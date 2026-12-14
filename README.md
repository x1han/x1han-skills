# x1han-skills

A collection of self-contained agent skills, plus one root router that decides which of them applies.

Each skill lives in its own directory with its own `SKILL.md`, own references and own scripts. Nothing is shared between them at runtime, and none of them imports another. The root `SKILL.md` adds routing on top; it does not replace any of them.

## Layout

```
x1han-skills/
├── SKILL.md                      # router: pick one sub-skill, then hand over
├── <sub-skill>/SKILL.md          # 16 self-contained skills
└── .gitignore
```

`experimental/` exists on some branches as vendored upstream code. It is an artefact, not a set of routable skills.

## Using it

**As one skill (router mode).** Install this repository as a single skill. The agent loads the root `SKILL.md`, which names the sub-skill that fits the request and reads `<root>/<sub-skill>/SKILL.md` before acting. Exactly one sub-skill is applied per request unless a declared chain applies.

**As individual skills.** Copy or link any single sub-skill directory into your agent's skills directory (`~/.codex/skills/`, `~/.claude/skills/`, or your agent's equivalent). Each one stands alone; the router is not required.

Either way, a sub-skill's own rules outrank the router. If they disagree, the sub-skill wins.

## Skills

| Directory | Use it when |
|---|---|
| `clone-develop-patch` | Copy repo A to path B as repo B, develop only in B, export a patch for upstream review |
| `consensus-citation-mapping` | Manuscript citations need claim-level provenance, stable document-level numbering, reusable paper identity, evidence-depth gates |
| `game-architecture-rules` | A game repo spans client, web, backend, shared contracts and gameplay systems, especially when code, docs and target architecture disagree |
| `gpt-image-producer` | A rough image idea needs clarifying questions, a structured brief and a final English prompt |
| `miniproj-arcguide` | Structuring a small project: shipped code vs. workspace material, git ownership, worktrees, path migration, project instructions |
| `obsidian-vistudy-notes` | Obsidian study notes needing durable Markdown records plus visual HTML study pages with formulas, diagrams, tables or concept views |
| `project-code-mapper` | The deliverable is a saved, reusable project code map for onboarding, refactor, architecture review, debugging or impact analysis |
| `refactor` | Editing existing code now: extract functions, rename, break up a god function, tighten types, remove smells |
| `refactor-method-complexity-reduce` | One method's cognitive complexity is over a threshold and needs helper extraction |
| `refactor-plan` | A multi-file refactor needs a plan, a sequence and a scope before any code changes |
| `rep2me` | A status report, weekly recap or "what did I do" — written for three audiences at once, never just one |
| `results-to-introduction-discussion` | A manuscript has Results only and needs Introduction and Discussion derived, with citation state prebuilt |
| `scientific-figure-preflight` | Scientific PDF figures to prepare, rearrange, edit or preflight for print and Illustrator: panel layout, supplemental figures, native text, paired axes, Cairo export, clipping, font repair, QA |
| `senior-architecture-guardrails` | Reviewing or approving a non-trivial change where ownership, boundaries, state flow, control flow or maintainability is at risk |
| `vps-xray-repair` | An Xray-based VPS proxy stack lost node reachability, or Windows and the VPS resolve SS node hostnames differently |
| `wt-worktree-manager` | Many worktrees to audit, clean, remove, or promote as merge candidates |

## Conventions

- A skill directory name matches the `name` field in its frontmatter.
- Each `SKILL.md` is self-sufficient. Reading it is enough to run that skill; nothing requires the router.
- `description` states when to use the skill, not what it contains, so a router or an agent can decide from the frontmatter alone.
- Skills that carry `scripts/` or `agents/` keep them inside their own directory.

## Notes

- There is no repository-wide `LICENSE` file. Skills that declare a licence do so in their own frontmatter.
