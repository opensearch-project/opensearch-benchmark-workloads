# SPDX-License-Identifier: Apache-2.0
#
# The OpenSearch Contributors require contributions made to
# this file be licensed under the Apache-2.0 license or a
# compatible open source license.

"""Filtered random-vector indexing and filtered k-NN search with recall (filtered_corpus.py has the data).

* ``filtered-random-bulk-param-source``: bulks documents 0 .. filtered_doc_count - 1 exactly once, each with a
  stable id (``_id``, or the ``id_field_name`` field where custom ids aren't allowed), its vector and the
  ``bucket``, ``category`` and ``tenant`` fields. Clients take whole blocks of filtered_corpus.BLOCK_ROWS rows
  in turn, so the corpus is the same for any client count or bulk size.
* ``filtered-random-search-param-source``: sends the pool's entries, each the normal k-NN query with the
  entry's filter. How often each entry is sent follows ``query_profile`` (query_profile.py): ``prod`` (default)
  sends entry at popularity position r with weight 1 / r^s, the same Zipf and drift as corpus-search's prod
  traffic, but each entry is sent as is so its ground truth holds; ``uniform`` picks every entry equally. With
  a time_period each client picks until the time is up; without, query_count x repetitions picks are made once
  and split across the clients.
* ``filtered-vector-search`` runner: the search, then recall@k and recall@1 against the entry's ground truth
  (padding ignored), returned to OSB as usual, and one line per response (entry, recall, service time) in
  ``<ground truth dir>/responses/<key>/`` for ``filtered_corpus.py summarize``'s breakdown by filter.
"""

import atexit
import copy
import json
import logging
import os
import threading
import time

import numpy as np

from osbenchmark import exceptions
from osbenchmark.worker_coordinator.runner import Query
from osbenchmark.workload.params import ParamSource, SearchParamSource

from . import filtered_corpus as fc
from . import query_profile as qp

_STATE = {}       # (key, gt dir) -> (pool, truth ids, counts), one per worker process


def _config_error(error):
    return exceptions.InvalidSyntax(str(error))


class FilteredRandomBulkParamSource(ParamSource):
    def __init__(self, workload, params, **kwargs):
        super().__init__(workload, params, **kwargs)
        try:
            self.corpus = fc.corpus_from(params)
        except fc.SpecError as error:
            raise _config_error(error)
        self.bulk_size = int(params.get("bulk-size", 100))
        self.index_name = params.get("index", "target_index")
        self.field = params.get("field", "target_field")
        self.id_field = params.get("id-field-name") or "_id"
        self.blocks = []
        self.block_position = 0
        self.current = None
        self.offset = 0
        self.sent = 0
        self.total = self.corpus.doc_count

    def partition(self, partition_index, total_partitions):
        partition = copy.copy(self)
        partition.blocks = list(range(partition_index, self.corpus.block_count, total_partitions))
        partition.total = sum(min(fc.BLOCK_ROWS, self.corpus.doc_count - b * fc.BLOCK_ROWS) for b in partition.blocks)
        partition.block_position, partition.current, partition.offset, partition.sent = 0, None, 0, 0
        return partition

    @property
    def infinite(self):
        return False              # OSB runs the task until params() raises StopIteration (base: one request)

    @property
    def percent_completed(self):
        return self.sent / float(self.total) if self.total else 1.0

    def _rows(self):
        while self.current is None or self.offset >= len(self.current["rows"]):
            if self.block_position >= len(self.blocks):
                raise StopIteration
            self.current = self.corpus.block(self.blocks[self.block_position])
            self.block_position += 1
            self.offset = 0
        start, stop = self.offset, min(self.offset + self.bulk_size, len(self.current["rows"]))
        self.offset = stop
        return start, stop

    def params(self):
        start, stop = self._rows()
        block = self.current
        body = []
        for position in range(start, stop):
            row = int(block["rows"][position])
            meta = {"_index": self.index_name}
            doc = {self.field: block["vectors"][position].tolist(), "bucket": int(block["bucket"][position]),
                   "category": int(block["category"][position]), "tenant": int(block["tenant"][position])}
            if self.id_field == "_id":
                meta["_id"] = str(row)
                body.append({"index": meta})
            else:                         # AOSS vector collections: no custom _id, the id is a field
                doc[self.id_field] = str(row)
                body.append({"create": meta})
            body.append(doc)
        self.sent += stop - start
        return {"body": body, "bulk-size": stop - start, "action-metadata-present": True, "unit": "docs",
                "index": self.index_name, "type": ""}


