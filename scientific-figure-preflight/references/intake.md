# First delivery with unfamiliar inputs

Count from actual task receipt. Record the first proof, changes, reruns, final review and handoff. Include waiting. Frozen local inputs with an existing renderer measure a revision. An inventory or a prior PDF hash measures neither.

## Inspect sources once

~~~sh
python scripts/first_pass.py source1.pdf source2.pdf -o intake.json
python scripts/first_pass.py --cells selections.json -o scoped.json
~~~

Both commands are read-only for the PDFs. Use a fresh JSON output. The report contains original label text and coordinates, so keep it local. For a ready project use its saved recipe directly. For a newly supplied plate check for native Forms, source annotations, raster layers and external text before moving panels. Use unpack_plate.py for a prior CompPanel sheet. When a PDF consists of Form XObjects containing text, the low-level marker extractor may reject it. Inspect the inventory or use the original panel pages. Never turn an exception into a successful extraction flag.

An optional selections.json is a list of intended regions, typically exported by the existing layout script. The page index starts at zero. PDF coordinates here are top-down points. A user-provided frame is more informative than a cell for alignment. Retain full precision until display.

~~~json
[
  {"id":"A","source_pdf":"raw.pdf","page":0,"source_cell_td":[10,20,210,140],"source_frame_td":[35,34,202,118],"width_pt":180},
  {"id":"B","source_pdf":"raw.pdf","page":0,"source_cell_td":[212,20,412,140],"width_pt":180}
]
~~~

The engine parses each selected page once. It uses the original classifier's tolerance, first text origin, marker anchor and path intersection semantics. Review shared primitives, rotated text, boundary crossings and truncated labels together. Shared borders and page backgrounds may be legitimate. No elements are deleted by this scan. A REVIEW_SOURCE entry signals an unsupported extraction. The independent text inventory is still available. For a shared source confirm ownership before declaring a prune. Match every removed source ID to an unchanged redraw or to a documented exclusion. Never move an axis or remove data to fix a text collision.

## Protect labels before the first export

These optional fields are at the top level of a figure_workflow recipe.

~~~json
{
  "preserve_text":[
    {"panel_id":"A","source_pdf":"source.pdf","page":0,"source_rect_td":[10,20,210,140],"lines":["median +0.12"],"native":true}
  ],
  "label_rows":[
    {"panel_id":"A","labels":["WT-1","WT-2","WT-3"],"aligned_with":["73","78","77"],"min_gap_pt":1.5,"native":true}
  ]
}
~~~

Copy lines from the inventory. Omitting lines selects all nonblank text lines whose centres fall within the source rectangle. Literal matching preserves case, punctuation, Unicode minus and multiplicity, as extracted by PyMuPDF. It checks presence within the intended panel. It cannot establish the scientific meaning, complete text order, visibility or correct sample pairing. Deliberate line rewrapping, ligatures and conversions require review. Only rewrite source wording when authorized.

Set native to true for panel-local labels. This checks them before expensive composition and once more in the final PDF. For late overlays omit native so the final check sees the overlay. Row checks compare horizontal glyph advances at one baseline. Optional aligned_with checks centring against a corresponding row within 0.25 pt. Review the measured positions against actual ticks. In a cramped row change available width, spacing or line layout before reducing type size. The automatic warning for three or more adjacent alphanumeric sample IDs is heuristic. The 1.5 pt default and 0.25 pt alignment tolerance are local design choices. Ordinary prose and rotated text require visual review.

## Overlay and handoff

Use the composer label API where possible. Every imported graphics stream needs its own balanced q and Q. A transform in one Cairo stream may otherwise mirror all following text. For labels compare the declared baseline and orientation with the final glyphs. Review repeated y inversions at the stream boundary. Never apply a global flip based on appearance alone.

The report distinguishes all executed TJ arrays from fragmented text runs. Preserve normal spacing. Only a narrowly supported Cairo numeric row with large separations and explicit simple font widths is split into positioned strings. For other failures, return to the label writer and compare original and final glyph geometry.

Keep the layout manifest in the work directory, including its fingerprint. For PDF-only handoff, verify a copy in a fresh directory with the same mode and strict style. Use this extra test only when the handoff changes available context.

~~~sh
python scripts/fig_preflight.py verify delivery/plate.pdf --layout-mode main --strict-fixed-style --output single.json
~~~

Domain 9 prefers the declared layout. For a standalone plate it can recover nonoverlapping native CompPanel placements with a single letter each and at most one page heading. Complex overlay pages still need explicit ownership. Review any geometry-only inference against visible rows. Compare real font medians and real axis positions. Do not alter a threshold to turn a failure green. Keep raster-only and composite comparisons distinct, with any mask and alignment documented in advance. An unresolved fidelity failure remains unresolved.

Apply the [ten-rule review](review.md) to the proof. Confirm message, caption, scale, units, legend, colour-independent cues and source correspondence at final print size. Diagnose failed cases together and rerun only changed panels and affected sheets.

