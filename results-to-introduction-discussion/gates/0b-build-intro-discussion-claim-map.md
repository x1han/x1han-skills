# Gate 0B: Build Introduction And Discussion Claim Map

Input: story modules from Gate 0A.

Actions:
- derive Introduction claims from the actual Results story
- derive Discussion claims from the actual Results story
- classify claims as:
  - `results_grounded`
  - `needs_external_support`
  - `speculative_risk`
- save `artifacts/stage0/section_claim_map.tsv`
- prepopulate `claims` rows in shared SQLite

PASS only if every planned Introduction and Discussion claim is mapped and classified.

FAIL if the sections are planned from generic disease templates or if claims are unclassified.
