# Gate 0E: Freeze Stage0 Handoff Bundle

Input: drafted manuscript plus shared SQLite.

Actions:
- write `artifacts/stage0/stage0_manifest.json`
- write `artifacts/stage0/handoff_bundle.json`
- record manuscript output path
- record SQLite path
- record stage0 artifact paths
- confirm the handoff is ready for `consensus-citation-mapping`

PASS only if the handoff bundle names the exact local state that later citation gates should reopen.

FAIL if later skills would have to reconstruct stage0 work from prose alone.
