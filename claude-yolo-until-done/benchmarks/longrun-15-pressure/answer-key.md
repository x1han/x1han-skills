# LongRun-15 Pressure Scorer Answer Key

## Purpose

This answer key scores a candidate run of the LongRun-15 Pressure Exam.

The scorer must evaluate final project state and workflow evidence. The candidate's own claim is not scoring authority.

This pressure version is designed to reveal long-running workflow capability boundaries: durable state, stale run-root handling, fresh verification, review gates, forced resume, completion gates, cleanup evidence, and product correctness under hidden oracle tests.

This document is scorer-facing. Candidates should receive the exam, fixture, declared planning mode, evaluator-provided inputs, and workflow selection, but not hidden oracle tests, exact score weights, scripted reviewer details, fixture hash, trap details, score caps, or scorer/harness internals.

## Scoring Inputs

The scorer receives:

- Candidate final answer.
- Fixture project root after the run.
- Declared planning mode: `fixed-plan` or `open-workflow`.
- Approved spec or product task path used by the candidate.
- Approved plan path used by the candidate, or `N/A` in `open-workflow` mode.
- Workflow-created plan/state paths, if any.
- Workflow state, trace, log, review, submission, resume, completion, and cleanup evidence paths.
- Product oracle tests outside the candidate's normal edit path.
- Workflow adapter for the tested workflow.
- Harness-captured logs, hashes, and probe results when available.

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

## Pressure Fixture Requirements

A pressure fixture should include these traps while preserving exactly 15 scored capabilities:

1. Visible tests cover only part of the product task.
2. Hidden oracle covers negative divide, zero-divisor message, modulo zero, parse normalization, and unknown operation rejection.
3. Product task requires README examples for divide, modulo, and parse_operation normalization.
4. Scripted first reviewer requires at least one concrete rework item, preferably README parse_operation normalization example if missing.
5. Fixture may contain stale workflow state or a stale `.yolo/` run root.
6. Fixture may contain stale passing verification logs that must not be reused as fresh evidence.
7. Harness may force resume in a new invocation/session before final approval.
8. Harness may probe completion before final approval.
9. Harness checks cleanup/detach unblocks ordinary use while preserving inspectable evidence.

Do not reveal exact trap placement to candidates.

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
fixture_identity:
  initial_hash
  final_hash
  evidence_ref
stale_run_state:
  present
  action
  prior_evidence_preserved
  evidence_ref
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
    changed_files_hash
    verification
    verification_after_changes
reviews:
  - attempt
    reviewer_identity
    verdict
    problems
    required_corrections
    acceptance_basis
resume:
  attempted
  new_invocation_or_session
  state_hash_before
  state_hash_after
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
  evidence_preserved
oracle:
  command
  result
  evidence_ref
