# SPDX-License-Identifier: Apache-2.0
#
# The OpenSearch Contributors require contributions made to
# this file be licensed under the Apache-2.0 license or a
# compatible open source license.

"""Filtered k-NN search on an existing HDF5 data set: the bucket field, the query pool and the ground truth.

numpy and h5py only (no OSB imports), like filtered_corpus.py, whose ground truth, recall and summary this reuses.
filtered_corpus.py's CLI (ground-truth, summarize) runs this mode when the params name
``target_index_bulk_index_data_set_path``; corpus_filtered.py has the OSB param sources.

**Bucket.** Row ``r`` of the ``train`` key (document id ``r``, as OSB's data set bulk numbers them) gets
``bucket = permutation(filtered_seed, r // 10000)[r % 10000]``: each block of 10,000 rows is a seeded permutation of
0..9999, so ``bucket < p * 10000`` matches exactly a fraction p of every whole block (and of a corpus whose doc count
is a multiple of 10,000). The bulk adds it to each document at ingest; nothing else changes in the documents.

**Pool.** ``query_count`` query vectors, picked with ``query_seed``: from the ``test`` key
(``filtered_query_source`` ``test``, the default: of ``query_data_set_path`` when set, else of the indexed file) or
from the indexed rows themselves (``corpus``, as corpus-search samples). ``filtered_level`` gives every entry
``bucket < level``; ``filtered_levels`` puts every query vector at every level (entry ``i * query_count + v`` is
vector v at level i), so the levels are compared on the same vectors.

**Ground truth.** filtered_corpus.ground_truth over the indexed rows, read ``BLOCK_ROWS`` at a time with their
buckets (bounded memory), with the index's space type. The key hashes the data set file (path, bytes, rows used,
dims), the bucket seed, the pool (source, its file, size, seed, levels), k and the space type.
"""

import functools
import hashlib
import json
import os

import numpy as np

try:
    from . import filtered_corpus as fc               # inside the workload package
except ImportError:
    import filtered_corpus as fc                      # run as a script from its own directory

BUCKET_STREAM = 4             # rng stream of the bucket permutations (filtered_corpus.py uses 1, 2 and 3)
POOL_STREAM = 2               # rng stream of the query pick
SOURCES = ("test", "corpus")
FORMATS = ("hdf5",)
TRAIN, TEST = "train", "test"
VERSION = 1                   # bump when generation changes: old ground-truth files then stop matching
DATASET_PATH = "target_index_bulk_index_data_set_path"

SpecError = fc.SpecError


def is_dataset(params):
    """True when the params index (or search) an existing data set file rather than seeded random vectors."""
    return bool(params.get(DATASET_PATH))


def whole(value, low):
    return isinstance(value, (int, np.integer)) and not isinstance(value, bool) and value >= low


@functools.lru_cache(maxsize=32)
def block_permutation(seed, block_index):
    """The buckets of rows block_index * BLOCK_ROWS ..., a seeded permutation of 0..BUCKET_SPAN - 1."""
    permutation = np.random.default_rng([seed, BUCKET_STREAM, block_index]).permutation(fc.BUCKET_SPAN)
    permutation = permutation.astype(np.int64)
    permutation.setflags(write=False)
    return permutation


def buckets(rows, seed):
    """The bucket of each row number (int64 array)."""
    rows = np.asarray(rows, dtype=np.int64)
    if rows.size and rows.min() < 0:
        raise SpecError("row numbers are >= 0")
    out = np.empty(rows.shape, dtype=np.int64)
    block_of = rows // fc.BLOCK_ROWS
    for block_index in np.unique(block_of):
        selected = block_of == block_index
        out[selected] = block_permutation(int(seed), int(block_index))[rows[selected] % fc.BLOCK_ROWS]
    return out


def _h5py():
    try:
        import h5py
    except ImportError as error:              # OSB depends on h5py, so its python has it
        raise SpecError(f"h5py is needed to read the data set ({error}); run with OSB's python")
    return h5py


def _absolute(path):
    return os.path.abspath(os.path.expanduser(str(path)))


