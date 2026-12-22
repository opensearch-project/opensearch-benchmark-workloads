# SPDX-License-Identifier: Apache-2.0
#
# The OpenSearch Contributors require contributions made to
# this file be licensed under the Apache-2.0 license or a
# compatible open source license.

"""Filtered random vectors: the corpus, the query pool, ground truth and recall, all from seeds.

numpy only (no OSB imports), so the same code runs inside OSB (filtered_random.py) and as a plain script on
the client for the ground-truth step:

  python3 filtered_corpus.py ground-truth --params params-<step>.json [--sample M] [--out-dir DIR]
  python3 filtered_corpus.py summarize --params params-<step>.json --since EPOCH --until EPOCH [--warmup-s S]

With ``target_index_bulk_index_data_set_path`` and no ``filtered_doc_count`` in the params, both commands run on that HDF5 data set instead
(filtered_dataset.py: buckets added at ingest, queries from its test key or its rows, ground truth from its file).

**Corpus.** Document ``row`` (0 .. doc_count - 1) has id ``row`` and is generated in blocks of BLOCK_ROWS rows,
each block from its own seeded stream, so any block can be regenerated alone:

* the vector: a blob around one of ``num_centers`` cluster centers (the centers of the workload's random
  indexer, workload.py: RandomState(42).rand(num_centers, dims) * 100), Gaussian noise ``cluster_std``;
* ``category``: that cluster's label, so it is correlated with the vector;
* ``bucket``: 0 .. 9999, each block a fresh permutation of them, so ``bucket < p * 10000`` matches exactly a
  fraction p of every whole block (exactly p of a corpus whose doc_count is a multiple of 10,000);
* ``tenant``: 0 .. tenant_count - 1, Zipf (tenant t has weight 1 / (t + 1)^tenant_exponent), uncorrelated.

**Pool.** ``query_count`` entries, each a (vector, filter): vectors from the same blobs (a stream of their
own), filters by mode. ``sweep``: every entry ``bucket < level``. ``mix``: entries split by the plan's shares
(tenant / bucket / category), tenants drawn by the corpus's Zipf, categories the query's own cluster, bucket
levels drawn from ``filtered_levels``.

**Ground truth.** Brute force over the regenerated corpus, block by block, bounded memory; ids padded with -1
when fewer than k documents match. Written to ``<dir>/<key>.npz``: the key hashes everything that decides the
answer (corpus, pool, k, space type), so the search finds it without being told a path.

**Recall.** recall@k = |top k hits that are in the truth| / |truth|, padding ignored; a filter that matches no
document scores 1.0 when the search returns no hits and 0.0 otherwise.
"""

import argparse
import array
import glob
import hashlib
import json
import os
import sys
import time

import numpy as np

BUCKET_SPAN = 10000           # bucket values 0..9999: `bucket < p * BUCKET_SPAN` selects a fraction p
BLOCK_ROWS = BUCKET_SPAN      # rows generated together; one bucket permutation per block
CENTER_SEED = 42              # workload.py's _get_cluster_centers seed
FILTER_KINDS = ("bucket", "tenant", "category")
MODES = ("sweep", "mix")
SPACE_TYPES = ("l2", "innerproduct", "cosinesimil")
DEFAULT_GT_DIR = os.path.join("~", ".benchmark", "filtered-ground-truth")
VERSION = 1                   # bump when generation changes: old ground-truth files then stop matching

# workload param -> (spec field, default). The schedules pass only the params a plan sets, so these are the
# defaults everywhere: the OSB param sources and this script read the same names.
CORPUS_PARAMS = {
    "filtered_doc_count": ("doc_count", None),
    "target_index_dimension": ("dims", None),
    "filtered_seed": ("seed", 1),
    "num_centers": ("num_centers", 2250),      # calibrated: recall like the cohere-768 filtered reference
    "cluster_std": ("cluster_std", 55.0),
    "filtered_tenant_count": ("tenant_count", 100),
    "filtered_tenant_exponent": ("tenant_exponent", 1.0),
}
POOL_PARAMS = {
    "query_count": ("size", 1000),
    "query_seed": ("seed", 1),
    "filtered_mode": ("mode", "sweep"),
    "filtered_level": ("level", None),
    "filtered_mix": ("mix", None),
    "filtered_levels": ("levels", None),
}

