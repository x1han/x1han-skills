---
name: x1han-skills
description: Router for the x1han skill collection. Use when a request involves multi-file refactoring or a refactor plan, architecture boundary review, git worktree cleanup, cloning a repo to patch upstream, small-project structure, game project layering, a reusable project code map, manuscript citations or Introduction/Discussion derivation, scientific PDF figure preflight for print, Obsidian study notes, a multi-audience work report, an image-generation prompt, or Xray VPS node repair — and you must decide which bundled skill applies. Dispatches to one sub-skill and then gets out of the way; never acts as a substitute for it.
type: router
---

# x1han-skills

A dispatcher over a set of self-contained skills kept as subdirectories of this repository. This file decides **which** sub-skill applies. It does not carry workflow content of its own.

## Operating rules

1. **Route first, act second.** Do not start the work until you have named the sub-skill you are using.
2. **One sub-skill per request**, unless a chain in *Allowed chains* applies. Two adjacent-looking skills are usually a trap, not a pair.
3. **The sub-skill is authoritative.** When its rules and this file disagree, the sub-skill wins. This router adds routing, never policy.
4. **Do not read every `SKILL.md`.** Read the routed one, plus a second only when a chain below says so. Reading the collection is not routing.
5. **Do not paste a sub-skill body back verbatim.** Read it to act on it.
6. **No match means no match.** Say that none of the bundled skills fits and continue without one. Forcing a distant skill is worse than no skill.
7. **Sub-skills stay independently installable.** Anything that installs one of these on its own must keep working; this router has no say in how a sub-skill is installed or invoked.

## Path resolution

`<root>` is the directory that contains this `SKILL.md`. A sub-skill lives at:

```
<root>/<sub-skill>/SKILL.md
```

Confirm the file exists before relying on it. If a routed sub-skill is absent, report the gap instead of reconstructing it from memory.

## Routing table

| The request is about | Sub-skill | Note |
|---|---|---|
| Refactoring across several files; "plan it first", "sequence this", "scope this" | `refactor-plan` | Investigates, outputs a plan, waits for confirmation |
| Editing existing code now: extract functions, rename, break up a god function, tighten types, remove smells | `refactor` | Gradual, behaviour-preserving |
| One method whose cognitive complexity is over a threshold | `refactor-method-complexity-reduce` | Single-method scope, helper extraction |
| Reviewing or approving a non-trivial change where ownership, abstraction boundary, state flow, control flow or maintainability is at risk | `senior-architecture-guardrails` | A pre-filter, not a mechanical edit |
| Many worktrees to audit, clean, remove or promote as merge candidates | `wt-worktree-manager` | Worktrunk-oriented |
| Copy repo A to path B as repo B, develop only in B, export a patch for upstream | `clone-develop-patch` | Upstream-review flow |
| Structuring a small project: shipped code vs. workspace material, git ownership, worktrees, path migration, project instructions | `miniproj-arcguide` | Layout and ownership |
| A game repository spanning client, web, backend, shared contracts, gameplay systems, especially when code, docs and target architecture disagree | `game-architecture-rules` | Domain-specific layering |
| Produce and save a reusable project code map for onboarding, refactor, architecture review, debugging or impact analysis | `project-code-mapper` | GitNexus + CodeGraph; the deliverable is the saved map |
| Manuscript citations: claim-level provenance, stable document-level numbering, reusable paper identity, evidence-depth gates | `consensus-citation-mapping` | Needs the consensus tooling |
| A manuscript has Results only and needs Introduction and Discussion derived, with citation state prebuilt | `results-to-introduction-discussion` | Stage-0 for the skill above |
| Scientific PDF figures to prepare, rearrange, edit or preflight for print and Illustrator: panel layout, supplemental figures, native text, paired genomic axes, Cairo export, clipping, font repair, figure QA | `scientific-figure-preflight` | Has scripts and tests; 科研绘图、论文组图、可编辑 PDF |
| Status report, weekly recap, "what did I do", one work summary written for three audiences at once | `rep2me` | Always three reports, never one |
| Obsidian study notes needing durable Markdown records plus visual HTML study pages with formulas, diagrams, tables or learning-oriented concept views | `obsidian-vistudy-notes` | Markdown records plus generated HTML pages |
| A rough image idea that needs clarifying questions, a structured brief and a final English prompt | `gpt-image-producer` | Prompt production, not image generation |
| An Xray-based VPS proxy stack lost node reachability, or Windows and the VPS resolve SS node hostnames differently | `vps-xray-repair` | Has scripts and agents |

## Disambiguating the refactor family

Four sub-skills share the word "refactor". Pick by *what the user is asking you to produce*:

- **A schedule or approval before touching code** → `refactor-plan`
- **Changed code** → `refactor`
- **A single method's complexity brought under a number** → `refactor-method-complexity-reduce`
- **A judgement about boundaries and ownership, not a diff** → `senior-architecture-guardrails`

`refactor` and `senior-architecture-guardrails` overlap in tone but not in output: one edits, the other reviews. If the user wants both, that is a chain, not a merge.

## Allowed chains

Run these in order, one sub-skill at a time, finishing each stage before starting the next:

1. `senior-architecture-guardrails` → `refactor-plan` → `refactor` — set boundaries, sequence the work, execute.
2. `refactor-plan` → `refactor` — plan, confirm, execute.
3. `results-to-introduction-discussion` → `consensus-citation-mapping` — derive sections, then map citations.
4. `miniproj-arcguide` → `wt-worktree-manager` — decide the layout, then manage the worktrees it created.

Any other combination needs a reason you can state in one sentence. "Both seemed relevant" is not one.

## Not skills

- `experimental/` — present on some branches only. Vendored upstream code kept as an artefact, including its own nested skill folders. Those belong to that project, not to this router. If the directory exists, never route into it from here.

## Do not

- Load several sub-skills "to be safe".
- Answer from this table alone when the request is concrete — the table describes when to use a skill, not how to do the work.
- Rewrite a sub-skill's thresholds, file names or command shapes to make your plan convenient.
- Treat a passing router decision as evidence that the work is correct.
