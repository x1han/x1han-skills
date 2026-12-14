# Fast editing recipes

## Inputs

Each source must contain one selected panel page. Add --heading "Supplementary Figure 8" when init should print the page heading. The mode alone sets layout policy. The starter command takes files in reading order. Relative panel paths in the workflow resolve beside the JSON. Keep panel pages at print size. Use `panel_type: diagram` only for genuine schematics. For cropped panels use the advanced engine. A fixed layout specifies x_pt, y_pt, w_pt and h_pt for every cell. An ordered layout omits all four and calls the planner. A fixed recipe can include optional page labels, source anchors and review notes.

```json
{
  "layout_mode": "supp",
  "page_size_pt": [595.27559, 841.88976],
  "margin_pt": 42.519685,
  "panels": [
    {"pdf":"structure.pdf","panel_id":"G","x_pt":42.519685,"y_pt":64,"w_pt":510.23622,"h_pt":164},
    {"pdf":"coverage.pdf","panel_id":"H","x_pt":42.519685,"y_pt":243,"w_pt":510.23622,"h_pt":164}
  ],
  "labels": [{"text":"Supplementary Figure 1","x_pt":42.52,"y_pt":40,"size_pt":12,"bold":true}],
  "shared_x": [{"ids":["G","H"],"ticks":["81.703","81.704","81.705"]}],
  "required_words": ["WT", "KO"],
  "review": {
    "audience":"RNA researchers",
    "message":"Compare the two tracks at the same genomic position",
    "medium":"printed supplement",
    "caption":"Give units and define conditions in the caption",
    "comparison":"Check that both horizontal genomic scales agree",
    "colour":"Match the colour key to both tracks"
  }
}
```

The example assumes corresponding native frames, supplied panel letters and matching page sizes. Change the numbers for your inputs. IDs are identifiers, distinct from visible labels. Optional `label` adds a letter. Check it does not collide with an existing letter. The direct legacy `fig_preflight.py` CLI resolves paths from the current working directory.

## Commands and release status

```sh
python scripts/figure_workflow.py probe source.pdf -o source-inventory.json
python scripts/unpack_plate.py plate.pdf -o parts --mode supp
python scripts/figure_workflow.py draft plate.spec.json --out-dir scratch --dpi 120
python scripts/figure_workflow.py publish A.spec.json B.spec.json --out-dir release --jobs 2
```

Probe reads text and suggests candidate horizontal lines. Unpack accepts only a conservative subset of native CompPanel placements. It extracts each Form and the separate page layer into a fresh working folder. In REVIEW_PAGE_LAYER examine inventory.json and page-layer.pdf. Page labels and marks must travel with the right panels. A recovered recipe assumes regular plot cells. Check its margins, page mode, drawing types and metadata. The previous source and caption remain authoritative.

DRAFT produces only a PNG. Within an interactive Python session, reuse a single `figure_workflow.Preview(dpi=120)` and call `image, changed = preview.draw(layout)` for each changed explicit layout containing absolute paths. The byte-keyed RGB cache is memory-bounded and never used for release.

COMMITTED means the PDF was published through the strict gate. Keep its .layout.json and .result.json for later revisions. Warnings require review. BLOCKED leaves any previous published sheet intact. Exit status is nonzero if a job fails. Batches commit independently. Use a dedicated output folder with unique stems and only one writer. For a trusted workspace only, `publish --reuse` permits UNCHANGED for an intact, warning-free prior receipt and identical input, engine, profile, layout and output fingerprints. This is a local incremental build check, with no fresh verification. Do not use it to trust external receipts or after changing dependencies or system fonts.

## What alignment checks measure

The optional shared_x check is for simple vector horizontal spines. It finds a long baseline and compares its endpoints and the printed centres of at least two unique tick words below it within 0.10 pt. List ticks from left to right. Use more anchors to detect non-linear mismatches. It cannot prove that other values, source coordinates, units or scales correspond. Review irregular axes, panel-local transforms, different bin boundaries and crowded labels directly. required_text checks for literal substrings in the exported document. required_words checks for exact PDF words, including case and punctuation. Both checks are page-wide. They cannot determine whether a symbol matches the right group. Retain a source-specific check for data values and marker counts when available.

The final PDF and layout manifest are staged together with rollback on ordinary write failures. A power loss or a second concurrent writer can interrupt a multi-file operation. Check the recorded PDF digest before relying on a manifest. Never use the preview or an old build receipt as a substitute for independent final review.

## Delivery timing

For a timed comparison use the same brief, inputs, output quality and human review criteria. Use the actual timezone-aware task receipt timestamp if known. Otherwise omit --received-at and label the measurement as starting at the first timer invocation. Choose a fresh job filename for each run.

~~~sh
python scripts/figure_workflow.py start -o trial.json --received-at 2026-12-13T09:00:00+08:00
python scripts/figure_workflow.py finish trial.json S8.spec.json --out-dir final --reviewed
~~~

Run start before investigating the job. Use finish immediately before handoff, only after visual and scientific review of all listed outputs. Pass all recipes from that job. It checks current sources, the strict receipts and their output hashes. Warnings require manual resolution. A missing review note is listed for transparency. A timer does not certify a review or measure the client's download. If the client supplies an actual delivery timestamp, use that for the full elapsed interval. Include waiting and retries. Report first deliveries separately from revisions and unchanged-file retrieval. A COMMITTED receipt alone measures only the build.
