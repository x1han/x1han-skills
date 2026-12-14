---
name: scientific-figure-preflight
description: >-
  Prepare, rearrange, edit and preflight scientific PDF figures for print and Adobe Illustrator.
  Use for panel layout, supplemental figures, native text, paired genomic axes, Cairo export,
  clipping and font repair, figure QA, 科研绘图、论文组图、附图排版和可编辑 PDF。
---

# Scientific figure preflight

## Choose the shortest valid route

Work on a copy. Keep editable PDFs, the recipe and source scripts for the next iteration. Run from the skill root or use absolute script paths. Use the current Python 3.11+ environment if ready, otherwise use `uv run` with the script's inline dependencies. Read only the reference needed for the chosen route.

For a new multi-panel job use [first delivery](references/intake.md) to collect actual labels, rotated text and ownership conflicts in one pass. Run `python scripts/first_pass.py source.pdf -o intake.json`. Keep one short source-to-panel map and test the most crowded comparison first. Preserve original scientific strings by default. Use preserve_text and label_rows for critical claims and adjacent sample names. For PDF-only delivery check a standalone copy under the same policy before release.

1. **Previously composed sheet, no recipe**. Run `python scripts/unpack_plate.py old.pdf -o work/parts --mode supp` for a prior CompPanel PDF. A recovered recipe is a starting layout. With `REVIEW_PAGE_LAYER`, inspect the separate page-layer PDF and inventory before moving anything. This layer may hold the actual axis labels, statistics and legend marks. With a flat or unsupported source use `python scripts/figure_workflow.py probe old.pdf -o inventory.json` once to locate native text and axis candidates. Follow the existing reflow or audited crop route in [Advanced operations](references/advanced.md). Never deliver a whole hidden sheet behind a clipping mask.
2. **Source data or plotting scripts**. Start with [Cairo export](references/upstream_plotting.md) and `scripts/pub_style.py`. Set final physical dimensions upstream. Render only changed panels. Do not manufacture data, recover individual points from pixels, or unilaterally change scientific labels, tests, units or ranges.
3. **Single finished page, no rearrangement**. Use `python scripts/fig_preflight.py gate input.pdf -o clean.pdf --strict-fixed-style --output gate.json`. If inspecting only, use `verify`. For an independent paired PNG supply `--png`. A preview made from the PDF cannot independently establish its fidelity.
4. **Ready panel PDFs or existing recipe**. Use the workflow below. Keep the user's panel order and canvas. The starter recipe defaults to portrait A4 with a 180 mm print width. Edit it for other media. Use measured plot frames for comparisons.

## Build once, iterate cheaply

```sh
python scripts/figure_workflow.py init A.pdf B.pdf C.pdf D.pdf --mode supp --heading "Supplementary Figure 8" -o S8.spec.json
python scripts/figure_workflow.py draft S8.spec.json --out-dir work
python scripts/figure_workflow.py publish S8.spec.json --out-dir final
```

Skip init if a recipe exists. Use a saved project recipe before trying to recover an old sheet. For time trials use the [delivery timer](references/recipes.md#delivery-timing) from receipt through final review. Use absolute panel paths or paths relative to the recipe. Pass several recipes and `--jobs 2` for independent plates, increasing to 3–4 only when memory allows. Use one writer per output. For reusing exact trusted local builds add `--reuse`. UNCHANGED is a hash match to the existing files, never a fresh verification. Omit reuse after changing environments, fonts or dependencies. See [Recipes and checks](references/recipes.md).

- Plan once. Either leave all cells unspecified for ordered row planning, or specify every cell in points from the top left. Explicit cells skip the solver. Include either a panel's own letter or an external label. Never duplicate both.
- The draft is a PNG for layout only. Inspect crowded labels, legend symbols, alignment and the intended comparison. Adjust failed panels together. Read the first failure and its coordinates before rerunning. Avoid retrying the identical input. Reuse saved recipes and panel PDFs instead of writing a new plotting program.
- Publish performs uniform placement, staged cleanup, integrity checks and the nine-domain gate once. Read the result and visually inspect the final PDF at print size and enlarged. Report unresolved warnings. If an output was blocked, a previous version may still exist. Check command exit status and the current run's result. Avoid running inspect, sanitize, gate and verify in series on the same file.
- Use [Advanced operations](references/advanced.md) for reflow-aware packing, source-shape restrictions, preservation scopes, legacy pruning, exceptions and profiles. Never bypass a failing check to improve speed. Never present a draft as a release or claim actual Illustrator testing unless performed.

## Scientific review

Before rendering, identify the audience, one comparison, the final medium, and what the caption must explain. Use [the ten-rule review](references/review.md) when deciding how to simplify. Keep a common scale for comparable quantities. Preserve point shapes, line styles, texture, orientation and statistical context. For shared axes explicitly supply tick anchors. Request exact group keys with required_words so WTAP cannot satisfy WT. Equal panel widths alone do not imply aligned coordinates.

At final size use the [style profile](references/style_profile.yaml). Default Arial sizes are 12 pt bold letters, 8 pt bold titles, 8 pt regular axes, 7 pt ticks and legend items, 6 pt compact statistics. Use 0.5 pt axes, 0.25 pt grids, 0.75 or 1 pt data lines and unoutlined bars. Keep real Unicode text for scientific notation. Treat these defaults as project conventions. Journal instructions and the user's brief determine the deliverable.


