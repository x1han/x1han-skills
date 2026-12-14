# Visual Study Rules

Use these rules whenever this skill records durable Markdown notes or generates reader-facing visual HTML study pages.

## Source Influences

- Diataxis: separate learning needs into tutorial, how-to, explanation, and reference.
- Evergreen/atomic notes: keep concept notes focused, linkable, and revisable.
- Nielsen Norman Group web-reading research: make pages scannable; users scan before they read deeply.
- Mayer multimedia learning principles: remove irrelevant material, signal what matters, keep labels near visuals, and split hard topics into small steps.
- Google/Microsoft/GOV.UK style guidance: use clear headings, short lists, consistent tables, and plain language.
- WCAG 2.2: keep contrast, spacing, focus, and text layout readable.
- Open Design: use explicit design tokens, modular page sections, real content, and artifact-style verification.
- SkillOpt-style skill maintenance: improve rules with bounded edits and validation, not broad rewrites.

## Research-Thinking Learning Frame

Use this frame as the default learning narrative, especially for machine learning, statistics, and computational biology notes:

1. **Why this exists / background**
   - What problem, confusion, or biological/ML need created this concept?
   - What could not be explained or optimized without it?

2. **What it does / result**
   - Definition, rule, formula, algorithm, worked example, or observed result.
   - Include exact notation and a small hand-checkable calculation when relevant.

3. **Why it matters / discussion**
   - Meaning for ML training, biological interpretation, limitations, common mistakes, and the next concept.
   - Keep the tone like a study explanation, not a formal paper.

This frame complements definition-first teaching. Do not turn every section into a paper abstract; use the frame to make motivation, mechanism, and significance explicit.

This frame is an authoring rule. In reader-facing HTML, fold these ideas into the concept explanation instead of exposing a standalone "research frame", "three questions", or other meta-method section.

## Markdown Note Rules

Markdown is the deep record. It can be longer than HTML, but it must be organized.

0. Use stable Markdown formatting.
   - Use one `#` title for the file, then `##` for lessons or major concepts, then `###` for sub-concepts.
   - Keep one blank line before and after headings, lists, formulas, tables, and code blocks.
   - Use fenced code blocks with language tags when code appears.
   - Keep formulas in display form for important equations; follow each important formula with a symbol table.
   - Use tables for symbol definitions, comparisons, and "term -> biological meaning" mappings.
   - Do not put HTML-only layout classes into Markdown notes unless the local vault explicitly wants embedded HTML.
   - Do not nest tables, `$$` display math, or long fenced code blocks inside list items. Obsidian can render these inconsistently. Use a `###` heading and top-level blocks instead.

1. Preserve the local note role.
   - Learning diary notes stay chronological.
   - Overall notes stay conceptual and current.
   - Do not merge separate notes unless the user asks.

1.1. Preserve deep learning content.
   - Keep course context, definitions, formulas, symbol tables, derivations, code, biological meaning, ML meaning, user questions, answers, pitfalls, and useful extensions.
   - Keep the user's confusion as data: if the user asks "what does X mean?", record the question and the corrected mental model.
   - Do not delete advanced material just because HTML will be simpler; move it later or label it as advanced.
   - Do not paste source-output wrappers into the note. If the source says "for Obsidian", "Markdown version", or wraps a duplicate note inside a fenced `markdown` block, remove the wrapper and merge only the useful content into the live note.
   - Treat source headings that describe packaging, not concepts, as disposable. Examples: "for Obsidian", "copy into notes", "Markdown version", "template", "整理版本".

2. Use progressive depth.
   - Start with the shortest possible "what this means".
   - Then add intuition, formulas, worked examples, biological meaning, code, pitfalls, and Q&A.
   - Put advanced details after basic explanations, not before.
   - Prefer the order: background/problem -> definition/result -> formula/symbols -> example -> interpretation/discussion -> pitfalls -> extension.

3. Write concept blocks atomically.
   - One concept block should answer one durable question.
   - Preferred block shape: background, definition, intuition, formula, example, discussion, common confusion, related links.
   - If a concept needs more than one screen of explanation, split it into sub-concepts.

4. Use Diataxis roles inside notes.
   - Tutorial: "follow this path to learn".
   - How-to: "do this task".
   - Explanation: "understand why".
   - Reference: "look up exact terms, symbols, APIs, formulas".
   - Do not mix all four roles in one undifferentiated bullet dump.

5. Make formulas learnable.
   - Every important formula needs a symbol table.
   - Explain units and biological interpretation when available.
   - Include at least one numeric example for formulas that drive training, probability, or statistics.

6. Capture user questions as first-class learning material.
   - Record the exact question if it reveals confusion.
   - Answer with the simplest correct explanation first.
   - Add "why this matters for ML/biology" when relevant.