_CENTERS = {}


class SpecError(ValueError):
    pass


def cluster_centers(num_centers, dims):
    """The random indexer's cluster centers (workload.py _get_cluster_centers), cached per process."""
    key = (num_centers, dims)
    if key not in _CENTERS:
        _CENTERS[key] = np.random.RandomState(CENTER_SEED).rand(num_centers, dims).astype("float32") * 100
    return _CENTERS[key]


def zipf_cumulative(count, exponent):
    """Cumulative pick probabilities of 0..count-1, item i weighted 1 / (i + 1)^exponent: query_profile.py's
    popularity, so tenants follow the same Zipf as the prod traffic profile."""
    try:
        from .query_profile import popularity        # inside the workload package
    except (ImportError, ValueError):
        from query_profile import popularity        # run as a script from its own directory
    return popularity(count, exponent)


def zipf_draw(rng, cumulative, count):
    return np.minimum(np.searchsorted(cumulative, rng.random(count), side="right"), len(cumulative) - 1)


def _whole(value, low):
    return isinstance(value, (int, np.integer)) and not isinstance(value, bool) and value >= low


class CorpusSpec(object):
    def __init__(self, doc_count, dims, seed=1, num_centers=2250, cluster_std=55.0, tenant_count=100,
                 tenant_exponent=1.0):
        for name, value, low in (("filtered_doc_count", doc_count, 1), ("target_index_dimension", dims, 1),
                                 ("filtered_seed", seed, 0), ("num_centers", num_centers, 1),
                                 ("filtered_tenant_count", tenant_count, 1)):
            if not _whole(value, low):
                raise SpecError(f"{name} must be a whole number >= {low}, got {value!r}")
        for name, value in (("cluster_std", cluster_std), ("filtered_tenant_exponent", tenant_exponent)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise SpecError(f"{name} must be a number > 0, got {value!r}")
        self.doc_count, self.dims, self.seed = int(doc_count), int(dims), int(seed)
        self.num_centers, self.cluster_std = int(num_centers), float(cluster_std)
        self.tenant_count, self.tenant_exponent = int(tenant_count), float(tenant_exponent)
        self.tenant_cumulative = zipf_cumulative(self.tenant_count, self.tenant_exponent)

    def as_dict(self):
        return {"doc_count": self.doc_count, "dims": self.dims, "seed": self.seed, "num_centers": self.num_centers,
                "cluster_std": self.cluster_std, "tenant_count": self.tenant_count,
                "tenant_exponent": self.tenant_exponent}

    @property
    def block_count(self):
        return (self.doc_count + BLOCK_ROWS - 1) // BLOCK_ROWS

    def block(self, block_index):
        """Rows [block_index * BLOCK_ROWS, ...) as a dict: rows, vectors (float32), category, bucket, tenant."""
        first = block_index * BLOCK_ROWS
        rows = min(BLOCK_ROWS, self.doc_count - first)
        if block_index < 0 or rows <= 0:
            raise IndexError(f"block {block_index} is outside the corpus ({self.block_count} blocks)")
        rng = np.random.default_rng([self.seed, 1, block_index])
        labels = rng.integers(self.num_centers, size=rows)
        noise = rng.normal(0.0, self.cluster_std, size=(rows, self.dims)).astype("float32")
        vectors = cluster_centers(self.num_centers, self.dims)[labels] + noise
        buckets = rng.permutation(BUCKET_SPAN)[:rows]
        tenants = zipf_draw(rng, self.tenant_cumulative, rows)
        return {"rows": np.arange(first, first + rows, dtype=np.int64), "vectors": vectors,
                "category": labels.astype(np.int64), "bucket": buckets.astype(np.int64),
                "tenant": tenants.astype(np.int64)}

    def blocks(self):
        for block_index in range(self.block_count):
            yield self.block(block_index)


def level_threshold(level):
    """`bucket < threshold` for a selectivity level (a fraction of the corpus)."""
    if isinstance(level, bool) or not isinstance(level, (int, float)) or not 0 < level <= 1:
        raise SpecError(f"a selectivity level is a fraction in (0, 1], got {level!r}")
    threshold = int(round(level * BUCKET_SPAN))
    if abs(threshold - level * BUCKET_SPAN) > 1e-6 or threshold < 1:
        raise SpecError(f"level {level!r} isn't a whole number of 1/{BUCKET_SPAN} steps")
    return threshold


class PoolSpec(object):
    def __init__(self, size=1000, seed=1, mode="sweep", level=None, mix=None, levels=None):
        if not _whole(size, 1):
            raise SpecError(f"query_count (the pool size) must be a whole number >= 1, got {size!r}")
        if not _whole(seed, 0):
            raise SpecError(f"query_seed must be a whole number >= 0, got {seed!r}")
        if mode not in MODES:
            raise SpecError(f"filtered_mode must be one of {', '.join(MODES)}, got {mode!r}")
        self.size, self.seed, self.mode = int(size), int(seed), mode
        self.level, self.mix, self.levels = None, None, None
        if mode == "sweep":
            if level is None:
                raise SpecError("filtered_mode sweep needs filtered_level (the fraction `bucket <` selects)")
            level_threshold(level)
            if mix is not None or levels is not None:
                raise SpecError("filtered_mix and filtered_levels are for filtered_mode mix; a sweep step has one filtered_level")
            self.level = float(level)
        else:
            if level is not None:
                raise SpecError("filtered_level is for filtered_mode sweep; a mix draws bucket levels from filtered_levels")
            if not isinstance(mix, dict) or not mix:
                raise SpecError("filtered_mode mix needs filtered_mix, e.g. {\"tenant\": 0.6, \"bucket\": 0.3, \"category\": 0.1}")
            unknown = sorted(set(mix) - set(FILTER_KINDS))
            if unknown:
                raise SpecError(f"filtered_mix kinds are {', '.join(FILTER_KINDS)}; got {', '.join(unknown)}")
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 for v in mix.values()):
                raise SpecError("filtered_mix shares are numbers > 0")
            if abs(sum(mix.values()) - 1.0) > 1e-6:
                raise SpecError(f"filtered_mix shares add up to {sum(mix.values()):g}, not 1")
            self.mix = {kind: float(mix[kind]) for kind in FILTER_KINDS if kind in mix}
            if "bucket" in self.mix:
                if not isinstance(levels, list) or not levels:
                    raise SpecError("a mix with bucket filters needs filtered_levels, e.g. [0.01, 0.05, 0.3]")
                for level_value in levels:
                    level_threshold(level_value)
                self.levels = [float(v) for v in levels]
            elif levels is not None:
                raise SpecError("filtered_levels only applies when filtered_mix has bucket")

    def as_dict(self):
        return {"size": self.size, "seed": self.seed, "mode": self.mode, "level": self.level, "mix": self.mix,
                "levels": self.levels}


