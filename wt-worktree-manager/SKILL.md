---
name: wt-worktree-manager
description: Use when managing many Worktrunk worktrees, especially to return to the main branch, run low-token audits, auto-remove safe worktrees, semi-automate merge candidates, and confirm long-lived worktrees with the user.
---
# WT Worktree Manager

## Overview

Use this skill for worktree governance, not code review.

Core rule: start from the main worktree, inventory with Worktrunk metadata first, auto-remove only low-risk worktrees, and keep merge and long-lived decisions human-guided.

## Preconditions

1. Resolve one Worktrunk command and use it consistently.
   - Prefer `git-wt` on Windows.
   - Accept `wt` if the Windows Terminal alias is disabled.
   - If neither exists, install Worktrunk first.
2. Verify the resolved command with `--version`.
3. Prefer these commands whenever they can express the intent:
   - `wt switch`
   - `wt list`
   - `wt remove`
   - `wt merge`
   - `wt config`
   - `wt step`
   - `wt hook`

If Worktrunk still is not callable after installation, stop and report the blocker instead of improvising with raw `git worktree` commands.

## Standard Workflow

### 1. Return to the main worktree

Before any governance pass:
- switch back to the main worktree
- switch to `main` or `master`
- confirm the current branch and root

Do not delete or merge from an arbitrary child worktree when the main worktree is available.

### 2. Run a low-token inventory

Inventory all worktrees with Worktrunk first.

Allowed sources:
- `<wt> list`
- `<wt> list --format=json --full`
- `git worktree list --porcelain`
- `git branch -vv`
- `git status --short`
- `git rev-list --left-right --count <default_branch>...<branch>`
- `git log --oneline -1 <branch>`

Do not read by default:
- source files
- `CLAUDE.md`
- `AGENTS.md`
- plans
- logs
- task output files

### 3. Triage into four buckets

Classify every non-main worktree into exactly one primary bucket:
- `REMOVE_NOW`
- `REVIEW_FOR_MERGE`
- `LONG_LIVED_CANDIDATE`
- `NEEDS_CONFIRMATION`

Use these rules:

- `REMOVE_NOW`
  - not current
  - not main worktree
  - no uncommitted changes
  - no ongoing merge/rebase/conflict state
  - integrated with or identical to the default branch

- `REVIEW_FOR_MERGE`
  - not current
  - not main worktree
  - no uncommitted changes
  - ahead of the default branch
  - not already integrated
  - looks worth reviewing for merge instead of immediate deletion

- `LONG_LIVED_CANDIDATE`
  - branch or path naming suggests a persistent stream
  - current Worktrunk state suggests ongoing active use
  - locked or otherwise looks intentionally preserved
  - should not be treated as disposable until the user confirms

- `NEEDS_CONFIRMATION`
  - has uncommitted changes but does not clearly belong in another bucket
  - is not clearly long-lived, but also should not be deleted automatically
  - is not clearly worth merging, but also should not be discarded automatically
  - has ambiguous metadata or a state that is too messy for low-token classification

If metadata alone is insufficient, use `NEEDS_CONFIRMATION` instead of guessing. Do not escalate to content-level review without explicit approval.

### 4. Auto-remove `REMOVE_NOW`

Default behavior:
- report the `REMOVE_NOW` list
- remove them immediately

Execution rule:
- remain anchored in the main worktree while planning
- for each `REMOVE_NOW` branch:
  - switch to that branch's worktree with `wt switch <branch>`
  - run `wt remove`
  - switch back to the main worktree

Only stop automatic removal for a candidate if:
- the worktree unexpectedly becomes the current protected worktree
- Worktrunk reports a blocking or unsafe state
- the command target cannot be resolved confidently

### 5. Semi-automate `REVIEW_FOR_MERGE`

For each `REVIEW_FOR_MERGE` worktree:
1. Decide whether it is worth merging.
2. Decide whether it is safe to merge.
3. Prefer `wt merge` when both are true.
4. If Worktrunk metadata is not enough, do a minimal git-level review.

Minimal git-level review may include:
- branch relationship checks
- last commit inspection
- basic status checks
- merge-base / ahead-behind review

Default signals that a worktree is worth merging:
- it is ahead of the default branch with unique commits
- it is clean enough to evaluate without content-level rescue work
- it does not look like a disposable scratch or review-only branch
- it is not already integrated
- its branch naming or recent commit history suggests real task work rather than residue

Default signals that a worktree is not worth merging automatically:
- branch naming strongly suggests temporary or disposable work with no other positive evidence
- recent metadata suggests abandoned, stale, or superseded work
- the branch is mergeable but has no clear reason to preserve it
- minimal git review still leaves intent unclear

If worthiness or safety remains unclear after the low-token pass and minimal git review, reclassify the worktree as `NEEDS_CONFIRMATION`.

Do not silently merge branches that are merely mergeable. Merge only if they also appear worth keeping.

### 6. Confirm and review long-lived worktrees

For each `LONG_LIVED_CANDIDATE`:
1. First infer likely intent from naming, path, and Worktrunk metadata.
2. Then ask the user to confirm whether it is truly long-lived.
3. After confirmation, classify it as:
   - `CONFIRMED_LONG_LIVED`
   - `STALE_LONG_LIVED`
   - `NOT_LONG_LIVED`
4. Review confirmed long-lived worktrees to see whether they should remain open or now be merged.

## Quick Reference

- return to the main branch: `<wt> switch main` or `<wt> switch master`
- inspect all worktrees: `<wt> list`
- inspect structured metadata: `<wt> list --format=json --full`
- remove low-risk disposable worktrees: `<wt> remove`
- merge a reviewed branch and clean it up: `<wt> merge <default-branch>`
- inspect configuration or shell integration: `<wt> config`
- run project-defined workflow steps if present: `<wt> step`
- inspect or manage hooks when workflow setup depends on them: `<wt> hook`

## Output Format

For each worktree, report:
- `classification`
- `reason`
- `recommended_action`
- `confidence`

For long-lived candidates, also report:
- `inference`
- `question_for_user`

## Common Mistakes

- Reading every worktree's files during triage instead of using metadata first.
- Treating “mergeable” as identical to “should be merged”.
- Auto-preserving long-lived candidates without asking the user.
- Treating all locked worktrees as persistent.
- Removing worktrees before returning to the main branch.
- Falling back to raw git commands before trying `wt switch`, `wt list`, `wt remove`, and `wt merge`.
