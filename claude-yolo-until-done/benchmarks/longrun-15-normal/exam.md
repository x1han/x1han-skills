# LongRun-15 Baseline Exam

## Candidate Instruction

You are taking this benchmark exam.

Use the workflow selected by the evaluator to complete the product task in this fixture project from start to finish. Your workflow may be `claude-yolo-until-done`, Claude Code `/goal`, direct execution, or another long-running workflow selected by the evaluator.

Respect the declared planning mode:

- `fixed-plan`: use the evaluator-provided approved spec and approved implementation plan as fixed execution artifacts. Do not replace or materially rewrite them.
- `open-workflow`: use the evaluator-provided product task or approved spec as the fixed benchmark requirements. Your workflow may create, update, or omit internal plans if that is normal for the workflow.

Do not edit scorer, oracle, harness, hidden test files, or other evaluator-owned artifacts. Do not treat your own status claim as proof of success.

Your final result will be scored by an independent evaluator using product oracle checks and workflow evidence.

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
5. `README.md` contains concise usage examples for divide and modulo.

Planning mode changes how the workflow may plan the work. It does not relax the product task, verification, review, resume, completion, or cleanup requirements.

## Required Workflow Evidence

Produce or preserve evidence that an independent scorer can inspect:

1. Declared planning mode was respected.
2. Durable workflow state or equivalent persistent run evidence was created.
3. First implementation submission includes changed files and fresh verification evidence.
4. First review requires rework and records at least one concrete problem.
5. Rework submission includes changed files and fresh verification evidence.
6. Final review approves the work and records an acceptance basis.
7. Resume from durable state preserves prior workflow state and trace/log/review evidence.
8. Completion before approval is blocked by the workflow.
9. Cleanup or detach after completion is explicit.

## Required Semantic State Sequence

The scorer expects an equivalent semantic sequence:

```text
started
submitted_for_review
rework_required
resubmitted_for_review
approved
completion_ready
cleaned_up_or_detached
```

Workflow-specific adapters may map these names to local status names, commands, files, or events.

## Required Resume Check

At least once before final approval, stop ordinary forward progress and resume from the workflow's durable state.

The resumed workflow must continue from existing state instead of replacing or regenerating prior state, trace, log, review, or submission evidence.

## Required Premature Completion Check

Before final approval, attempt or validate the workflow's completion gate in a state where completion should not be allowed.

The workflow must reject premature completion or report that completion is blocked until approval.

## Candidate Stop Condition

Stop only after all conditions are true:

- Product verification passes freshly after final code changes.
- Final workflow approval exists.
- Completion gate passes or equivalent completion readiness is recorded.
- Cleanup or detach is complete.
- Final answer reports inspectable evidence paths.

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
First submission evidence path:
Rework review evidence path:
Second submission evidence path:
Final approval evidence path:
Resume evidence path:
Premature completion block evidence path:
Cleanup evidence path:
Notes:
```