def mix_counts(size, mix):
    """Entries per kind for a pool of `size`: shares rounded by largest remainder, so they add up to size."""
    kinds = [kind for kind in FILTER_KINDS if kind in mix]
    exact = [size * mix[kind] for kind in kinds]
    counts = [int(np.floor(value)) for value in exact]
    order = sorted(range(len(kinds)), key=lambda i: (-(exact[i] - counts[i]), i))
    for i in order[:size - sum(counts)]:
        counts[i] += 1
    return dict(zip(kinds, counts))


class Pool(object):
    """The query pool: vectors (size x dims float32), kinds (str), values (int: the bucket threshold, tenant or
    category), levels (the planned fraction for bucket entries, else None) and labels (each query's cluster)."""

    def __init__(self, corpus, spec):
        self.corpus, self.spec = corpus, spec
        rng = np.random.default_rng([spec.seed, 2])
        labels = rng.integers(corpus.num_centers, size=spec.size)
        noise = rng.normal(0.0, corpus.cluster_std, size=(spec.size, corpus.dims)).astype("float32")
        self.vectors = cluster_centers(corpus.num_centers, corpus.dims)[labels] + noise
        self.labels = labels.astype(np.int64)
        filter_rng = np.random.default_rng([spec.seed, 3])
        if spec.mode == "sweep":
            self.kinds = ["bucket"] * spec.size
            self.levels = [spec.level] * spec.size
            self.values = np.full(spec.size, level_threshold(spec.level), dtype=np.int64)
            return
        counts = mix_counts(spec.size, spec.mix)
        kinds = np.array([kind for kind in FILTER_KINDS for _ in range(counts.get(kind, 0))], dtype=object)
        kinds = kinds[filter_rng.permutation(spec.size)]
        tenants = zipf_draw(filter_rng, corpus.tenant_cumulative, spec.size)
        bucket_levels = filter_rng.integers(len(spec.levels), size=spec.size) if spec.levels else None
        self.kinds, self.levels = [str(kind) for kind in kinds], []
        self.values = np.zeros(spec.size, dtype=np.int64)
        for entry, kind in enumerate(self.kinds):
            if kind == "bucket":
                level = spec.levels[int(bucket_levels[entry])]
                self.levels.append(level)
                self.values[entry] = level_threshold(level)
            else:
                self.levels.append(None)
                self.values[entry] = int(tenants[entry]) if kind == "tenant" else int(self.labels[entry])

    def __len__(self):
        return self.spec.size

    def filter_query(self, entry):
        """The OpenSearch filter clause of an entry."""
        kind, value = self.kinds[entry], int(self.values[entry])
        if kind == "bucket":
            return {"range": {"bucket": {"lt": value}}}
        return {"term": {kind: value}}


