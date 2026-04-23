# Gate 0C: Harvest Local Evidence

Input: stage0 claim map.

Actions:
- search literature for `needs_external_support` claims while drafting remains in progress
- save local search artifacts under `sources/` or `artifacts/stage0/`
- populate reusable `search_logs`, `candidate_papers`, and `papers` rows in the shared SQLite
- save `artifacts/stage0/literature_harvest.tsv`

PASS only if evidence harvest is saved as reusable local state.

FAIL if search work exists only in prose, memory, or chat summaries.

Hard rule:
- harvested literature is preparatory state only, not final citation support
