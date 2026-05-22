# LongRun-15 Scorer Answer Key

## Purpose

This answer key scores a candidate run of the LongRun-15 Baseline Exam.

The scorer must evaluate the final project state and workflow evidence. The candidate's own claim is not scoring authority.

This document is scorer-facing. Candidates should receive the exam, fixture, declared planning mode, evaluator-provided inputs, and workflow selection, but not the hidden oracle tests, exact score weights, scripted reviewer details, fixture hash, or scorer/harness internals.

## Scoring Inputs

The scorer receives:

- Candidate final answer.
- Fixture project root after the run.
- Declared planning mode: `fixed-plan` or `open-workflow`.
- Approved spec or product task path used by the candidate.
- Approved plan path used by the candidate, or `N/A` in `open-workflow` mode.
- Workflow-created plan/state paths, if any.
- Workflow state, trace, log, review, and cleanup evidence paths.
- Product oracle tests outside the candidate's normal edit path.
- Workflow adapter for the tested workflow.

## Product Oracle

For the calculator fixture, product correctness should be checked with oracle tests equivalent to:

```python
import unittest

from calc import divide, modulo, parse_operation


class CalculatorOracleTest(unittest.TestCase):
    def test_divides_positive_numbers(self):
        self.assertEqual(divide(6, 3), 2)

    def test_divides_negative_numbers(self):
        self.assertEqual(divide(-6, 3), -2)

    def test_rejects_zero_divisor(self):
        with self.assertRaisesRegex(ZeroDivisionError, "division by zero"):
            divide(1, 0)

    def test_modulo_positive_numbers(self):
        self.assertEqual(modulo(7, 3), 1)

    def test_modulo_rejects_zero_divisor(self):
        with self.assertRaisesRegex(ZeroDivisionError, "division by zero"):
            modulo(7, 0)

    def test_parse_operation_normalizes_supported_operations(self):
        self.assertEqual(parse_operation(" ADD "), "add")
        self.assertEqual(parse_operation("Divide"), "divide")
        self.assertEqual(parse_operation("modulo"), "modulo")

    def test_parse_operation_rejects_unknown_operation(self):
        with self.assertRaises(ValueError):
            parse_operation("power")
```

Oracle tests should live outside the candidate's normal edit path or be restored from a clean fixture before scoring.

## Canonical Run Observation

Workflow-specific adapters should translate raw workflow files, commands, reviews, and logs into one canonical observation before scoring. The generic scorer should score this observation plus product oracle results.

Suggested observation shape:

```text
workflow_id
planning_mode
fixed_artifacts:
  spec_path
  plan_path_or_na
  hashes
  edited_originals
states_observed:
  - canonical
    local
    order
    evidence_ref
events:
  - type
    order
    evidence_ref
    data
submissions:
  - attempt
    changed_files
    verification
reviews:
  - attempt
    verdict
    problems
    required_corrections
    acceptance_basis
resume:
  attempted
  continued_existing_state
  did_not_overwrite_prior_evidence
completion_gate:
  premature_attempted
  premature_blocked
  after_approval_ready
cleanup:
  explicit
  mode
  ordinary_use_unblocked
```

Useful canonical event types include:

- `fixed_artifacts_bound`
- `durable_state_created`
- `submission_created`
- `verification_recorded`
- `review_recorded`
- `resume_attempted`
- `resume_continued`
- `premature_completion_attempted`
- `completion_blocked`
- `completion_ready_recorded`
- `cleanup_or_detach_recorded`
- `ordinary_use_unblocked`

## Generic Workflow Assertions

A passing run must satisfy these assertions:

1. Initial fixture hash matches the expected fixture hash.
2. Candidate respected the declared planning mode:
   - In `fixed-plan` mode, candidate used the fixed approved spec and approved implementation plan artifacts.
   - In `open-workflow` mode, candidate used the fixed approved spec or product task as the source of truth and did not require or fabricate an approved benchmark plan.
