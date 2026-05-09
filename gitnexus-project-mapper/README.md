# gitnexus-project-mapper

Reusable Claude Code skill for producing a saved GitNexus repository map when the user needs durable architecture output instead of a one-off answer.

## What this skill is for
Use this skill when the goal is to generate a reusable repository map for onboarding, refactors, architecture review, debugging, or impact analysis. It is not meant for quick symbol lookup or an informal question that does not need saved map files.

## Where the full contract lives
- `CLAUDE.md` is the executable contract for the skill: required inputs, mandatory workflow, repair expectations, completion gate, and the full per-layer content rules.
- `docs/specs/` contains the approved design specification.
- `docs/plans/` contains the implementation plan and task breakdown.

If you are changing skill behavior or validating compliance, read `CLAUDE.md` first.

## Guaranteed output shape
For every completed run, the skill guarantees a fixed six-file deliverable under the default output path:

`<project>/<repo-name>-map/`

Required files:
- `README.md`
- `01-overview.md`
- `02-architecture.md`
- `03-runtime-flows.md`
- `04-subsystems-and-seams.md`
- `05-files-and-symbols.md`

A run is not complete unless all six files exist and the README correctly guides the reader through the map.

## Compact layer overview
The map always follows the same resolution ladder:
- `README.md` - summary and navigation
- `01-overview.md` - repo-wide orientation
- `02-architecture.md` - top-level structure and ownership
- `03-runtime-flows.md` - important execution paths
- `04-subsystems-and-seams.md` - subsystem boundaries and handoff points
- `05-files-and-symbols.md` - key files and symbols

`CLAUDE.md` contains the full layer-by-layer content and avoidance rules; this README intentionally does not restate the full spec.
