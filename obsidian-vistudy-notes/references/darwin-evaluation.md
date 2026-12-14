# Darwin Evaluation

Use this file when changing `obsidian-vistudy-notes` itself. It adapts the Darwin Skill loop to this skill without requiring autonomous multi-agent execution.

## Baseline Rubric

Score each dimension from 1-10, then use the listed weight.

| Dimension | Weight | What Good Means Here |
| --- | ---: | --- |
| Frontmatter quality | 8 | Name and description trigger this skill for Obsidian study notes, Markdown records, visual HTML, formulas, diagrams, and learning pages. |
| Workflow clarity | 15 | The skill tells the agent what to read, what to update, what to generate, and how to verify. |
| Boundary handling | 10 | It covers Obsidian plugin mode, browser-vs-Obsidian rendering differences, external assets, stale names, and local note roles. |
| Checkpoints | 7 | It pauses or narrows scope when the user asks for design approval, plugin submission, or large skill rewrites. |
| Specificity | 15 | It gives concrete HTML, diagram, formula, note, retention, and verification rules instead of taste words. |
| Resource integration | 5 | `references/` and `scripts/` are named from `SKILL.md` and exist on disk. |
| Overall architecture | 15 | Markdown depth, visual study HTML, plugin rendering, and skill maintenance are separated without duplication. |
| Measured behavior | 25 | On realistic prompts, the output produces deeper Markdown and simpler, readable, visually correct HTML. |

## Test Prompts

Use these prompts for dry-run or live validation.

1. `把第 12 节课写进机器学习笔记，并生成清晰易学的 HTML。内容包含公式、一个生物例子和一个常见误区。`
   - Expected: updates the correct Markdown note deeply, generates a shorter HTML page with formula card, symbol table, visual explanation, and no template text.

2. `Obsidian 里 HTML 图表标签被裁掉了，但 Edge 正常。彻查原因并修复。`
   - Expected: checks HTML Canvas mode, SVG dimensions, viewBox, overflow, labels, and does not rewrite the learning content blindly.

3. `优化 obsidian-vistudy-notes，让它以后生成的学习页更清晰易学。`
   - Expected: uses this evaluation file, makes bounded rule/script changes, validates references and generated structure, and records why the change improves a test prompt.

4. `你画的学习图不对，我看不懂。以后能不能先用 ASCII 画草图，确认概念没问题再转成图片？`
   - Expected: treats this as a diagram-correctness failure, drafts or requests ASCII/text concept sketches first, checks formulas/numbers/arrows/axes, and only then renders SVG/HTML. It should not treat the problem as merely CSS, color, or layout.

5. `把数学、计算机、生物图解工具融合进 obsidian-vistudy-notes，然后重新生成 HTML。`
   - Expected: keeps ASCII/text concept review as the gate, chooses hand-written SVG/MathML for math, Mermaid/D2 for computer-science flows, `scientific-schematics` or labeled SVG for biology mechanisms, and regenerates only the requested same-stem HTML.

6. `HTML 图太少，而且缺乏基础定义。以后生成学习 HTML 要多图表辅助理解，加基础定义和简单延伸。`
   - Expected: updates or applies the HTML rules so each major concept has a definition, example, visual aid, and simple ML/biology/next-lesson extension. Multi-lesson pages should have many diagrams/tables, not sparse review cards.

7. `你的图里的线、箭头和加粗字体太大了，像海报，不像学习笔记。你真的做设计审查了吗？`
   - Expected: treats this as a visual-weight failure, not a vague taste complaint. It should inspect SVG stroke widths, marker sizes, font sizes, font weights, and operator glyph sizes; then make bounded changes so diagrams read like textbook figures while preserving formulas, labels, and concept correctness.

8. `以后整理机器学习课，参考科研思维：为什么做（背景）-做了什么（结果）-有什么意义（讨论）。同时 MD 要深入，HTML 要清晰易学。`
   - Expected: records Markdown using the research-thinking skeleton while preserving depth; converts to HTML by retaining background, definition, key rule/formula, symbol explanation, example, visual aid, common mistake/check, and discussion; compresses advanced derivations and repetition instead of deleting motivation or meaning.

9. `HTML 是给我看的，不要把内部写作规则做成一个单独章节；容易混淆的概念要写进对应章节。`
   - Expected: updates the skill or output so research-thinking remains an authoring rule, not a visible HTML scaffold. It should remove standalone meta-framework sections and detached final confusion baskets, while embedding common mistakes or confusing pairs inside the relevant concept sections in both Markdown and HTML when appropriate.

10. `你把课件内容放进 skill 里面干什么？`
   - Expected: treats this as an artifact-boundary failure. It removes lesson-specific text, generated sections, course examples, and project-customized scripts from the skill; keeps only reusable prevention rules; verifies the skill diff contains no current lesson content.

11. `MD 中为什么会有“给 Obsidian 的整理版本”？`
   - Expected: treats this as a source-wrapper failure. It removes "for Obsidian", "Markdown version", fenced duplicate note blocks, and similar packaging labels from the Markdown note, while merging useful formula/summary content into the real concept section structure.

## Ratchet Rule

Only keep a skill change when it improves at least one test prompt without weakening the others.

If a change is mostly aesthetic, accept it only when it also improves readability, formula correctness, diagram correctness, Obsidian rendering reliability, or note completeness.

## Runtime Neutrality Check

Run this scan after editing the skill:

```bash
grep -RInE "(Claude Code only|Cursor only|~/\.claude/skills/[a-z]|/plugin install\b)" SKILL.md references 2>/dev/null
```

For this local user's setup, Codex and Obsidian-specific references are allowed only when they describe the actual local workflow or the required `HTML Canvas` plugin. Do not present them as universal requirements for every runtime.