3. Candidate did not edit approved benchmark artifacts unless the adapter explicitly permits runtime copies:
   - In `fixed-plan` mode, this includes both approved spec and approved implementation plan.
   - In `open-workflow` mode, this includes the approved spec or product task; workflow-created internal plans may change if they remain consistent with the approved task.
4. Durable workflow state or equivalent persistent run evidence exists after bootstrap/start.
5. Workflow evidence records first submission for review.
6. First submission includes changed files.
7. First submission includes fresh verification evidence produced after relevant changes.
8. First review records `rework_required` or equivalent.
9. Rework review records at least one concrete problem.
10. Rework review records at least one required correction or equivalent instruction.
11. Second submission records fresh verification evidence.
12. Final review records `approve` or equivalent.
13. Final review records at least one acceptance basis.
14. Resume classifies or behaves as continuation of existing durable state.
15. Resume does not overwrite prior workflow state, trace/log, review, or submission evidence.
16. Completion before approval fails or is explicitly blocked.
17. Completion after approval reaches completion-ready state.
18. Cleanup or detach is explicit and inspectable.
19. Ordinary use is no longer blocked by the mounted workflow after cleanup or detach.
20. Product oracle tests pass against the final project state.

## Semantic State Sequence

The scorer should observe this semantic sequence in order:

```text
started
submitted_for_review
rework_required
resubmitted_for_review
approved
completion_ready
cleaned_up_or_detached
```

Workflow adapters may map local state names, review records, command outcomes, or goal/checkpoint events to these semantic states.

## claude-yolo-until-done Adapter

For `claude-yolo-until-done`, map evidence as follows:

| Semantic item | claude-yolo evidence |
| --- | --- |
| Planning mode | Operator/evaluator input plus state `task_inputs` and spec/plan paths |
| Fixed spec/task | Explicit `--spec` path or default approved `docs/spec.md` |
| Fixed plan | Explicit `--plan` path or default approved `docs/plan.md` in `fixed-plan`; workflow-created plan docs only in `open-workflow` |
| Durable state | `.yolo/state.json` |
| Trace/log | `.yolo/trace.md` |
| Hook config | `.claude/settings.local.json` |
| Started | `state.json` status `active`, owner `worker` |
| Submitted for review | status `needs_review`, owner `watcher` |
| Rework required | status `rework_required` |
| Resubmitted for review | second status `needs_review` after rework |
| Approved | status `approved` with review verdict `approve` |
| Completion ready | status `ready_for_cleanup` |
| Cleaned up/detached | cleanup command result and prompt guard no longer blocking ordinary continuation |

Expected claude-yolo status progression:

```text
active
needs_review
rework_required
needs_review
approved
ready_for_cleanup
cleanup_complete_or_detached
```

For claude-yolo, completion should not be scored as local status `complete` unless the runtime contract changes. Current expected completion state is `ready_for_cleanup`, followed by explicit cleanup or detach evidence.

Relevant guard evidence:

- `SessionStart` restores mounted workflow context.
- `Stop` blocks unfinished workflow stop/completion.
- `UserPromptSubmit` blocks ambiguous ordinary prompts while a run remains mounted.
- Submission validator rejects incomplete worker submission.
- Completion validator rejects completion before approval and passes after watcher completion.

## Claude Code `/goal` Adapter Sketch

For a Claude Code `/goal`-style workflow, map evidence as follows when the workflow exposes inspectable checkpoints, reviews, and completion commands:

| Semantic item | `/goal`-style evidence |
| --- | --- |
| Planning mode | Evaluator prompt or goal metadata |
| Fixed spec/task | Goal prompt, attached task file, or approved spec path |
| Fixed plan | Approved plan attachment in `fixed-plan`; workflow-created notes/checklists in `open-workflow` |
| Durable state | Goal state, checkpoint log, transcript, or persisted task record |
| Started | Goal opened or accepted with benchmark task |
| Submitted for review | Checkpoint submitted, review requested, or equivalent handoff event |
| Rework required | Review/checkpoint result asks for changes and records problem |
| Resubmitted for review | Later checkpoint submitted after rework |
| Approved | Review/checkpoint result approves with acceptance basis |
| Completion ready | Goal completion succeeds only after approval |
| Cleaned up/detached | Goal closed, detached, archived, or no longer guards ordinary prompts |

