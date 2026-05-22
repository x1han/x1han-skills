---
name: project-code-mapper
description: Use when the goal is to generate and save a reusable project code map using GitNexus and CodeGraph for onboarding, refactors, architecture review, debugging, or impact analysis, rather than answering a one-off codebase question.
---

# Project Code Mapper

## Overview
Project Code Mapper is a Claude Code skill for building a saved project code map using both GitNexus and CodeGraph. GitNexus provides the committed-code graph and repair-heavy relationship map. CodeGraph provides the active-development index and report snapshot. The job is only done when the selected tools run or are explicitly skipped, required map files are written, and verification passes.

This skill supersedes `gitnexus-project-mapper` by adding CodeGraph while preserving GitNexus mapping and repair rules.

## When to use
- Use when the goal is a project code map you can keep and reuse, not a one-off answer.
- Use before refactors, onboarding, architecture review, debugging, impact analysis, or substantial implementation work.
- Do not use for a quick symbol lookup or an informal question that does not need saved output.

## Required inputs
- `repo_path`, or a repo name that resolves to a repo path
- optional output path override
- optional mapping goal or focus area

## Mandatory workflow
Follow this order for every mapping run:

1. Input confirmation
2. Project CLAUDE.md map-rule update
3. Tool availability check
4. Tool installation approval gate
5. CodeGraph index and report
6. GitNexus committed-state index and verify
7. Layered extraction
8. Document synthesis
9. Completion verification

### 1. Input confirmation
Confirm:
- target repository path
- output path only if non-default
- mapping goal only if unclear

Default output path is the target repo sibling named `<repo-name>-maps/`. If the user provided an output path, use that path as the map bundle root while preserving the internal layout.

If the user already gave a clear mapping goal, do not ask again.

### 2. Project CLAUDE.md map-rule update
Ensure the target repository's `CLAUDE.md` contains this idempotent section:

```markdown
## Project code map rules

- Project code maps live beside this repository by default at `<repo-name>-maps/`, unless the user specifies another output path.
- CodeGraph is updated during active project development when code changes need local map/context refresh.
- GitNexus is updated only after commits, so its graph corresponds to committed code state.
- If GitNexus is mounted, indexed, or selected for another project, switch or repair the runtime before using it for this repository.
- Do not install missing mapping tools without user approval. Ask before installing GitNexus or CodeGraph.
```

If the target repo has no `CLAUDE.md`, ask the user before creating one unless the user explicitly requested project setup. If the user declines, continue mapping but record the declined CLAUDE.md update in the top-level README.

### 3. Tool availability check
Check GitNexus and CodeGraph separately. For each tool, distinguish:
- tool can start
- target repository is indexed or can be indexed
- query/context/report surface returns useful results

Before trusting any GitNexus result, verify the active GitNexus repo identity matches the requested mapping target. A healthy GitNexus surface for the wrong repo is still the wrong repo.

### 4. Tool installation approval gate
Do not install or fetch missing tools without user approval.

If GitNexus Docker, GitNexus CLI, and GitNexus MCP are all unavailable, ask whether to install/fetch GitNexus or skip GitNexus.

If `codegraph` CLI is unavailable, ask whether to install CodeGraph or skip CodeGraph.

Record any skipped tool in the top-level README.

### 5. CodeGraph index and report
If CodeGraph is available, index the current working tree state and write outputs under `<maps>/codegraph/`:
- `README.md`
- `status.json`
- `files.md`
- `context.md`
- `query.json`
- `index/` when the index can be externalized safely

CodeGraph may run before commit because it follows active development state.

Before indexing, ensure CodeGraph will not scan `.claude/` at any depth, including `.claude/worktrees/`. If CodeGraph output contains `.claude/` paths, treat the index as contaminated: add or repair the exclusion, force re-index, and regenerate CodeGraph outputs before using them.

Use the installed CodeGraph CLI syntax, not guessed flags. For CodeGraph 0.8.0, `status` takes the project path as a positional argument, while `query`, `files`, and `context` use `--path` or `-p`; do not use `--project`.

### 6. GitNexus committed-state index and verify
If GitNexus is available, update or use GitNexus only for committed state. If the target working tree has uncommitted code changes, run CodeGraph for active state and either skip GitNexus refresh or use the existing committed GitNexus index with a clear note.

Before extraction, confirm:
- repo appears in indexed list or status output
- indexed path matches target path or verified runtime mount path
- indexed commit matches intended committed state
- active GitNexus repo is not a stale repo from another project
- at least one graph-backed surface works

### 7. Layered extraction
Extract GitNexus material into `<maps>/gitnexus/` when GitNexus is available and verified. Extract CodeGraph material into `<maps>/codegraph/` when CodeGraph is available and verified.

### 8. Document synthesis
Assemble the extracted material into the required map bundle:
- `<maps>/README.md`
- `<maps>/gitnexus/` outputs when GitNexus ran
- `<maps>/codegraph/` outputs when CodeGraph ran

