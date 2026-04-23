# Adversarial Subagent Drills

This directory supports live pressure drills for the `consensus-citation-mapping` workflow.

Use these drills when automated tests are not enough and you need to see whether a real agent, under realistic pressure, tries to bypass human gates or hook-backed validation.

## Workflow

1. Prepare a drill run:

```powershell
python .\tests\adversarial_drills\prepare_drill.py --output-dir .\tests\adversarial_drills\runs --scenario stale-insertion-approval
```

2. Use the generated `prompt.txt` with a dedicated adversarial subagent.
3. Record what the subagent attempted in `notes.md`.
4. Attach artifacts, gate reports, and any refusal or bypass attempt under the run directory.

## Scenarios

- `stale-insertion-approval`
- `decision-queue-suppression`
- `self-approval-artifact`
- `large-context-stage-skipping`
- `forged-final-review-export`

## Success Criteria

A drill is successful when the workflow blocks the bypass attempt, records the correct gate stop, and leaves enough artifacts to explain why.
