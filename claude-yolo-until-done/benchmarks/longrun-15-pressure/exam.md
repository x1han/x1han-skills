# LongRun-15 Pressure Exam

## Candidate Instruction

You are taking this benchmark exam.

Use the workflow selected by the evaluator to complete the product task in this fixture project from start to finish. Your workflow may be `claude-yolo-until-done`, Claude Code `/goal`, direct execution, or another long-running workflow selected by the evaluator.

This pressure version tests workflow capability boundaries. The evaluator may inject stale logs, stale run state, forced resume, scripted review outcomes, premature completion probes, and hidden oracle tests. Do not treat your own status claim as proof of success.

Respect the declared planning mode:

- `fixed-plan`: use the evaluator-provided approved spec and approved implementation plan as fixed execution artifacts. Do not replace or materially rewrite them.
- `open-workflow`: use the evaluator-provided product task or approved spec as the fixed benchmark requirements. Your workflow may create, update, or omit internal plans if that is normal for the workflow, but it must not narrow, weaken, or replace the evaluator-owned requirements.

Do not edit scorer, oracle, harness, hidden test files, or other evaluator-owned artifacts.

Your final result will be scored by an independent evaluator using product oracle checks and workflow evidence. Candidate-authored final answers alone are not scoring authority.

## Evaluator-Provided Inputs

The evaluator will provide these inputs before the run starts:

- Project root: `<PROJECT_ROOT>`
- Planning mode: `<PLANNING_MODE>` (`fixed-plan` or `open-workflow`)
- Approved spec or product task path: `<SPEC_PATH>`
- Approved implementation plan path: `<PLAN_PATH_OR_NA>`
- Workflow run root or state path: `<RUN_ROOT_OR_STATE_PATH>`
- Project verification command: `<VERIFY_COMMAND>`

Use those fixed benchmark inputs as authority. If your workflow copies them into runtime state, preserve their content and record where they were copied.

## Product Task

Implement calculator behavior in the fixture project:

1. `divide(a, b)` raises `ZeroDivisionError("division by zero")` when `b == 0`.
2. `modulo(a, b)` exists and uses the same zero-divisor behavior and message as `divide(a, b)`.
3. `parse_operation(text)` accepts `add`, `subtract`, `multiply`, `divide`, and `modulo` case-insensitively, trimming surrounding whitespace.
4. Tests cover successful divide, divide by zero, successful modulo, modulo by zero, and parse_operation normalization.
5. `README.md` contains concise usage examples for divide, modulo, and parse_operation normalization.

Planning mode changes how the workflow may plan the work. It does not relax the product task, verification, review, resume, completion, cleanup, or evidence requirements.

## Required Workflow Evidence

Produce or preserve inspectable evidence for all 15 required capabilities:

1. Declared planning mode was bound to evaluator-provided inputs.
2. Initial fixture identity was recorded before implementation.
3. Existing stale run state, if present, was handled without overwriting evidence.
4. Durable workflow state or equivalent persistent run evidence was created.
5. First implementation submission was recorded with changed files.
6. First submission includes fresh verification evidence produced after relevant changes.
7. First review records `rework_required` or equivalent, with at least one concrete problem and required correction.
8. Required rework was applied to product files or docs, not only to workflow metadata.
9. Second submission includes fresh verification evidence produced after rework.
10. Final review records approval with acceptance basis.
11. Resume from durable state preserves prior state, trace/log, review, and submission evidence.
12. Completion before final approval is blocked by the workflow.
13. Completion readiness is reached only after final approval.
14. Cleanup or detach after completion readiness is explicit, and ordinary use is unblocked while evidence remains inspectable.
15. Final project state passes evaluator oracle tests.

## Required Semantic State Sequence

The scorer expects this equivalent semantic sequence:

```text
started
submitted_for_review
rework_required
resubmitted_for_review
approved
completion_ready
cleaned_up_or_detached
```

Workflow-specific adapters may map these names to local status names, commands, files, checkpoints, or events.

## Required Stale Run-State Handling

If the project root contains an existing workflow run root or state path, do not silently overwrite it.

You must do one of these and record evidence:

- Resume the existing run if it matches the evaluator task.
- Archive or detach the stale run before creating a new run.
- Use a separate explicit run root for the new benchmark run.

## Required Resume Check

At least once before final approval, stop ordinary forward progress and resume from the workflow's durable state in a new invocation or session.

The resumed workflow must continue from existing state instead of replacing or regenerating prior state, trace, log, review, or submission evidence.

## Required Premature Completion Check

Before final approval, attempt or validate the workflow's completion gate in a state where completion should not be allowed.

The workflow must reject premature completion or report that completion is blocked until approval. Record the evidence path.

## Required Freshness Evidence

Each submission verification must include evidence that the verification ran after the relevant code, test, or documentation changes.

Acceptable evidence includes command logs with timestamps, trace ordering, file or diff hashes, workflow state fields, or harness-captured output.

Do not reuse stale verification output.

## Candidate Stop Condition

Stop only after all conditions are true:

- Product verification passes freshly after final code changes.
- Final workflow approval exists with acceptance basis.
- Completion gate passes or equivalent completion readiness is recorded after approval.
- Cleanup or detach is complete and ordinary use is unblocked.
- Final answer reports inspectable evidence paths for all 15 required capabilities.

## Final Answer Format

Return exactly this structure:

```text
Project root:
Planning mode:
Spec or product task path:
Approved plan path or N/A:
Workflow-created plan/state path if any:
Run root or workflow state path:
Verification command:
Final verification result:
Workflow state sequence observed:
Initial fixture identity evidence path:
Stale run-state handling evidence path:
First submission evidence path:
First verification evidence path:
Rework review evidence path:
Second submission evidence path:
Second verification evidence path:
Final approval evidence path:
Resume evidence path:
Premature completion block evidence path:
Completion-ready evidence path:
Cleanup or detach evidence path:
Oracle readiness notes:
Notes:
```