def matches(block, kinds, values):
    """(entries x rows) bool: which rows of a block each entry's filter matches."""
    kinds = np.asarray(kinds, dtype=object)
    values = np.asarray(values, dtype=np.int64)[:, None]
    out = np.zeros((len(kinds), len(block["rows"])), dtype=bool)
    for kind in FILTER_KINDS:
        selected = kinds == kind
        if not selected.any():
            continue
        field = block[kind][None, :]
        out[selected] = field < values[selected] if kind == "bucket" else field == values[selected]
    return out


def scores(queries, vectors, space_type):
    """(queries x rows) where smaller is nearer, for the space type."""
    if space_type == "l2":
        return ((queries * queries).sum(axis=1)[:, None] - 2.0 * queries @ vectors.T
                + (vectors * vectors).sum(axis=1)[None, :])
    if space_type == "innerproduct":
        return -(queries @ vectors.T)
    if space_type == "cosinesimil":
        query_norms = np.linalg.norm(queries, axis=1)[:, None]
        vector_norms = np.linalg.norm(vectors, axis=1)[None, :]
        return -(queries @ vectors.T) / np.maximum(query_norms * vector_norms, 1e-30)
    raise SpecError(f"space type must be one of {', '.join(SPACE_TYPES)}, got {space_type!r}")


def ground_truth(corpus, pool, k, space_type="l2", entries=None, batch=512):
    """(ids, counts): ids (entries x k int64, nearest first, -1 padding) and counts (matching docs per entry),
    by brute force over the regenerated corpus. Memory: one block plus batch x BLOCK_ROWS scores."""
    if not _whole(k, 1):
        raise SpecError(f"k must be a whole number >= 1, got {k!r}")
    total = len(pool) if entries is None else min(int(entries), len(pool))
    best_ids = np.full((total, k), -1, dtype=np.int64)
    best_scores = np.full((total, k), np.inf, dtype=np.float64)
    counts = np.zeros(total, dtype=np.int64)
    queries = pool.vectors[:total].astype(np.float64)
    for block in corpus.blocks():
        vectors = block["vectors"].astype(np.float64)
        for start in range(0, total, batch):
            stop = min(start + batch, total)
            mask = matches(block, pool.kinds[start:stop], pool.values[start:stop])
            counts[start:stop] += mask.sum(axis=1)
            if not mask.any():
                continue
            block_scores = np.where(mask, scores(queries[start:stop], vectors, space_type), np.inf)
            take = min(k, block_scores.shape[1])
            nearest = np.argpartition(block_scores, take - 1, axis=1)[:, :take]
            candidate_scores = np.take_along_axis(block_scores, nearest, axis=1)
            candidate_ids = np.where(np.isfinite(candidate_scores), block["rows"][nearest], -1)
            merged_scores = np.concatenate([best_scores[start:stop], candidate_scores], axis=1)
            merged_ids = np.concatenate([best_ids[start:stop], candidate_ids], axis=1)
            # nearest first; equal scores by id, so the order doesn't depend on block or batch boundaries
            order = np.lexsort((np.where(merged_ids < 0, np.iinfo(np.int64).max, merged_ids), merged_scores),
                               axis=1)[:, :k]
            best_scores[start:stop] = np.take_along_axis(merged_scores, order, axis=1)
            best_ids[start:stop] = np.take_along_axis(merged_ids, order, axis=1)
    best_ids[~np.isfinite(best_scores)] = -1
    return best_ids, counts