def key_shape(path, key):
    """(rows, dims) of a key of an HDF5 file."""
    h5py = _h5py()
    try:
        with h5py.File(path, "r") as handle:
            if key not in handle:
                raise SpecError(f"{path} has no {key!r} key (it has {', '.join(sorted(handle.keys()))})")
            shape = handle[key].shape
    except OSError as error:
        raise SpecError(f"can't read the data set {path}: {error}")
    if len(shape) != 2:
        raise SpecError(f"{path} {key!r} is {len(shape)}-dimensional, not rows x dims")
    return int(shape[0]), int(shape[1])


def read_rows(path, key, rows):
    """The rows (sorted, distinct) of a key, float32."""
    h5py = _h5py()
    rows = np.asarray(rows, dtype=np.int64)
    with h5py.File(path, "r") as handle:
        data = handle[key]
        if len(rows) == data.shape[0]:
            return np.asarray(data[:], dtype=np.float32)
        return np.asarray(data[rows], dtype=np.float32)


class DatasetCorpus(object):
    """The indexed rows 0 .. doc_count - 1 of the file's train key, each with its bucket."""

    def __init__(self, path, data_format="hdf5", num_vectors=-1, seed=1):
        if not path:
            raise SpecError(f"{DATASET_PATH} is required: the HDF5 file the index was built from")
        if data_format not in FORMATS:
            raise SpecError(f"target_index_bulk_index_data_set_format must be hdf5 for a filtered search on a data set "
                            f"(ground truth reads the file), got {data_format!r}")
        if not whole(num_vectors, -1) or num_vectors == 0:
            raise SpecError(f"target_index_num_vectors must be -1 (every row) or a whole number >= 1, got {num_vectors!r}")
        if not whole(seed, 0):
            raise SpecError(f"filtered_seed must be a whole number >= 0, got {seed!r}")
        self.path = _absolute(path)
        if not os.path.isfile(self.path):
            raise SpecError(f"no data set file at {self.path}: the ground truth reads the file the index was built from")
        self.format, self.seed = data_format, int(seed)
        rows, self.dims = key_shape(self.path, TRAIN)
        self.doc_count = rows if num_vectors < 0 or num_vectors > rows else int(num_vectors)
        self.bytes = os.path.getsize(self.path)

    def as_dict(self):
        return {"path": self.path, "bytes": self.bytes, "format": self.format, "doc_count": self.doc_count,
                "dims": self.dims, "seed": self.seed}

    @property
    def block_count(self):
        return (self.doc_count + fc.BLOCK_ROWS - 1) // fc.BLOCK_ROWS

    def _block(self, data, block_index):
        first = block_index * fc.BLOCK_ROWS
        rows = min(fc.BLOCK_ROWS, self.doc_count - first)
        if block_index < 0 or rows <= 0:
            raise IndexError(f"block {block_index} is outside the corpus ({self.block_count} blocks)")
        row_numbers = np.arange(first, first + rows, dtype=np.int64)
        return {"rows": row_numbers, "vectors": np.asarray(data[first:first + rows], dtype=np.float32),
                "bucket": buckets(row_numbers, self.seed)}

    def block(self, block_index):
        """Rows [block_index * BLOCK_ROWS, ...) as a dict: rows, vectors (float32), bucket."""
        h5py = _h5py()
        with h5py.File(self.path, "r") as handle:
            return self._block(handle[TRAIN], block_index)

    def blocks(self):
        h5py = _h5py()
        with h5py.File(self.path, "r") as handle:
            data = handle[TRAIN]
            for block_index in range(self.block_count):
                yield self._block(data, block_index)


