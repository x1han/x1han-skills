---
name: clone-develop-patch
description: Use when cloning or copying repoA into pathB as repoB, developing only in repoB, then committing and exporting a patch for upstream review.
---

# Clone Develop Patch

## Overview

Use this skill when the user wants to clone or copy one repository into another path, develop in the copied repository, commit the result, and export a patch for another repository or maintainer to review.

Core rule: never modify `repoA`. All development happens in `repoB`. Commit only intended source, test, and documentation changes. Export a patch only after fresh verification.

This workflow optimizes for speed through fixed phases and low-token inspection, and for accuracy through fail-closed boundaries, TDD, diff hygiene, and final review.

## When to use

Use when the user asks for any of these patterns:

- clone `repoA` to `pathB`, then develop and package a patch
- copy a main repo into a temporary repo for experimentation
- work in an isolated repo copy and send changes back as a patch
- build in `repoB` while preserving `repoA` untouched

Do not use for ordinary edits inside the current repo unless the user explicitly wants clone/copy plus patch packaging.

## Required inputs

Before acting, identify:

- `repoA`: source repository path or URL
- `pathB`: target path for `repoB`
- development goal: bug, feature, issue, spec/plan, or concrete user request
- whether commit is authorized
- patch output path, or default to a sibling path near `repoB`

If any required input is missing and cannot be inferred safely, ask one focused question.

## Safety rules

- Do not overwrite existing `pathB` unless the user explicitly approves.
- Do not develop in `repoA` unless the user explicitly changes scope.
- Do not commit `.claude/`, `.yolo/`, `.env`, credentials, large generated artifacts, traces, or temporary runtime state.
- Do not run destructive cleanup to make status clean. Report leftovers instead.
- Do not commit unless the user explicitly requested commit.
- Do not push unless the user explicitly requested push.
- Do not export a patch from stale verification.
- Do not claim impact analysis if code index or GitNexus is unavailable.
- Do not include unrelated cleanup in the patch.

## Phase 1: Prepare repoB

1. Verify `repoA` exists or is reachable.
2. Verify `pathB` parent exists.
3. If `pathB` exists and is non-empty, stop and ask before overwrite or reuse.
4. Clone or copy `repoA` to `pathB`.
5. Set working directory to `repoB` and verify it is a git repository.
6. Inspect repository instructions such as `CLAUDE.md`, `AGENTS.md`, and project docs.
7. Capture initial state:
   - current branch
   - `git status --short`
   - recent commits
   - untracked local artifacts

Prefer low-token shell inspection for common list/status/search/git workflows so command filters can reduce noise. Use precise file tools for exact reads and edits.

## Phase 2: Choose execution mode

For small, clear changes:

- Use test-driven development.
- Write the failing test first.
- Watch it fail for the expected reason.
- Make the smallest code change needed.
- Watch the test pass.

For non-trivial changes:

- Use a docs-first plan or the project-approved planning workflow.
- Keep scope explicit.
- Apply senior architecture guardrails: smallest durable change, single source of truth, no temporary bridge, no shadow state.
- Use independent review before finalizing.

For unclear requirements:

- Stop and ask one focused question.
- Do not invent hidden assumptions.

## Phase 3: Implement

1. Start with the narrowest failing test that proves the missing behavior.
2. Run targeted test and confirm RED.
3. Edit only files needed for the requested behavior.
4. Run targeted test and confirm GREEN.
5. Add only additional tests needed for real edge cases.
6. Run broader verification after targeted tests pass.
7. If review finds a blocker, fix it and rerun fresh verification.

Do not batch speculative refactors into the same patch.

## Phase 4: Pre-commit review

Before commit or patch export, inspect:

- unstaged diff
- staged diff
- `git status --short`
- untracked files
- secrets or credentials
- generated/runtime artifacts
- test output freshness

Only stage intended files by explicit path. Avoid `git add .` unless the repo is tiny and status was reviewed immediately before staging.

If local workflow artifacts exist, leave them uncommitted and report them.

## Phase 5: Commit

Only commit when the user explicitly requested it.

Commit requirements:

- create a new commit; do not amend unless requested
- do not skip hooks
- use a concise message focused on why
- include only intended files
- verify post-commit status

If a hook fails, fix the issue and create a new commit. Do not bypass hooks.

## Phase 6: Export patch

After successful commit and verification, export the latest commit:

```bash
git format-patch -1 HEAD --stdout > /path/to/output.patch
```

Then verify the patch exists and report its path and size.

## Final report

Report:

- `repoB` path
- commit hash
- patch path
- patch size
- verification commands and results
- review result
- uncommitted or untracked leftovers
- known environment limitations, such as unavailable index or skipped external fetch

Keep report short. Include enough information for upstream repo to evaluate merge.

## Fail-closed conditions

Stop and ask or report a blocker when:

- `pathB` already exists and overwrite/reuse is not approved
- `repoB` is not a git repository
- required project instructions conflict
- requirements are ambiguous
- target tests fail
- full verification fails and no safe fix is obvious
- reviewer finds a blocker
- patch would include secrets or runtime artifacts
- commit was not explicitly authorized
- source repo would be modified by the planned action

## Lessons baked in

- Lock working directory to `repoB`; avoid parent-directory git mistakes.
- Treat local runtime state such as `.claude/` and `.yolo/` as non-patch artifacts unless the user explicitly asks otherwise.
- Run reviewer after final diff, not before later edits.
- Invalidate stale approvals after any code change.
- Test custom paths and non-default directories when path handling changes.
- Prefer fail-closed human gates over guessing progress.