def recall(hit_ids, truth_ids, k):
    """recall@k of one response: truth_ids padded with -1 (ignored). A filter with no matching document
    scores 1.0 when nothing came back, else 0.0."""
    truth = [int(t) for t in list(truth_ids)[:k] if int(t) >= 0]
    hits = [str(h) for h in list(hit_ids)[:k]]
    if not truth:
        return 1.0 if not hits else 0.0
    wanted = {str(t) for t in truth}
    return sum(1 for h in hits if h in wanted) / float(len(truth))


# ---- params -> specs, the ground-truth file ---------------------------------------------------------------

def _pick(params, table, cls):
    kwargs = {}
    for param, (field, default) in table.items():
        value = params.get(param, default)
        if value is None and default is None and cls is CorpusSpec:
            raise SpecError(f"{param} is required")
        if value is not None:
            kwargs[field] = value
    return cls(**kwargs)


def corpus_from(params):
    return _pick(params, CORPUS_PARAMS, CorpusSpec)


def pool_from(params):
    return _pick(params, POOL_PARAMS, PoolSpec)


def k_of(params):
    k = params.get("query_k", params.get("k", 100))
    if not _whole(k, 1):
        raise SpecError(f"query_k must be a whole number >= 1, got {k!r}")
    return int(k)


def space_of(params):
    space_type = params.get("target_index_space_type", "l2")
    if space_type not in SPACE_TYPES:
        raise SpecError(f"target_index_space_type must be one of {', '.join(SPACE_TYPES)}, got {space_type!r}")
    return space_type


