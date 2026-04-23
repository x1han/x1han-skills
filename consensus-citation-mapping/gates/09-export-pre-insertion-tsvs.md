# Stage 9: Export Pre-Insertion TSVs

Input: numbered audited SQLite state.

Required files:
- `citation_registry_export.tsv`
- `citation_occurrences.tsv`

Rules:
- regenerate from current SQLite, not by hand
- include `consensus_url`
- metadata must match verbatim Consensus metadata
- registry order must match final reference order
- occurrence order must match manuscript insertion order

PASS only if both TSVs validate against the same current SQL state.

FAIL if either export is stale, hand-edited, missing columns, missing URLs, unsorted, or inconsistent with SQL.

Preferred hook:

```powershell
python .\hooks\run_gate.py --db sources\citation_state.sqlite --stage 9 --artifacts-dir artifacts
```
