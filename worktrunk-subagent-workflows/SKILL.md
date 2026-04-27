---
name: worktrunk-subagent-workflows
description: Use when managing many Git worktrees with Worktrunk, especially for superpowers-style subagent workflows that need safe worktree reuse, low-token audits, merge-vs-remove decisions, or Windows-specific Worktrunk installation and command resolution.
---
# Worktrunk Subagent Workflows

## Overview

Use Worktrunk as the worktree lifecycle layer under `superpowers:using-git-worktrees`, `superpowers:subagent-driven-development`, and `superpowers:finishing-a-development-branch`.

Core rule: one task branch = one Worktrunk worktree, and audits stay metadata-only until a human asks for code-level review.

## Preconditions

1. Check whether Worktrunk is callable.
   - Prefer `git-wt` on Windows when `wt` collides with Windows Terminal.
   - Accept `wt` if the Windows Terminal alias is disabled.
2. If neither command exists, install Worktrunk before using this skill.
   - Preferred Windows install:
     - `winget install max-sixty.worktrunk`
     - `git-wt config shell install`
   - If `winget` is unavailable, download the latest Windows release from `max-sixty/worktrunk` and unpack it into a stable local tools directory, then run shell install with the resolved executable.
3. Verify the resolved command with `--version` before managing worktrees.

If the command still is not executable after installation, stop and report the blocker instead of improvising with raw `git worktree` commands.

## Command Resolution

Resolve one command name up front and use it consistently for the whole session.

Priority:
- `git-wt`
- `wt`
- absolute executable path supplied by the user or found during install

When reporting commands to the user, show the resolved command literally so future sessions can reuse it.

## Standard Workflow

### 1. Start from the main worktree

Before audit, merge, or cleanup:
- return to the main worktree
- switch to `main` or `master`
- confirm:
  - `git rev-parse --show-toplevel`
  - `git rev-parse --git-common-dir`
  - `git branch --show-current`

Do not perform destructive worktree operations from an arbitrary child worktree when the main worktree is available.

### 2. Reuse before creating

For a new task, first inspect metadata:
- `<wt> list --format=json --full`

If a branch-specific worktree already exists, reuse it with:
- `<wt> switch <branch>`

Create only when there is no existing worktree for that branch:
- `<wt> switch --create <branch>`

For external agent handoff flows, use:
- `<wt> switch -c -x <agent-command> <branch> -- <task prompt>`

### 3. Keep setup in hooks

Prefer Worktrunk hooks over ad hoc agent instructions for repeatable setup:
- `post-create`: dependency install, env bootstrapping
- `post-start`: dev server, cache copy, watcher startup
- `pre-merge`: tests, lint, build
- `post-remove`: cleanup of ports, temp files, helper processes

This keeps subagent prompts smaller and more reliable.

### 4. End each task with one of three paths

- Merge locally:
  - `<wt> merge <default-branch>`
- Remove after PR merge:
  - `<wt> remove`
- Keep intentionally:
  - leave the worktree in place and report why it is persistent

Do not silently keep temporary worktrees. If keeping one, say whether it is:
- persistent
- temporary but active
- blocked and awaiting confirmation

## Low-Token Audit Mode

When the user asks which worktrees can be removed or merged, stay at the metadata layer first.

Allowed sources:
- `<wt> list --format=json --full`
- `git worktree list --porcelain`
- `git branch -vv`
- `git status --short`
- `git rev-list --left-right --count <default_branch>...<branch>`
- `git log --oneline -1 <branch>`

Do not read:
- source files
- `CLAUDE.md`
- `AGENTS.md`
- plans
- logs
- task output files

Classify each worktree into exactly one bucket:
- `SAFE_REMOVE`
- `READY_MERGE`
- `KEEP`
- `NEEDS_CONFIRMATION`

Use these rules:

- `SAFE_REMOVE`
  - not current
  - not main worktree
  - no uncommitted changes
  - no ongoing merge/rebase/conflict state
  - integrated with or identical to the default branch

- `READY_MERGE`
  - not current
  - not main worktree
  - no uncommitted changes
  - ahead of default branch in a way that appears mergeable
  - not already integrated

- `KEEP`
  - current worktree
  - main worktree
  - clearly persistent branch
  - active uncommitted work
  - active locked worktree with an obvious ongoing purpose

- `NEEDS_CONFIRMATION`
  - diverged
  - conflict-prone
  - locked for unclear reasons
  - ambiguous ahead/behind state
  - unclear whether uncommitted changes still matter

If metadata alone is insufficient, stop at `NEEDS_CONFIRMATION`. Do not escalate to code reading without explicit approval.

## Reusable Audit Prompt

Use this prompt shape when the user wants a precise, low-token review:

```text
Please run a low-token Worktrunk audit.

Start from the main worktree on the default branch. If not already there, switch there first.

Only inspect Worktrunk and Git metadata. Do not read source files, CLAUDE.md, AGENTS.md, plans, logs, or task outputs.

Use Worktrunk first, then only minimal read-only git commands if needed.

Classify every worktree as SAFE_REMOVE, READY_MERGE, KEEP, or NEEDS_CONFIRMATION.

For each worktree, output only:
- branch
- path
- classification
- evidence
- recommended_action

Do not merge or delete anything yet.
```

## Quick Reference

- install on Windows: `winget install max-sixty.worktrunk`
- shell integration on Windows: `git-wt config shell install`
- list with status: `<wt> list --format=json --full`
- reuse an existing branch worktree: `<wt> switch <branch>`
- create a new task worktree: `<wt> switch --create <branch>`
- launch an external agent in a new worktree: `<wt> switch -c -x <agent-command> <branch> -- <task prompt>`
- local merge and cleanup: `<wt> merge <default-branch>`
- cleanup after remote merge: `<wt> remove`

## Common Mistakes

- Reading every worktree's files during triage instead of using metadata first.
- Creating a new worktree before checking whether that branch already exists in Worktrunk.
- Running cleanup from a child worktree instead of returning to the main worktree.
- Falling back to raw `git worktree remove` before checking whether Worktrunk can classify the branch safely.
- Treating all locked worktrees as disposable.
- Keeping temporary subagent worktrees without explicitly naming why they remain.