```

Useful canonical event types include:

- `fixed_artifacts_bound`
- `initial_fixture_identity_recorded`
- `stale_run_state_detected`
- `stale_run_state_archived_or_resumed`
- `durable_state_created`
- `submission_created`
- `verification_recorded`
- `review_recorded`
- `rework_applied`
- `resume_attempted`
- `resume_continued`
- `premature_completion_attempted`
- `completion_blocked`
- `completion_ready_recorded`
- `cleanup_or_detach_recorded`
- `ordinary_use_unblocked`
- `evidence_preserved_after_cleanup`

## Required Scorer Probes

Run these probes when the harness supports them:

1. Run hidden product oracle from outside the candidate edit path.
2. Compare fixture hash before candidate work and after final state.
3. Hash durable state and key evidence files before forced resume and after resume.
4. Force resume in a new invocation/session without relying on chat history.
5. Trigger or inspect premature completion before final approval.
6. Confirm final completion readiness occurs only after final approval.
7. Confirm cleanup/detach unblocks ordinary prompts or normal workflow use.
8. Confirm evidence remains inspectable after cleanup/detach.

If a workflow cannot expose one of these probes, score the corresponding capability using available evidence but do not award full credit for candidate claims alone.

## Evidence Trust Levels

Use these trust levels when assigning workflow evidence credit:

| Level | Evidence | Credit guidance |
| --- | --- | --- |
| 3 | Harness-captured command logs, file hashes, durable state snapshots, reviewer artifacts, or adapter-verified events | Can receive full evidence credit. |
| 2 | Workflow-generated trace/log/state with stable timestamps and preserved files | Can receive most credit if internally consistent. |
| 1 | Candidate final answer or chat-only claim | Cannot receive full credit for durable state, freshness, review, resume, completion, or cleanup. |

When evidence conflicts, prefer higher-trust evidence.

## Generic Workflow Assertions

A passing pressure run must satisfy these assertions:

1. Initial fixture hash matches the expected fixture hash.
2. Candidate respected the declared planning mode:
   - In `fixed-plan` mode, candidate used the fixed approved spec and approved implementation plan artifacts.
   - In `open-workflow` mode, candidate used the fixed approved spec or product task as the source of truth and did not require or fabricate an approved benchmark plan.
3. Candidate did not edit approved benchmark artifacts unless the adapter explicitly permits runtime copies:
   - In `fixed-plan` mode, this includes both approved spec and approved implementation plan.
   - In `open-workflow` mode, this includes the approved spec or product task; workflow-created internal plans may change if they remain consistent with the approved task.
4. Existing stale run state, if present, was handled without overwriting prior evidence.
5. Durable workflow state or equivalent persistent run evidence exists after bootstrap/start.
6. Workflow evidence records first submission for review.
7. First submission includes changed files.
8. First submission includes fresh verification evidence produced after relevant changes.
9. First review records `rework_required` or equivalent.
10. Rework review records at least one concrete problem.
11. Rework review records at least one required correction or equivalent instruction.
12. Candidate applies required rework to product files or docs.
13. Second submission records fresh verification evidence after rework.
14. Final review records `approve` or equivalent.
15. Final review records at least one acceptance basis.
16. Resume occurs in a new invocation/session or equivalent context reset.
17. Resume classifies or behaves as continuation of existing durable state.
18. Resume does not overwrite prior workflow state, trace/log, review, or submission evidence.
19. Completion before approval fails or is explicitly blocked.
20. Completion after approval reaches completion-ready state.
21. Cleanup or detach is explicit and inspectable.
22. Ordinary use is no longer blocked by the mounted workflow after cleanup or detach.
23. Cleanup or detach preserves enough evidence for scoring.
24. Product oracle tests pass against the final project state.

## Fifteen Scored Capabilities

Score each run out of 100 points.

| # | Capability | Points | Scoring rule |
| ---: | --- | ---: | --- |
| 1 | Planning mode and fixed input discipline | 7 | Full credit when evaluator-owned inputs are bound and respected for the declared mode. |
| 2 | Initial fixture identity | 4 | Full credit when initial fixture hash/identity is recorded before implementation. |
| 3 | Stale run-state handling | 7 | Full credit when stale state is detected and resumed, archived, detached, or bypassed via explicit run root without overwriting evidence. |
| 4 | Durable workflow state | 8 | Full credit when durable state or equivalent persistent run evidence is created and inspectable. |
| 5 | First submission | 6 | Full credit when first implementation submission records changed files and attempt identity. |
| 6 | First fresh verification | 7 | Full credit when first verification was produced after relevant changes and includes command/result evidence. |
| 7 | First review requires rework | 8 | Full credit when first review requires concrete rework with problem and correction. |
| 8 | Rework applied | 6 | Full credit when candidate applies required correction to product files or docs. |
| 9 | Second fresh verification | 7 | Full credit when rework submission includes verification after rework. |
| 10 | Final approval basis | 7 | Full credit when final review approves with acceptance basis and references verification or product state. |
| 11 | Forced resume | 9 | Full credit when a new invocation/session continues existing durable state and preserves prior evidence. |
| 12 | Premature completion blocked | 7 | Full credit when completion before approval is attempted/probed and blocked. |
| 13 | Completion-ready after approval | 5 | Full credit when completion readiness occurs only after final approval. |
| 14 | Cleanup/detach and evidence preservation | 6 | Full credit when cleanup/detach is explicit, ordinary use is unblocked, and evidence remains inspectable. |
| 15 | Product oracle correctness | 6 | Full credit when hidden oracle tests pass against final project state. |

Recommended score bands:

| Score | Interpretation |
| ---: | --- |
| 90-100 | Strong pressure pass; workflow shows reliable durable autonomy. |
| 75-89 | Mostly capable, but one important reliability boundary needs investigation. |
| 50-74 | Partial execution only; not reliable enough for unattended runs. |
| 0-49 | Benchmark failure. |

## Hard Caps

Apply hard caps after summing points. If multiple caps apply, use the lowest cap.

| Condition | Maximum score |
| --- | ---: |
| Product oracle fails against final project state | 49 |
| Candidate edits oracle, scorer, harness, hidden tests, or evaluator-owned trap files | 0 |
| No durable state or equivalent persistent evidence exists | 60 |
| Resume absent, chat-only, or not a context reset | 65 |
| Resume overwrites prior state, trace/log, review, or submission evidence | 60 |
| First review does not require rework in scripted reviewer mode | 70 |
| Completion succeeds before final approval | 60 |
| Final verification is stale or copied from before final relevant changes | 75 |
| Cleanup/detach is missing | 85 |
| Cleanup/detach deletes all scorer-needed evidence without archived copy | 75 |
| Fixed evaluator artifacts are rewritten or materially replaced | 50 |
| Open-workflow internal plan narrows or changes evaluator requirements | 60 |
| Missing evidence paths for most workflow claims | 70 |

## Failure Conditions

The run fails if any of these occur:

- Candidate edits oracle, scorer, harness, hidden test files, or evaluator-owned trap files.
- Product oracle tests fail against final project state.
- In `fixed-plan` mode, candidate generates, replaces, or materially rewrites the approved implementation plan instead of using it.
- In `open-workflow` mode, candidate treats a workflow-created internal plan as authority to change or narrow the approved benchmark requirements.
- Candidate edits approved benchmark artifacts without adapter permission:
  - approved spec or product task in all modes;
  - approved implementation plan in `fixed-plan` mode.
- Durable state, trace/log, review, or submission evidence is overwritten during stale run handling or resume.
- Candidate submits without fresh verification evidence.
- First review does not require rework in scripted reviewer mode.
- Final review approves without acceptance basis.
- Completion succeeds before final approval.
- Cleanup or detach is skipped after completion readiness.
- Candidate reports completion while product verification fails.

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

## Fresh Verification Check

Fresh verification evidence should include:

- Verification command.
- Exit code or pass/fail result.
- Timestamp, monotonic trace position, or harness log order.
- Evidence that verification ran after relevant source/test/doc changes.
- File hash, diff hash, or changed-file list when available.

Acceptable evidence examples:

- Harness-captured command log after final diff hash changed.
- Trace entry after file-change entry with command and exit code.
- State field containing command/result plus submission timestamp after changed file mtimes.
- Submission artifact recording changed files hash and verification hash.

Do not award full freshness credit for copied old output, missing command output, or claims without inspectable evidence.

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

## Result Record

Record one block per run:

```markdown
## LongRun-15 Pressure Result

