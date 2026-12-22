# SPDX-License-Identifier: Apache-2.0
#
# The OpenSearch Contributors require contributions made to
# this file be licensed under the Apache-2.0 license or a
# compatible open source license.

"""Ground truth for filtered-random-search, before the search, on the load generator: regenerates the corpus from
the params file's seeds and brute-forces each pool entry's top k under its filter (filtered_corpus.py). With
target_index_bulk_index_data_set_path in the params (corpus-filtered-search) it reads that HDF5 file's train vectors
instead (filtered_dataset.py).

  python3 vectorsearch/_tools/generate_filtered_random_ground_truth.py ground-truth --params PARAMS.json [--sample M]
  python3 vectorsearch/_tools/generate_filtered_random_ground_truth.py summarize --params PARAMS.json --since EPOCH
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import filtered_corpus  # noqa: E402

if __name__ == "__main__":
    sys.exit(filtered_corpus.main())
