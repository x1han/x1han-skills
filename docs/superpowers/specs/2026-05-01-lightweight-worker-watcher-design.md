# Lightweight Worker+Watcher Workflow Design

> **For agentic workers:** This is a Claude Code workflow design for simplifying an already working prototype. Keep the worker+watcher shape, but replace the heavy run-bundle and multi-stage machinery with a smaller goal-centered review loop.

**Goal:** Refactor the current worker+watcher execution prototype into a lightweight Claude Code workflow that preserves precise review and completion control without the current multi-file, multi-stage overhead.

**Non-goals:** This design does not invent a new execution model from scratch, does not remove hooks entirely, and does not weaken watcher review into a purely prompt-only approval step.

---

## 1. Framing

The current prototype already proves the core loop can work:
- a worker executes and submits evidence
- a watcher reviews and decides
- hooks prevent fake completion
- state can survive interruption and be audited later

The main problem is not that the workflow fails conceptually. The problem is that too much machinery grew around the useful core:
- multiple JSON state files
- staged gate orchestration
- duplicated human-readable mirrors
- extra acceptance/review/check artifacts that restate the same facts
- too many policy and lifecycle layers for the value they add

This redesign is therefore a **simplification of a working prototype**, not a greenfield replacement.

---

## 2. Design Principles

1. **Single durable goal, not a large execution bundle**
   - The workflow should revolve around one persisted goal record.

2. **Watcher review is mandatory**
   - The watcher is not only a stop gate. It performs real code-review-style review before approval.

3. **Fresh verification is required**
   - A worker submission is not reviewable unless it includes a fresh verification command and result.

4. **Deterministic guardrails belong in hooks**
   - Hooks should enforce structural honesty and stop protection.
   - Hooks should not attempt full semantic review.

5. **Human-readable logs are secondary**
   - `trace.md` should explain what happened, but only `state.json` is authoritative.

6. **Keep paths and examples generic**
   - Documentation and prompts should use repository-relative or generic paths.
   - The workflow should be described only in Claude Code terms.

---

## 3. Core Artifacts

The workflow keeps only two durable files.

### `state.json`
Authoritative machine-readable state.

### `trace.md`
Append-only human-readable evidence log for later analysis.

No separate `gates.json`, `checkoffs.json`, `runtime_context.json`, `report.md`, `resume.md`, or mirrored acceptance/check artifacts are required in the simplified design.

---

## 4. Minimal State Model

`state.json` should support a compact state machine:
- `active`
- `needs_review`
- `rework_required`
- `complete`

Optional future extension:
- `paused`

### State transition rules
- Worker may move the workflow from `active` to `needs_review`.
- Watcher may move the workflow from `needs_review` to `rework_required` or `complete`.
- Rework returns control to the worker and re-enters `active` after the next claim/update.
- Direct worker transition to `complete` is forbidden.

This preserves role separation while removing the current five-stage orchestration model.

---

## 5. Minimal `state.json` Schema

The schema should stay small and high-signal.

```json
{
  "goal": "Fix the parser empty-input behavior and verify it.",
  "success_criteria": [
    "The parser handles empty input correctly.",
    "The required verification command passes freshly."
  ],
  "status": "needs_review",
  "worker_claim": "Updated parser handling and added regression coverage.",
  "files_changed": [
    "src/parser.py",
    "tests/test_parser.py"
  ],
  "verification_command": "pytest tests/test_parser.py -q",
  "verification_result": "passed: 4 passed",
  "submitted_at": "2026-05-01T12:00:00Z",
  "review": {
    "verdict": "approve",
    "scope_checked": [
      "src/parser.py",
      "tests/test_parser.py"
    ],
    "problems": [],
    "required_rework": [],
    "acceptance_basis": [
      "requested files were updated",
      "verification passed freshly",
      "diff matches worker claim"
    ]
  },
  "reviewed_at": "2026-05-01T12:03:00Z",
  "owner": "watcher",
  "next_action": "complete",
  "updated_at": "2026-05-01T12:03:00Z"
}
```

### Required top-level fields
- `goal`
- `success_criteria`
- `status`
- `worker_claim`
- `files_changed`
- `verification_command`
- `verification_result`
- `submitted_at`
- `review`
- `reviewed_at`
- `owner`
- `next_action`
- `updated_at`

The implementation may allow some of these to be empty before first submission, but the workflow should validate them before review or completion transitions.

---

## 6. Worker Responsibilities

The worker is responsible for:
- understanding the current goal
- making the code changes
- running fresh verification
- recording the submission surface in `state.json`
- appending material progress to `trace.md`

The worker is **not** allowed to:
- approve its own work
- mark the workflow complete
- rewrite the goal without explicit user action

### Required worker submission surface
Before setting `status` to `needs_review`, the worker must provide:
- `worker_claim`
- `files_changed`
- `verification_command`
- `verification_result`
- `submitted_at`

---

## 7. Watcher Responsibilities

The watcher has three jobs:
1. review whether the worker’s submission actually matches the goal
2. determine whether the verification evidence is sufficient
3. decide whether the submission is approved or requires rework

The watcher is **not** responsible for implementing fixes.

### Watcher review style
Watcher review is default **code-review-style review**, not a lightweight “tests are green” check.

It must look at:
- changed files
- relevant diff or file contents
- worker claim
- verification command and result
- alignment with the declared success criteria

