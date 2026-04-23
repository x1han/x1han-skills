---
name: consensus-citation-mapping
description: Use when building or revising scientific manuscript citations with consensus MCP and claim-level provenance, stable document-level numbering, reusable paper identity, or evidence-depth gates across manuscript sections.
---
# Consensus Citation Mapping

## Overview
This skill should run as a gate machine, not as a free-form citation workflow. The long-form policy is split into stage files and executable hooks so later context cannot silently dilute earlier constraints.

Core rule: a Consensus MCP paper is only a candidate until the current gate, saved state, and required artifact prove otherwise.

## Required Operating Mode
- Treat this directory as a multi-file workflow, not a single prompt.
- `scientific-critical-thinking` and `scientific-writing` are mandatory support skills for this workflow.
- If either required support skill is not installed at `~/.codex/skills/`, this workflow must fail closed and stop.
- Load only the stage files needed for the current step, but obey `policy/invariants.md` and `policy/failure-behavior.md` throughout.
- Do not skip forward because a later task sounds urgent.
- If a hook exists for the current gate, run it. No hook result means no pass claim.
- If a required artifact, SQL row, or field cannot be positively verified, mark the gate failed.

## Required File Order
Read these files first:
- `policy/required-support-skills.md`
- `policy/invariants.md`
- `policy/state-model.md`
- `policy/failure-behavior.md`
- `policy/hook-contract.md`
- `policy/subagent-orchestration.md`
- `policy/optional-stage0-handoff.md`

Then load only the active gate file(s):
- `gates/01-scope-and-anchor.md`
- `gates/02-query-the-claim.md`
- `gates/03-register-consensus-candidates.md`
- `gates/04-evidence-depth-triage.md`
- `gates/05-register-claim-support.md`
- `gates/06-resolve-claim-status.md`
- `gates/07-sql-completeness-audit.md`
- `gates/08-number-references.md`
- `gates/09-export-pre-insertion-tsvs.md`
- `gates/10-approval-gated-insertion.md`
- `gates/11-adjacent-overlap-audit.md`
- `gates/12-final-human-review-tsv.md`

## Gate Contract
Every stage must produce both:
- a human-readable artifact or saved state update
- a machine-checkable pass/fail result when a hook is available

Minimum required artifacts by stage family:
- Stages 1-5: saved SQLite rows plus source artifacts in `sources/`
- Stages 6-9: audit output under `artifacts/`
- Stages 10-12: explicit approval record or insertion/audit exports under `artifacts/`

## Hooks
Use Python hooks in `hooks/` for structural checks that models tend to rationalize away.

Recommended usage pattern:

```powershell
python .\hooks\run_gate.py --db sources\citation_state.sqlite --stage 7 --artifacts-dir artifacts
```

Current hook coverage:
- Stage 1-12: hook-backed gate validation

## Workflow Controller
Use the workflow controller to auto-advance mechanical stages and stop only at explicit human gates.

Recommended usage pattern:

```powershell
python .\workflow\controller.py --db sources\citation_state.sqlite --artifacts-dir artifacts
```

Controller behavior:
- auto-advances Stages 1-9 when hooks pass
- stops after Stage 6 for the evidence decision gate when review queues are non-empty
- stops before Stage 10 for explicit insertion approval
- auto-continues through Stages 10-12 after approval and passing hooks
- writes machine-readable run state to `artifacts/controller_status.json`

If a gate has no hook yet, the stage file still applies, but do not claim stronger certainty than the available checks justify.

## Method Citations
Method citations are attribution and reproducibility citations, not biological conclusion support. Apply the dedicated rules in `policy/method-citations.md`.

## Anti-Bypass Rules
- Do not continue if `scientific-critical-thinking` or `scientific-writing` is unavailable.
- Do not compress multiple gates into one summary.
- Do not let subagent output write final support, refs, TSVs, or manuscript text unless the same gate chain passes locally.
- Do not let old approval survive state changes.
- Do not treat "mostly done" as a pass condition.
- Do not claim completion unless Stage 12 passes.
- Do not require Stage 0 artifacts when no optional `results-to-introduction-discussion` handoff exists.
- Do not ignore valid Stage 0 prebuilt state when a handoff bundle is present and fresh.

## File Map
- `policy/`: always-on constraints
- `gates/`: one file per stage
- `hooks/`: executable validators
- `workflow/`: controller and stage manifest
- `templates/`: artifact schema templates for audits and exports

## When Refactoring This Skill
Prefer moving enforceable checks into hooks rather than adding more prose to this file. Keep `SKILL.md` short enough that future agents read it fully before opening stage files.
