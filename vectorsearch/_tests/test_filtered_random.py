# SPDX-License-Identifier: Apache-2.0
#
# The OpenSearch Contributors require contributions made to
# this file be licensed under the Apache-2.0 license or a
# compatible open source license.

"""filtered-random-index and filtered-random-search: the seeded corpus, the query pool, brute-force ground truth,
recall, the param sources and the filtered-vector-search runner.

Run from the repository root: python -m unittest vectorsearch._tests.test_filtered_random
"""
import asyncio
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

from osbenchmark import exceptions
from vectorsearch import filtered_corpus as fc
from vectorsearch import filtered_random as fr

WORKLOAD = SimpleNamespace(corpora=[], indices=[], data_streams=[])
SMALL = {"filtered_doc_count": 23000, "target_index_dimension": 8, "num_centers": 20, "filtered_tenant_count": 12,
         "filtered_seed": 5}
MIX = {"filtered_mode": "mix", "filtered_mix": {"tenant": 0.6, "bucket": 0.3, "category": 0.1},
       "filtered_levels": [0.01, 0.05, 0.3], "query_count": 1000}


def corpus_params(**overrides):
    return dict(SMALL, **overrides)


def write_json(path, value):
    with open(path, "w") as handle:
        json.dump(value, handle)


def naive_ground_truth(corpus, pool, k, space_type, entries):
    """Reference: every document at once, one entry at a time, a full sort (ties by id)."""
    blocks = list(corpus.blocks())
    vectors = np.concatenate([block["vectors"] for block in blocks]).astype(np.float64)
    fields = {kind: np.concatenate([block[kind] for block in blocks]) for kind in fc.FILTER_KINDS}
    ids = np.concatenate([block["rows"] for block in blocks])
    out = []
    for entry in range(entries):
        kind, value = pool.kinds[entry], pool.values[entry]
        mask = fields[kind] < value if kind == "bucket" else fields[kind] == value
        query = pool.vectors[entry].astype(np.float64)
        distance = ((vectors - query) ** 2).sum(axis=1) if space_type == "l2" else -(vectors @ query)
        candidates = np.where(mask)[0]
        order = candidates[np.lexsort((ids[candidates], distance[candidates]))][:k]
        out.append(list(ids[order]) + [-1] * (k - len(order)))
    return np.array(out, dtype=np.int64)


class Corpus(unittest.TestCase):
    def test_regenerated_documents_equal_the_indexed_ones(self):
        params = dict(corpus_params(), **{"bulk-size": 333, "index": "ix", "field": "vec"})
        source = fr.FilteredRandomBulkParamSource(WORKLOAD, params)
        indexed = {}
        for partition_index in range(3):
            partition = source.partition(partition_index, 3)
            self.assertFalse(partition.infinite)                  # OSB runs it until StopIteration
            while True:
                try:
                    request = partition.params()
                except StopIteration:
                    break
                body = request["body"]
                for action, doc in zip(body[::2], body[1::2]):
                    indexed[int(action["index"]["_id"])] = doc
            self.assertAlmostEqual(partition.percent_completed, 1.0)
        corpus = fc.corpus_from(params)
        self.assertEqual(sorted(indexed), list(range(corpus.doc_count)))
        for block in corpus.blocks():
            for position, row in enumerate(block["rows"]):
                doc = indexed[int(row)]
                self.assertEqual(doc["vec"], block["vectors"][position].tolist())
                for kind in fc.FILTER_KINDS:
                    self.assertEqual(doc[kind], int(block[kind][position]))

    def test_id_field_where_custom_ids_are_not_allowed(self):
        params = dict(corpus_params(filtered_doc_count=5), **{"id-field-name": "id"})
        body = fr.FilteredRandomBulkParamSource(WORKLOAD, params).partition(0, 1).params()["body"]
        self.assertEqual(body[0], {"create": {"_index": "target_index"}})
        self.assertEqual(body[1]["id"], "0")

    def test_bucket_selectivity_is_exact_on_100k_docs(self):
        corpus = fc.corpus_from(corpus_params(filtered_doc_count=100000))
        buckets = np.concatenate([block["bucket"] for block in corpus.blocks()])
        for level in (0.01, 0.05, 0.3):
            self.assertEqual(int((buckets < fc.level_threshold(level)).sum()), int(level * 100000))

    def test_tenants_follow_zipf(self):
        corpus = fc.corpus_from(corpus_params(filtered_doc_count=100000, filtered_tenant_count=100))
        tenants = np.concatenate([block["tenant"] for block in corpus.blocks()])
        harmonic = sum(1.0 / rank for rank in range(1, 101))
        for tenant in (0, 1, 9):
            self.assertAlmostEqual(float((tenants == tenant).mean()), (1.0 / (tenant + 1)) / harmonic, delta=0.01)

    def test_category_is_the_blob_label(self):
        corpus = fc.corpus_from(corpus_params(cluster_std=0.5))     # blobs far apart at 8-d
        block = corpus.block(0)
        centers = fc.cluster_centers(corpus.num_centers, corpus.dims)
        nearest = ((block["vectors"][:500, None, :] - centers[None, :, :]) ** 2).sum(axis=2).argmin(axis=1)
        np.testing.assert_array_equal(nearest, block["category"][:500])

    def test_calibrated_blob_defaults(self):
        corpus = fc.corpus_from({"filtered_doc_count": 10000, "target_index_dimension": 8})
        self.assertEqual((corpus.num_centers, corpus.cluster_std), (2250, 55.0))
        direct = fc.CorpusSpec(10000, 8)
        self.assertEqual((direct.num_centers, direct.cluster_std), (2250, 55.0))

    def test_missing_required_params_are_refused(self):
        with self.assertRaises(exceptions.InvalidSyntax):
            fr.FilteredRandomBulkParamSource(WORKLOAD, {"filtered_doc_count": None, "target_index_dimension": 8})


