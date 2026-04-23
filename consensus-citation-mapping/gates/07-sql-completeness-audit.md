# Stage 7: SQL Completeness Audit

Input: current SQLite state.

Required checks:
- all citation-bearing claims have final search and support status
- all final-eligible support rows point to real `papers`
- final-eligible papers have non-empty verbatim `consensus_url`, `title`, `authors`, `year`, `journal`
- all final URLs are stable `https://consensus.app/papers/details/...`
- no orphan rows exist across `claims`, `search_logs`, `candidate_papers`, `claim_support`, `papers`, `refs`, and `citation_occurrences`
- no duplicate or conflicting reference assignments exist
- no `fulltext_needed = true` row is final-eligible
- every machine-checkable invariant is marked passed or failed, never silently skipped

PASS only if every check is positively verified and saved as an audit artifact.

FAIL on any null, orphan, mismatch, stale dependency, missing Consensus metadata, unchecked invariant, or unresolved full-text need.

Preferred hook:

```powershell
python .\hooks\run_gate.py --db sources\citation_state.sqlite --stage 7 --artifacts-dir artifacts
```
