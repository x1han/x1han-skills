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

### 3. Repair path
If the preferred path is unavailable, repair the setup before moving on.

### 4. Index and verify
Index or analyze the target repository, then confirm:
- repo appears in indexed list
- indexed path matches target path
- repo identity or commit looks correct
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

## Layer definitions
The map has one README and five fixed layers. Keep them distinct in purpose and level of resolution.

### README.md
Role: execution summary plus navigation.

Include:
- which repository was mapped
- the mapping goal
- the most important high-level conclusions
- where to start reading
- which two documents to read first when time is limited

Avoid:
- acting as only a directory listing
- repeating the full content of the five map layers

### 01-overview.md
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

### 02-architecture.md
Role: top-level structural ownership.

Include:
- module boundaries
- high-level responsibilities
- ownership model
- major structural relationships
- the core skeleton of the system

Avoid:
- per-file walkthroughs
- narrow function detail

### 03-runtime-flows.md
Role: how the system behaves when it runs.

Include:
- the most important runtime flows
- entry points, transitions, and exits
- the normal path first
- key exceptional branches only when relevant

Avoid:
- exhaustive minor flows
- long raw symbol lists

### 04-subsystems-and-seams.md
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

### 05-files-and-symbols.md
Role: highest-resolution technical map.

Include:
- key files
- key symbols
- the role of each file or symbol
- entry points and caller or callee relevance when known
- links back to the key runtime flows and owning abstractions

Avoid:
- treating the layer as borrowing-only analysis
- narrowing the layer to a single downstream use case

## Verification before completion
This is the canonical final acceptance gate for the entire mapping run. Do not claim completion until every item below is true, even if earlier workflow steps appeared to pass.

- GitNexus execution path is verified
- target repository is indexed or confirmed queryable
- output folder exists
- all six required files exist
- README provides a real navigation summary
- the five layers are distinct in purpose and resolution
- updated maps do not mix fresh and stale content in a confusing way

## Common failure modes
Treat this as a quality and guardrail section, especially during late-stage review. These are common ways a run can look finished while still failing the skill's standard:
- verifying only that the tool starts, not that indexing and query work
- relying on the shortest container invocation instead of the stable wrapper runtime model
- generating subjective prose instead of structured layered maps
- letting the five layers repeat one another
- turning `05-files-and-symbols.md` into a repository-borrowing opinion piece
- writing a README that is only a directory listing instead of a usable executive summary
- refreshing only some map files and leaving the final set with mixed fresh and stale conclusions
- using completion language before the canonical verification gate is actually passed