class Pool(unittest.TestCase):
    def pool(self, **params):
        return fc.Pool(fc.corpus_from(corpus_params()), fc.pool_from(params))

    def test_mix_proportions(self):
        pool = self.pool(**MIX)
        self.assertEqual({kind: pool.kinds.count(kind) for kind in fc.FILTER_KINDS},
                         {"tenant": 600, "bucket": 300, "category": 100})
        categories = [entry for entry in range(len(pool)) if pool.kinds[entry] == "category"]
        np.testing.assert_array_equal(pool.values[categories], pool.labels[categories])

    def test_sweep_uses_the_same_vectors_at_every_level(self):
        low, high = self.pool(filtered_level=0.01, query_count=50), self.pool(filtered_level=0.3, query_count=50)
        np.testing.assert_array_equal(low.vectors, high.vectors)
        self.assertEqual(low.filter_query(0), {"range": {"bucket": {"lt": 100}}})

    def test_pool_is_determined_by_its_seed(self):
        first, again, other = self.pool(query_seed=3, **MIX), self.pool(query_seed=3, **MIX), self.pool(query_seed=4, **MIX)
        np.testing.assert_array_equal(first.vectors, again.vectors)
        self.assertEqual(first.kinds, again.kinds)
        self.assertFalse(np.array_equal(first.vectors, other.vectors))

    def test_bad_pool_params_are_refused(self):
        for params in ({"filtered_level": 0.00001}, {}, {"filtered_mode": "mix", "filtered_mix": {"tenant": 0.5}},
                       {"filtered_mode": "mix", "filtered_mix": {"bucket": 1.0}}):
            with self.assertRaises(fc.SpecError, msg=params):
                fc.pool_from(params)


class GroundTruth(unittest.TestCase):
    def check_against_naive(self, space_type):
        corpus = fc.corpus_from(corpus_params())
        pool = fc.Pool(corpus, fc.pool_from(dict(MIX, query_count=60)))
        pool.kinds[0], pool.values[0] = "tenant", 10 ** 6            # no document has this tenant
        ids, counts = fc.ground_truth(corpus, pool, 10, space_type, batch=7)
        np.testing.assert_array_equal(ids, naive_ground_truth(corpus, pool, 10, space_type, len(pool)))
        self.assertEqual(counts[0], 0)
        self.assertTrue((ids[0] == -1).all())

    def test_brute_force_equals_a_naive_reference_l2(self):
        self.check_against_naive("l2")

    def test_brute_force_equals_a_naive_reference_innerproduct(self):
        self.check_against_naive("innerproduct")

    def test_recall_math(self):
        self.assertAlmostEqual(fc.recall(["1", "9", "3"], [1, 2, 3], 3), 2 / 3.0)
        self.assertEqual(fc.recall(["2", "1"], [1, 2, -1, -1], 4), 1.0)        # padding ignored
        self.assertEqual(fc.recall([], [-1, -1], 2), 1.0)                      # nothing to find, nothing found
        self.assertEqual(fc.recall(["4"], [-1, -1], 2), 0.0)


