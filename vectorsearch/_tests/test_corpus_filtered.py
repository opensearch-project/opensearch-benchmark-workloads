# SPDX-License-Identifier: Apache-2.0
#
# The OpenSearch Contributors require contributions made to
# this file be licensed under the Apache-2.0 license or a
# compatible open source license.

"""corpus-filtered-index and corpus-filtered-search: buckets added at ingest to an HDF5 data set, the query pool,
ground truth from the file, and the param sources.

Run from the repository root: python -m unittest vectorsearch._tests.test_corpus_filtered
"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace

import h5py
import numpy as np

from osbenchmark import exceptions
from vectorsearch import corpus_filtered as cf
from vectorsearch import filtered_corpus as fc
from vectorsearch import filtered_dataset as fd
from vectorsearch import filtered_random as fr

WORKLOAD = SimpleNamespace(corpora=[], indices=[], data_streams=[])


def write_dataset(path, rows=23000, dims=6, tests=40):
    rng = np.random.default_rng(0)
    with h5py.File(path, "w") as handle:
        handle["train"] = rng.normal(size=(rows, dims)).astype("float32")
        handle["test"] = rng.normal(size=(tests, dims)).astype("float32")


def naive_ground_truth(path, seed, pool, k, space_type):
    """Reference: every row at once, each row's bucket on its own, one entry at a time, a full sort (ties by id)."""
    with h5py.File(path, "r") as handle:
        vectors = np.asarray(handle["train"][:], dtype=np.float64)
    ids = np.arange(len(vectors))
    buckets = np.array([fd.block_permutation(seed, row // fc.BLOCK_ROWS)[row % fc.BLOCK_ROWS] for row in ids])
    out = []
    for entry in range(len(pool)):
        query = pool.vectors[entry].astype(np.float64)
        distance = ((vectors - query) ** 2).sum(axis=1) if space_type == "l2" else -(vectors @ query)
        candidates = np.where(buckets < pool.values[entry])[0]
        order = candidates[np.lexsort((ids[candidates], distance[candidates]))][:k]
        out.append(list(ids[order]) + [-1] * (k - len(order)))
    return np.array(out, dtype=np.int64)


class CorpusFiltered(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.addCleanup(fr._STATE.clear)
        self.data = os.path.join(self.tmp, "data.hdf5")
        write_dataset(self.data)
        self.params = {"target_index_bulk_index_data_set_path": self.data, "filtered_seed": 3, "query_count": 20,
                       "query_k": 10, "filtered_levels": [0.01, 0.3], "index": "ix", "field": "vec",
                       "filtered_ground_truth_dir": os.path.join(self.tmp, "gt")}

    def test_buckets_are_exact_per_block(self):
        values = fd.buckets(np.arange(3 * fc.BLOCK_ROWS), 7).reshape(3, fc.BLOCK_ROWS)
        self.assertTrue(((values < 500).sum(axis=1) == 500).all())

    def test_ground_truth_equals_a_naive_reference(self):
        for space_type in ("l2", "innerproduct"):
            corpus, pool_spec, k, space, _ = fd.specs(dict(self.params, target_index_space_type=space_type))
            pool = fd.Pool(corpus, pool_spec)
            ids, _ = fc.ground_truth(corpus, pool, k, space, batch=7)
            np.testing.assert_array_equal(ids, naive_ground_truth(self.data, 3, pool, k, space))

    def test_bulk_adds_the_bucket_of_each_row(self):
        source = cf.CorpusFilteredBulkParamSource(WORKLOAD, {"data_set_format": "hdf5", "data_set_path": self.data,
                                                             "field": "vec", "bulk_size": 900, "index": "ix",
                                                             "filtered_seed": 3})
        buckets = {}
        for partition_index in range(2):
            partition = source.partition(partition_index, 2)
            while True:
                try:
                    body = partition.params()["body"]
                except StopIteration:
                    break
                for action, doc in zip(body[0::2], body[1::2]):
                    buckets[int(action["index"]["_id"])] = doc["bucket"]
        self.assertEqual(sorted(buckets), list(range(23000)))
        np.testing.assert_array_equal([buckets[row] for row in range(23000)], fd.buckets(np.arange(23000), 3))

    def test_search_sends_each_entry_with_its_truth(self):
        path = os.path.join(self.tmp, "p.json")
        with open(path, "w") as handle:
            json.dump(self.params, handle)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fc.main(["ground-truth", "--params", path]), 0)
        partition = cf.CorpusFilteredSearchParamSource(WORKLOAD, dict(self.params, query_profile="uniform")).partition(0, 1)
        corpus, pool_spec, k, space, _ = fd.specs(self.params)
        truth, _ = fc.ground_truth(corpus, fd.Pool(corpus, pool_spec), k, space)
        entries = []
        for _ in range(partition.picker.total):
            request = partition.params()
            entries.append(request["filtered-entry"])
            self.assertEqual(request["filtered-truth"], truth[request["filtered-entry"]].tolist())
            self.assertIn("range", request["body"]["query"]["knn"]["vec"]["filter"])
        self.assertEqual(sorted(entries), list(range(40)))

    def test_search_before_ground_truth_fails_clearly(self):
        with self.assertRaises(exceptions.ConfigurationError):
            cf.CorpusFilteredSearchParamSource(WORKLOAD, self.params).partition(0, 1)


if __name__ == "__main__":
    unittest.main()
