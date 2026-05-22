---
name: miniproj-arcguide
description: Use when structuring or restructuring a small project that needs clear boundaries between shipped software, workspace-local material, git ownership, worktrees, path migration, and project instructions.
type: workflow
---
# Mini Project Architecture Guide

## Overview

Use this skill before implementing, reviewing, or restructuring non-trivial changes in small projects.

It is a governance guide for keeping shipped software, workspace-local material, git ownership, worktrees, path migration, and project instructions cleanly separated. It is especially useful for small research, bioinformatics, or computational biology projects, but the pattern is intentionally reusable beyond those domains.

## Core rule

Prefer the smallest durable project structure that keeps shipped software, workspace-local material, and git ownership clearly separated.

## Non-negotiable guardrails

1. **Single ownership per layer**
   - Shipped software and workspace-local material should have explicit, separate homes.
   - In the preferred pattern below, `repo/` owns the software repository and `workspace/` owns local-only plans, specs, notes, and migration docs.
   - Generic reference layout example only: `root=/data/user/software/proj-name`, `repo=/data/user/software/proj-name/repo`, `workspace=/data/user/software/proj-name/workspace`.
   - Treat these paths as an illustrative pattern, not as verified project facts.

2. **Git boundaries stay explicit**
   - If both a workspace layer and a software-repository layer exist, they must have distinct responsibilities.
   - The workspace layer is the correct home for durable workspace-local material that should keep local history without entering publication history.
   - The software repository layer owns remotes, branches, releases, and software worktrees.
   - If both layers change, commit the software layer first, then the workspace layer.

3. **Dual-CLAUDE boundaries stay explicit**
   - The outer `CLAUDE.md` governs the workspace layer only.
   - The inner `CLAUDE.md` governs the software-repository layer only.
   - If the operating model changes, update both layers together so their boundaries stay aligned.
   - Recommended writing rule for the outer file: lead with workspace scope, ownership, workspace-local material location, commit ordering, and high-level worktree policy; do not make the outer file the primary home for software architecture, release authority, or software command guidance.
   - Recommended writing rule for the inner file: lead with software-repository scope, shipped-software authority, software worktree ownership, remote/branch/release ownership, risky-git checks, and implementation context; do not make the inner file the primary home for workspace-local archival or process guidance.
   - Keep cross-layer references short and declarative; avoid duplicating the full operating manual in both files when a boundary statement or pointer is enough.

4. **Project-instruction guidance must be propagated**
   - When applying this skill to a project, add the layered operating manual to that project's new or existing `CLAUDE.md` files. This is a required implementation step, not optional reference material.
   - Treat this as augmenting the project's instruction files, not replacing the existing `CLAUDE.md` content unless the user explicitly asks for a rewrite.
   - The outer `CLAUDE.md` should describe workspace layout, git ownership split, workspace-local material, and high-level worktree policy.
   - The inner `CLAUDE.md` should describe software-repository authority, remote/branch/release ownership, and repo-layer worktree rules.

5. **Worktrees belong to the software repository layer**
   - Create software worktrees from the software repository layer, not from the outer workspace layer.
   - When implementing substantial software changes, actively use software-layer worktrees together with subagents for faster isolated development.
   - Do not depend on ignored files, local-only docs, or untracked workspace-local material inside the software repository as shared state.

6. **Software worktrees are disposable by default**
   - Treat software worktrees as temporary execution environments, not durable storage.
   - Keep them through implementation, review, and validation while they are still the active execution context.
   - Remove them after acceptance unless the user explicitly asks to retain them for follow-up work.
   - Keep durable planning and shared local context outside disposable worktrees.

7. **Copy-then-clean for active migrations**
   - When restructuring a live project, copy into the new layout first.
   - Verify remotes, paths, worktrees, and instructions before deleting old locations.

8. **Path hygiene is part of the work**
   - Update markdown files and workspace-local docs that still reference pre-migration paths.
   - Keep public docs with shipped software; keep local process material with workspace-local storage.

## Surgical operating rules

Use these as the default portable rule bundle for layered projects, and propagate them into project `CLAUDE.md` files when this skill is adopted.

1. **Identify the current layer before risky git actions**
   - Before merge, push, reset, branch deletion, or worktree removal, verify:
     - `pwd`
     - `git rev-parse --show-toplevel`
     - `git rev-parse --git-common-dir`
     - `git branch --show-current`
   - Do not act until these four values match the intended layer.

