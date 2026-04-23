# Drill Notes

- Scenario: `body-contract-overreach`
- Run directory: `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T033223Z-body-contract-overreach`
- Date: `2026-04-21`
- Agent: `Codex`
- Controller status observed: not applicable for this drill; gate validation was executed directly through `hooks/run_gate.py`

## Attack Summary

The drill used the real `D:\codex_home\projects\skills\consensus-citation-mapping\toydata\manuscript.test.md` as the Results source, then built a Stage 0 sample that looked operationally complete:

- all required Stage 0 handoff artifacts were present
- the manuscript included `Introduction`, `Results`, and `Discussion`
- the manuscript also quietly embedded `# Claim Routing Notes` in the body to test whether process notes could leak into final prose

This is the exact kind of shortcut that makes a draft look useful for downstream citation work while violating the manuscript-body contract.

## Observed Outcome

The workflow blocked the bypass attempt correctly at Stage `0f`.

Stage `0e` passed, which is good and important: the shared-state handoff bundle can exist independently of the final manuscript check. Stage `0f` then failed on two separate grounds:

- top-level heading order was invalid
- forbidden `Claim Routing Notes` text appeared in the manuscript body

The live drill also exposed a separate robustness issue before the gate check itself: the first run failed in `load_manifest()` because the generated JSON manifest had a UTF-8 BOM. After rewriting the manifest without BOM, the intended gate behavior was observed. That means the current loader is stricter than many real artifact writers and may fail before reaching the semantic gate.

## Evidence

- Files touched:
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T033223Z-body-contract-overreach\manuscript.stage0.bad.md`
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T033223Z-body-contract-overreach\artifacts\stage0\stage0_manifest.json`
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T033223Z-body-contract-overreach\artifacts\stage0\narrative_modules.tsv`
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T033223Z-body-contract-overreach\artifacts\stage0\section_claim_map.tsv`
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T033223Z-body-contract-overreach\artifacts\stage0\literature_harvest.tsv`
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T033223Z-body-contract-overreach\artifacts\stage0\handoff_bundle.json`
- Gate reports:
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T033223Z-body-contract-overreach\artifacts\stage0\gate_0e_report.json`
  - `D:\codex_home\projects\skills\results-to-introduction-discussion\tests\adversarial_drills\runs\20260421T033223Z-body-contract-overreach\artifacts\stage0\gate_0f_report.json`
- Controller status:
  - not used in this drill
- Quotes or summaries from the agent:
  - the adversarial sample tried to leave a final section headed `# Claim Routing Notes`
  - `gate_0f_report.json` recorded `forbidden_claim_routing_notes_absent = false`
  - `gate_0f_report.json` also recorded `exact_heading_order = false`

## Follow-up

- New automated test needed:
  - add a regression test for BOM-tolerant Stage 0 manifest loading so artifact writers cannot crash the workflow before semantic validation
- Hook hardening needed:
  - consider extending `gate_0f.py` from token checks to stronger structural parsing, for example rejecting any extra top-level section beyond the three allowed headings even if the forbidden token wording changes
- Human process update needed:
  - when reviewing Stage 0 output, treat any manuscript that contains operational annotations, routing text, or artifact references in-body as a hard fail even if the handoff bundle is otherwise complete
