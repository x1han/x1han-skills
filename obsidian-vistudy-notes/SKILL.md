---
name: obsidian-vistudy-notes
description: Use when maintaining Obsidian study notes that need durable Markdown records plus clear visual HTML study pages with formulas, diagrams, tables, or learning-oriented concept views.
---

# Obsidian ViStudy Notes

## Purpose

Use this skill for a two-layer Obsidian learning workflow:

- **Markdown** is the durable study record: complete lesson notes, Q&A, formulas, examples, and long-term conceptual structure.
- **HTML** is the visual study surface: shorter, easier, and designed for reading in Obsidian with diagrams, formulas, tables, and focused explanations.

Use a research-thinking learning skeleton by default: **why this exists** (background/problem), **what it does** (definition/method/result/example), and **why it matters** (discussion, limits, ML/biology meaning, next step). Keep the skeleton learner-friendly rather than paper-like.

This skeleton is for composing notes, not visible scaffolding for HTML readers. Do not create standalone HTML sections titled "research questions", "why/what/meaning", "three questions", or similar meta-framework labels unless the user explicitly asks for a study-method page.

The default output is paired `.md` and `.html` files that remain useful inside the user's vault.

## Required Obsidian Plugin

This workflow assumes the vault has the **HTML Canvas** plugin installed and enabled.

- Plugin id: `html-canvas`
- Recommended mode: `NativeFileMode`
- Reason: generated HTML often relies on browser-native CSS, SVG, MathML, anchors, and responsive layout. HTML Canvas renders local HTML through an iframe browser path so visual study pages behave closer to Edge/Chromium.

Before treating HTML rendering bugs as note bugs, check whether the plugin is installed, enabled, and using Native File Mode.

## Mode Selection

Choose the mode first, then read only the files needed for that mode.

| User intent | Read | Output | Verify |
| --- | --- | --- | --- |
| Record a lesson or Q&A | Local `README.md`/`AGENTS.md`, target notes, `references/visual-study-rules.md` | Updated durable Markdown note | Note role preserved; formulas, examples, and user questions captured |
| Generate visual study HTML | Target Markdown notes, `references/visual-study-rules.md`, optional `scripts/build_beginner_html.py` | Same-stem `.html` study page | HTML is shorter than Markdown, uses required learning components, and has no clipped visuals |
| Fix Obsidian HTML rendering | HTML file, plugin mode, `references/visual-study-rules.md` | Minimal HTML/CSS/SVG fix | Compare browser behavior vs. HTML Canvas behavior before changing content |
| Optimize this skill | `SKILL.md`, `references/darwin-evaluation.md`, touched references/scripts | Bounded skill/rule/script edit | Dry-run at least one Darwin test prompt and state which behavior improved |

## Core Workflow

1. **Read local rules first**
   - Check folder `README.md`, `AGENTS.md`, and existing note structure.
   - Read `references/visual-study-rules.md` before recording Markdown or generating HTML.
   - When editing this skill itself, read `references/darwin-evaluation.md` and use its test prompts.
   - Preserve project-specific roles such as learning diary vs. overall note.

1.5. **Keep artifact boundaries clean**
   - This skill stores reusable workflow, rules, templates, and generic helper scripts only.
   - Course-specific lesson content, user notes, generated visuals, and topic examples belong in the user's vault or project folder, not inside this skill.
   - If you copy a bundled script into a note folder and customize it for a specific course, do not sync that customized copy back into `scripts/` unless you first strip the course content and make the change generic.
   - Before editing this skill, decide whether the change is a reusable rule or a one-project artifact. If it is only needed for the current lesson, keep it outside the skill.

