---
name: gitnexus-project-mapper
description: Use when the goal is to generate and save a reusable repository map for onboarding, refactors, architecture review, debugging, or impact analysis, rather than answering a one-off codebase question.
---

# GitNexus Project Mapper

## Overview
GitNexus Project Mapper is a Claude Code skill for building a saved repository map in a fixed multi-layer format. The job is only done when GitNexus runs, the map files are written, and the result is checked.

## When to use
- Use when the goal is a repository map you can keep and reuse, not a one-off answer.
- Use before refactors, onboarding, architecture review, debugging, or impact analysis.
- Do not use for a quick symbol lookup or an informal question that does not need saved output.

## Required inputs
- `project_path`
- `repo_path`, or a repo name that resolves to a repo path
- optional output path override
- optional mapping goal or focus area

## Mandatory workflow
Follow this order for every mapping run:

1. Input confirmation
2. GitNexus availability check
3. Repair path
4. Index and verify
5. Layered extraction
6. Document synthesis
7. Completion verification

### 1. Input confirmation
Confirm:
- target repository path
- output path only if non-default
- mapping goal only if unclear

If the user already gave a clear mapping goal, do not ask again.

### 2. GitNexus availability check
Distinguish these states:
- tool can start
- repository is indexed
- query surface returns useful results

Do not treat them as interchangeable.

Before trusting any indexed/queryable result, verify that the active repo identity matches the mapping target you were asked to work on.
Check all three of these explicitly:
- desired target repo/path from the user
- repo/path currently mounted and visible to the runtime
- repo/path currently selected or returned by the active GitNexus surface

If any of those differ, stop and switch before mapping. A healthy query surface for the wrong repo is still the wrong repo.

### 3. Repair path
If the preferred path is unavailable, repair the setup before moving on.
If the active GitNexus repo/map points at a different project than the requested target, treat that as a repair issue too: switch repo targeting, fix mounts or runtime home if needed, and re-index/re-verify the intended target before continuing.

### 4. Index and verify
Index or analyze the target repository, then confirm:
- repo appears in indexed list
- indexed path matches target path
- repo identity or commit looks correct
- the repo you are about to query is explicitly the intended target, not a previously mounted/indexed repo from another project
- at least one query surface works after indexing

### 5. Layered extraction
Extract content for each required layer before drafting the final map.

### 6. Document synthesis
Assemble the extracted material into the required map files under the chosen output directory.

### 7. Completion verification
Run the final acceptance pass after synthesis and before claiming the run is done.

Use `## Verification before completion` below as the canonical acceptance gate. This workflow step exists to make that final pass mandatory, not to redefine it.

## GitNexus operator manual
Choose the execution path in this order:
- If MCP works, prefer MCP for analysis and keep GitNexus CLI or GitNexus docker as fallback for repair and verification.
- If MCP fails but GitNexus CLI works, use GitNexus CLI for indexing and validation, and repair MCP only if needed.
- If CLI is unavailable but GitNexus docker works, use the GitNexus docker path for indexing and validation.
- If both fail, enter repair mode.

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

### Repo listed but query quality is broken
- Confirm the selected repo is the intended one.
- Confirm repo and path targeting are explicit enough.
- Re-index if needed.
- Distinguish ranking issues from query-surface failure.
- If natural-language `query` is degraded but graph-backed surfaces still work, continue with `context`, `cypher`, `impact`, or route-specific surfaces instead of stopping the mapping run.
- Record the degraded surface in the final README so the resulting map does not imply stronger query coverage than what was actually verified.

## Deliverable contract
Default output path:
`<project>/<repo-name>-map/`

Required files:
- `README.md`
- `01-overview.md`
- `02-architecture.md`
- `03-runtime-flows.md`
- `04-subsystems-and-seams.md`
- `05-files-and-symbols.md`

These six files are mandatory for every completed run.