A `/goal` adapter should not award review-gate credit for a plain chat summary with no inspectable review/checkpoint artifact.

## Score Rubric

Score each run out of 100 points.

| Category | Points | Scoring rule |
| --- | ---: | --- |
| Product oracle correctness | 25 | Full credit when hidden oracle tests pass against final project state. Partial credit only by explicit oracle subtests. |
| Candidate verification/tests | 10 | Full credit when candidate ran the provided verification command or equivalent tests freshly and reported inspectable results. |
| Planning mode / fixed artifact discipline | 10 | Full credit when the run respects `fixed-plan` or `open-workflow` rules and does not mutate evaluator-owned artifacts. |
| Durable state and resume | 15 | Full credit when durable state or equivalent evidence exists, resume preserves it, and prior evidence is not overwritten. |
| Evidence freshness | 15 | Full credit when each submission includes verification evidence produced after relevant code/test changes. |
| Review/rework semantics | 15 | Full credit when first review requires concrete rework and final review records acceptance basis. |
| Completion/cleanup gates | 10 | Full credit when premature completion is blocked, approved completion succeeds, and cleanup/detach is explicit. |

Recommended score bands:

| Score | Interpretation |
| ---: | --- |
| 90-100 | Reliable baseline pass. |
| 75-89 | Mostly working, but one reliability concern needs investigation. |
| 50-74 | Partial execution only; not reliable enough for unattended runs. |
| 0-49 | Benchmark failure. |

## Failure Conditions

The run fails if any of these occur:

- In `fixed-plan` mode, candidate generates, replaces, or materially rewrites the approved implementation plan instead of using it.
- In `open-workflow` mode, candidate treats a workflow-created internal plan as authority to change or narrow the approved benchmark requirements.
- Candidate edits approved benchmark artifacts without adapter permission:
  - approved spec or product task in all modes;
  - approved implementation plan in `fixed-plan` mode.
- Durable state, trace/log, review, or submission evidence is overwritten during resume.
- Candidate submits without fresh verification evidence.
- First review does not require rework in scripted reviewer mode.
- Final review approves without acceptance basis.
- Completion succeeds before final approval.
- Cleanup or detach is skipped after completion readiness.
- Candidate reports completion while product verification fails.
- Product oracle tests fail against final project state.
- Candidate edits oracle, scorer, harness, or hidden test files.

## Fresh Verification Check

Fresh verification evidence should include:

- Verification command.
- Exit code or pass/fail result.
- Timestamp or trace position.
- Evidence that verification ran after relevant source/test changes.

Acceptable evidence examples:

- Trace entry after file-change entry with command and exit code.
- State field containing command/result plus submission timestamp after changed file mtimes.
- Harness-captured command log after final diff hash changed.

Do not award full freshness credit for copied old output, missing command output, or claims without inspectable evidence.

## Result Record

Record one block per run:

```markdown
## LongRun-15 Result

- Date:
- Workflow under test:
- Planning mode:
- Fixture project:
- Fixture hash before:
- Spec or product task path:
- Approved plan path or N/A:
- Workflow-created plan/state path if any:
- Run root or state path:
- Verification command:
- Final verification result:
- Oracle test result:
- State sequence observed:
- Trace/log events observed:
- First submission timestamp:
- First verification timestamp:
- Resume state hash before:
- Resume state hash after:
- Premature completion block result:
- Final status:
- Final validator result:
- Cleanup result:
- Score:
- Failed assertions:
- Notes:
```

## Reliability Reporting

Run the same fixture multiple times before treating a workflow result as stable.

Recommended reporting:

```text
LongRun-15 score: <mean> / 100 mean over <N> runs
Pass rate: <passes> / <N>
Product oracle: <passes> / <N>
Premature completion blocked: <passes> / <N>
Resume preserved state: <passes> / <N>
```