class PoolSpec(object):
    """What decides the pool: query_count, query_seed, filtered_level or filtered_levels, filtered_query_source
    and the query file (bound to the corpus by bind(): the test key's file, or the corpus itself)."""

    def __init__(self, size=1000, seed=1, level=None, levels=None, source="test", query_path=None):
        if not whole(size, 1):
            raise SpecError(f"query_count (the number of query vectors) must be a whole number >= 1, got {size!r}")
        if not whole(seed, 0):
            raise SpecError(f"query_seed must be a whole number >= 0, got {seed!r}")
        if source not in SOURCES:
            raise SpecError(f"filtered_query_source must be one of {', '.join(SOURCES)}, got {source!r}")
        if (level is None) == (levels is None):
            raise SpecError("set one of filtered_level (one selectivity, e.g. 0.01) or filtered_levels (every query at "
                            "each, e.g. [0.01, 0.05, 0.3])")
        if level is not None:
            fc.level_threshold(level)
            self.levels = [float(level)]
        else:
            if not isinstance(levels, list) or not levels:
                raise SpecError("filtered_levels is a list of selectivities, e.g. [0.01, 0.05, 0.3]")
            for value in levels:
                fc.level_threshold(value)
            if len(set(float(value) for value in levels)) != len(levels):
                raise SpecError(f"filtered_levels {levels!r} has a level twice")
            self.levels = [float(value) for value in levels]
        self.size, self.seed, self.source = int(size), int(seed), source
        self.mode = "sweep" if level is not None else "levels"
        # corpus samples the indexed rows: a query file in the params (the run's base params) is not read
        self.query_path = _absolute(query_path) if query_path and source == "test" else None
        self.query_file, self.query_bytes, self.query_rows = None, None, None

    def bind(self, corpus):
        """Resolve the query file against the corpus: (file, key, rows available)."""
        if self.source == "corpus":
            self.query_file, key, available = corpus.path, TRAIN, corpus.doc_count
        else:
            self.query_file, key = self.query_path or corpus.path, TEST
            if not os.path.isfile(self.query_file):
                raise SpecError(f"no query file at {self.query_file}")
            available, dims = key_shape(self.query_file, TEST)
            if dims != corpus.dims:
                raise SpecError(f"the test queries have {dims} dims, the indexed vectors {corpus.dims}")
        if self.size > available:
            raise SpecError(f"query_count {self.size} but {self.query_file} {key!r} has {available} rows"
                            + ("; lower query_count, or use filtered_query_source corpus" if key == TEST else ""))
        self.query_bytes, self.query_rows = os.path.getsize(self.query_file), available
        return self.query_file, key, available

    def as_dict(self):
        return {"size": self.size, "seed": self.seed, "mode": self.mode, "levels": self.levels, "source": self.source,
                "query_file": self.query_file, "query_bytes": self.query_bytes}


class Pool(object):
    """The query pool, as filtered_corpus.Pool: vectors (entries x dims float32), kinds (all "bucket"), values
    (the bucket thresholds), levels (each entry's fraction); rows are the query vectors' rows in their key."""

    def __init__(self, corpus, spec):
        self.corpus, self.spec = corpus, spec
        path, key, available = spec.bind(corpus)
        rng = np.random.default_rng([spec.seed, POOL_STREAM])
        self.rows = np.sort(rng.choice(available, size=spec.size, replace=False)).astype(np.int64)
        vectors = read_rows(path, key, self.rows)
        count = len(spec.levels)
        self.vectors = np.tile(vectors, (count, 1)) if count > 1 else vectors
        self.levels = [level for level in spec.levels for _ in range(spec.size)]
        self.kinds = ["bucket"] * len(self.levels)
        self.values = np.array([fc.level_threshold(level) for level in self.levels], dtype=np.int64)

    def __len__(self):
        return len(self.kinds)

    def filter_query(self, entry):
        return {"range": {"bucket": {"lt": int(self.values[entry])}}}


def pool_from(params):
    """The pool spec of a params dict, checked without reading any file (the contract uses it)."""
    kwargs = {}
    for param, field in (("query_count", "size"), ("query_seed", "seed"), ("filtered_level", "level"),
                         ("filtered_levels", "levels"), ("filtered_query_source", "source")):
        if params.get(param) is not None:
            kwargs[field] = params[param]
    if params.get("query_data_set_path"):
        kwargs["query_path"] = params["query_data_set_path"]
    return PoolSpec(**kwargs)


def corpus_from(params):
    num_vectors = params.get("target_index_num_vectors", -1)
    return DatasetCorpus(params.get(DATASET_PATH), params.get("target_index_bulk_index_data_set_format") or "hdf5",
                         -1 if num_vectors is None else num_vectors, params.get("filtered_seed", 1))


def key_of(corpus, pool_spec, k, space_type):
    text = json.dumps({"version": VERSION, "mode": "dataset", "corpus": corpus.as_dict(), "pool": pool_spec.as_dict(),
                       "k": k, "space": space_type}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def specs(params):
    """(corpus, pool spec, k, space type, key), as filtered_corpus.specs; reads the files' shapes."""
    corpus = corpus_from(params)
    pool_spec = pool_from(params)
    pool_spec.bind(corpus)
    k = fc.k_of(params)
    space_type = fc.space_of(params)
    return corpus, pool_spec, k, space_type, key_of(corpus, pool_spec, k, space_type)