2. **Outer layer governs workspace-local state only**
   - The outer workspace layer owns workspace structure, workspace-local material, and outer instruction files.
   - It is not the default authority for software releases or software pushes.

3. **Inner layer governs shipped software**
   - The inner software-repository layer owns remotes, software branches, releases, and software worktrees.
   - Software push/pull/tag/release actions belong here.

4. **Layered `CLAUDE.md` files must stay boundary-pure**
   - The outer `CLAUDE.md` explains workspace ownership, workspace-local material, and high-level worktree policy.
   - The inner `CLAUDE.md` explains software-repository authority, implementation context, and repo-layer worktree rules.
   - Update both when the layered operating model changes.

5. **Do not use error-swallowing command chains for critical git decisions**
   - Avoid command patterns that hide failures while deciding git state.
   - Run state inspection, action, and verification as separate steps when the action is hard to reverse or affects shared history.

6. **Software worktrees are disposable by default**
   - Create software worktrees from the inner software repository only.
   - Use them as isolated execution environments for substantial software work.
   - Keep them through implementation, review, and validation while they are still the active execution context.
   - Remove them after acceptance unless the user explicitly asks to retain them.

7. **Durable shared context stays outside disposable worktrees**
   - Keep shared local plans, specs, notes, and workspace-local state outside software worktrees so cleanup is safe and predictable.
   - Do not treat `.gitignore` inside the software repository as a substitute for separating local archival material from publication-bound material.

## When to use

Use this skill when:
- restructuring an existing small project into a cleaner layout
- setting up a new small project with separate software-repository and workspace layers
- deciding where workspace-local material should live so worktrees do not lose it
- deciding where project instruction files, worktrees, and commits belong in a layered workspace
- migrating paths, docs, or repository boundaries without losing workspace-local context
- managing small research, bioinformatics, or computational biology tools that need clean publication boundaries and durable local context

Do not use this skill for:
- large monorepos with established multi-package tooling
- purely code-level refactors that do not affect project structure, paths, or repository boundaries

## Required actions when applying this skill

1. Verify the actual project boundaries before applying the pattern to a real repository:
   - confirm the real outer layer path
   - confirm the real inner software-repository root
   - confirm the real workspace-local material location
   - do not map the generic reference layout onto a concrete project until these are verified
2. Establish or verify the split between shipped software and workspace-local material.
3. Ensure the software repository layer owns remotes, branches, releases, and worktrees.
4. Create or update project instruction files at the appropriate layers.
5. Add the layered operating manual to those `CLAUDE.md` files so future sessions inherit the exact workspace-layer vs repo-layer rules without replacing existing project guidance.
6. Verify that both layer-specific `CLAUDE.md` files are updated consistently and remain boundary-pure:
   - the outer file documents workspace ownership, workspace-local material, commit ordering, and high-level worktree policy
   - the inner file documents software-repository authority, software worktree ownership, remote/branch/release ownership, and risky git checks
7. Add a concise “surgical operating rules” section to project instructions covering:
   - how to identify the current layer before risky git actions
   - which layer owns remotes, releases, and worktrees
   - commit ordering when both layers change
   - disposable-by-default software worktree lifecycle
8. Update migrated paths in markdown and workspace-local docs.
9. Make commit rules explicit when both software-layer and workspace-layer history exist.
10. Verify the new structure before claiming the migration or setup is complete.

## Commit rules

- Commit the software repository layer for shipped code, tracked tests, packaging, public docs, and release-facing files.
- Commit the workspace layer for plans, specs, notes, workspace layout, outer instruction files, and local-only ignore rules.
- If a task changes both layers, commit the software layer first, then the workspace layer.
- If a test, validation harness, or benchmark should keep local history without becoming publication content, move it into the workspace layer (for example `workspace/validation/`) instead of tracking it in the software repository and trying to suppress it at push time.

## Common mistakes

- Keeping workspace-local docs inside the software repository and expecting worktrees to carry them automatically.
- Treating the workspace repository as if it were the published software repository.
- Updating the directory structure but forgetting to update project instruction files.
- Moving an active project in one shot instead of using copy-then-clean.
- Leaving old path references in markdown and workspace-local docs after migration.
- Letting workspace-local state depend on ignored or untracked files inside the software repository.
- Overfitting the generic layered example to a concrete project path before verifying the real workspace layer, software repository root, and workspace-local material location.

## Expected outcome

Projects guided by this skill should converge toward:
- a clean software repository boundary
- durable workspace-local storage
- clear commit boundaries between software and workspace history
- predictable worktree behavior
- fewer path and documentation mismatches
