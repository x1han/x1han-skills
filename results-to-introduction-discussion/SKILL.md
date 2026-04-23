---
name: results-to-introduction-discussion
description: Use when a manuscript has Results only or a results-dominant draft and you need an optional stage0 workflow that derives Introduction and Discussion while prebuilding reusable local citation state for later consensus-citation-mapping.
---
# Results To Introduction And Discussion

## Overview
This skill is an optional Stage 0 workflow that derives `Introduction` and `Discussion` from `Results` while prebuilding reusable local citation state for later `consensus-citation-mapping`.

Core rule: this skill may search literature while writing, but it may not declare final citation truth. It may only create draft prose plus shared state that `consensus-citation-mapping` can later validate and promote.

## Required Operating Mode
- Treat this skill as a hard gate machine, not a free-form expansion tool.
- `scientific-critical-thinking` and `scientific-writing` are mandatory support skills for this workflow.
- If either required support skill is not installed at `~/.codex/skills/`, this workflow must fail closed and stop.
- Final manuscript output may contain only `Introduction`, `Results`, and `Discussion`, in that order.
- Planning notes, source dumps, claim-routing notes, and internal evidence notes must stay in separate artifacts, never in the manuscript body.
- This skill may initialize and populate shared SQLite state for later reuse.
- This skill may not create final `claim_support`, `refs`, `citation_occurrences`, or completion claims that belong to `consensus-citation-mapping`.

## Required Files
Read these first:
- `policy/required-support-skills.md`
- `policy/shared-state-contract.md`
- `policy/final-output-contract.md`
- `policy/failure-behavior.md`
- `policy/hook-contract.md`

Then run the stage files in order:
- `gates/0a-read-results-and-extract-story.md`
- `gates/0b-build-intro-discussion-claim-map.md`
- `gates/0c-harvest-local-evidence.md`
- `gates/0d-draft-manuscript-under-claim-constraints.md`
- `gates/0e-freeze-stage0-handoff-bundle.md`
- `gates/0f-verify-final-manuscript-contract.md`

## Shared State
Use the same manuscript-level SQLite file that `consensus-citation-mapping` will later reopen, normally `sources/citation_state.sqlite`.

This skill is allowed to prepopulate:
- `claims`
- `search_logs`
- `candidate_papers`
- `papers`

This skill is not allowed to finalize:
- `claim_support`
- `refs`
- `citation_occurrences`

## Hooks
Use the hook runner to validate stage0 artifacts and shared-state handoff:

```powershell
python .\hooks\run_gate.py --stage 0e --manifest artifacts\stage0\stage0_manifest.json
```

## Handoff Rule
When Stage 0 is complete, hand the manuscript draft, shared SQLite path, and stage0 artifact bundle to `consensus-citation-mapping`. That skill must still run its own gates before any citation-bearing completion or insertion claim.

## Anti-Bypass Rules
- Do not continue if `scientific-critical-thinking` or `scientific-writing` is unavailable.
- Do not treat literature search notes as final support.
- Do not skip from prose drafting to citation-ready claims.
- Do not put planning artifacts into the manuscript body.
- Do not claim Stages 4-9 of `consensus-citation-mapping` are satisfied just because Stage 0 has harvested literature.
- Do not let this skill replace final citation triage, numbering, insertion, or audit.