def load_state(corpus, pool_spec, k, space_type, key, directory, make_pool=None):
    """The pool and its ground truth for this worker process (refused when the file isn't this pool's)."""
    cache_key = (key, directory)
    if cache_key not in _STATE:
        pool = (make_pool or fc.Pool)(corpus, pool_spec)
        ids, counts, meta = fc.load_ground_truth(fc.gt_path(directory, key), key, pool)
        logging.getLogger(__name__).info(
            "filtered-random-search: key %s, %d of %d pool entries with ground truth (sample %s), mode %s, k %d",
            key, len(ids), len(pool), meta.get("sample"), pool_spec.mode, k)
        _STATE[cache_key] = (pool, ids, counts)
    return _STATE[cache_key]


class EntryPicker(object):
    """Which pool entry each request sends: the prod profile's popularity (query_profile.Prod over the pool
    entries, used for its order, ranks and drift only: the entries are sent unchanged) or uniform."""

    def __init__(self, entries, seed, profile, exponent, timed, repetitions, time_period, partition_index,
                 total_partitions):
        self.entries, self.timed, self.time_period = entries, timed, time_period
        self.prod = qp.Prod(np.zeros((entries, 1), np.float32), 0.0, seed, exponent) if profile == "prod" else None
        self.rng = np.random.default_rng([seed, partition_index + 1])
        self.started = None
        self.sequence, self.position = None, 0
        if not timed:
            sequence_rng = np.random.default_rng([seed, 0])
            if self.prod is not None:
                picks = self.prod.order[self.prod.ranks(sequence_rng, entries * repetitions)]
            else:
                picks = np.concatenate([sequence_rng.permutation(entries) for _ in range(repetitions)])
            base, extra = divmod(len(picks), total_partitions)
            start = partition_index * base + min(partition_index, extra)
            self.sequence = picks[start:start + base + (1 if partition_index < extra else 0)]

    @property
    def total(self):
        return None if self.timed else len(self.sequence)

    def next(self):
        if not self.timed:
            if self.position >= len(self.sequence):
                raise StopIteration
            self.position += 1
            return int(self.sequence[self.position - 1])
        if self.prod is None:
            return int(self.rng.integers(self.entries))
        now = time.monotonic()
        self.started = self.started or now
        epoch = qp.drift_epoch(now - self.started, self.time_period)
        order = np.roll(self.prod.order, -epoch * self.prod.rotate_by) if epoch else self.prod.order
        return int(order[self.prod.ranks(self.rng, 1)[0]])


class FilteredRandomSearchParamSource(SearchParamSource):
    # the corpus and pool: seeded random here; corpus_filtered.py's subclass reads an existing data set
    specs = staticmethod(fc.specs)
    make_pool = staticmethod(fc.Pool)

    def __init__(self, workload, params, **kwargs):
        super().__init__(workload, params, **kwargs)
        try:
            self.corpus, self.pool_spec, self.k, self.space_type, self.key = self.specs(params)
            self.exponent = qp.exponent(params.get("query_concentration"))
        except (fc.SpecError, ValueError) as error:
            raise _config_error(error)
        self.profile = str(params.get("query_profile") or qp.DEFAULT_PROFILE).lower()
        if self.profile not in qp.PROFILES:
            raise exceptions.InvalidSyntax(f"query_profile must be one of {', '.join(qp.PROFILES)}, "
                                           f"got {params.get('query_profile')!r}")
        self.field = params.get("field", "target_field")
        self.directory = fc.gt_dir(params)
        self.timed = bool(params.get("timed", False))
        self.time_period = float(params.get("time_period") or 0)
        self.repetitions = int(params.get("repetitions", 1))
        extras = params.get("body") or {}
        if not isinstance(extras, dict) or "query" in extras:
            raise exceptions.InvalidSyntax("filtered-random-search builds the query with its filter; query_body may "
                                           "set response options (_source, docvalue_fields, stored_fields), not query")
        self.extras = copy.deepcopy(extras)
        request_params = dict(self.query_params.get("request-params") or {})
        request_params.setdefault("_source", "false")
        request_params.setdefault("allow_partial_search_results", "false")
        self.query_params.update({"request-params": request_params, "k": self.k,
                                  "id-field-name": params.get("id-field-name") or "_id",
                                  "filtered-key": self.key, "filtered-dir": self.directory})
        self.picker, self.pool, self.truth, self.current = None, None, None, 0

    @property
    def infinite(self):
        return self.timed

    def partition(self, partition_index, total_partitions):
        try:
            pool, truth, _ = load_state(self.corpus, self.pool_spec, self.k, self.space_type, self.key, self.directory,
                                        self.make_pool)
        except fc.SpecError as error:
            raise exceptions.ConfigurationError(str(error))
        partition = copy.copy(self)
        partition.query_params = copy.deepcopy(self.query_params)
        partition.pool, partition.truth, partition.current = pool, truth, 0
        partition.picker = EntryPicker(len(truth), self.pool_spec.seed, self.profile, self.exponent, self.timed,
                                       self.repetitions, self.time_period, partition_index, total_partitions)
        return partition

    @property
    def percent_completed(self):
        total = self.picker.total if self.picker else None
        return self.current / float(total) if total else None

    def params(self):
        if self.picker is None:
            raise exceptions.WorkloadConfigError("Do not use a FilteredRandomSearchParamSource without partitioning")
        entry = self.picker.next()
        body = copy.deepcopy(self.extras)
        body["size"] = self.k
        body["query"] = {"knn": {self.field: {"vector": self.pool.vectors[entry].tolist(), "k": self.k,
                                              "filter": self.pool.filter_query(entry)}}}
        self.current += 1
        out = dict(self.query_params)
        out.update({"body": body, "filtered-entry": entry, "filtered-truth": self.truth[entry].tolist()})
        return out