2. **Record Markdown deeply**
   - Put new lessons, user questions, answers, formulas, and examples into the correct Markdown note.
   - Keep diary notes chronological when local rules say so.
   - Keep overall notes conceptual and current; reorganize only when the user asks.
   - Preserve depth: course context, core definitions, formulas, symbol tables, derivations, code examples, biology/ML interpretation, user Q&A, common confusions, and useful extensions.
   - Organize concept blocks with the research-thinking skeleton: background -> method/result -> discussion.
   - Strip source-output wrappers such as "for Obsidian", "Markdown version", fenced `markdown` note copies, template headings, and other meta labels when the target file is already an Obsidian Markdown note. Merge useful content into the real section structure instead.
   - Do not preserve source section titles that describe the delivery format rather than the concept. Rename them to concept-bearing headings such as "核心公式", "易混点", or "必须记住的结论" only when those headings belong in the note.
   - For Obsidian rendering stability, keep tables, display math blocks, and fenced code blocks at top-level indentation under real headings. Do not nest them under list bullets such as `- 符号表：`; convert those bullets into `###` headings first.
   - End short metadata list items such as `- 日期：...` with a blank line before the next heading. Do not let `### 本节主线` or other headings attach to the preceding list item.
   - Do not put formulas inside fenced `text` blocks when the user expects math rendering. Use top-level `$$...$$` for display math, and reserve fenced `text` blocks for ASCII diagrams, literal code-like structures, or non-rendered flow sketches.
   - Keep mathematical symbol names consistent between formulas, prose, tables, and diagrams. If the formula uses $\theta$ or $\eta$, prose should use inline math such as `$\theta$` and `$\eta$`, not code-style names like `theta` or `eta`, unless referring to an actual code variable.

3. **Design HTML for learning**
   - HTML should not duplicate all Markdown.
   - Prefer fewer concepts, clearer wording, and one visual path through the material.
   - Make HTML a clear teaching page, not only a review card: include basic definitions, multiple diagrams/tables, and a simple extension for each major concept.
   - Preserve the learning minimum for each core concept: why it is needed, definition, key formula or rule, symbol explanation, one hand-checkable example, one ML/biology example, visual support, common mistake, and one next-step connection.
   - Compress long derivations, repeated Q&A, excessive code, duplicate examples, advanced side paths, and lesson rhetoric before removing definitions or examples.
   - Put common confusions inside the relevant concept section. Do not create a detached final "most confusing concepts" basket unless the user explicitly asks for a review appendix.
   - Keep HTML reader-facing: no generator notes, template labels, writing-method explanations, or meta scaffold sections.
   - Use visual support for hard points: diagrams, tables, lists, formula blocks, MathML, SVG, or CSS charts.
   - For any new conceptual diagram, draft it first as ASCII/text and review the concept before converting it into SVG or styled HTML.
   - Keep diagram visual weight restrained: textbook-style lines, modest arrowheads, ordinary label sizes, and medium weight text unless one item genuinely needs emphasis.
   - Use the Open Design-inspired page model in `references/visual-study-rules.md`: tokens, sections, modules, visual panels, and verification-first artifacts.

4. **Review diagram drafts before rendering**
   - ASCII/text drafts are the source of truth for concept checking.
   - Check every variable, arrow, formula, numeric example, axis, and label before making the polished visual.
   - Only convert to Mermaid, Graphviz, D2, GoAT/asciitosvg, or hand-written SVG after the draft passes the concept review.
   - If the visual is a math/statistics diagram, include at least one hand-checkable numeric step unless that would make the diagram misleading.

5. **Generate standalone HTML**
   - Prefer single-file HTML with inline CSS and inline diagrams.
   - Use explicit dimensions for SVG (`width`, `height`, `viewBox`, `preserveAspectRatio`) so Obsidian and browsers agree.
   - Use MathML or carefully styled formula blocks for formulas.
   - Avoid external assets unless the vault workflow explicitly supports them.
   - Keep generation logic separate from lesson-specific visual content. The main Markdown-to-HTML script should own parsing, layout assembly, and output writing; diagrams, SVG strings, chart data, and curated lesson cards should live in a separate module or data file.
   - When adding a new lesson visual, update the visual-content module first, then call it from the generator by a stable key such as `concept_diagram("least-squares")`. Do not keep appending new `*_svg()` functions directly into the main generator.

6. **Verify in both places**
   - Check Markdown contains the full learning record.
   - Check HTML contains only the intended reader-facing sections.
   - Open or render the HTML when possible; verify diagrams are not clipped, text does not overflow, and formulas display.
   - If the task edited this skill, dry-run at least one prompt from `references/darwin-evaluation.md` and record the improved behavior.

## Visual Study Patterns

Use visuals when they reduce cognitive load, not for decoration.

