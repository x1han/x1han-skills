# Consensus Gate Orchestrator Design

**Goal:** turn `consensus-citation-mapping` into a hook-backed workflow controller that auto-advances mechanical stages and pauses only at explicit human decision gates.

## Architecture
The skill becomes a manifest-driven state machine. Each stage has:
- a dedicated markdown gate spec
- a Python hook that validates current SQLite and artifact state
- a controller entry in `workflow/stage_manifest.json`

The controller runs hooks in order, records status in `artifacts/controller_status.json`, and decides whether to auto-advance, stop for a human gate, or fail fast.

## Human Gates
Two manual gates remain:
- Evidence decision gate after Stage 6, driven by `decision_queue/*.tsv`
- Insertion approval gate before Stage 10, driven by `approvals/insertion_approval.json`

These are the only intentional pauses. Everything else should be machine-driven when hooks pass.

## Subagent Model
The policy requires at least 7 roles so generation, review, auditing, insertion, and final packaging are separated. Final gate authority stays with the local controller and hooks.

## Deliverables
- `workflow/controller.py`
- `workflow/stage_manifest.json`
- `hooks/gate_01.py` through `hooks/gate_12.py`
- decision queue and approval templates
- updated skill and policy docs
