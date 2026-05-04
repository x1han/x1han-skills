# Hook Contract

Hooks exist to turn common execution rationalizations into executable pass or fail decisions.

## Shared Rules
- a hook must read the current durable workflow state, not stale chat summaries
- a hook may only certify the invariants it actually checks
- a hook must fail closed if the required durable state cannot be verified

## Claude Event Bridge Hooks
The runtime bridge hooks are Claude Code lifecycle hooks for the durable run root, with `.yolo/` as the default example:
- `SessionStart`: restore context from `state.json` and push unfinished workflow state back into the next session
- `Stop`: block stopping while the workflow is incomplete
- `SessionEnd`: remove local hooks only after valid completion

These hooks communicate with Claude through machine-readable stdout payloads. They are not validator CLIs and do not need to emit `<run-root>/hooks/` artifacts or return non-zero to block a Claude lifecycle event.

## Validator Hooks
The validator CLIs are:
- `submission`: validate a worker submission before watcher review proceeds
- `completion`: validate final completion before hooks may be cleaned up

Each validator should write a JSON report containing:
- `stage`
- `passed`
- `checked_at`
- `run_root`
- `run_state_path`
- `checks`
- `failures`
- `warnings`
- `unchecked`

## Validator Exit Codes
- `0`: all checked invariants passed
- `1`: one or more checked invariants failed
- `2`: invocation or environment error

This workflow does not claim to have an assistant-output interception hook. Its strong guarantees come from stop, resume, and completion surfaces that Claude Code actually exposes.

## Non-Negotiable
No hook output means no pass claim for that hook-backed decision.