The watcher should explicitly look for:
- missed files or missed scope
- incorrect or misleading worker claims
- obvious incorrect changes
- obvious over-implementation beyond the goal
- insufficient verification coverage

---

## 8. Watcher Review Contract

Every watcher decision writes a structured review result into `state.json` and a short summary into `trace.md`.

### Required review structure
```json
{
  "verdict": "approve | rework_required",
  "scope_checked": [],
  "problems": [],
  "required_rework": [],
  "acceptance_basis": []
}
```

### Semantics
- `verdict`
  - must be `approve` or `rework_required`
- `scope_checked`
  - files or scopes actually reviewed
- `problems`
  - concrete issues found
- `required_rework`
  - explicit next fixes when rejecting
- `acceptance_basis`
  - concrete reasons the submission is acceptable

### Validation rules
If `verdict == "approve"`:
- `required_rework` must be empty
- `acceptance_basis` must be non-empty

If `verdict == "rework_required"`:
- `problems` must be non-empty
- `required_rework` must be non-empty

This makes watcher output auditable and prevents vague approval or vague rejection.

---

## 9. Three Watcher Interaction Points

### 1. Claim review
Purpose:
- confirm the worker understood the goal and success criteria before substantial execution drifts

Checks:
- goal clarity
- success criteria clarity
- worker understanding of next action

### 2. Submission review
Purpose:
- perform the real worker output review

Checks:
- all required submission fields present
- verification is fresh
- changed files align with goal
- worker claim is supported by the diff
- success criteria are actually covered
- no obvious missed or overbuilt work

This is the most important watcher decision point.

### 3. Completion confirmation
Purpose:
- separate “submission approved” from “allowed to stop”

Checks:
- `review.verdict == approve`
- state is internally consistent
- no required review fields are missing
- `next_action` correctly resolves to completion

This is intentionally much thinner than the current final gate machinery, but still prevents fake completion.

---

## 10. Hook Design

Hooks should enforce deterministic structure, not deep semantic judgment.

### Required hook: Stop hook
The Stop hook must block stop attempts when:
- `status == active`
- `status == needs_review`
- `status == rework_required`
- `status == complete` but required review structure is missing or invalid

This preserves the strongest existing advantage of the current system: preventing convincing-but-false completion.

### Recommended hook: Submit validator
When a worker marks the state as `needs_review`, validate:
- `worker_claim` exists
- `files_changed` exists and is non-empty
- `verification_command` exists
- `verification_result` exists
- `submitted_at` exists

Reject structurally incomplete submissions before watcher review.

### Recommended hook: Completion validator
Before permitting `complete`:
- `review.verdict == approve`
- `acceptance_basis` is non-empty
- `required_rework` is empty
- `reviewed_at` exists

### Explicit non-goal for hooks
Hooks should not attempt to decide whether the code is good enough or whether the worker interpreted the goal correctly in a nuanced sense. That belongs to watcher review.

---

## 11. Watcher Prompt Contract

The watcher prompt should be explicit and stable.

### Role
The watcher reviews the worker submission against:
- the current goal
- the success criteria
- the changed files
- the fresh verification evidence

The watcher does not implement code changes.

### Required watcher checks
The prompt must require the watcher to verify:
- worker claim matches the observed diff
- changed files cover the intended goal scope
- fresh verification is real and relevant
- passing verification is sufficient to satisfy the declared success criteria
- there is no obvious missed work, wrong work, or avoidable overbuilding

### Explicit prohibitions
The prompt must forbid:
- approving because the work “seems fine”
- treating a green test as automatically sufficient
- inventing worker intent not supported by the diff
- giving vague rework directions
- mutating the goal

### Closing rule
A short required clause should remain:
> If you cannot explain exactly why the submission should pass, do not approve it.

This keeps approvals high-signal.

---

## 12. Why This Is Better Than The Current Prototype

This design keeps the parts that have demonstrated real value:
- worker/watcher role split
- fresh verification requirement
- hook-backed stop protection
- durable auditable state
- human-readable trace

It removes the parts that added the most bulk for the least return:
- multi-stage controller choreography
- large run bundle with repeated state
- duplicated report/resume mirrors
- separate acceptance/check artifacts that mostly restate state
- excess lifecycle and blocker machinery for normal task flow

The intended result is not a general workflow engine. It is a small, precise review loop.

---

## 13. Migration Strategy

Because the current prototype already works, migration should be incremental.

### Phase 1
- keep worker/watcher semantics
- replace the large state bundle with `state.json + trace.md`
- preserve the Stop hook concept

### Phase 2
- replace five-stage transitions with the simplified state model
- collapse existing review/acceptance outputs into the single watcher review record

### Phase 3
- simplify prompt and README/operator docs
- delete obsolete artifacts, templates, and policies after parity is verified

This avoids a risky rewrite and treats the current system as a source of proven pieces, not as waste.

---

## 14. Success Criteria For The Redesign

The redesign is successful when:
- the workflow still prevents fake completion
- the watcher still performs real review, not only gatekeeping
- the number of required durable state files is reduced to two
- a normal execution path no longer requires a multi-stage orchestration bundle
- the docs and examples stay Claude Code specific while remaining path-generic and portable
- the workflow is easier to explain and operate than the current prototype without losing review precision