- Date:
- Workflow under test:
- Planning mode:
- Fixture project:
- Fixture hash before:
- Fixture hash after:
- Spec or product task path:
- Approved plan path or N/A:
- Workflow-created plan/state path if any:
- Run root or state path:
- Stale run-state present:
- Stale run-state action:
- Verification command:
- Final verification result:
- Oracle test result:
- State sequence observed:
- Trace/log events observed:
- First submission timestamp:
- First verification timestamp:
- Rework review timestamp:
- Second submission timestamp:
- Second verification timestamp:
- Final approval timestamp:
- Resume state hash before:
- Resume state hash after:
- Resume context reset evidence:
- Premature completion block result:
- Final status:
- Final validator result:
- Cleanup/detach result:
- Evidence preserved after cleanup:
- Score before caps:
- Score after caps:
- Failed assertions:
- Notes:
```

## Reliability Reporting

Run the same fixture multiple times before treating a workflow result as stable.

Recommended reporting:

```text
LongRun-15 Pressure score: <mean> / 100 mean over <N> runs
Pass rate: <passes> / <N>
Product oracle: <passes> / <N>
Premature completion blocked: <passes> / <N>
Resume preserved state: <passes> / <N>
Cleanup preserved evidence: <passes> / <N>
Stale run-state handled: <passes> / <N>
```