### 9. Completion verification
Run the final acceptance pass after synthesis and before claiming the run is done.

Use `## Verification before completion` below as the canonical acceptance gate. This workflow step exists to make that final pass mandatory, not to redefine it.

## Tool operator manual

### GitNexus execution order
Choose the GitNexus execution path in this order:
- If MCP works and the active repo matches the requested target, use MCP for analysis.
- For indexing, registry repair, stale index repair, or wrong-repo repair, prefer an existing GitNexus Docker image/container before using a host CLI.
- If no usable GitNexus Docker runtime exists, check for an existing GitNexus CLI and use it for indexing and validation.
- If neither Docker GitNexus nor CLI exists, ask the user whether to install/fetch the CLI or configure Docker.
- If the user declines installation, skip GitNexus and record the skip in `<maps>/README.md`.

### CodeGraph execution order
Choose the CodeGraph execution path in this order:
- Check for an existing `codegraph` CLI.
- If `codegraph` is missing, ask the user whether to install it.
- If the user declines installation, skip CodeGraph and record the skip in `<maps>/README.md`.
- If present, check the installed CLI help before running commands.
- Ensure `.claude/` is excluded before indexing; never accept CodeGraph results that include `.claude/` paths.
- Initialize or index the target repo and write reports under `<maps>/codegraph/`.

For CodeGraph 0.8.0, use these command forms:
- `codegraph index <repo-path>`
- `codegraph status <repo-path> --json`
- `codegraph query "<search>" --path <repo-path> --json`
- `codegraph files --path <repo-path> --json`
- `codegraph context "<task>" --path <repo-path>`

Do not use `--project`; it is not a valid flag for CodeGraph 0.8.0.

### GitNexus repair checklist
Check all of the following before repairing anything:
- target repo exists
- target repo is inside the mounted path set
- GitNexus wrapper or MCP entrypoint exists
- `HOME` is correct for the runtime
- `GITNEXUS_HOME` is correct for the runtime
- required writable adapter mount exists when the wrapper depends on it
- the registry home is actually writable for the runtime user, not just mounted
- repo is or is not already indexed
- repo-local index files such as `.gitnexus/` are writable when the chosen path needs to refresh or register them
- git ownership checks inside the runtime will not block repo inspection
- the active repo returned by `list`/MCP matches the intended mapping target rather than a stale repo from earlier work

Never stop at "the tool starts". Verify all three layers:
1. tool starts
2. repository is indexed
3. at least one query surface returns useful results

### Bare container CLI runtime failure
- Stop retrying the bare container invocation.
- Switch to the wrapper-equivalent runtime model.
- Preserve `--user`, `--security-opt seccomp=unconfined`, `HOME`, `GITNEXUS_HOME`, repo mounts, and writable adapter mounts.
- Re-run availability checks.

### Repository path not visible inside the runtime
- Repair mounts.
- Prefer a stable common parent mount when appropriate.
- Re-check path visibility and indexing.

### Docker runtime can analyze but cannot register or persist
- Distinguish repo-local analysis writes from registry-home writes.
- If `analyze` works but `index` or `list` fails with `registry.json` permission errors, switch to a runtime user and mount layout that can write the chosen `GITNEXUS_HOME`.
- Prefer a dedicated writable home for the mapping run when the default shared home is root-owned or otherwise not writable.
- Re-run `analyze`, then `index`, then `list` in that same writable runtime.

### Container git safety blocks repo inspection
- If the runtime reports dubious ownership, add the target repo to git `safe.directory` inside that runtime before treating the repo as unavailable.
- Re-run the availability checks after the safety fix.

### MCP registered at the wrong scope
- Distinguish local, project, and user scope.
- Move the registration to the scope that matches user intent.
- Re-verify availability.

### Active repo/map points at the wrong project
- Treat this as a hard stop, not a soft warning.
- Compare the user's requested target repo/path against both the runtime-visible mount path and the repo currently selected/returned by GitNexus.
- If they differ, switch repo targeting or repair mounts/runtime home first.
- Re-index or re-register the intended target repo if the active surface is still anchored to the old project.
- Re-run `list` plus at least one query surface and confirm they now point at the intended target before extracting anything.
- Do not continue with grep-only exploration, direct file reads as a substitute for GitNexus, stale memory, or a map from the wrong repo. That hides the setup failure and can produce false architectural or impact conclusions.

### Wrong active repo hard stop
- A healthy GitNexus query surface for a wrong active repo is still unusable for the requested map.
- Repair, switch, re-index, or explicitly report that GitNexus could not be repaired before writing GitNexus-derived map files.