7. Avoid shallow note smells.
   - No transcript dumps without structure.
   - No orphan definitions that are never connected to examples.
   - No vague "important" labels without saying important for what.
   - No decorative diagrams in Markdown unless they clarify a relation.
   - No "copy this into Obsidian" sections inside an Obsidian note.

## Skill Boundary Rules

Use these rules when a note workflow causes edits to this skill.

- The skill may contain reusable instructions, generic scripts, generic templates, and validation rules.
- The skill must not contain a user's lesson text, course-specific HTML sections, generated page content, or domain examples copied from a current note.
- A script copied from this skill into a vault can be customized for that vault. That customized script is now a project artifact; do not copy it back into the skill unless all lesson-specific content has been removed.
- If a mistake happens in one lesson, encode only the reusable prevention rule in the skill. Keep the lesson correction in the vault.
- Before committing skill changes, inspect the diff and search for current lesson markers such as lesson numbers, exact course titles, worked-example constants, and generated section titles.

## HTML Study Page Rules

HTML is the visual learning surface. It should be simpler than Markdown and easier to read in Obsidian.

0. Convert by retention, not by blind summarization.
   - Preserve for each core concept: background/problem, basic definition, key formula/rule, symbol explanation, one hand-checkable example, one ML or biology example, one visual aid, one common mistake or quick check, and one next-step meaning.
   - Compress first: long derivations, repeated Q&A, excessive code, duplicate examples, expert-only side paths, motivational rhetoric, and transcript-like wording.
   - Do not compress away foundational definitions, notation, examples, or "why this matters" discussion.
   - Put common mistakes and confusing concept pairs inside the concept section they clarify; do not create a detached final confusion section unless explicitly requested.
   - Do not show authoring scaffolds, generator notes, prompt logic, or note-construction rules in HTML.

1. First screen must teach immediately.
   - No landing page, template explanation, or visible "template/title" scaffolding.
   - Show lesson title, one-sentence purpose, and the first learning card or diagram.

2. One page, one guided path.
   - Prefer 4-7 sections.
   - Each section should answer one question.
   - Put the key takeaway before detail.

2.1. Include the required learning components.
   - Core question: what confusion this section resolves.
   - Why this exists: one short background sentence before the formula.
   - Basic definition before any formula-heavy explanation.
   - One-sentence answer: the shortest correct explanation.
   - Formula or rule when the concept has one.
   - Symbol table for every important formula.
   - Visual explanation for abstract math, flow, or probability concepts.
   - Biology or ML example.
   - Discussion: one sentence connecting the concept to a later lesson, a real ML operation, a biological interpretation, or a limitation.
   - Common mistake or pitfall.
   - Quick check question when the section is central to the lesson.

2.2. Use many visual supports for learner comprehension.
   - A multi-lesson HTML page should usually contain at least one visual aid per lesson or central concept.
   - Mix diagram types: diagrams for mechanisms, tables for definitions/comparisons, formula cards for equations, and charts for distributions or optimization.
   - If a section has no diagram, it should usually have a table, formula card, or quick-check module.
   - Do not treat visuals as decoration; each visual must answer a learner confusion.
   - Do not make the page sparse by deleting definitions. Shorten advanced derivations first.

3. Keep text scannable.
   - Use short headings that describe the concept.
   - Keep paragraphs to 1-3 sentences.
   - Use lists for steps or sets; use tables for comparison.
   - Avoid long centered text blocks.

4. Use visuals only when they teach.
   - Process: flow diagram.
   - Comparison: table.
   - Distribution or curve: plotted SVG/chart with axes.
   - Formula: formula card plus symbol table.
   - Optimization/training: forward pass, loss, backward pass, update diagram.
   - Biology mapping: math term on one side, concrete biological object on the other.
   - Research-thinking visual: use background/problem -> method/result -> discussion/meaning only when the concept itself needs that map; do not add it as a generic page scaffold.

4.1. Use an ASCII-first diagram gate for custom visuals.
   - Before writing SVG, draw the idea in a monospace block.
   - The draft must show the concept relation, not just the intended layout.
   - Review the draft before rendering:
     - Does every arrow mean a real dependency or transformation?
     - Does every number match the formula?
     - Do axes, units, and labels mean what they claim?
     - Could a learner hand-check at least one step?
     - Is any decorative shape pretending to explain something?
   - Only after the draft passes should it become Mermaid, Graphviz, D2, GoAT/asciitosvg, or hand-written SVG.
   - For math/statistics figures, prefer one small numeric example over a vague conceptual picture.

