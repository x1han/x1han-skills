# Stage 8: Number References

Input: clean Stage 7 audit.

Actions:
- assign numbers at manuscript level from first claim appearance
- reuse existing paper numbers
- number only final-eligible journal-article sources
- verify `refs.reference_number` against paper IDs and claim order

PASS only if numbering is derived from audited manuscript claim order.

FAIL if numbering is section-local, historical, manually preferred, or inconsistent with `refs`.

Preferred hook:

```powershell
python .\hooks\run_gate.py --db sources\citation_state.sqlite --stage 8 --artifacts-dir artifacts
```
