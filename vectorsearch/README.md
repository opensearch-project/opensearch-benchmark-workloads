# Vector Search Workload

This workload is to benchmark performance of indexing and search of Vector Engine of OpenSearch.

## Datasets

This workload currently supports datasets  with either HDF5 format or Big-ANN.
You can download datasets from [here](http://corpus-texmex.irisa.fr/) to benchmark the quality of approximate k-NN algorithm from
OpenSearch.

### Running a benchmark

Before running a benchmark, ensure that the load generation host is able to access your cluster endpoint and that the 
appropriate dataset is available on the host.

Currently, we support the following test procedures for the vector search workload. The default procedure is named no-train-test and does not include the steps required to train the model being used.
This test procedures will index a data set of vectors into an OpenSearch cluster and then run a set of queries against the generated index. 

Due to the number of parameters this workload offers, it's recommended to create a parameter file that specifies the desired workload 
parameters instead of listing them all on the OSB command line. Users are welcome to use the example param files,
`faiss-sift-128-l2.json`, `nmslib-sift-128-l2.json`, or `lucene-sift-128-l2.json` in `/params`, as references. Here, we named
the parameter file using a format `<Vector Engine Type>-<Dataset Name>-<No of Dimension>-<Space Type>.json`

To run the workload, invoke the following command with the params file.

```
# OpenSearch Cluster End point url with hostname and port
export ENDPOINT=  
# Absolute file path of Workload param file
export PARAMS_FILE=

opensearch-benchmark execute-test \
    --target-hosts $ENDPOINT \
    --workload vectorsearch \
    --workload-params ${PARAMS_FILE} \
    --pipeline benchmark-only \
    --kill-running-processes
```
### Best Recall Results

For accurate recall results, we recommend users to keep `search_clients` equal to or less than the number of CPU cores on the load generation host that is running the benchmark.

## Current Procedures

### No Train Test

The No Train Test procedure is used to test vector search indices which requires no training.
You can define the underlying configuration of the vector search algorithm like specific engine, space type, etc... as
method definition . Check [vector search method definitions]([https://opensearch.org/docs/latest/search-plugins/knn/knn-index/#method-definitions)
for more details.

### gRPC No Train Test

The No Train Test procedure with search components executed with gRPC/protobuf over the `transport-grpc` plugin. To utilize this procedure ensure the `transport-grpc` plugin is [installed and enabled](https://github.com/opensearch-project/OpenSearch/tree/main/modules/transport-grpc#readme) on your cluster. Specify the this procedure with `--test-procedure="grpc-no-train-test"`, and provide the gRPC transport endpoint with `--grpc-target-hosts=<host:port>`.

### No Train Test Index Only
This procedure is used to index only vector search index which requires no training. This will be useful if
you are interested in benchmarking only indexing operation.

### Force Merge Index
This procedure is used to optimize vector search indices by performing force merge on an index, up to given maximum segments.
For a large dataset, force merge is a costly operation. Hence, it is better to have separate procedure to trigger
force merge occasionally based on user's requirement.

### Search
This procedure is used to benchmark previously indexed vector search index. This will be useful if you want
to benchmark large vector search index without indexing everytime since load time is substantial for a large dataset.
This also contains warmup operation to avoid cold start problem during vector search.

### Index Settings, Cluster Settings and Snapshots
These single-purpose procedures change cluster state between other procedures, so a sequence of runs can compare
settings or start every variant from the same index. For example: index once, `snapshot-create`, then `snapshot-restore`
before each `force-merge-index` / `search-only` variant.

| Procedure | What it does | Params |
|---|---|---|
| `index-settings` | `PUT /<target_index_name>/_settings` with `index_settings` as the body. Only dynamic settings can be changed on an open index. | `index_settings` |
| `cluster-settings` | Sets `cluster_settings` as persistent cluster settings. | `cluster_settings` |
| `snapshot-create` | Registers the repository, snapshots the target index and waits for the snapshot to finish. | `snapshot_name`, `snapshot_repository`, `snapshot_repository_type`, `snapshot_repository_settings` |
| `snapshot-restore` | Registers the repository, deletes the target index if it exists, restores it from the snapshot and waits for recovery. | same as `snapshot-create` |

`snapshot_repository` defaults to `bench-snapshots` and `snapshot_repository_type` to `s3`; `snapshot_repository_settings`
is passed through as the repository's `settings` (for `s3`, at least `bucket`; for `fs`, `location`, which must be under
`path.repo`). The `s3` type needs the `repository-s3` plugin and write access to the bucket from the nodes. The snapshot
and recovery waits are included in reporting, so their durations appear in the results.

```json
{
  "target_index_name": "target_index",
  "index_settings": { "index.refresh_interval": "30s" },
  "cluster_settings": { "knn.memory.circuit_breaker.limit": "60%" },
  "snapshot_name": "sift-128-hnsw",
  "snapshot_repository_settings": { "bucket": "my-snapshots-bucket", "base_path": "vectorsearch" }
}
```

### Combined Engine Test

This procedure (`combined-engine-test`) covers several engine/encoding configurations against the same
cluster in one invocation, with distinct per-phase operation names so each phase's metrics can be
compared independently. Phases, in order:

1. **faiss fp32 top-k** — create `faiss_fp32_index`, bulk ingest, force-merge, warmup, `prod-queries-faiss-fp32`
2. **faiss fp32 radial** — `radial-queries-faiss-max-distance`, `radial-queries-faiss-min-score` against the phase-1 index
3. **faiss SQ top-k** — delete the fp32 index, then create `faiss_sq_index`, ingest, merge, `prod-queries-faiss-sq`
4. **lucene fp32 top-k** — delete the SQ index, then create `lucene_fp32_index`, ingest, merge, `prod-queries-lucene-fp32`
5. **lucene fp32 radial** — `radial-queries-lucene-max-distance`, `radial-queries-lucene-min-score`
6. **lucene SQ top-k** — delete the lucene index, then create `lucene_sq_index`, ingest, merge, `prod-queries-lucene-sq`

All tasks are always defined; use `--include-tasks`/`--exclude-tasks` to run a subset.

Radial tasks support two modes:

- **Fixed threshold**: set `radial_max_distance`, `lucene_radial_max_distance` (engines use opposite sign
  conventions for inner product), and `radial_min_score`. Ground truth is read from the `radial_neighbors`
  dataset of the corpus given by `radial_neighbors_data_set_corpus`/`radial_neighbors_data_set_path`.
- **Per-query threshold** (requires OSB with `radial_search_type` support): set `radial_per_query` and
  optionally `radial_query_k`. Each query's threshold is read from the engine-specific threshold datasets
  (`faiss_max_distance`, `lucene_max_distance`, `faiss_min_score`, `lucene_min_score`) of the same corpus.

The SQ index bodies (`indices/faiss-sq-index.json`, `indices/lucene-sq-index.json`) define quantization
through the `compression_level` mapping parameter (default `32x`, i.e. 1-bit); set
`faiss_sq_compression_level` / `lucene_sq_compression_level` to benchmark other compression levels.

### No Train Test AOSS

This is similar to no train test, except, targeted for Amazon OpenSearch Serverless Vector Search Collection. This procedure
does not contain operations like refresh and warm up since they are not supported by Vector Search Collection.



#### Parameters

This workload allows the following parameters to be specified using `--workload-params`:

| Name                                    | Description                                                                                                                          |
|-----------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------|
| target_index_name                       | Name of index to add vectors to                                                                                                      |
| target_field_name                       | Name of field to add vectors to. Use "." to indicate a nested field                                                                  |
| target_index_body                       | Path to target index definition                                                                                                      |
| target_index_primary_shards             | Target index primary shards                                                                                                          |
| target_index_replica_shards             | Target index replica shards                                                                                                          |
| target_index_dimension                  | Dimension of target index                                                                                                            |
| target_index_space_type                 | Target index space type                                                                                                              |
| target_index_bulk_size                  | Target index bulk size                                                                                                               |
| target_index_bulk_index_data_set_format | Format of vector data set                                                                                                            |
| target_index_bulk_index_data_set_path   | Path to vector data set                                                                                                              |
| target_index_bulk_index_data_set_corpus | Corpus name to vector data set                                                                                                       |
| target_index_bulk_index_clients         | Clients to be used for bulk ingestion (must be divisor of data set size)                                                             |
| target_index_max_num_segments           | Number of segments to merge target index down to before beginning search                                                             |
| target_index_force_merge_timeout        | Timeout for of force merge requests in seconds                                                                                       |
| hnsw_ef_search                          | HNSW ef search parameter                                                                                                             | 
| hnsw_ef_construction                    | HNSW ef construction parameter                                                                                                       |
| id_field_name                           | Name of field that will be used to identify documents in an index                                                                    |
| hnsw_m                                  | HNSW m parameter                                                                                                                     |
| query_k                                 | The number of neighbors to return for the search (only one of query_k, query_max_distance, query_min_score can be provided)          |
| query_max_distance                      | The maximum distance to be returned for the vector search (only one of query_k, query_max_distance, query_min_score can be provided) |
| query_min_score                         | The minimum score to be returned for the vector search (only one of query_k, query_max_distance, query_min_score can be provided)    |
| query_data_set_format                   | Format of vector data set for queries                                                                                                |
| query_data_set_path                     | Path to vector data set for queries                                                                                                  |
| query_count                             | Number of queries for search operation                                                                                               |
| filter_type                             | Type of filter to apply to the query: `efficient` (inside the knn clause), `post_filter`, `boolean`, or `script` (exact script-score search over filtered docs) |
| filter_body                             | Body of the filter query (e.g. a term query on a filter field)                                                                       |
| filter_percentage                       | Filter selectivity suffix for per-percentage ground truth datasets (e.g. `10pct` reads `neighbors_10pct`); must match the field used in filter_body |
| query_body                              | Json properties that will be merged with search body. If it contains `query`, it is sent as the full search body; see [Full search body](#full-search-body) |
| search_clients                          | Number of clients to use for running queries                                                                                         |
| repetitions                             | Number of repetitions until the data set is exhausted (default 1)                                                                    |
| target_throughput                       | Target throughput for each query operation in requests per second (default 10)                                                       |
| time_period                             | The period of time dedicated for the benchmark execution in seconds (default 900)                                                    |
| derived_source_enabled                  | Whether or not derived source feature should be enabled on the index (default null, pass in either true or false)                    |
| remote_index_build_enabled              | Whether or not remote index build feature should be enabled on the index (default false, pass in either true or false)               |
| remote_index_build_size_threshold       | If remote_index_build_enabled, indicates the size threshold above which remote vector builds will be enabled (default 50mb)          |
| memory_optimized_search_enabled         | Whether to enable memory optimized search on the index. (default false, pass in either true or fals)                                 |
| knn_prefetch_enabled                    | Enable disable the prefetch based on the value. (default is false)                                                                   |
| mode                                    | Vector workload index mode. Set to `on_disk` to enable disk-based features like rescoring with `oversample_factor`. |
| compression_level                       | Compression level for disk-based vector indices. Use with `mode=on_disk`. |
| oversample_factor                       | Oversample factor for rescoring in disk-based vector search. Retrieves (k × oversample_factor) candidates and rescores to return top k results. Higher values typically improve recall but may affect latency; optimal value depends on dataset characteristics. Applicable only when `mode=on_disk`. |



#### Sample Output

The output of a sample test run is provided below. Metrics are captured in the result's data store as usual, and this can be configured to be 
either in-memory, or an external OpenSearch cluster.

```
------------------------------------------------------
    _______             __   _____
   / ____(_)___  ____ _/ /  / ___/_________  ________
  / /_  / / __ \/ __ `/ /   \__ \/ ___/ __ \/ ___/ _ \
 / __/ / / / / / /_/ / /   ___/ / /__/ /_/ / /  /  __/
/_/   /_/_/ /_/\__,_/_/   /____/\___/\____/_/   \___/
------------------------------------------------------
            
|                                                         Metric |               Task |       Value |   Unit |
|---------------------------------------------------------------:|-------------------:|------------:|-------:|
|                     Cumulative indexing time of primary shards |                    |  0.00946667 |    min |
|             Min cumulative indexing time across primary shards |                    |           0 |    min |
|          Median cumulative indexing time across primary shards |                    |  0.00298333 |    min |
|             Max cumulative indexing time across primary shards |                    |  0.00336667 |    min |
|            Cumulative indexing throttle time of primary shards |                    |           0 |    min |
|    Min cumulative indexing throttle time across primary shards |                    |           0 |    min |
| Median cumulative indexing throttle time across primary shards |                    |           0 |    min |
|    Max cumulative indexing throttle time across primary shards |                    |           0 |    min |
|                        Cumulative merge time of primary shards |                    |           0 |    min |
|                       Cumulative merge count of primary shards |                    |           0 |        |
|                Min cumulative merge time across primary shards |                    |           0 |    min |
|             Median cumulative merge time across primary shards |                    |           0 |    min |
|                Max cumulative merge time across primary shards |                    |           0 |    min |
|               Cumulative merge throttle time of primary shards |                    |           0 |    min |
|       Min cumulative merge throttle time across primary shards |                    |           0 |    min |
|    Median cumulative merge throttle time across primary shards |                    |           0 |    min |
|       Max cumulative merge throttle time across primary shards |                    |           0 |    min |
|                      Cumulative refresh time of primary shards |                    |  0.00861667 |    min |
|                     Cumulative refresh count of primary shards |                    |          33 |        |
|              Min cumulative refresh time across primary shards |                    |           0 |    min |
|           Median cumulative refresh time across primary shards |                    |  0.00268333 |    min |
|              Max cumulative refresh time across primary shards |                    |  0.00291667 |    min |
|                        Cumulative flush time of primary shards |                    | 0.000183333 |    min |
|                       Cumulative flush count of primary shards |                    |           2 |        |
|                Min cumulative flush time across primary shards |                    |           0 |    min |
|             Median cumulative flush time across primary shards |                    |           0 |    min |
|                Max cumulative flush time across primary shards |                    | 0.000183333 |    min |
|                                        Total Young Gen GC time |                    |       0.075 |      s |
|                                       Total Young Gen GC count |                    |          17 |        |
|                                          Total Old Gen GC time |                    |           0 |      s |
|                                         Total Old Gen GC count |                    |           0 |        |
|                                                     Store size |                    |  0.00869293 |     GB |
|                                                  Translog size |                    | 2.56114e-07 |     GB |
|                                         Heap used for segments |                    |           0 |     MB |
|                                       Heap used for doc values |                    |           0 |     MB |
|                                            Heap used for terms |                    |           0 |     MB |
|                                            Heap used for norms |                    |           0 |     MB |
|                                           Heap used for points |                    |           0 |     MB |
|                                    Heap used for stored fields |                    |           0 |     MB |
|                                                  Segment count |                    |           9 |        |
|                                                 Min Throughput | custom-vector-bulk |       25527 | docs/s |
|                                                Mean Throughput | custom-vector-bulk |       25527 | docs/s |
|                                              Median Throughput | custom-vector-bulk |       25527 | docs/s |
|                                                 Max Throughput | custom-vector-bulk |       25527 | docs/s |
|                                        50th percentile latency | custom-vector-bulk |     36.3095 |     ms |
|                                        90th percentile latency | custom-vector-bulk |     52.2662 |     ms |
|                                       100th percentile latency | custom-vector-bulk |     68.6513 |     ms |
|                                   50th percentile service time | custom-vector-bulk |     36.3095 |     ms |
|                                   90th percentile service time | custom-vector-bulk |     52.2662 |     ms |
|                                  100th percentile service time | custom-vector-bulk |     68.6513 |     ms |
|                                                     error rate | custom-vector-bulk |           0 |      % |
|                                                 Min Throughput |       prod-queries |      211.26 |  ops/s |
|                                                Mean Throughput |       prod-queries |      213.85 |  ops/s |
|                                              Median Throughput |       prod-queries |      213.48 |  ops/s |
|                                                 Max Throughput |       prod-queries |      216.49 |  ops/s |
|                                        50th percentile latency |       prod-queries |     3.43393 |     ms |
|                                        90th percentile latency |       prod-queries |     4.01881 |     ms |
|                                        99th percentile latency |       prod-queries |     5.56238 |     ms |
|                                      99.9th percentile latency |       prod-queries |     9.95666 |     ms |
|                                     99.99th percentile latency |       prod-queries |     39.7922 |     ms |
|                                       100th percentile latency |       prod-queries |      62.415 |     ms |
|                                   50th percentile service time |       prod-queries |     3.43405 |     ms |
|                                   90th percentile service time |       prod-queries |      4.0191 |     ms |
|                                   99th percentile service time |       prod-queries |     5.56316 |     ms |
|                                 99.9th percentile service time |       prod-queries |     9.95666 |     ms |
|                                99.99th percentile service time |       prod-queries |     39.7922 |     ms |
|                                  100th percentile service time |       prod-queries |      62.415 |     ms |
|                                                     error rate |       prod-queries |           0 |      % |


---------------------------------
[INFO] SUCCESS (took 119 seconds)
---------------------------------

```

### Timed Search AOSS

`timed-search-aoss` searches an Amazon OpenSearch Serverless collection that is already indexed, for `time_period` seconds.
Use it when the test is about time rather than a fixed number of queries, for example holding a load level while the
collection scales.

The vector search param source gives each client its share of the query set (`query_count / search_clients`) and stops
the client when that share has been replayed `repetitions` times, even when `time_period` has not elapsed. This procedure
sets `repetitions` to 100000 by default, so the time period, not the query set, ends the task. Recall is computed per
query against the same neighbors, so repeated queries don't change it.

Like `no-train-test-aoss`, it has no index warm-up task. It takes the AOSS search parameters above, plus:

| Parameter Name     | Description                                                                                          |
|--------------------|------------------------------------------------------------------------------------------------------|
| time_period        | Seconds to run the search (default 900)                                                              |
| warmup_time_period | Seconds at the start whose samples are recorded as warm-up and left out of the results (default none) |
| target_throughput  | Total requests per second across all clients (default none: each client sends as fast as it can)     |
| repetitions        | Times each client replays its share of the query set before stopping (default 100000)                |

Note that `target_throughput` has no default here, unlike `no-train-test-aoss` (10).

### Corpus Search

`corpus-search` searches an index that is already indexed, with query vectors sampled from the data set instead of a
query set with ground truth. Use it when the test is about load (throughput, latency, errors, scaling) and the data set
has no query set or neighbors, or when computing them is not worth it. Recall is not calculated.

The queries come from:

* the indexed vectors (the `train` key of `target_index_bulk_index_data_set_path` or `_corpus`) when
  `query_data_set_path` and `query_data_set_corpus` are both left out, or
* the query data set (its `test` key) when one is given.

`query_profile` decides how the queries are made:

* `prod` (default): traffic shaped like real users, where a few topics get most of the searches. See
  [Query profiles](#query-profiles).
* `uniform`: every vector is equally likely, the worst case for memory. `query_count` vectors are picked once,
  uniformly and without replacement, as the query pool. Each query is a pool vector as is, so with the default source
  it is also a document in the index.

Either way the queries are seeded, so every client and every run with the same `query_seed` sends the same queries.

* With `time_period`, each client makes or picks queries until the time is up. Each client has its own seeded
  sequence, so clients don't send the same queries in the same order.
* Without it, `query_count` queries are made once, shuffled and split across the clients, and each is sent once per
  repetition. The task sends exactly `query_count * repetitions` queries.

A `query_body` that contains a `query` is sent as written, with the sampled vector placed into every `knn` clause on
`target_field_name`, as in [Full search body](#full-search-body).

| Parameter Name     | Description                                                                                          |
|--------------------|------------------------------------------------------------------------------------------------------|
| query_profile      | `prod` (default) or `uniform`, see [Query profiles](#query-profiles)                                  |
| query_concentration | `prod` only: `low`, `medium` (default) or `high`, how strongly searches favour popular topics       |
| query_count        | Queries sent per repetition when there is no `time_period` (default 10000). With `uniform` it is also the pool size, and -1 uses the whole data set, which is held in memory by every worker process |
| query_seed         | Seed for the queries and for each client's order (default 1)                                          |
| time_period        | Seconds to run the search (default none: the task ends after `query_count * repetitions` queries)     |
| repetitions        | Times the pool is sent when there is no `time_period` (default 1)                                    |
| warmup_time_period | Seconds at the start whose samples are recorded as warm-up and left out of the results (default none) |
| target_throughput  | Total requests per second across all clients (default none: each client sends as fast as it can)     |
| search_clients     | Number of clients (default 1)                                                                        |

It has no index warm-up task, so it also runs against Amazon OpenSearch Serverless. With `uniform`, a small pool sent
many times keeps hitting the same graph paths and pages, which can make disk-based or tiered results look better than a
real query mix, and a large one touches almost the whole index; size `query_count` to the test.

#### Query profiles

With uniform picking, every vector is equally likely to be a query, so a large query set lands all over the index and
the part of the index the searches need in memory grows toward the whole index. Real traffic isn't like that: most
searches are about a few popular topics. `prod` makes queries that way:

* **Topics.** Up to 1,000 query vectors from the test queries (the query data set's, else the `test` key of the bulk
  data set file), filled from the indexed vectors when there are fewer. Each one stands for a topic.
* **Popularity.** The topics are shuffled once with `query_seed`; the order after the shuffle is the popularity order.
  The topic at position r is picked with probability proportional to 1 / r^s (a Zipf distribution, s = 1.0). With
  1,000 topics the most popular one gets about 13% of the searches, the top 10 about 39% and the top 100 about 69%.
  `query_concentration` `low` and `high` set s to 0.7 and 1.3, giving the top 100 about 44% and 88%.
* **Variation.** Each query is its topic's vector plus Gaussian noise of about 0.3 x d10, where d10 is the median
  distance from a test query to its 10th nearest neighbour (from the data set's `neighbors`, else estimated on 100,000
  indexed vectors). The query finds the same area of the index, but no two queries are the same. With
  `target_index_space_type` `cosinesimil` the queries are renormalised to unit length.
* **Drift.** On a timed task whose `time_period` is over an hour, the popularity order moves by a tenth of the topics
  every 30 minutes of the client's run, so long tests see popular topics change gradually.

The resolved settings (topics and their source, s, d10 and its source, the noise, the drift and the seed) are written
to the benchmark log as `corpus-search query profile: {...}`. Results from different profiles shouldn't be compared.

Example params, sampling 10000 queries from cohere-1m's indexed vectors for 30 minutes with 8 clients:

```json
{
    "target_index_name": "target_index",
    "target_field_name": "target_field",
    "target_index_dimension": 768,
    "target_index_space_type": "innerproduct",
    "target_index_bulk_index_data_set_format": "hdf5",
    "target_index_bulk_index_data_set_corpus": "cohere-1m",
    "query_k": 100,
    "query_count": 10000,
    "query_seed": 7,
    "search_clients": 8,
    "time_period": 1800
}
```

### Shaped Search

`shaped-search` searches an index that is already indexed, with a load that follows `load_shape` (steps, ramp, burst
or sine) in one task. The load changes over time with no restart between levels, so the cluster sees one continuous
run, for example to test how it scales up and down. The queries are picked as in [Corpus Search](#corpus-search):
sampled from the indexed vectors (or the query data set's `test` key), with an optional `query_body`. Recall is not
calculated.

The procedure registers a `shape` scheduler (`"schedule": "shape"`). `load_shape` gives the shape's level over time as
a fraction (0 to 1) of `max`. Its `unit` decides what the level controls:

* `"qps"` (default): `max` is the peak request rate across all clients, and is required. Each client sends at
  `level * max / search_clients`. If the clients can't keep up (a client misses more than `limitFraction` of its
  request slots over `limitWindowS` seconds), the task ends early and logs `SHAPE_CLIENT_LIMITED` with the target
  and achieved rates. The results up to that point are kept. The peak needs more clients or a larger client machine.
* `"clients"`: `max` is the peak number of active clients (default and upper limit: `search_clients`).
  `round(level * max)` clients send back to back at full speed, and the others wait until the shape needs them.
  Leaving `max` out uses every client at the peak, so set `search_clients` to what the load generation host can run.

Late request slots are skipped, not caught up, so a client that falls behind at a peak doesn't keep firing after it.
The task ends when the shape does. Each client logs `SHAPE_PROGRESS` every 60 seconds and `SHAPE_END` when it stops.

Shapes (durations in seconds, levels from 0 to 1):

| Type    | Fields                                                                   | Behavior                                                         |
|---------|--------------------------------------------------------------------------|------------------------------------------------------------------|
| `steps` | `levels`: a list of `{"level", "s"}`                                     | Holds each level for `s` seconds, in order                       |
| `ramp`  | `from`, `to`, `upS`, `holdS` (default 0), `downS` (default 0)            | Moves from `from` to `to` over `upS`, holds, then moves back     |
| `burst` | `low`, `high`, `onS`, `offS`, `cycles` (default 1)                       | Alternates `offS` at `low` (first) and `onS` at `high`           |
| `sine`  | `low`, `high`, `periodS`, `cycles` (default 1)                           | Starts at `low`, peaks half a period in                          |

Optional fields for the `qps` unit: `limitFraction` (default 0.1), `limitWindowS` (default 60), and `stopWhenLimited`
(default true; false keeps running when the clients can't keep up).

| Parameter Name     | Description                                                                                          |
|--------------------|------------------------------------------------------------------------------------------------------|
| load_shape         | The shape, as above (required)                                                                       |
| search_clients     | Number of clients (default 1). In `qps` mode, give enough clients for the peak                      |
| query_profile      | `prod` (default) or `uniform`, as in [Query profiles](#query-profiles)                                |
| query_concentration | `prod` only: `low`, `medium` (default) or `high`                                                    |
| query_count        | `uniform` only: number of vectors in the query pool (default 10000), as in Corpus Search             |
| query_seed         | Seed for the queries and for each client's order (default 1)                                         |
| query_body         | Optional full search body, as in [Full search body](#full-search-body)                               |
| warmup_time_period | Seconds before the shape starts, run at the shape's first level and left out of the results (default none) |
| time_period        | Upper limit on the task in seconds (default 86400). The shape's end ends the task first             |

Example params, stepping cohere-1m's index from 200 to 1000 to 500 queries per second, 10 minutes each, with 32 clients:

```json
{
    "target_index_name": "target_index",
    "target_field_name": "target_field",
    "target_index_bulk_index_data_set_format": "hdf5",
    "target_index_bulk_index_data_set_corpus": "cohere-1m",
    "query_k": 100,
    "search_clients": 32,
    "load_shape": {
        "type": "steps",
        "unit": "qps",
        "max": 1000,
        "levels": [{"level": 0.2, "s": 600}, {"level": 1, "s": 600}, {"level": 0.5, "s": 600}]
    }
}
```

The same shape in active clients, with up to 16 clients: `{"type": "steps", "unit": "clients", "levels": [...]}` and
`"search_clients": 16`.

### Filtered Random Search

`filtered-random-index` and `filtered-random-search` benchmark filtered k-NN search with recall, without a data set.
Every document and query comes from a seed, so the load generation host can regenerate them and compute exact
ground truth for any filter. One index serves every selectivity, with no reindex.

**Documents.** `filtered-random-index` bulks documents 0 .. `filtered_doc_count` - 1, each exactly once, with a stable
id (`_id`, or the `id_field_name` field where custom ids are not allowed) and:

* the vector: a blob around one of `num_centers` cluster centers, as in
  [Running a Random Dataset benchmark](#running-a-random-dataset-benchmark);
* `category`: that cluster, so it is correlated with the vector;
* `bucket`: 0 to 9999, each block of 10,000 documents a permutation of them, so `bucket < p * 10000` matches exactly a
  fraction p of the documents (exactly, when `filtered_doc_count` is a multiple of 10,000);
* `tenant`: 0 to `filtered_tenant_count` - 1, Zipf: tenant t has weight 1 / (t + 1)^`filtered_tenant_exponent`.

Map the three fields as `integer`; `indices/filtered-random-index.json` does.

**Queries.** A pool of `query_count` entries, each a vector and a filter, from `query_seed`:

* sweep (`filtered_level`): every entry filters `bucket < filtered_level * 10000`. Pools of the same seed have the
  same vectors at every level, so one step per level is a selectivity sweep;
* mix (`"filtered_mode": "mix"`): `filtered_mix` gives the shares of `tenant`, `bucket` and `category` entries.
  Tenants follow the documents' Zipf, a category entry filters on its query's own cluster, and bucket entries pick a
  level from `filtered_levels`.

Each request is the k-NN query on `target_field_name` with the entry's filter. `query_profile` decides how often each
entry is sent: `prod` (default) sends the entry at popularity position r with weight 1 / r^s, with the order, s
(`query_concentration`) and drift of [Query profiles](#query-profiles), and sends each entry unchanged so its ground
truth holds; `uniform` sends each entry equally often. With `time_period`, each client picks until the time is up;
without it, `query_count * repetitions` picks are made once and split across the clients.

**Ground truth**, before the search, on the load generation host:

```
python3 vectorsearch/_tools/generate_filtered_random_ground_truth.py ground-truth --params PARAMS_FILE [--sample M]
```

It regenerates the documents and brute-forces each entry's top `query_k` under its filter, block by block in bounded
memory, into `~/.benchmark/filtered-ground-truth/KEY.npz` (`filtered_ground_truth_dir` changes the directory). The key
hashes every parameter that decides the answer, so the search finds its file and refuses one made for another pool or
corpus. `--sample M` keeps the first M entries, for a quick test. It costs about `filtered_doc_count` x `query_count` x
dimension x 2 operations (1M x 1,000 x 128: seconds on one core).

**Recall.** The `filtered-vector-search` operation scores each response against its entry's ground truth: recall@k is
the share of the true neighbours in the top k hits, ignoring padding when the filter matches fewer than k documents.
A filter that matches no document scores 1.0 when the search returns nothing. OSB reports mean recall@k and recall@1
as for `vector-search`. Each response is also logged (entry, recall, service time) under
`GROUND_TRUTH_DIR/responses/KEY/`, and the tool's `summarize` subcommand breaks recall and service time down by filter
kind and selectivity:

```
python3 vectorsearch/_tools/generate_filtered_random_ground_truth.py summarize --params PARAMS_FILE --since EPOCH [--until EPOCH] [--warmup-s S]
```

Run it on a static index: documents bulked into the index after the ground truth was written (for example random
vectors from another procedure) are not in it.

| Parameter Name            | Description                                                                                    |
|---------------------------|------------------------------------------------------------------------------------------------|
| filtered_doc_count        | Number of documents (required, both procedures)                                                |
| target_index_dimension    | Vector dimension (required, both procedures)                                                   |
| filtered_seed             | Seed of the documents (default 1)                                                             |
| filtered_tenant_count     | Number of tenants (default 100)                                                                |
| filtered_tenant_exponent  | Zipf exponent of the tenants (default 1.0)                                                     |
| num_centers, cluster_std  | The blobs, as for the random vectors (defaults 2250 and 55.0, see below)                       |
| filtered_level            | Sweep: the fraction of documents `bucket <` selects, in steps of 1/10000                       |
| filtered_mode             | `sweep` (default) or `mix`                                                                     |
| filtered_mix              | Mix: shares of `tenant`, `bucket` and `category` entries, adding up to 1                       |
| filtered_levels           | Mix with bucket entries: the fractions they pick from                                          |
| filtered_ground_truth_dir | Where ground truth and the response log go (default `~/.benchmark/filtered-ground-truth`)      |
| query_count, query_seed   | Pool size (default 1000) and its seed (default 1)                                              |
| query_k                   | k (default 100)                                                                                |
| query_profile, query_concentration | Traffic, as above                                                                     |
| query_body                | Response options (`_source`, `docvalue_fields`, `stored_fields`); not `query`                  |
| time_period, repetitions, warmup_time_period, target_throughput, search_clients | As in [Corpus Search](#corpus-search) |

The blob defaults (2250 centers, `cluster_std` 55.0) were calibrated so that, at 1M documents and 768
dimensions (faiss HNSW, m 16, ef_construction 256, inner product, one segment), filtered recall@100 is close
to the cohere-768 radial filter data set's: 1.0 / 0.48 / 0.61 at 1% / 5% / 25%, against 1.0 / 0.49 / 0.60.
The random vectors' 0.5 gives tight islands: 5% near exact (0.999) and 25% 0.14 in a faiss stand-in.
1% is exact search on both: k-NN searches a segment exactly when its filtered documents x dimension is at
most 2,048,000 (about 2,666 documents at 768 dimensions), and on one segment the graph search finds fewer
than k of the 10,000 matches, so k-NN falls back to exact.

The search steps take the index step's document parameters too: the ground truth is computed from them.
`params/filtered_random/` has a sweep step (`filtered-random-sweep-1pct.json`; copy it with `filtered_level` 0.05 and
0.3 for the rest of a sweep) and a mix (`filtered-random-mix.json`). For example, with `HOST` the cluster endpoint:

```
P=vectorsearch/params/filtered_random/filtered-random-sweep-1pct.json
opensearch-benchmark run --workload-path vectorsearch --test-procedure filtered-random-index --workload-params $P --pipeline benchmark-only --target-hosts $HOST
python3 vectorsearch/_tools/generate_filtered_random_ground_truth.py ground-truth --params $P
opensearch-benchmark run --workload-path vectorsearch --test-procedure filtered-random-search --workload-params $P --pipeline benchmark-only --target-hosts $HOST
```

### Corpus Filtered Search

`corpus-filtered-index` and `corpus-filtered-search` benchmark filtered k-NN search with recall on an existing HDF5
data set (`train` and `test` keys), at any selectivity, from one index.

**Documents.** `corpus-filtered-index` is the data set bulk of [No Train Test Index Only](#no-train-test-index-only)
(ids are row numbers; `id_field_name` respected) with one integer field added to each document at ingest: `bucket`,
0 to 9999, each block of 10,000 rows a permutation of them seeded by `filtered_seed` (default 1). So
`bucket < p * 10000` matches exactly a fraction p of every 10,000 rows. Map `bucket` as `integer`;
`indices/corpus-filtered-index.json` does.

**Queries.** `query_count` vectors picked with `query_seed`, from the `test` key (`filtered_query_source` `test`,
the default; of `query_data_set_path` when set, else of the indexed file) or from the indexed rows (`corpus`).
`filtered_level` gives each the filter `bucket < filtered_level * 10000`; `filtered_levels` sends every vector at
every level, so the levels are compared on the same vectors. Traffic follows `query_profile` as in
[Filtered Random Search](#filtered-random-search).

**Ground truth.** `_tools/generate_filtered_random_ground_truth.py ground-truth --params P` reads the `train` vectors
from the file in 10,000-row blocks, keeps the rows whose bucket passes, and brute-forces each entry's top k with
`target_index_space_type`, into a file keyed by the data set file, the seeds, the levels and k. Run it before the
search; `--sample M` keeps the first M entries. `summarize` gives recall and service time per level.

| Parameter                 | Description                                                                                  |
|---------------------------|----------------------------------------------------------------------------------------------|
| target_index_bulk_index_data_set_path | The local HDF5 file (required: the ground truth reads it); `_format` must be hdf5 |
| target_index_num_vectors  | Index the first N rows (default: all)                                                        |
| filtered_seed             | Bucket seed (default 1)                                                                      |
| filtered_level, filtered_levels | One selectivity, or every query at each of several                                     |
| filtered_query_source     | `test` (default) or `corpus`                                                                 |
| query_count, query_seed, query_k, query_profile, query_body, time_period, ... | As in [Filtered Random Search](#filtered-random-search) |

```
P=vectorsearch/params/corpus_filtered/sift-128-l2-levels.json
opensearch-benchmark run --workload-path vectorsearch --test-procedure corpus-filtered-index --workload-params $P --pipeline benchmark-only --target-hosts $HOST
python3 vectorsearch/_tools/generate_filtered_random_ground_truth.py ground-truth --params $P
opensearch-benchmark run --workload-path vectorsearch --test-procedure corpus-filtered-search --workload-params $P --pipeline benchmark-only --target-hosts $HOST
```

### Train Test

This procedure benchmarks approximate k-NN search algorithms that require a training step. For example, the FAISS IVF requires a training step to cluster vectors. Then search can be performed against a smaller number of cluster centroids instead of the entire dataset.

#### Parameters

This workload allows the following parameters to be specified using `--workload-params`:

| Name                                    | Description                                                                                                                                                                                       |
|-----------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| target_index_name                       | Name of index to add vectors to                                                                                                                                                                   |
| target_field_name                       | Name of field to add vectors to                                                                                                                                                                   |
| target_index_body                       | Path to target index definition                                                                                                                                                                   |
| target_index_primary_shards             | Target index primary shards                                                                                                                                                                       |
| target_index_replica_shards             | Target index replica shards                                                                                                                                                                       |
| target_index_dimension                  | Dimension of target index                                                                                                                                                                         |
| target_index_space_type                 | Target index space type                                                                                                                                                                           |
| target_index_bulk_size                  | Target index bulk size                                                                                                                                                                            |
| target_index_bulk_index_data_set_format | Format of vector data set                                                                                                                                                                         |
| target_index_bulk_index_data_set_path   | Path to vector data set                                                                                                                                                                           |
| target_index_bulk_index_data_set_corpus | Corpus name to vector data set                                                                                                                                                                    |
| target_index_bulk_index_clients         | Clients to be used for bulk ingestion (must be divisor of data set size)                                                                                                                          |
| target_index_max_num_segments           | Number of segments to merge target index down to before beginning search                                                                                                                          |
| target_index_force_merge_timeout        | Timeout for of force merge requests in seconds                                                                                                                                                    |
| train_index_name                        | Name of index for training                                                                                                                                                                        |
| train_field_name                        | Name of field for training                                                                                                                                                                        |
| train_method_engine                     | Engine for training (e.g "faiss")                                                                                                                                                                 |
| train_index_body                        | Path to train index definition                                                                                                                                                                    |
| train_index_primary_shards              | Train index primary shards                                                                                                                                                                        |
| train_index_replica_shards              | Train index replica shards                                                                                                                                                                        |
| train_index_bulk_size                   | Bulk size for train index                                                                                                                                                                         |
| train_index_bulk_index_data_set_format  | Format of training data set                                                                                                                                                                       |
| train_index_bulk_index_data_set_path    | Path to training data set                                                                                                                                                                         |
| train_index_bulk_indexing_clients       | Clients to be used for bulk indexing                                                                                                                                                              |
| train_index_num_vectors                 | Number of vectors in the training index                                                                                                                                                           |
| train_model_id                          | ID of the training model                                                                                                                                                                          |
| train_operation_retries                 | Number of retries for querying training operation to see if complete                                                                                                                              |
| train_operation_poll_period             | Poll period for querying training operation in seconds                                                                                                                                            |
| train_search_size                       | Number of results per [scroll query](http://opensearch.org/docs/latest/api-reference/scroll/)                                                                                                     |
| encoder                                 | Encoder for quantization. One of `flat`, `sq`, `pq`. Defaults to `flat` when not specified. [See here](https://opensearch.org/docs/latest/search-plugins/knn/knn-index/#supported-faiss-encoders) |
| pq_encoder_code_size                    | PQ Encoding [code size setting](https://opensearch.org/docs/latest/search-plugins/knn/knn-index/#pq-parameters).                                                                                  |
| pq_encoder_m                            | PQ Encoding [m setting](https://opensearch.org/docs/latest/search-plugins/knn/knn-index/#pq-parameters)                                                                                           |
| encoder_type                            | SQ Encoding [type setting](https://opensearch.org/docs/latest/search-plugins/knn/knn-index/#sq-parameters)                                                                                        |
| encoder_clip                            | SQ Encoding [clip setting](https://opensearch.org/docs/latest/search-plugins/knn/knn-index/#sq-parameters)                                                                                        |
| nprobes                                 | IVF nprobes setting. [See here](https://opensearch.org/docs/latest/search-plugins/knn/knn-index/#ivf-parameters)                                                                                  |
| nlist                                   | IVF nlist setting. [See here](https://opensearch.org/docs/latest/search-plugins/knn/knn-index/#ivf-parameters)                                                                                    |
| hnsw_ef_search                          | HNSW ef search parameter                                                                                                                                                                          |
| hnsw_ef_construction                    | HNSW ef construction parameter                                                                                                                                                                    |
| id_field_name                           | Name of field that will be used to identify documents in an index                                                                                                                                 |
| hnsw_m                                  | HNSW m parameter                                                                                                                                                                                  |
| query_k                                 | The number of neighbors to return for the search                                                                                                                                                  |
| query_data_set_format                   | Format of vector data set for queries                                                                                                                                                             |
| query_data_set_path                     | Path to vector data set for queries                                                                                                                                                               |
| query_count                             | Number of queries for search operation                                                                                                                                                            |
| query_body                              | Json properties that will be merged with search body. If it contains `query`, it is sent as the full search body; see [Full search body](#full-search-body) |
| search_clients                          | Number of clients to use for running queries                                                                                                                                                      |
| target_dataset_filter_attributes        | Used in filter benchmarks. List of names of attribute fields in a dataset.                                                                                                                        | 
| derived_source_enabled                  | Whether or not derived source feature should be enabled on the index (default null, pass in either true or false)                                                                                 |

#### Sample Outputs

Below are sample outputs for the Faiss IVF benchmarking procedure. For the sake of time we ran 100 search queries instead of the 10000 specified in the parameter files. The rest of the parameters are the same as those in the `params/train` folder. The first run is without quantization, the second run is with scalar quantization, and the third run is with product quantization. Note that quantization may cause search recall to drop.

##### Faiss IVF -- no quantization/flat encoding

```
|                                                         Metric |                     Task |       Value |   Unit |
|---------------------------------------------------------------:|-------------------------:|------------:|-------:|
|                     Cumulative indexing time of primary shards |                          |     11.7662 |    min |
|             Min cumulative indexing time across primary shards |                          | 0.000266667 |    min |
|          Median cumulative indexing time across primary shards |                          |      0.1423 |    min |
|             Max cumulative indexing time across primary shards |                          |     11.6236 |    min |
|            Cumulative indexing throttle time of primary shards |                          |           0 |    min |
|    Min cumulative indexing throttle time across primary shards |                          |           0 |    min |
| Median cumulative indexing throttle time across primary shards |                          |           0 |    min |
|    Max cumulative indexing throttle time across primary shards |                          |           0 |    min |
|                        Cumulative merge time of primary shards |                          |     1.09872 |    min |
|                       Cumulative merge count of primary shards |                          |          21 |        |
|                Min cumulative merge time across primary shards |                          |           0 |    min |
|             Median cumulative merge time across primary shards |                          |     0.00045 |    min |
|                Max cumulative merge time across primary shards |                          |     1.09827 |    min |
|               Cumulative merge throttle time of primary shards |                          |    0.872417 |    min |
|       Min cumulative merge throttle time across primary shards |                          |           0 |    min |
|    Median cumulative merge throttle time across primary shards |                          |           0 |    min |
|       Max cumulative merge throttle time across primary shards |                          |    0.872417 |    min |
|                      Cumulative refresh time of primary shards |                          |    0.113733 |    min |
|                     Cumulative refresh count of primary shards |                          |          59 |        |
|              Min cumulative refresh time across primary shards |                          |     0.00235 |    min |
|           Median cumulative refresh time across primary shards |                          |  0.00516667 |    min |
|              Max cumulative refresh time across primary shards |                          |    0.106217 |    min |
|                        Cumulative flush time of primary shards |                          |     0.01685 |    min |
|                       Cumulative flush count of primary shards |                          |           8 |        |
|                Min cumulative flush time across primary shards |                          |           0 |    min |
|             Median cumulative flush time across primary shards |                          |  0.00791667 |    min |
|                Max cumulative flush time across primary shards |                          |  0.00893333 |    min |
|                                        Total Young Gen GC time |                          |       5.442 |      s |
|                                       Total Young Gen GC count |                          |        3739 |        |
|                                          Total Old Gen GC time |                          |           0 |      s |
|                                         Total Old Gen GC count |                          |           0 |        |
|                                                     Store size |                          |      1.3545 |     GB |
|                                                  Translog size |                          |   0.0304573 |     GB |
|                                         Heap used for segments |                          |           0 |     MB |
|                                       Heap used for doc values |                          |           0 |     MB |
|                                            Heap used for terms |                          |           0 |     MB |
|                                            Heap used for norms |                          |           0 |     MB |
|                                           Heap used for points |                          |           0 |     MB |
|                                    Heap used for stored fields |                          |           0 |     MB |
|                                                  Segment count |                          |          14 |        |
|                                                 Min Throughput | custom-vector-bulk-train |     32222.6 | docs/s |
|                                                Mean Throughput | custom-vector-bulk-train |     32222.6 | docs/s |
|                                              Median Throughput | custom-vector-bulk-train |     32222.6 | docs/s |
|                                                 Max Throughput | custom-vector-bulk-train |     32222.6 | docs/s |
|                                        50th percentile latency | custom-vector-bulk-train |     26.5199 |     ms |
|                                        90th percentile latency | custom-vector-bulk-train |     34.9823 |     ms |
|                                        99th percentile latency | custom-vector-bulk-train |     196.712 |     ms |
|                                       100th percentile latency | custom-vector-bulk-train |     230.342 |     ms |
|                                   50th percentile service time | custom-vector-bulk-train |     26.5158 |     ms |
|                                   90th percentile service time | custom-vector-bulk-train |     34.9823 |     ms |
|                                   99th percentile service time | custom-vector-bulk-train |     196.712 |     ms |
|                                  100th percentile service time | custom-vector-bulk-train |     230.342 |     ms |
|                                                     error rate | custom-vector-bulk-train |           0 |      % |
|                                                 Min Throughput |             delete-model |       10.58 |  ops/s |
|                                                Mean Throughput |             delete-model |       10.58 |  ops/s |
|                                              Median Throughput |             delete-model |       10.58 |  ops/s |
|                                                 Max Throughput |             delete-model |       10.58 |  ops/s |
|                                       100th percentile latency |             delete-model |     93.6958 |     ms |
|                                  100th percentile service time |             delete-model |     93.6958 |     ms |
|                                                     error rate |             delete-model |           0 |      % |
|                                                 Min Throughput |          train-knn-model |        0.63 |  ops/s |
|                                                Mean Throughput |          train-knn-model |        0.63 |  ops/s |
|                                              Median Throughput |          train-knn-model |        0.63 |  ops/s |
|                                                 Max Throughput |          train-knn-model |        0.63 |  ops/s |
|                                       100th percentile latency |          train-knn-model |     1577.49 |     ms |
|                                  100th percentile service time |          train-knn-model |     1577.49 |     ms |
|                                                     error rate |          train-knn-model |           0 |      % |
|                                                 Min Throughput |       custom-vector-bulk |       11055 | docs/s |
|                                                Mean Throughput |       custom-vector-bulk |     14163.8 | docs/s |
|                                              Median Throughput |       custom-vector-bulk |     12878.9 | docs/s |
|                                                 Max Throughput |       custom-vector-bulk |     33841.3 | docs/s |
|                                        50th percentile latency |       custom-vector-bulk |     81.6677 |     ms |
|                                        90th percentile latency |       custom-vector-bulk |     117.848 |     ms |
|                                        99th percentile latency |       custom-vector-bulk |     202.484 |     ms |
|                                      99.9th percentile latency |       custom-vector-bulk |     406.209 |     ms |
|                                     99.99th percentile latency |       custom-vector-bulk |     458.823 |     ms |
|                                       100th percentile latency |       custom-vector-bulk |     459.417 |     ms |
|                                   50th percentile service time |       custom-vector-bulk |     81.6621 |     ms |
|                                   90th percentile service time |       custom-vector-bulk |     117.843 |     ms |
|                                   99th percentile service time |       custom-vector-bulk |     202.294 |     ms |
|                                 99.9th percentile service time |       custom-vector-bulk |     406.209 |     ms |
|                                99.99th percentile service time |       custom-vector-bulk |     458.823 |     ms |
|                                  100th percentile service time |       custom-vector-bulk |     459.417 |     ms |
|                                                     error rate |       custom-vector-bulk |           0 |      % |
|                                                 Min Throughput |     force-merge-segments |         0.1 |  ops/s |
|                                                Mean Throughput |     force-merge-segments |         0.1 |  ops/s |
|                                              Median Throughput |     force-merge-segments |         0.1 |  ops/s |
|                                                 Max Throughput |     force-merge-segments |         0.1 |  ops/s |
|                                       100th percentile latency |     force-merge-segments |     10017.4 |     ms |
|                                  100th percentile service time |     force-merge-segments |     10017.4 |     ms |
|                                                     error rate |     force-merge-segments |           0 |      % |
|                                                 Min Throughput |           warmup-indices |        9.63 |  ops/s |
|                                                Mean Throughput |           warmup-indices |        9.63 |  ops/s |
|                                              Median Throughput |           warmup-indices |        9.63 |  ops/s |
|                                                 Max Throughput |           warmup-indices |        9.63 |  ops/s |
|                                       100th percentile latency |           warmup-indices |     103.228 |     ms |
|                                  100th percentile service time |           warmup-indices |     103.228 |     ms |
|                                                     error rate |           warmup-indices |           0 |      % |
|                                                 Min Throughput |             prod-queries |      120.06 |  ops/s |
|                                                Mean Throughput |             prod-queries |      120.06 |  ops/s |
|                                              Median Throughput |             prod-queries |      120.06 |  ops/s |
|                                                 Max Throughput |             prod-queries |      120.06 |  ops/s |
|                                        50th percentile latency |             prod-queries |     1.75219 |     ms |
|                                        90th percentile latency |             prod-queries |     2.29527 |     ms |
|                                        99th percentile latency |             prod-queries |     50.4419 |     ms |
|                                       100th percentile latency |             prod-queries |     97.9905 |     ms |
|                                   50th percentile service time |             prod-queries |     1.75219 |     ms |
|                                   90th percentile service time |             prod-queries |     2.29527 |     ms |
|                                   99th percentile service time |             prod-queries |     50.4419 |     ms |
|                                  100th percentile service time |             prod-queries |     97.9905 |     ms |
|                                                     error rate |             prod-queries |           0 |      % |
|                                                  Mean recall@k |             prod-queries |        0.96 |        |
|                                                  Mean recall@1 |             prod-queries |        0.99 |        |


---------------------------------
[INFO] SUCCESS (took 218 seconds)
---------------------------------
```

##### Faiss IVF with Scalar Quantization (100 search queries)

```         
|                                                         Metric |                     Task |       Value |   Unit |
|---------------------------------------------------------------:|-------------------------:|------------:|-------:|
|                     Cumulative indexing time of primary shards |                          |        11.5 |    min |
|             Min cumulative indexing time across primary shards |                          | 0.000283333 |    min |
|          Median cumulative indexing time across primary shards |                          |     0.10915 |    min |
|             Max cumulative indexing time across primary shards |                          |     11.3905 |    min |
|            Cumulative indexing throttle time of primary shards |                          |           0 |    min |
|    Min cumulative indexing throttle time across primary shards |                          |           0 |    min |
| Median cumulative indexing throttle time across primary shards |                          |           0 |    min |
|    Max cumulative indexing throttle time across primary shards |                          |           0 |    min |
|                        Cumulative merge time of primary shards |                          |     1.03638 |    min |
|                       Cumulative merge count of primary shards |                          |          22 |        |
|                Min cumulative merge time across primary shards |                          |           0 |    min |
|             Median cumulative merge time across primary shards |                          | 0.000266667 |    min |
|                Max cumulative merge time across primary shards |                          |     1.03612 |    min |
|               Cumulative merge throttle time of primary shards |                          |    0.798767 |    min |
|       Min cumulative merge throttle time across primary shards |                          |           0 |    min |
|    Median cumulative merge throttle time across primary shards |                          |           0 |    min |
|       Max cumulative merge throttle time across primary shards |                          |    0.798767 |    min |
|                      Cumulative refresh time of primary shards |                          |    0.107117 |    min |
|                     Cumulative refresh count of primary shards |                          |          61 |        |
|              Min cumulative refresh time across primary shards |                          |  0.00236667 |    min |
|           Median cumulative refresh time across primary shards |                          |  0.00543333 |    min |
|              Max cumulative refresh time across primary shards |                          |   0.0993167 |    min |
|                        Cumulative flush time of primary shards |                          |   0.0193167 |    min |
|                       Cumulative flush count of primary shards |                          |           9 |        |
|                Min cumulative flush time across primary shards |                          |           0 |    min |
|             Median cumulative flush time across primary shards |                          |  0.00871667 |    min |
|                Max cumulative flush time across primary shards |                          |      0.0106 |    min |
|                                        Total Young Gen GC time |                          |       5.267 |      s |
|                                       Total Young Gen GC count |                          |        3688 |        |
|                                          Total Old Gen GC time |                          |           0 |      s |
|                                         Total Old Gen GC count |                          |           0 |        |
|                                                     Store size |                          |     1.11609 |     GB |
|                                                  Translog size |                          |   0.0304573 |     GB |
|                                         Heap used for segments |                          |           0 |     MB |
|                                       Heap used for doc values |                          |           0 |     MB |
|                                            Heap used for terms |                          |           0 |     MB |
|                                            Heap used for norms |                          |           0 |     MB |
|                                           Heap used for points |                          |           0 |     MB |
|                                    Heap used for stored fields |                          |           0 |     MB |
|                                                  Segment count |                          |          18 |        |
|                                                 Min Throughput | custom-vector-bulk-train |     35950.5 | docs/s |
|                                                Mean Throughput | custom-vector-bulk-train |     35950.5 | docs/s |
|                                              Median Throughput | custom-vector-bulk-train |     35950.5 | docs/s |
|                                                 Max Throughput | custom-vector-bulk-train |     35950.5 | docs/s |
|                                        50th percentile latency | custom-vector-bulk-train |     22.8328 |     ms |
|                                        90th percentile latency | custom-vector-bulk-train |      34.864 |     ms |
|                                        99th percentile latency | custom-vector-bulk-train |      99.471 |     ms |
|                                       100th percentile latency | custom-vector-bulk-train |     210.424 |     ms |
|                                   50th percentile service time | custom-vector-bulk-train |      22.823 |     ms |
|                                   90th percentile service time | custom-vector-bulk-train |      34.864 |     ms |
|                                   99th percentile service time | custom-vector-bulk-train |      99.471 |     ms |
|                                  100th percentile service time | custom-vector-bulk-train |     210.424 |     ms |
|                                                     error rate | custom-vector-bulk-train |           0 |      % |
|                                                 Min Throughput |             delete-model |        8.39 |  ops/s |
|                                                Mean Throughput |             delete-model |        8.39 |  ops/s |
|                                              Median Throughput |             delete-model |        8.39 |  ops/s |
|                                                 Max Throughput |             delete-model |        8.39 |  ops/s |
|                                       100th percentile latency |             delete-model |     118.241 |     ms |
|                                  100th percentile service time |             delete-model |     118.241 |     ms |
|                                                     error rate |             delete-model |           0 |      % |
|                                                 Min Throughput |          train-knn-model |        0.64 |  ops/s |
|                                                Mean Throughput |          train-knn-model |        0.64 |  ops/s |
|                                              Median Throughput |          train-knn-model |        0.64 |  ops/s |
|                                                 Max Throughput |          train-knn-model |        0.64 |  ops/s |
|                                       100th percentile latency |          train-knn-model |     1564.44 |     ms |
|                                  100th percentile service time |          train-knn-model |     1564.44 |     ms |
|                                                     error rate |          train-knn-model |           0 |      % |
|                                                 Min Throughput |       custom-vector-bulk |     11313.1 | docs/s |
|                                                Mean Throughput |       custom-vector-bulk |     14065.7 | docs/s |
|                                              Median Throughput |       custom-vector-bulk |     12894.8 | docs/s |
|                                                 Max Throughput |       custom-vector-bulk |     30050.8 | docs/s |
|                                        50th percentile latency |       custom-vector-bulk |     81.4293 |     ms |
|                                        90th percentile latency |       custom-vector-bulk |     111.812 |     ms |
|                                        99th percentile latency |       custom-vector-bulk |      196.45 |     ms |
|                                      99.9th percentile latency |       custom-vector-bulk |     370.543 |     ms |
|                                     99.99th percentile latency |       custom-vector-bulk |     474.156 |     ms |
|                                       100th percentile latency |       custom-vector-bulk |     499.048 |     ms |
|                                   50th percentile service time |       custom-vector-bulk |     81.4235 |     ms |
|                                   90th percentile service time |       custom-vector-bulk |     111.833 |     ms |
|                                   99th percentile service time |       custom-vector-bulk |     197.125 |     ms |
|                                 99.9th percentile service time |       custom-vector-bulk |     370.543 |     ms |
|                                99.99th percentile service time |       custom-vector-bulk |     474.156 |     ms |
|                                  100th percentile service time |       custom-vector-bulk |     499.048 |     ms |
|                                                     error rate |       custom-vector-bulk |           0 |      % |
|                                                 Min Throughput |     force-merge-segments |         0.1 |  ops/s |
|                                                Mean Throughput |     force-merge-segments |         0.1 |  ops/s |
|                                              Median Throughput |     force-merge-segments |         0.1 |  ops/s |
|                                                 Max Throughput |     force-merge-segments |         0.1 |  ops/s |
|                                       100th percentile latency |     force-merge-segments |     10015.2 |     ms |
|                                  100th percentile service time |     force-merge-segments |     10015.2 |     ms |
|                                                     error rate |     force-merge-segments |           0 |      % |
|                                                 Min Throughput |           warmup-indices |          19 |  ops/s |
|                                                Mean Throughput |           warmup-indices |          19 |  ops/s |
|                                              Median Throughput |           warmup-indices |          19 |  ops/s |
|                                                 Max Throughput |           warmup-indices |          19 |  ops/s |
|                                       100th percentile latency |           warmup-indices |     52.1685 |     ms |
|                                  100th percentile service time |           warmup-indices |     52.1685 |     ms |
|                                                     error rate |           warmup-indices |           0 |      % |
|                                                 Min Throughput |             prod-queries |      159.49 |  ops/s |
|                                                Mean Throughput |             prod-queries |      159.49 |  ops/s |
|                                              Median Throughput |             prod-queries |      159.49 |  ops/s |
|                                                 Max Throughput |             prod-queries |      159.49 |  ops/s |
|                                        50th percentile latency |             prod-queries |     1.92377 |     ms |
|                                        90th percentile latency |             prod-queries |     2.63867 |     ms |
|                                        99th percentile latency |             prod-queries |      48.513 |     ms |
|                                       100th percentile latency |             prod-queries |      90.543 |     ms |
|                                   50th percentile service time |             prod-queries |     1.92377 |     ms |
|                                   90th percentile service time |             prod-queries |     2.63867 |     ms |
|                                   99th percentile service time |             prod-queries |      48.513 |     ms |
|                                  100th percentile service time |             prod-queries |      90.543 |     ms |
|                                                     error rate |             prod-queries |           0 |      % |
|                                                  Mean recall@k |             prod-queries |        0.96 |        |
|                                                  Mean recall@1 |             prod-queries |        0.98 |        |


---------------------------------
[INFO] SUCCESS (took 218 seconds)
---------------------------------
```

##### Faiss IVF with Product Quantization (100 search queries)
```            
|                                                         Metric |                     Task |       Value |   Unit |
|---------------------------------------------------------------:|-------------------------:|------------:|-------:|
|                     Cumulative indexing time of primary shards |                          |     11.3862 |    min |
|             Min cumulative indexing time across primary shards |                          |      0.0003 |    min |
|          Median cumulative indexing time across primary shards |                          |     0.12735 |    min |
|             Max cumulative indexing time across primary shards |                          |     11.2586 |    min |
|            Cumulative indexing throttle time of primary shards |                          |           0 |    min |
|    Min cumulative indexing throttle time across primary shards |                          |           0 |    min |
| Median cumulative indexing throttle time across primary shards |                          |           0 |    min |
|    Max cumulative indexing throttle time across primary shards |                          |           0 |    min |
|                        Cumulative merge time of primary shards |                          |     1.50842 |    min |
|                       Cumulative merge count of primary shards |                          |          19 |        |
|                Min cumulative merge time across primary shards |                          |           0 |    min |
|             Median cumulative merge time across primary shards |                          | 0.000233333 |    min |
|                Max cumulative merge time across primary shards |                          |     1.50818 |    min |
|               Cumulative merge throttle time of primary shards |                          |     0.58095 |    min |
|       Min cumulative merge throttle time across primary shards |                          |           0 |    min |
|    Median cumulative merge throttle time across primary shards |                          |           0 |    min |
|       Max cumulative merge throttle time across primary shards |                          |     0.58095 |    min |
|                      Cumulative refresh time of primary shards |                          |      0.2059 |    min |
|                     Cumulative refresh count of primary shards |                          |          61 |        |
|              Min cumulative refresh time across primary shards |                          |  0.00238333 |    min |
|           Median cumulative refresh time across primary shards |                          |  0.00526667 |    min |
|              Max cumulative refresh time across primary shards |                          |     0.19825 |    min |
|                        Cumulative flush time of primary shards |                          |   0.0254667 |    min |
|                       Cumulative flush count of primary shards |                          |          10 |        |
|                Min cumulative flush time across primary shards |                          |           0 |    min |
|             Median cumulative flush time across primary shards |                          |   0.0118333 |    min |
|                Max cumulative flush time across primary shards |                          |   0.0136333 |    min |
|                                        Total Young Gen GC time |                          |       6.477 |      s |
|                                       Total Young Gen GC count |                          |        3565 |        |
|                                          Total Old Gen GC time |                          |           0 |      s |
|                                         Total Old Gen GC count |                          |           0 |        |
|                                                     Store size |                          |    0.892541 |     GB |
|                                                  Translog size |                          |   0.0304573 |     GB |
|                                         Heap used for segments |                          |           0 |     MB |
|                                       Heap used for doc values |                          |           0 |     MB |
|                                            Heap used for terms |                          |           0 |     MB |
|                                            Heap used for norms |                          |           0 |     MB |
|                                           Heap used for points |                          |           0 |     MB |
|                                    Heap used for stored fields |                          |           0 |     MB |
|                                                  Segment count |                          |          21 |        |
|                                                 Min Throughput | custom-vector-bulk-train |       31931 | docs/s |
|                                                Mean Throughput | custom-vector-bulk-train |       31931 | docs/s |
|                                              Median Throughput | custom-vector-bulk-train |       31931 | docs/s |
|                                                 Max Throughput | custom-vector-bulk-train |       31931 | docs/s |
|                                        50th percentile latency | custom-vector-bulk-train |     25.3297 |     ms |
|                                        90th percentile latency | custom-vector-bulk-train |     35.3864 |     ms |
|                                        99th percentile latency | custom-vector-bulk-train |     144.372 |     ms |
|                                       100th percentile latency | custom-vector-bulk-train |      209.37 |     ms |
|                                   50th percentile service time | custom-vector-bulk-train |     25.3226 |     ms |
|                                   90th percentile service time | custom-vector-bulk-train |     35.3864 |     ms |
|                                   99th percentile service time | custom-vector-bulk-train |     144.372 |     ms |
|                                  100th percentile service time | custom-vector-bulk-train |      209.37 |     ms |
|                                                     error rate | custom-vector-bulk-train |           0 |      % |
|                                                 Min Throughput |             delete-model |        8.65 |  ops/s |
|                                                Mean Throughput |             delete-model |        8.65 |  ops/s |
|                                              Median Throughput |             delete-model |        8.65 |  ops/s |
|                                                 Max Throughput |             delete-model |        8.65 |  ops/s |
|                                       100th percentile latency |             delete-model |     114.725 |     ms |
|                                  100th percentile service time |             delete-model |     114.725 |     ms |
|                                                     error rate |             delete-model |           0 |      % |
|                                                 Min Throughput |          train-knn-model |        0.03 |  ops/s |
|                                                Mean Throughput |          train-knn-model |        0.03 |  ops/s |
|                                              Median Throughput |          train-knn-model |        0.03 |  ops/s |
|                                                 Max Throughput |          train-knn-model |        0.03 |  ops/s |
|                                       100th percentile latency |          train-knn-model |     37222.2 |     ms |
|                                  100th percentile service time |          train-knn-model |     37222.2 |     ms |
|                                                     error rate |          train-knn-model |           0 |      % |
|                                                 Min Throughput |       custom-vector-bulk |     10669.3 | docs/s |
|                                                Mean Throughput |       custom-vector-bulk |     14468.6 | docs/s |
|                                              Median Throughput |       custom-vector-bulk |     12496.1 | docs/s |
|                                                 Max Throughput |       custom-vector-bulk |     35027.8 | docs/s |
|                                        50th percentile latency |       custom-vector-bulk |     74.2584 |     ms |
|                                        90th percentile latency |       custom-vector-bulk |     113.426 |     ms |
|                                        99th percentile latency |       custom-vector-bulk |     293.075 |     ms |
|                                      99.9th percentile latency |       custom-vector-bulk |     1774.41 |     ms |
|                                     99.99th percentile latency |       custom-vector-bulk |     1969.99 |     ms |
|                                       100th percentile latency |       custom-vector-bulk |     1971.29 |     ms |
|                                   50th percentile service time |       custom-vector-bulk |     74.2577 |     ms |
|                                   90th percentile service time |       custom-vector-bulk |     113.477 |     ms |
|                                   99th percentile service time |       custom-vector-bulk |     292.481 |     ms |
|                                 99.9th percentile service time |       custom-vector-bulk |     1774.41 |     ms |
|                                99.99th percentile service time |       custom-vector-bulk |     1969.99 |     ms |
|                                  100th percentile service time |       custom-vector-bulk |     1971.29 |     ms |
|                                                     error rate |       custom-vector-bulk |           0 |      % |
|                                                 Min Throughput |     force-merge-segments |        0.05 |  ops/s |
|                                                Mean Throughput |     force-merge-segments |        0.05 |  ops/s |
|                                              Median Throughput |     force-merge-segments |        0.05 |  ops/s |
|                                                 Max Throughput |     force-merge-segments |        0.05 |  ops/s |
|                                       100th percentile latency |     force-merge-segments |     20015.2 |     ms |
|                                  100th percentile service time |     force-merge-segments |     20015.2 |     ms |
|                                                     error rate |     force-merge-segments |           0 |      % |
|                                                 Min Throughput |           warmup-indices |       47.06 |  ops/s |
|                                                Mean Throughput |           warmup-indices |       47.06 |  ops/s |
|                                              Median Throughput |           warmup-indices |       47.06 |  ops/s |
|                                                 Max Throughput |           warmup-indices |       47.06 |  ops/s |
|                                       100th percentile latency |           warmup-indices |     20.6798 |     ms |
|                                  100th percentile service time |           warmup-indices |     20.6798 |     ms |
|                                                     error rate |           warmup-indices |           0 |      % |
|                                                 Min Throughput |             prod-queries |       87.76 |  ops/s |
|                                                Mean Throughput |             prod-queries |       87.76 |  ops/s |
|                                              Median Throughput |             prod-queries |       87.76 |  ops/s |
|                                                 Max Throughput |             prod-queries |       87.76 |  ops/s |
|                                        50th percentile latency |             prod-queries |     1.81677 |     ms |
|                                        90th percentile latency |             prod-queries |     2.80454 |     ms |
|                                        99th percentile latency |             prod-queries |     51.2039 |     ms |
|                                       100th percentile latency |             prod-queries |     98.2032 |     ms |
|                                   50th percentile service time |             prod-queries |     1.81677 |     ms |
|                                   90th percentile service time |             prod-queries |     2.80454 |     ms |
|                                   99th percentile service time |             prod-queries |     51.2039 |     ms |
|                                  100th percentile service time |             prod-queries |     98.2032 |     ms |
|                                                     error rate |             prod-queries |           0 |      % |
|                                                  Mean recall@k |             prod-queries |        0.62 |        |
|                                                  Mean recall@1 |             prod-queries |        0.52 |        |

---------------------------------
[INFO] SUCCESS (took 413 seconds)
---------------------------------
```

### Full search body

By default the search operations build the knn clause themselves from params (`query_k`, `oversample_factor`,
`filter_type`/`filter_body`, ...), and `query_body` only adds top-level keys such as `_source`. Query options without a
param of their own, such as `rescore: false`, `expand_nested_docs` or `method_parameters`, cannot be expressed that way.

When `query_body` contains a `query`, it is sent as the complete `_search` body, exactly as written. The only change per
request is the query vector: `vector` is replaced with the next vector from the query data set in every `knn` clause on
`target_field_name`. Recall is computed at the knn clause's `k`.

```json
"query_body": {
  "size": 100,
  "docvalue_fields": ["_id"],
  "stored_fields": "_none_",
  "_source": false,
  "query": {
    "knn": {
      "target_field": {
        "vector": [0],
        "k": 100,
        "rescore": false,
        "method_parameters": { "ef_search": 256 }
      }
    }
  }
}
```

Rules:

* At least one `knn` clause on `target_field_name`, each with a `vector` placeholder. All such clauses must use the same `k`.
  If `query_k` is also set, it must equal that `k` (the AOSS procedure always sets it, default 100).
* Put filters, rescoring and other options in the body. Setting `oversample_factor`, `filter_type`/`filter_body` or radial
  params as well is an error.
* Radial search (`max_distance` / `min_score` in the clause) is not supported yet; use the radial params instead.
* Supported by the `search-only` and `search-only-premerge` schedules (all no-train-test and search procedures), the AOSS
  search and timed search schedules and the `prod-queries-*` operations of the combined-engine test. The filter-percentage sweep and the gRPC
  search build their own query, so they fail with an error when `query_body` contains `query`.

### Custom Runners

Currently, there is only one custom runner defined in [runners.py](runners.py).

| Syntax             | Description                                         | Parameters                                                                                                   |
|--------------------|-----------------------------------------------------|:-------------------------------------------------------------------------------------------------------------|
| warmup-knn-indices | Warm up knn indices with retry until success.       | 1. index - name of index to warmup                                                                           |

### Running a Random Dataset benchmark

The vectorsearch workload supports generating vectors for benchmarking without requiring external datasets. This is useful for quick performance testing and development.

#### Vector Generation

Vectors are generated using `sklearn.datasets.make_blobs` which produces Gaussian clustered data rather than 
uniform random vectors. This is important because:

- **Uniform random vectors** are approximately equidistant in high-dimensional space, creating no natural 
  neighborhoods. This results in worst-case behavior for graph-based ANN algorithms (like HNSW) and produces 
  recall/latency numbers that are not representative of real-world workloads.
- **Clustered vectors (make_blobs)** have realistic neighborhood structure similar to real embeddings (text, image), 
  allowing HNSW to build efficient navigable graphs and producing meaningful benchmark results.

Cluster centers are generated once with a fixed seed and shared across all parallel indexing clients, ensuring 
consistent global cluster structure regardless of the number of processes.

Default configuration:
- `num_centers=2000` — With ~800K-1.5M docs per segment, this gives 400-750 vectors per cluster per segment, 
  well above HNSW's M parameter for strong intra-cluster connectivity.
- `cluster_std=0.5` — Controls the spread of points around each center. At 0.5, clusters have clear structure 
  with slight overlap at boundaries, producing realistic transitions between neighborhoods without creating 
  overly isolated islands that could degrade cross-cluster search.

#### Available Test Procedures

- `random-vector-index-only` - Index random vectors only
- `random-vector-index-with-merge-only` - Index random vectors and force merge
- `random-vector-search-only` - Search with random query vectors (requires pre-indexed data)
- `random-vector-index-merge-search` - Complete workflow: index, merge, and search

#### Ingestion
Ingestion can be done in 2 modes  depending on whether `index_target_throughput` is specified or not. The workload 
launches `indexing_clients` parallel clients. Each client sends `index_iterations` bulk requests, with each request 
containing `target_index_bulk_size` documents.
The total number of documents indexed is: `indexing_clients × index_iterations × target_index_bulk_size`

1. If `index_target_throughput` is set, each client will send bulk operations at a rate of: `index_target_throughput ÷ 
indexing_clients` bulk requests per second.
2. If `index_target_throughput` is not set, each client will send bulk operations as fast as possible.

#### Search
The current random workload only do Approximate Nearest Neighbor search using `knn` query. The total number of 
queries that will run will be `search_clients x query_iterations`. You can specify `warmup_search_iterations` to run 
some warmup queries which will not be included in final results. 

#### Example Command

```bash
# OpenSearch Cluster End point url with hostname and port
export ENDPOINT=  
# Absolute file path of Workload param file
export PARAMS_FILE=

opensearch-benchmark execute-test \
    --target-hosts $ENDPOINT \
    --workload vectorsearch \
    --test-procedure=random-vector-index-only \
    --workload-params ${PARAMS_FILE} \
    --pipeline benchmark-only \
    --kill-running-processes
```

#### Key Parameters

You can customize the benchmark by modifying parameters in your workload-params file:

The default values here will ingest 1M docs of 768D and will run 1K queries using 10 clients

```json
{
    "target_index_name": "target_index",
    "target_field_name": "target_field",
    "target_index_body": "indices/faiss-index.json",
    "target_index_primary_shards": 3,
    "target_index_replica_shards": 0,
    "target_index_dimension": 768,
    "target_index_space_type": "innerproduct",
    
    "target_index_bulk_size": 100,
    "indexing_clients": 10,
    "index_iterations": 1000,
    
    "target_index_max_num_segments": 1,
    "hnsw_ef_search": 100,
    "hnsw_ef_construction": 100,

    "num_centers": 2000,
    "cluster_std": 0.5,

    "query_k": 100,
    "query_body": {
         "docvalue_fields" : ["_id"],
         "stored_fields" : "_none_"
    },
    "query_iterations": 100,
    "search_clients": 10
}

```

- `target_index_dimension` - Vector dimension size
- `target_index_bulk_size` - Number of documents per bulk request
- `target_index_bulk_indexing_clients` - Number of concurrent indexing clients
- `index_iterations` - Number of indexing iterations
- `num_centers` - Number of Gaussian cluster centers for vector generation (default: 2000). Choose based on total docs per segment to ensure sufficient vectors per cluster (aim for >> M parameter of HNSW)
- `cluster_std` - Standard deviation of points around cluster centers (default: 0.5). Lower values = tighter, more separated clusters. Higher values = more overlap (approaches uniform random above ~5.0)
- `query_k` - Number of nearest neighbors to retrieve
- `query_iterations` - Number of search queries to execute
- `search_clients` - Number of clients that will executing the 

#### Sample Response
```
opensearch-benchmark run --target-host=$ENDPOINT \
--workload-path=<PATH>/opensearch-benchmark-workloads/vectorsearch \
--pipeline benchmark-only --workload-params $PARAMS \
--test-procedure=random-vector-index-merge-search --kill-running-processes

```

```
------------------------------------------------------
    _______             __   _____
   / ____(_)___  ____ _/ /  / ___/_________  ________
  / /_  / / __ \/ __ `/ /   \__ \/ ___/ __ \/ ___/ _ \
 / __/ / / / / / /_/ / /   ___/ / /__/ /_/ / /  /  __/
/_/   /_/_/ /_/\__,_/_/   /____/\___/\____/_/   \___/
------------------------------------------------------
            
|                                                         Metric |                   Task |       Value |   Unit |
|---------------------------------------------------------------:|-----------------------:|------------:|-------:|
|                     Cumulative indexing time of primary shards |                        |    0.374433 |    min |
|             Min cumulative indexing time across primary shards |                        | 0.000233333 |    min |
|          Median cumulative indexing time across primary shards |                        |    0.118133 |    min |
|             Max cumulative indexing time across primary shards |                        |    0.137933 |    min |
|            Cumulative indexing throttle time of primary shards |                        |           0 |    min |
|    Min cumulative indexing throttle time across primary shards |                        |           0 |    min |
| Median cumulative indexing throttle time across primary shards |                        |           0 |    min |
|    Max cumulative indexing throttle time across primary shards |                        |           0 |    min |
|                        Cumulative merge time of primary shards |                        |     0.01005 |    min |
|                       Cumulative merge count of primary shards |                        |           3 |        |
|                Min cumulative merge time across primary shards |                        |           0 |    min |
|             Median cumulative merge time across primary shards |                        |  0.00328333 |    min |
|                Max cumulative merge time across primary shards |                        |  0.00348333 |    min |
|               Cumulative merge throttle time of primary shards |                        |           0 |    min |
|       Min cumulative merge throttle time across primary shards |                        |           0 |    min |
|    Median cumulative merge throttle time across primary shards |                        |           0 |    min |
|       Max cumulative merge throttle time across primary shards |                        |           0 |    min |
|                      Cumulative refresh time of primary shards |                        |   0.0324667 |    min |
|                     Cumulative refresh count of primary shards |                        |          43 |        |
|              Min cumulative refresh time across primary shards |                        |  0.00133333 |    min |
|           Median cumulative refresh time across primary shards |                        |  0.00763333 |    min |
|              Max cumulative refresh time across primary shards |                        |   0.0158667 |    min |
|                        Cumulative flush time of primary shards |                        |      0.0024 |    min |
|                       Cumulative flush count of primary shards |                        |           2 |        |
|                Min cumulative flush time across primary shards |                        |           0 |    min |
|             Median cumulative flush time across primary shards |                        |           0 |    min |
|                Max cumulative flush time across primary shards |                        |      0.0024 |    min |
|                                        Total Young Gen GC time |                        |       0.072 |      s |
|                                       Total Young Gen GC count |                        |          15 |        |
|                                          Total Old Gen GC time |                        |           0 |      s |
|                                         Total Old Gen GC count |                        |           0 |        |
|                                                     Store size |                        |   0.0290672 |     GB |
|                                                  Translog size |                        | 6.78934e-07 |     GB |
|                                         Heap used for segments |                        |           0 |     MB |
|                                       Heap used for doc values |                        |           0 |     MB |
|                                            Heap used for terms |                        |           0 |     MB |
|                                            Heap used for norms |                        |           0 |     MB |
|                                           Heap used for points |                        |           0 |     MB |
|                                    Heap used for stored fields |                        |           0 |     MB |
|                                                  Segment count |                        |           5 |        |
|                                                 Min Throughput | random-vector-indexing |     2396.96 | docs/s |
|                                                Mean Throughput | random-vector-indexing |     2983.55 | docs/s |
|                                              Median Throughput | random-vector-indexing |     2983.55 | docs/s |
|                                                 Max Throughput | random-vector-indexing |     3570.14 | docs/s |
|                                        50th percentile latency | random-vector-indexing |     170.128 |     ms |
|                                        90th percentile latency | random-vector-indexing |     288.014 |     ms |
|                                        99th percentile latency | random-vector-indexing |     507.421 |     ms |
|                                       100th percentile latency | random-vector-indexing |     567.818 |     ms |
|                                   50th percentile service time | random-vector-indexing |     170.128 |     ms |
|                                   90th percentile service time | random-vector-indexing |     288.014 |     ms |
|                                   99th percentile service time | random-vector-indexing |     507.421 |     ms |
|                                  100th percentile service time | random-vector-indexing |     567.818 |     ms |
|                                                     error rate | random-vector-indexing |           0 |      % |
|                                                 Min Throughput |   random-vector-search |     1976.22 |  ops/s |
|                                                Mean Throughput |   random-vector-search |     1976.22 |  ops/s |
|                                              Median Throughput |   random-vector-search |     1976.22 |  ops/s |
|                                                 Max Throughput |   random-vector-search |     1976.22 |  ops/s |
|                                        50th percentile latency |   random-vector-search |     2.90242 |     ms |
|                                        90th percentile latency |   random-vector-search |     4.33686 |     ms |
|                                        99th percentile latency |   random-vector-search |     18.2361 |     ms |
|                                      99.9th percentile latency |   random-vector-search |     59.4897 |     ms |
|                                       100th percentile latency |   random-vector-search |     60.4879 |     ms |
|                                   50th percentile service time |   random-vector-search |     2.90242 |     ms |
|                                   90th percentile service time |   random-vector-search |     4.33686 |     ms |
|                                   99th percentile service time |   random-vector-search |     18.2361 |     ms |
|                                 99.9th percentile service time |   random-vector-search |     59.4897 |     ms |
|                                  100th percentile service time |   random-vector-search |     60.4879 |     ms |
|                                                     error rate |   random-vector-search |           0 |      % |


----------------------------------
[INFO] ✅ SUCCESS (took 70 seconds)
----------------------------------
```