4.2. Choose the rendering backend by concept type.
   - Math/statistics: use hand-written SVG plus MathML or formula/symbol tables. Prioritize exact axes, numbers, and formulas.
   - Computer science: use Mermaid or D2 for flowcharts, architecture, state machines, and data-flow diagrams.
   - Biology mechanisms: use `scientific-schematics` or hand-written labeled SVG for pathways, cellular processes, and molecular mechanisms.
   - Comparison/reference: use HTML tables when they communicate more clearly than a figure.
   - ASCII-to-polished: use GoAT/asciitosvg or hand-written SVG only after the ASCII draft is conceptually correct.
   - Do not use generative image tools for precise math or formulas unless the output is treated as illustrative and checked against text.

5. Follow multimedia-learning rules.
   - Coherence: remove decorative visuals, extra slogans, and off-topic text.
   - Signaling: highlight the variable, arrow, or region the learner must notice.
   - Spatial contiguity: labels must sit next to the visual element they explain.
   - Segmenting: split difficult derivations into small panels or steps.
   - Redundancy control: do not repeat the same paragraph beside the same diagram.

6. Make formulas browser-native and stable.
   - Prefer MathML for formulas when possible.
   - If using styled text formulas, keep them accessible and aligned.
   - Match formulas and notation exactly with the Markdown note.
   - Never simplify a formula in HTML so much that it becomes mathematically wrong.

7. Design for Obsidian HTML Canvas.
   - Use single-file HTML with inline CSS and inline SVG.
   - Avoid external fonts, scripts, CDN assets, and network dependencies.
   - Give every SVG explicit `width`, `height`, `viewBox`, and `preserveAspectRatio`.
   - Prefer `overflow: visible` for SVGs with labels near edges.
   - Avoid negative coordinates unless the viewBox includes them.
   - Avoid nested cards inside cards; use sections and panels.
   - Test for clipping, overlap, tiny text, and hidden labels.

8. Use readable defaults.
   - Base font size should usually be 16-18px.
   - Line height should usually be 1.55-1.75.
   - Content width should usually be 760-980px.
   - Small labels in diagrams should usually be at least 12-13px.
   - Most diagram labels should be 14-18px; reserve 19-20px for a figure title or one central takeaway.
   - Do not scale font size with viewport width.
   - Letter spacing should remain 0 unless there is a specific typographic need.

9. Use restrained visual hierarchy.
   - Dominant content should be text, formulas, diagrams, and tables.
   - Use color to encode meaning, not decoration.
   - Do not rely on color alone; pair it with labels, shapes, or legends.
   - Avoid one-note palettes dominated by one hue family.
   - Treat diagrams as textbook figures, not posters: normal strokes should be 1-2px, emphasized strokes 2.5-3.2px, and only rare primary curves may approach 4px.
   - Arrowheads should be modest and proportional to the line; avoid oversized arrow glyphs or marker heads that dominate labels.
   - SVG text should normally use `font-weight: 400-600`; use `700` only for one or two key labels, and avoid `800`.
   - Operators such as arrows, `×`, `=`, and `÷` should not be larger than the surrounding labels unless the operator is the lesson focus.
   - If a diagram feels heavier than the paragraph explaining it, reduce stroke width, marker size, font weight, or label count before changing colors.

10. Clear-study version means correct, not childish.
    - Keep language plain.
    - Define terms before using them heavily.
    - Use concrete examples from biology or ML.
    - Preserve the real concept instead of replacing it with a misleading analogy.

## Open Design Page Model

Use this model for generated study HTML unless the local project already has a better one.

1. Use explicit design tokens.
   - Define tokens in `:root`: `--bg`, `--surface`, `--surface-2`, `--fg`, `--muted`, `--border`, `--accent`, `--accent-2`, `--success`, `--warning`, `--shadow`, `--font-body`, `--font-display`, `--font-mono`.
   - Resolve real hex values and font stacks before writing page CSS.
   - Do not leave symbolic tokens, lorem ipsum, placeholder labels, or template comments visible in the output.

2. Use a stable learning-page skeleton.
   - `.shell` or `.page`: whole page wrapper.
   - `.container`: constrained reading width.
   - `.topbar` or `.study-nav`: optional lightweight navigation.
   - `.hero`: compact title, learning purpose, and 2-3 high-signal metadata chips.
   - `.section`: one learning question per section.
   - `.module`: a content block such as example, formula, checklist, or pitfall.
   - `.visual-panel`: diagram, chart, flow, or concept map.
   - `.symbol-table` and `.comparison-table`: structured learning support.
   - `.quick-check`: one short review question or answer check.

