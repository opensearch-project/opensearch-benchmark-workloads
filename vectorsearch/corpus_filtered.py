# SPDX-License-Identifier: Apache-2.0
#
# The OpenSearch Contributors require contributions made to
# this file be licensed under the Apache-2.0 license or a
# compatible open source license.

"""Filtered k-NN search with recall on an existing HDF5 data set (filtered_dataset.py has the data).

* ``corpus-filtered-bulk-param-source``: OSB's data set bulk (``bulk-vector-data-set``), each document keeping its
  row number as its id (``_id``, or the ``id-field-name`` field), with an integer ``bucket`` added from that row
  number and ``filtered_seed``, so one index serves any selectivity: ``bucket < p * 10000`` matches p of the docs.
* ``corpus-filtered-search-param-source``: filtered_random.py's search (each pool entry its k-NN query with
  ``bucket < level``, sent as the ``query_profile`` says, recall against the ground-truth step's file), with the pool
  read from the data set: its test queries or its indexed rows.
* ``filtered-vector-search``: filtered_random.py's runner, registered here too so either module can run alone.
"""

from osbenchmark import exceptions
from osbenchmark.workload.params import BulkVectorsFromDataSetParamSource

from . import filtered_dataset as fd
from . import filtered_random as fr


class CorpusFilteredBulkParamSource(BulkVectorsFromDataSetParamSource):
    def __init__(self, workload, params, **kwargs):
        super().__init__(workload, params, **kwargs)
        seed = params.get("filtered_seed", 1)
        if not fd.whole(seed, 0):
            raise exceptions.InvalidSyntax(f"filtered_seed must be a whole number >= 0, got {seed!r}")
        self.bucket_seed = int(seed)

    def params(self):
        out = super().params()
        body = out.get("body")
        if not isinstance(body, list) or len(body) % 2:
            raise exceptions.BenchmarkAssertionError("corpus-filtered bulk: expected action and document pairs")
        rows = []
        for action, doc in zip(body[0::2], body[1::2]):
            meta = next(iter(action.values())) if isinstance(action, dict) and action else {}
            row = meta.get("_id") if self.id_field_name == "_id" else doc.get(self.id_field_name)
            if row is None:
                raise exceptions.BenchmarkAssertionError(
                    f"corpus-filtered bulk: a document without its row id ({self.id_field_name})")
            rows.append(int(row))
        for doc, bucket in zip(body[1::2], fd.buckets(rows, self.bucket_seed)):
            doc["bucket"] = int(bucket)
        return out


class CorpusFilteredSearchParamSource(fr.FilteredRandomSearchParamSource):
    specs = staticmethod(fd.specs)
    make_pool = staticmethod(fd.Pool)


def register(registry):
    """Registers corpus-filtered's two param sources and the filtered-vector-search runner."""
    registry.register_param_source("corpus-filtered-bulk-param-source", CorpusFilteredBulkParamSource)
    registry.register_param_source("corpus-filtered-search-param-source", CorpusFilteredSearchParamSource)
    registry.register_runner("filtered-vector-search", fr.FilteredVectorSearchRunner(), async_runner=True)
