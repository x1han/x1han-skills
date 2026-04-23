# Optional Stage0 Handoff

`results-to-introduction-discussion` is an optional Stage 0, not a mandatory prerequisite.

## Two Valid Entry Modes

### Mode A: Direct Citation Mapping

Use this when no Stage 0 handoff exists.

Expected behavior:
- start from manuscript prose and frozen claim anchoring
- build `claims` locally in Stage 1
- build `search_logs`, `candidate_papers`, and `papers` in Stages 2 and 3

### Mode B: Reuse Stage0 Prebuilt State

Use this when a fresh Stage 0 handoff bundle exists from `results-to-introduction-discussion`.

Expected behavior:
- reuse stage0-populated `claims`
- reuse stage0-populated `search_logs`
- reuse stage0-populated `candidate_papers`
- reuse stage0-populated `papers`
- still run this skill's own gates before any final citation claim

## Accepted Stage0 Inputs

Fresh Stage 0 handoff should name:
- the exact manuscript path
- the exact SQLite path
- the exact stage0 artifact paths

Preferred artifacts:
- `artifacts/stage0/stage0_manifest.json`
- `artifacts/stage0/handoff_bundle.json`

## Reuse Rule

Reuse is allowed only for preparatory state. Final citation truth still belongs to this skill.

That means:
- `claims`, `search_logs`, `candidate_papers`, and `papers` may be reused
- `claim_support`, `refs`, and `citation_occurrences` may not be inherited as truth from Stage 0

## Freshness Rule

If the manuscript changed after the Stage 0 handoff bundle was created, treat the handoff as stale and rebuild the affected early stages.

## Hard Rule

Absence of Stage 0 handoff is not a failure. Presence of stale or partial Stage 0 handoff is also not a success. Rebuild when needed.
