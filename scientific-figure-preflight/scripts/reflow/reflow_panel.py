# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""reflow_panel.py - CLI entry point orchestrating r00..r08.

Every overwrite is a fail-closed atomic commit: nothing is written unless every
stage succeeds, and the PDF and its .reflow.json are written with os.replace.

Usage:
  uv run scripts/reflow_panel.py --spec spec.json [--allow-decouple-axes]
      [--accept-stroke-retier] [--merge-superscripts|--no-merge-superscripts]
      [--out-page cell|delivered] [--dry-run] [-o out.pdf] [--audit-json a.json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import r00_spec
import r01_extract
import r02_classify
import r03_affine
import r04_layer1
import r05_layer2
import r06_layer3
import r07_emit
import r08_audit


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="reflow-panel prototype")
    r00_spec.add_cli_arguments(p)
    ns = p.parse_args(argv)
    overrides = {k: v for k, v in vars(ns).items() if k != "spec"}
    for key in ("output_pdf", "audit_json"):
        if overrides.get(key):
            overrides[key] = os.path.abspath(overrides[key])

    try:
        spec = r00_spec.load_spec(ns.spec, overrides)
    except r00_spec.SpecError as e:
        print(f"SPEC ERROR: {e}", file=sys.stderr)
        return 2

    try:
        page = r01_extract.extract_page(spec["source_pdf"], spec["source_page"])
    except r01_extract.ExtractError as e:
        print(f"EXTRACT ERROR: {e}", file=sys.stderr)
        return 2

    try:
        cls = r02_classify.classify(page, spec)
        r02_classify.assert_clean(cls)
    except r02_classify.ClassifyError as e:
        print(f"CLASSIFY ERROR: {e}", file=sys.stderr)
        return 2

    aff = r03_affine.compute_affine(spec)
    print(f"affine: sx={aff['sx']:.8f} sy={aff['sy']:.8f} "
          f"tx={aff['tx']:.5f} ty={aff['ty']:.5f} aniso={aff['anisotropy']:.6f}")

    print()
    print(r08_audit.format_classification(r08_audit.classification_table(cls, page)))

    # Gates.  A refusal is recorded and reported; the read-only audit tables are
    # still printed so a dry run is informative, but NOTHING is ever written.
    gate_error = None
    try:
        gates = r03_affine.run_gates(spec, aff, page, cls["cell_prims"])
    except r03_affine.GateError as e:
        gate_error = str(e)
        gates = {"refused": gate_error, "warnings": [], "aspect_gate": "REFUSED"}
        print(f"\nGATE REFUSED: {gate_error}", file=sys.stderr)
    for w in gates["warnings"]:
        print(f"WARNING: {w}")
    print(f"aspect gate: {gates['aspect_gate']}")

    try:
        stroke_tbl = r04_layer1.stroke_table(cls["cell_prims"], spec, aff)
    except r04_layer1.Layer1Error as e:
        print(f"EMIT ERROR: {e}", file=sys.stderr)
        return 2
    print()
    print("=== stroke re-tier (before/after) ===")
    print(r04_layer1.format_stroke_table(stroke_tbl))
    ack_error = None
    try:
        r04_layer1.require_acknowledgement(stroke_tbl, spec)
    except r04_layer1.Layer1Error as e:
        ack_error = str(e)
        print(f"\nSTROKE ACK REQUIRED: {e}", file=sys.stderr)

    # P0: the emitted page is ZERO-ORIGIN, so the content is re-expressed in
    # the LOCAL frame the box declares.  `rect` carries the frame pair
    # (`out_h`, `origin_x`) every coordinate-emitting stage must thread.
    rect = r07_emit.output_rect(spec, aff)

    try:
        text_plan = r06_layer3.plan_text(page, spec, aff, cls["cell_prims"],
                                         rect["out_h"])
        text_resolved = r06_layer3.resolve_plans(
            text_plan, page, spec, aff, rect["out_h"], rect["origin_x"])
    except r06_layer3.Layer3Error as e:
        print(f"TEXT ERROR: {e}", file=sys.stderr)
        return 2

    for r in text_plan.get("inert_rules", []):
        print(f"WARNING: superscript rule ({r['base_text']!r}, {r['script_text']!r}) "
              f"matches no surviving source text group; the rule is inert")

    tt = r08_audit.text_table(text_plan, text_resolved)
    print()
    print(r08_audit.format_text_table(tt))

    gap = r06_layer3.min_label_gap(text_resolved["records"])
    print()
    print(f"minimum inter-label clear gap = {gap['min_gap_pt']} pt "
          f"({gap['pair']})  threshold = {spec['min_label_gap_pt']}")
    if gap["min_gap_pt"] is not None and gap["min_gap_pt"] < float(spec["min_label_gap_pt"]):
        print(f"LABEL GAP REFUSED: {gap['min_gap_pt']} < {spec['min_label_gap_pt']}",
              file=sys.stderr)
        return 2

    # T11: the tick sets are split by spine.  The crowding report clusters
    # markers by nearest x-tick, so it takes the bottom spine's set, falling
    # back to the top spine's when a panel has no bottom ticks.
    x_ticks_for_crowding = (text_plan["x_ticks_bottom"]
                            or text_plan["x_ticks_top"])
    crowding = r05_layer2.crowding_report(cls["cell_prims"], aff, page.page_h,
                                             spec, x_ticks_for_crowding)
    print()
    print("=== crowding (B4: reported, not hidden) ===")
    print(json.dumps({k: v for k, v in crowding.items() if k != "note"}, indent=1))
    print(crowding["note"])

    if gate_error is not None:
        print("\nREFUSED: a gate fired; nothing was written.", file=sys.stderr)
        return 2
    if ack_error is not None:
        print("\nREFUSED: stroke re-tier not acknowledged; nothing was written.",
              file=sys.stderr)
        return 2
    if spec["dry_run"]:
        print("\nDRY RUN: nothing written.")
        return 0

    try:
        emission = r07_emit.build_emission(page, spec, aff, cls, stroke_tbl,
                                           text_plan, text_resolved,
                                           rect["out_h"], rect["origin_x"])
        resources = r07_emit.write_pdf(spec["output_pdf"], page, spec, emission,
                                       text_resolved, rect)
    except r07_emit.EmitError as e:
        print(f"EMIT ERROR: {e}", file=sys.stderr)
        return 2

    # T14: the markers-only spread artefact is GONE.  Nothing read it, and it
    # always painted `S`, which misrepresented the filled marker forms.
    audit = r08_audit.build_audit(spec, page, cls, aff, gates, stroke_tbl,
                                  text_plan, text_resolved, crowding, emission,
                                  rect, resources, gap)
    r08_audit.write_audit(spec["audit_json"], audit)

    # S6: PLAN 5.9 and 5.4 both REQUIRE these to be reported, not merely
    # recorded.  They are printed after the write so the report describes the
    # file that exists.
    print()
    print(r08_audit.format_contrast_table(audit["effective_contrast"]))
    print()
    print(r08_audit.format_delivered_delta(audit["delivered_delta"]))

    print()
    print(f"wrote {spec['output_pdf']}")
    print(f"wrote {spec['audit_json']}")
    print(f"MediaBox = CropBox = {rect['mediabox']}  "
          f"(delivered-page top-down rect {rect['rect_td']}; local rect "
          f"{rect['rect_td_local']}; out_h={rect['out_h']}, "
          f"origin_x={rect['origin_x']})")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        raise SystemExit(3)