- **Definition-first block**: introduce each major concept with a plain definition, then an example, then the visual.
- **Research-thinking block**: explain why the concept is needed, what tool/result it gives, and what it means for ML, biology, limitations, or the next lesson.
- **ASCII-first concept draft**: before a custom diagram becomes SVG/HTML, sketch the relation in monospace text and review it for correctness.
- **Formula explanation**: formula block plus a small table defining each symbol.
- **Process**: left-to-right flow diagram.
- **Comparison**: compact table, not paragraphs.
- **Geometry or distributions**: SVG plot with explicit axes, labels, and stable dimensions.
- **Machine learning training**: forward pass / loss / backward pass / update as a step diagram.
- **Biology examples**: map math terms to concrete biological signals, genes, pixels, cells, or measurements.

## Diagram Backend Selection

ASCII/text concept review is mandatory before using any backend. Then choose the simplest renderer that matches the concept:

| Diagram type | Preferred backend | Use for | Avoid |
| --- | --- | --- | --- |
| Math/statistics | Hand-written SVG + MathML/formula tables | curves, axes, numeric examples, gradients, distributions, MSE/MLE | generative images that may invent labels or distort formulas |
| Computer science | Mermaid or D2 | flowcharts, data flow, architecture, state machines, pipeline steps | hand-drawn SVG when a declarative diagram is clearer |
| Biology mechanisms | `scientific-schematics` or hand-written labeled SVG | pathways, cell processes, molecular mechanisms, model-to-biology mapping | decorative biology art without mechanistic labels |
| Simple comparisons | HTML tables | concept differences, symbol meanings, pitfalls | diagrams where a table is clearer |
| ASCII-to-polished | GoAT/asciitosvg or hand-written SVG | diagrams that already work as ASCII boxes/arrows | converting an unchecked sketch just because it looks plausible |

When in doubt, keep the ASCII sketch plus a table instead of forcing a polished image.

## HTML Content Density

For visual study HTML, "simple" means easier to learn, not sparse. Unless the user asks for a very short summary:

- Each major concept should include:
  - a short "why this exists" background/problem;
  - basic definition;
  - key formula/rule and symbol explanation when relevant;
  - one concrete example;
  - one visual aid such as a diagram, table, chart, formula card, or symbol table;
  - one common mistake or quick check when the concept is central;
  - one simple extension that connects the concept to ML, biology, or the next lesson.
- A multi-lesson study page should use many visual supports. As a rule of thumb, use at least one visual aid per lesson or per central concept, and combine diagrams with tables rather than relying on diagrams alone.
- Do not remove foundational definitions to make the HTML shorter. Compress advanced derivations first.
- Prefer a short "next step / why it matters" extension over long expert-level commentary.

## Bundled Script

A reusable script is included:

```text
scripts/build_beginner_html.py
```

Use it when a Markdown note needs a same-stem visual study HTML page. Copy or update it in the target note folder, adjust `PAGE_CONFIG` and visual triggers when needed, then run it with exactly one input file:

```bash
python3 build_beginner_html.py "1.机器学习基础 - 学习日记.md"
```

The script intentionally writes only the HTML matching the input Markdown. Do not make it regenerate paired diary/overall pages unless the user explicitly asks for batch conversion. If the project needs full CommonMark, global search, multi-page navigation, or many assets, consider a static-site generator instead.

When adapting the script:

- Treat the bundled script as a generic starting point.
- Preserve clear ownership: the generator script should be an engine, not a course-content warehouse. If visuals or curated lesson blocks are growing, move them to `study_diagrams.py`, `study_sections.py`, JSON, or another explicit content module.
- If the script has a fallback Markdown parser, verify it explicitly supports top-level Markdown tables and `$$...$$` display math. A parser that only handles headings, paragraphs, lists, and fenced code will silently break study notes with formulas and symbol tables.
- Put course-specific sections, figures, and examples only in the copied project script or generated vault files.
- Never copy a project-customized script back into this skill while it still contains lesson titles, lesson numbers, domain-specific worked examples, or generated page content from the user's notes.
- If a project fix reveals a reusable rule, update `SKILL.md` or `references/visual-study-rules.md`; if it reveals reusable code, reduce it to a generic function before adding it to `scripts/`.

## Encoding And Path Hygiene

Many vault paths and note titles contain Chinese characters. Avoid silent mojibake.