2.1. Use a study-page visual hierarchy.
   - Hero should be compact but polished: title, short purpose, and small metadata chips.
   - Section cards should have a subtle accent rule or left border, not heavy decoration.
   - Modules should use soft surfaces, 8-10px radius, and clear spacing.
   - Visual panels should feel like diagrams inside the lesson, not separate decorative cards.
   - Keep the first useful learning section visible without excessive hero height.

3. Keep the Open Design "artifact" discipline.
   - The HTML file must be self-contained and inspectable.
   - Use real lesson content only.
   - Every visual has a clear educational job.
   - Every section has enough content to stand alone if linked from navigation.
   - Prefer direct CSS and SVG over framework dependencies.
   - Keep renderer code and visual content separated. A page builder may call `concept_diagram("topic")`, but the SVG/chart definitions and lesson-specific visual content should live in a diagram/content module rather than inside the builder engine.

4. Adapt, do not copy deck templates.
   - Do not use 1920x1080 slide-stage frameworks for normal Obsidian notes.
   - Use long-form responsive pages for study notes.
   - Use deck patterns only when the user explicitly asks for slides.

5. Use restrained visual density.
   - For first-year learners, choose `density=balanced`: enough whitespace to breathe, but not sparse marketing-page emptiness.
   - Avoid oversized hero typography that pushes learning content below the fold.
   - Avoid decorative grids, grain, or editorial effects unless they improve reading.
   - Prefer quiet study surfaces over flashy landing-page composition.

6. Use component-level checks.
   - Hero fits on mobile and desktop.
   - Side navigation does not hide content.
   - Modules do not nest cards inside cards.
   - Visual panels have captions or adjacent labels.
   - Tables remain readable on narrow screens.
   - Buttons or navigation links have clear hover/focus states when present.

## Visual Selection Rules

Choose the visual by the learner's confusion.

| Confusion | Best visual |
| --- | --- |
| "What are the parts?" | Labeled diagram or symbol table |
| "How does it move?" | Step flow |
| "How are these different?" | Comparison table |
| "Why does this formula behave this way?" | Curve or numeric mini-example |
| "Where does the gradient go?" | Forward/backward/update diagram |
| "How does this map to biology?" | Math-to-biology mapping table |
| "What is the basic definition?" | Definition table or term card |
| "What comes next?" | Simple extension card |
| "What should I remember?" | Summary card plus one example |
| "Why are we learning this?" | Background -> result -> discussion map |

## Diagram Draft Template

Use this before creating polished SVG or HTML diagrams:

```text
Concept:
Why this exists:
Formula or rule:
Numeric check:
Meaning / discussion:

ASCII draft:
[draw the relationship here]

Concept review:
- Arrow/dependency correctness:
- Formula and numeric consistency:
- Axis/unit/label correctness:
- Learner readability:
- What to remove before rendering:
```

## Verification Checklist

Before completion, check:

- Markdown has the full lesson record, formulas, examples, and user Q&A.
- HTML is shorter than Markdown and reader-facing.
- Markdown has no source-output wrapper sections such as "for Obsidian", "Markdown version", or fenced duplicate note copies.
- Markdown tables, display math, and fenced code blocks are top-level under headings, not indented under list bullets.
- HTML follows the Open Design page model or documents why the local project needs a different skeleton.
- HTML generation code keeps parsing/layout/output logic separate from diagram and lesson-content modules.
- HTML contains no raw template labels, scaffolding text, or accidental generator notes.
- HTML contains no standalone meta-framework section and no detached final confusion basket unless explicitly requested.
- Formulas in HTML match the Markdown formulas.
- Every diagram has correct content, labels, and direction.
- Every custom diagram has an ASCII/text draft or an explicit reason why a table/formula is enough.
- If the skill was edited, the skill diff contains no courseware, generated note sections, or project-specific lesson content.
- For Chinese paths, generated output names were verified with a directory listing, not trusted from potentially mojibake console text alone.
- SVG and charts have explicit dimensions and no clipped labels.
- Text is readable in both Edge/Chromium and Obsidian HTML Canvas when possible.
- Any failure becomes a small rule or script improvement only after the cause is understood.

## Maintenance Rule

When improving this skill, treat the rules as a trainable artifact:

1. Identify the exact observed failure.
2. Make the smallest add/delete/replace edit that would prevent recurrence.
3. Validate against at least one realistic note-generation case.
4. Reject broad style changes that do not improve the validation case.

## Reference URLs

- https://diataxis.fr/
- https://notes.andymatuschak.org/
- https://www.nngroup.com/articles/f-shaped-pattern-reading-web-content/
- https://developers.google.com/style
- https://learn.microsoft.com/en-us/style-guide/
- https://www.gov.uk/guidance/content-design/what-is-content-design
- https://www.w3.org/TR/WCAG22/
- https://arxiv.org/abs/2605.23904
