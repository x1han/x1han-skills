# Hook Contract

Hooks validate stage0 artifacts and the shared-state handoff contract.

## Standard Inputs

- `--stage`
- `--manifest`

Before stage-specific validation, the hook runner must verify that the required support skills are installed:

- `scientific-critical-thinking`
- `scientific-writing`

The manifest must be a JSON file describing:
- source manuscript path
- stage0 manuscript output path
- SQLite path
- stage0 artifact directory

## Standard Output

Each hook writes a JSON report with:
- `stage`
- `passed`
- `checked_at`
- `manifest_path`
- `checks`
- `failures`
- `warnings`

## Exit Codes

- `0`: passed
- `1`: failed validation
- `2`: invocation or environment error

Missing required support skills is a validation failure, not a warning.