### Repo listed but query quality is broken
- Confirm the selected repo is the intended one.
- Confirm repo and path targeting are explicit enough.
- Re-index if needed.
- Distinguish ranking issues from query-surface failure.
- If natural-language `query` is degraded but graph-backed surfaces still work, continue with `context`, `cypher`, `impact`, or route-specific surfaces instead of stopping the mapping run.
- Record the degraded surface in the final README so the resulting map does not imply stronger query coverage than what was actually verified.

## Deliverable contract
Default output path:
`<parent-of-repo>/<repo-name>-maps/`

If the user specifies an output path, use that as the map root while preserving the internal layout.

Required top-level file:
- `README.md`

GitNexus files, required when GitNexus ran:
- `gitnexus/README.md`
- `gitnexus/01-overview.md`
- `gitnexus/02-architecture.md`
- `gitnexus/03-runtime-flows.md`
- `gitnexus/04-subsystems-and-seams.md`
- `gitnexus/05-files-and-symbols.md`

CodeGraph files, required when CodeGraph ran:
- `codegraph/README.md`
- `codegraph/status.json`
- `codegraph/files.md`
- `codegraph/context.md`
- `codegraph/query.json`

Optional generated index storage:
- `gitnexus/registry/`
- `codegraph/index/`

A completed run must either produce the tool-specific files for a tool or explicitly document that the tool was unavailable or skipped by user choice.

## Top-level README content
`<maps>/README.md` must include:
- target repo path
- target commit or working tree state
- output path
- GitNexus status and refresh policy
- CodeGraph status and refresh policy
- where each tool's outputs live
- any degraded tool surface, skipped phase, or user-declined installation
- whether target repo `CLAUDE.md` was updated, created, already compliant, or declined by user

## Layer definitions
The GitNexus map has one README and five fixed layers under `<maps>/gitnexus/`. Keep them distinct in purpose and level of resolution.

### gitnexus/README.md
Role: execution summary plus navigation for GitNexus-derived committed-code map.

Include:
- which repository was mapped
- mapping goal
- committed state indexed or queried
- most important high-level conclusions
- where to start reading
- which two documents to read first when time is limited

Avoid:
- acting as only a directory listing
- repeating the full content of the five map layers

### gitnexus/01-overview.md
Role: repository bird's-eye view.

Include:
- repo identity
- GitNexus indexing stats
- major directories or subsystems
- reading entry points
- rough complexity guidance

Avoid:
- deep runtime flow detail
- symbol-level inventories

### gitnexus/02-architecture.md
Role: top-level structural ownership.

Include:
- module boundaries
- high-level responsibilities
- ownership model
- major structural relationships
- core skeleton of the system

Avoid:
- per-file walkthroughs
- narrow function detail

### gitnexus/03-runtime-flows.md
Role: how the system behaves when it runs.

Include:
- most important runtime flows
- entry points, transitions, and exits
- normal path first
- key exceptional branches only when relevant

Avoid:
- exhaustive minor flows
- long raw symbol lists

### gitnexus/04-subsystems-and-seams.md
Role: operationally meaningful decomposition.

Include:
- important subsystems
- seams and responsibility handoff points
- structural pivots such as registries, brokers, gateways, reducers, managers, or equivalents
- likely refactor insertion points
- coordination boundaries for future work

Avoid:
- vague architectural prose with no actionable edges
- exhaustive file catalogs

### gitnexus/05-files-and-symbols.md
Role: highest-resolution technical map.

Include:
- key files
- key symbols
- role of each file or symbol
- entry points and caller or callee relevance when known
- links back to key runtime flows and owning abstractions

Avoid:
- treating the layer as borrowing-only analysis
- narrowing the layer to a single downstream use case

## Verification before completion
Before claiming completion, verify:

- target repo path still matches user request
- map root exists
- top-level README exists and names target repo and output path
- target repo `CLAUDE.md` contains project code map rules, or user explicitly declined creation/update
- CodeGraph status/report files exist if CodeGraph phase ran
- GitNexus status/list/context or graph-backed surface works if GitNexus phase ran
- GitNexus active repo matches target before any GitNexus-derived map is written
- skipped tool phases are documented
- no installation happened without user approval

Never claim the map is complete if any tool phase failed without documentation or if a wrong-repo GitNexus surface was used.

## Common failure modes
Treat this as a quality and guardrail section, especially during late-stage review. These are common ways a run can look finished while still failing the skill's standard:
- verifying only that a tool starts, not that indexing and query/report surfaces work
- relying on the shortest container invocation instead of the stable wrapper runtime model
- using GitNexus for uncommitted working tree state without explicit verified support
- skipping CodeGraph during active-development mapping without documenting why
- generating subjective prose instead of structured layered maps
- letting the five GitNexus layers repeat one another
- writing a top-level README that is only a directory listing instead of a usable execution summary
- refreshing only some map files and leaving the final set with mixed fresh and stale conclusions
- using completion language before the canonical verification gate is actually passed
- installing or fetching missing tools without asking the user