class Search(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.addCleanup(fr._STATE.clear)
        self.params = dict(corpus_params(), filtered_mode="mix", filtered_mix={"tenant": 0.5, "bucket": 0.5},
                           filtered_levels=[0.05], query_count=40, query_k=5, index="ix", field="vec",
                           filtered_ground_truth_dir=os.path.join(self.tmp, "gt"), body={"_source": False})
        path = os.path.join(self.tmp, "params.json")
        write_json(path, self.params)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(fc.main(["ground-truth", "--params", path]), 0)
        self.assertTrue(out.getvalue().startswith("GROUND_TRUTH_OK "))
        self.path = path

    def test_requests_carry_the_filter_and_ground_truth(self):
        source = fr.FilteredRandomSearchParamSource(WORKLOAD, dict(self.params, repetitions=2))
        sent = []
        for partition_index in range(3):
            partition = source.partition(partition_index, 3)
            while True:
                try:
                    sent.append(partition.params())
                except StopIteration:
                    break
        self.assertEqual(len(sent), 80)                                    # query_count x repetitions, split
        corpus, pool_spec, k, space_type, key = fc.specs(self.params)
        pool = fc.Pool(corpus, pool_spec)
        truth, _ = fc.ground_truth(corpus, pool, 5)
        for request in sent:
            entry = request["filtered-entry"]
            self.assertEqual(request["body"]["query"]["knn"]["vec"]["filter"], pool.filter_query(entry))
            self.assertEqual(request["filtered-truth"], truth[entry].tolist())
        counts = np.bincount([request["filtered-entry"] for request in sent], minlength=40)
        self.assertGreater(counts.max(), 2 * np.median(counts))            # prod: popular entries more often

    def test_search_before_ground_truth_fails_clearly(self):
        source = fr.FilteredRandomSearchParamSource(WORKLOAD, dict(self.params, filtered_seed=99))
        with self.assertRaises(exceptions.ConfigurationError) as ctx:
            source.partition(0, 1)
        self.assertIn("ground-truth step", str(ctx.exception))

    def test_runner_scores_recall_and_the_summary_reads_it(self):
        request = fr.FilteredRandomSearchParamSource(WORKLOAD, self.params).partition(0, 1).params()
        truth = [str(t) for t in request["filtered-truth"] if t >= 0]
        hits = truth[:2] + ["999999"] * 3

        sent = []

        async def raw_search(runner, opensearch, doc_type, index, body, params, headers=None):
            sent.append(body)       # the real one also marks OSB's request timing, set up by OSB's executor
            payload = {"took": 1, "hits": {"total": {"value": 5}, "hits": [{"_id": hit} for hit in hits]}}
            return SimpleNamespace(getvalue=lambda: json.dumps(payload).encode())
        client = SimpleNamespace(return_raw_response=lambda: None)
        with mock.patch.object(fr, "RESPONSES", fr.ResponseLog()) as responses, \
                mock.patch.object(fr.FilteredVectorSearchRunner, "_raw_search", raw_search):
            result = asyncio.run(fr.FilteredVectorSearchRunner()(client, request))
            responses.close()
        self.assertEqual(sent[0]["query"]["knn"]["vec"]["filter"], request["body"]["query"]["knn"]["vec"]["filter"])
        self.assertAlmostEqual(result["recall@k"], 2.0 / len(truth))
        self.assertEqual(result["recall@1"], 1.0)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(fc.main(["summarize", "--params", self.path]), 0)
        summary = json.loads(out.getvalue().split("FILTERED_RECALL_JSON ", 1)[1])
        self.assertEqual(summary["overall"]["responses"], 1)

    def test_register(self):
        names = []
        registry = SimpleNamespace(register_param_source=lambda name, source: names.append(name),
                                   register_runner=lambda name, runner, **kwargs: names.append(name))
        fr.register(registry)
        self.assertEqual(names, ["filtered-random-bulk-param-source", "filtered-random-search-param-source",
                                 "filtered-vector-search"])


if __name__ == "__main__":
    unittest.main()
