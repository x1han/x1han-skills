# project-code-mapper

Reusable Claude Code skill for producing saved project code maps with GitNexus and CodeGraph.

## What this skill is for

Use this skill when the goal is to generate a reusable code map for onboarding, refactors, architecture review, debugging, impact analysis, or substantial implementation work. It is not meant for quick symbol lookup or an informal question that does not need saved map files.

## Tool roles

- GitNexus is the committed-code graph. Update it after commits and use it for relationship/process/symbol map extraction.
- CodeGraph is the active-development graph. Update it during implementation when current working tree context matters.
- CodeGraph must not scan `.claude/` directories. If results include `.claude/` paths, repair the exclusion and force re-index before using them.
- Check installed CodeGraph help before running commands. For CodeGraph 0.8.0, use `status <path>` and `query`/`files`/`context --path <path>`; do not use `--project`.

## Output shape

Default output lives beside the target repo:

```text
repoA/
repoA-maps/
  README.md
  gitnexus/
  codegraph/
```

A user-provided output path replaces `repoA-maps/` but keeps the same internal layout.

## Project instructions

When invoked, this skill ensures the target repo `CLAUDE.md` contains project code map rules. If no `CLAUDE.md` exists, it asks before creating one.

## Installation policy

The skill does not install missing tools without user approval. If GitNexus or CodeGraph is missing, it asks whether to install or skip that tool.

## Where the full contract lives

- `SKILL.md` is the executable Claude Code skill contract.
- `CLAUDE.md` mirrors the operator contract for local maintenance.
- `docs/specs/` contains approved designs.
- `docs/plans/` contains implementation plans.
