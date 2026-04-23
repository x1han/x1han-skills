# Stage 6: Resolve Claim Status Before Numbering

Input: all in-scope citation-bearing claims.

Actions:
- each claim must be exactly one of `mapped`, `blocked`, or `removed_from_scope`
- mapped claims need at least one final-eligible support row
- blocked claims need explicit blocker reason
- unresolved `fulltext_required` keeps the claim blocked

PASS only if no claim is unsearched, partially searched, provisionally mapped, or awaiting unread full text.

FAIL blocks numbering, TSV export, insertion, and completion language.

Preferred hook:

```powershell
python .\hooks\run_gate.py --db sources\citation_state.sqlite --stage 6 --artifacts-dir artifacts
```
