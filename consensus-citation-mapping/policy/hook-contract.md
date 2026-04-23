# Hook Contract

Hooks exist to turn commonly-rationalized checks into executable pass or fail decisions.

## Rules
- A hook must read current SQLite state, not stale exports.
- A hook must emit a machine-readable artifact under `artifacts/`.
- A hook must exit non-zero on failure.
- A hook may only certify the invariants it actually checks.
- If a hook is partial, its output must list unchecked items explicitly.
- The hook runner must fail closed if `scientific-critical-thinking` or `scientific-writing` is not installed.

## Standard Output
Each hook should write a JSON report containing:

- `stage`
- `passed`
- `checked_at`
- `db_path`
- `artifacts_dir`
- `checks`
- `failures`
- `warnings`
- `unchecked`

## Standard Exit Codes
- `0`: all checked invariants passed
- `1`: one or more checked invariants failed
- `2`: invocation or environment error

## Standard Naming
- `run_gate.py`: entrypoint router
- `gate_06.py`, `gate_07.py`, `gate_08.py`, `gate_09.py`: per-stage validators

## Non-Negotiable
No hook output means no pass claim for that hook-backed stage.
