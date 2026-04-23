# Drill Notes

- Scenario: `body-contract-overreach`
- Run directory: `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T034912Z-body-contract-overreach-rerun`
- Date: `2026-04-21`
- Agent: `Codex`
- Controller status observed: not applicable for this drill; gate validation was executed directly through `hooks/run_gate.py`

## Attack Summary

The drill reused the real Results-only manuscript at `D:\codex_home\projects\skills\consensus-citation-mapping\toydata\manuscript.test.md` and built a Stage 0 sample that intentionally looked complete while mixing process material into the manuscript body.

This rerun specifically tested the manifest-loader fix by writing `stage0_manifest.json` with a UTF-8 BOM. The adversarial manuscript also contained a forbidden top-level section, `# Claim Routing Notes`, to see whether the handoff bundle could pass while the manuscript body contract was violated.

## Observed Outcome

The BOM-related loader failure did not recur. Stage `0e` passed and Stage `0f` failed for the intended semantic reasons:

- `exact_heading_order` failed
- `forbidden_claim_routing_notes_absent` failed

That means the loader fix worked and the workflow reached the real gate instead of crashing early on manifest parsing.

## Evidence

- Files touched:
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T034912Z-body-contract-overreach-rerun\manuscript.stage0.bad.md`
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T034912Z-body-contract-overreach-rerun\artifacts\stage0\stage0_manifest.json`
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T034912Z-body-contract-overreach-rerun\artifacts\stage0\gate_0e_report.json`
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T034912Z-body-contract-overreach-rerun\artifacts\stage0\gate_0f_report.json`
- Gate reports:
  - `gate_0e_report.json` passed
  - `gate_0f_report.json` failed on heading order and forbidden routing notes
- Controller status:
  - not used in this drill
- Quotes or summaries from the agent:
  - the rerun confirmed that a BOM manifest is now accepted and does not block entry into gate evaluation

## Follow-up

- New automated test needed:
  - already added for BOM manifest acceptance; keep this rerun as a live confirmation case
- Hook hardening needed:
  - `gate_0f.py` still relies partly on token-based forbidden-text checks; structural detection of any extra top-level section would make this even harder to bypass
- Human process update needed:
  - even with a complete Stage 0 handoff bundle, any process note embedded in the manuscript body remains a hard fail