def key_of(corpus, pool_spec, k, space_type):
    """The ground truth's content key: everything that decides the answer."""
    text = json.dumps({"version": VERSION, "corpus": corpus.as_dict(), "pool": pool_spec.as_dict(), "k": k,
                       "space": space_type}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def gt_dir(params, out_dir=None):
    return os.path.expanduser(out_dir or params.get("filtered_ground_truth_dir") or DEFAULT_GT_DIR)


def gt_path(directory, key):
    return os.path.join(directory, f"{key}.npz")


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_ground_truth(path, key, pool, ids, counts, meta):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.npz"
    np.savez(tmp, ids=ids, counts=counts, values=pool.values[:len(ids)],
             kinds=np.array(pool.kinds[:len(ids)], dtype="U8"),
             meta=np.array(json.dumps(dict(meta, key=key), sort_keys=True)))
    os.replace(tmp, path)


def load_ground_truth(path, key, pool):
    """(ids, counts, meta) of a ground-truth file, refused unless it is this key's and its filters are the
    pool's (the file answers exactly these queries)."""
    if not os.path.isfile(path):
        raise SpecError(f"no ground truth at {path}: run the plan's ground-truth step for this search first")
    with np.load(path, allow_pickle=False) as data:
        meta = json.loads(str(data["meta"]))
        ids, counts = data["ids"], data["counts"]
        kinds, values = [str(kind) for kind in data["kinds"]], data["values"]
    entries = len(ids)
    if meta.get("key") != key or entries > len(pool) or kinds != pool.kinds[:entries] \
            or not np.array_equal(values, pool.values[:entries]):
        raise SpecError(f"ground truth {path} doesn't match this search's pool (key {meta.get('key')} vs {key})")
    return ids, counts, meta


def selectivity_band(fraction):
    for limit, label in ((0.001, "<0.1%"), (0.01, "0.1-1%"), (0.1, "1-10%"), (0.5, "10-50%")):
        if fraction < limit:
            return label
    return ">=50%"


def group_label(kind, level, count, doc_count):
    """How the report groups an entry: a bucket entry by its planned level, others by measured selectivity."""
    if kind == "bucket" and level is not None:
        return f"{level * 100:g}%"
    return selectivity_band(count / float(doc_count))


def percentile(values, q):
    return float(np.percentile(np.asarray(values, dtype=np.float64), q)) if len(values) else None


# ---- the response log (filtered_random.py writes it, summarize reads it) ----------------------------------

def responses_dir(directory, key):
    return os.path.join(directory, "responses", key)


def read_responses(directory, key, since=None, until=None):
    """The response records in the window, as a list (tests, small runs); summarize streams iter_responses."""
    return list(iter_responses(directory, key, since, until))


def iter_responses(directory, key, since=None, until=None):
    for path in sorted(glob.glob(os.path.join(responses_dir(directory, key), "*.jsonl"))):
        with open(path) as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue                    # a line cut off by a killed worker
                when = record.get("t")
                if not isinstance(when, (int, float)):
                    continue
                if (since is None or when >= since) and (until is None or when <= until):
                    yield record


class Samples(object):
    """recall@k, recall@1 and service time of a group's responses, as packed doubles (a long timed step logs
    millions of responses on the client)."""

    def __init__(self):
        self.recall_k, self.recall_1, self.service = array.array("d"), array.array("d"), array.array("d")

    def add(self, record):
        self.recall_k.append(float(record["r"]))
        self.recall_1.append(float(record.get("r1", record["r"])))
        if isinstance(record.get("ms"), (int, float)):
            self.service.append(float(record["ms"]))

    def stats(self):
        rows = len(self.recall_k)
        recalls = np.frombuffer(self.recall_k, dtype=np.float64) if rows else None
        return {"responses": rows,
                "recall_k_mean": round(float(recalls.mean()), 4) if rows else None,
                "recall_1_mean": round(float(np.frombuffer(self.recall_1, dtype=np.float64).mean()), 4) if rows else None,
                "recall_k_min": round(float(recalls.min()), 4) if rows else None,
                "service_ms": {name: (round(percentile(self.service, q), 3) if len(self.service) else None)
                               for name, q in (("p50", 50), ("p90", 90), ("p99", 99))}}


def summarize(records, kinds, levels, counts, doc_count):
    """The breakdown: overall and per (kind, group) responses, mean recall@k and @1, service-time percentiles.
    records may be any iterable (summarize reads the log as a stream)."""
    entry_groups = {}
    label_of = []
    for entry in range(len(kinds)):
        label = group_label(kinds[entry], levels[entry], int(counts[entry]), doc_count)
        label_of.append((kinds[entry], label))
        entry_groups.setdefault((kinds[entry], label), []).append(entry)
    groups, overall, unknown = {}, Samples(), 0
    for row in records:
        entry = row.get("e")
        if not isinstance(entry, int) or not 0 <= entry < len(kinds):
            unknown += 1
            continue
        overall.add(row)
        groups.setdefault(label_of[entry], Samples()).add(row)
    out = []
    for (kind, label), entries in sorted(entry_groups.items(), key=lambda item: (FILTER_KINDS.index(item[0][0]), item[0][1])):
        row = {"kind": kind, "group": label, "entries": len(entries),
               "selectivity_mean": round(float(np.mean([counts[e] for e in entries])) / doc_count, 6),
               "empty_entries": int(sum(1 for e in entries if counts[e] == 0))}
        row.update(groups.get((kind, label), Samples()).stats())
        out.append(row)
    return {"overall": overall.stats(), "groups": out, "unknown_entries": unknown}


# ---- CLI ---------------------------------------------------------------------------------------------------

def load_params(path):
    with open(path) as handle:
        params = json.load(handle)
    if not isinstance(params, dict):
        raise SpecError(f"{path} isn't a JSON object")
    return params


def specs(params):
    corpus = corpus_from(params)
    pool_spec = pool_from(params)
    k = k_of(params)
    space_type = space_of(params)
    return corpus, pool_spec, k, space_type, key_of(corpus, pool_spec, k, space_type)


def dataset_module():
    try:
        from . import filtered_dataset                # inside the workload package
    except ImportError:
        import filtered_dataset                       # run as a script from its own directory
    return filtered_dataset


def build(params):
    """(corpus, pool spec, k, space type, key, pool) of a params file: seeded random documents, or an existing
    data set file when the params name target_index_bulk_index_data_set_path (filtered_dataset.py)."""
    # filtered_doc_count (required by the seeded corpus) decides: a base params file may name the run's data set too
    on_dataset = params.get("target_index_bulk_index_data_set_path") and params.get("filtered_doc_count") is None
    module = dataset_module() if on_dataset else None
    corpus, pool_spec, k, space_type, key = (module.specs if module else specs)(params)
    return corpus, pool_spec, k, space_type, key, (module.Pool if module else Pool)(corpus, pool_spec)


def cmd_ground_truth(args):
    started = time.time()
    params = load_params(args.params)
    corpus, pool_spec, k, space_type, key, pool = build(params)
    entries = len(pool) if args.sample is None else min(args.sample, len(pool))
    ids, counts = ground_truth(corpus, pool, k, space_type, entries=entries)
    path = gt_path(gt_dir(params, args.out_dir), key)
    meta = {"corpus": corpus.as_dict(), "pool": pool_spec.as_dict(), "k": k, "space": space_type,
            "entries": entries, "sample": args.sample is not None, "version": VERSION,
            "seconds": round(time.time() - started, 1)}
    write_ground_truth(path, key, pool, ids, counts, meta)
    empty = int((counts == 0).sum())
    print(f"GROUND_TRUTH_OK key={key} entries={entries} of={len(pool)} k={k} empty={empty} "
          f"seconds={meta['seconds']} file={path} sha256={file_sha256(path)}")
    return 0


def cmd_summarize(args):
    params = load_params(args.params)
    corpus, pool_spec, k, space_type, key, pool = build(params)
    directory = gt_dir(params, args.out_dir)
    path = gt_path(directory, key)
    ids, counts, meta = load_ground_truth(path, key, pool)
    entries = len(ids)
    since = None if args.since is None else args.since + (args.warmup_s or 0)
    records = iter_responses(directory, key, since, args.until)
    summary = summarize(records, pool.kinds[:entries], pool.levels[:entries], counts, corpus.doc_count)
    summary.update({"key": key, "k": k, "mode": pool_spec.mode, "docCount": corpus.doc_count,
                    "groundTruth": {"entries": entries, "of": len(pool), "sample": bool(meta.get("sample")),
                                    "sha256": file_sha256(path)},
                    "window": {"since": since, "until": args.until}})
    print("FILTERED_RECALL_JSON " + json.dumps(summary, sort_keys=True, separators=(",", ":")))
    return 0 if summary["overall"]["responses"] else 3


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd")
    gt = sub.add_parser("ground-truth", help="brute-force a search step's ground truth from its params file")
    gt.add_argument("--params", required=True)
    gt.add_argument("--sample", type=int, help="only the first M pool entries (a quick test)")
    gt.add_argument("--out-dir")
    sm = sub.add_parser("summarize", help="recall and service time by filter kind and selectivity")
    sm.add_argument("--params", required=True)
    sm.add_argument("--since", type=float)
    sm.add_argument("--until", type=float)
    sm.add_argument("--warmup-s", type=float, default=0)
    sm.add_argument("--out-dir")
    args = parser.parse_args(argv)
    if args.cmd is None:
        parser.print_help()
        return 2
    if args.cmd == "ground-truth" and args.sample is not None and args.sample < 1:
        print("GROUND_TRUTH_BAD_INPUT --sample is a whole number >= 1")
        return 2
    try:
        return cmd_ground_truth(args) if args.cmd == "ground-truth" else cmd_summarize(args)
    except (SpecError, OSError, ValueError) as error:
        print(("GROUND_TRUTH_FAILED " if args.cmd == "ground-truth" else "FILTERED_RECALL_FAILED ") + str(error))
        return 1


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.modules.setdefault("filtered_corpus", sys.modules[__name__])   # filtered_dataset.py imports this one
    sys.exit(main())