class ResponseLog(object):
    """One jsonl file per worker process: {t, e, r, r1, ms, h} per response. Each line is written to the kernel
    as it comes (line buffered, the file kept open), so a worker OSB stops without running atexit loses nothing;
    it happens after the request, outside OSB's service time."""

    def __init__(self):
        self.lock = threading.Lock()
        self.handles = {}
        atexit.register(self.close)

    def add(self, directory, key, record):
        line = json.dumps(record, separators=(",", ":")) + "\n"
        with self.lock:
            handle = self.handles.get((directory, key))
            if handle is None:
                folder = fc.responses_dir(directory, key)
                os.makedirs(folder, exist_ok=True)
                handle = open(os.path.join(folder, f"{os.getpid()}.jsonl"), "a", buffering=1)
                self.handles[(directory, key)] = handle
            handle.write(line)

    def close(self):
        with self.lock:
            handles, self.handles = self.handles, {}
        for handle in handles.values():
            handle.close()


RESPONSES = ResponseLog()


def hit_ids(content, id_field):
    out = []
    for hit in ((content or {}).get("hits") or {}).get("hits") or []:
        if id_field in hit:
            out.append(hit[id_field])
        elif id_field in (hit.get("fields") or {}):
            out.append(hit["fields"][id_field][0])
        elif id_field in (hit.get("_source") or {}):
            out.append(hit["_source"][id_field])
    return out


class FilteredVectorSearchRunner(Query):
    """A k-NN search whose recall is scored here against the entry's own ground truth."""

    async def __call__(self, opensearch, params):
        request_params, headers = self._transport_request_params(params)
        encoding = self._query_headers(params)
        if encoding is not None:
            headers.update(encoding)
        opensearch.return_raw_response()
        started = time.perf_counter()
        response = await self._raw_search(opensearch, None, params["index"], params["body"], request_params,
                                          headers=headers or None)
        service_ms = (time.perf_counter() - started) * 1000.0
        content = json.loads(response.getvalue())
        ids = hit_ids(content, params.get("id-field-name") or "_id")
        truth, k = params["filtered-truth"], int(params["k"])
        recall_k, recall_1 = fc.recall(ids, truth, k), fc.recall(ids[:1], truth[:1], 1)
        RESPONSES.add(params["filtered-dir"], params["filtered-key"],
                      {"t": round(time.time(), 3), "e": int(params["filtered-entry"]), "r": round(recall_k, 4),
                       "r1": recall_1, "ms": round(service_ms, 3), "h": len(ids)})
        total = ((content.get("hits") or {}).get("total") or {})
        return {"weight": 1, "unit": "ops", "success": True, "recall@k": recall_k, "recall@1": recall_1,
                "hits": total.get("value", 0) if isinstance(total, dict) else total,
                "took": content.get("took", 0), "timed_out": content.get("timed_out", False)}

    def __repr__(self, *args, **kwargs):
        return "filtered-vector-search"


def register(registry):
    """Registers filtered-random's two param sources and its filtered-vector-search runner."""
    registry.register_param_source("filtered-random-bulk-param-source", FilteredRandomBulkParamSource)
    registry.register_param_source("filtered-random-search-param-source", FilteredRandomSearchParamSource)
    registry.register_runner("filtered-vector-search", FilteredVectorSearchRunner(), async_runner=True)