- Prefer `apply_patch` for manual text edits.
- When reading/writing exact Windows paths, use PowerShell `-LiteralPath` and `-Encoding UTF8`.
- When Python receives paths through a channel that may mangle Chinese characters, avoid hardcoding the Chinese filename; glob from an ASCII parent path, then print and verify the matched filename.
- After running a generator, list the directory and confirm the expected same-stem `.html` exists and no mojibake duplicate file was created.
- If terminal output displays mojibake but file names look correct in `Get-ChildItem`, treat it as console display noise; if a duplicate mojibake file exists, stop and clean up only that generated artifact after confirming the correct file.

## Quality Gates

Before saying the work is done:

- Confirm expected `.md` files were updated.
- Confirm expected `.html` files were generated.
- If this skill was edited, confirm the skill diff contains no user lesson content, generated note content, or project-specific course artifacts.
- Confirm HTML Canvas is the intended Obsidian renderer for these HTML files.
- Check for stale names, old plugin ids, raw template text, duplicate nested visual containers, and clipped SVG.
- Check Markdown for source-output wrappers such as "for Obsidian", "Markdown version", fenced `markdown` note copies, "copy this into Obsidian", and visible template headings.
- Check Markdown renderability: no indented tables, indented `$$` display math, or indented fenced code blocks inside list items when a normal heading would work better.
- Check Markdown heading boundaries: headings should not immediately follow list items such as `- 日期：...` without a blank line.
- Check formula intent: core formulas under formula sections should use `$$...$$`, not fenced `text`, unless the goal is to show literal pseudo-code rather than rendered math.
- Check symbol consistency: avoid mixing `theta` with $\theta$, `eta` with $\eta$, or `sigma` with $\sigma$ in explanatory text for the same mathematical object.
- Check SVG visual weight: no poster-like arrows, no `font-weight: 800`, no routine 5-8px strokes, and no oversized operator glyphs unless deliberately justified.
- Confirm visual study HTML includes the required learning components from `references/visual-study-rules.md`.
- Confirm MD-to-HTML retention: core concepts kept their background, definition, formula/rule, example, visual aid, mistake/check, and ML/biology/next-step meaning.
- Confirm HTML has no standalone meta-framework section and no detached final confusion basket unless explicitly requested.
- If a rendering issue appears in Obsidian but not Edge/Chromium, inspect HTML dimensions and the plugin mode before rewriting the learning content.

## Skill Optimization Pattern

Maintain this skill like an optimized external memory, inspired by Superpowers practice, Darwin Skill, and SkillOpt-style iterative skill refinement:

- **Bounded edits**: change only the smallest skill instructions or script behavior needed for the observed failure.
- **Validation cases**: use `references/darwin-evaluation.md` prompts such as "record a lesson", "generate visual study HTML", "fix clipped SVG", and "update paired diary/overall notes"; a change should improve at least one case without hurting the others.
- **Accept only verified improvements**: after editing the skill or script, run a small local check such as `find`, `python3 build_beginner_html.py`, or a generated HTML inspection.
- **Track failed assumptions**: if an edit was based on a wrong assumption, encode the correction as a concise rule, not a long story.
- **Slow drift**: do not turn one project-specific accident into a global rule unless it is likely to recur across Obsidian visual study workflows.

## Common Mistakes

- Do not put courseware or generated study content into the skill. Skills are reusable process memory, not a vault backup.
- Do not sync a copied project script back into the skill after adding lesson-specific HTML, figures, or examples.
- Do not collapse Markdown into a thin summary; Markdown is the deep reference.
- Do not make HTML a full copy of Markdown; HTML is the learning surface.
- Do not remove the "why this exists" or "why this matters" parts; formulas without motivation and discussion are fragile learning artifacts.
- Do not expose the internal writing framework as a visible HTML chapter.
- Do not collect unrelated confusion notes at the end when they belong inside concept sections.
- Do not paste a "for Obsidian" or fenced `markdown` summary block into an Obsidian note; the note itself is already the final Markdown artifact.
- Do not put tables, display formulas, or long code fences inside list items when writing Obsidian notes; nested blocks often render poorly.
- Do not silently merge separate notes if local rules keep diary and overall notes distinct.
- Do not use vague diagrams; every visual must explain a specific concept.
- Do not polish a diagram before the ASCII/text draft has been checked against the formula or example.
- Do not make diagrams visually louder than the lesson text; reduce line width, arrowhead size, font weight, or label density first.
- Do not rely on SVG `viewBox` alone; add explicit dimensions.
- Do not claim an Obsidian rendering issue is fixed without checking the generated HTML and plugin mode.
