# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""v06_frame_placement.py - catches a misplaced panel.

None of this is detectable by the frozen tool's `verify`: it is structural and
style-only and has no notion of panel identity or placement.

Checks, against the EMITTED file:
  0. the affine the ENGINE wrote into the audit equals the affine recomputed
     here from the spec (v02 / v04 / v05 all measure against `audit["affine"]`,
     so this file has to agree with it rather than ignore it);
  1. the output's axes frame equals target_frame_td within 0.01 pt, with the
     bottom spine identified EXPLICITLY (the long horizontal at the largest
     top-down y) rather than by a length tie-break - the gridlines are exactly
     as long as the spine, so a tie-break never compared the spine's own y;
  2. the left spine meets the bottom spine at the corner within 0.01 pt;
  3. the x-tick positions equal the affine images of the source x-ticks
     within 0.01 pt (the expected count is derived from the source, not
     hard-coded);
  4. every page has a zero-origin /MediaBox (and, when present, /CropBox);
  5. every page's /CropBox equals its /MediaBox within 0.01 pt;
  6. the output MediaBox equals the rect DERIVED INDEPENDENTLY from the spec
     (source_cell_td -> affine -> delivered rect -> zero-origin local box),
     where the affine is itself recomputed from the spec;
  7. the output MediaBox equals the rect the audit declares.

Checks 1 and 3 compare a MEASUREMENT taken in the emitted file's own frame
(x LOCAL, y delivered top-down via `out_h`) against a DECLARED expectation, so
the expectation is shifted into that frame rather than the measurement being
shifted out of it.

Usage: uv run scripts/v06_frame_placement.py <out.pdf> <audit.json> <report.json>
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pikepdf
import pymupdf

import r02_classify
import r03_affine
import vcommon
from vcommon import check, finish

TOL = 0.01


def main(argv) -> int:
    out_pdf, audit_path, report_path = argv[1], argv[2], argv[3]
    audit = vcommon.load_audit(audit_path)
    spec = audit["spec"]
    # S4: `aff` is DERIVED FROM THE SPEC, not read from the engine-written
    # `audit["affine"]`, so checks 3 and 4 below no longer share bookkeeping
    # with the engine.  What is kept as a SECOND check further down is
    # `audit["output"]["mediabox"]` (the L5 pattern) - `audit["affine"]` is NOT
    # checked anywhere else in this file, which is why the cross-check
    # immediately below exists.
    aff = r03_affine.compute_affine(spec)
    checks = []

    # P2-2: the engine writes its affine into `audit["affine"]`, and v02 / v04 /
    # v05 all measure geometry against THAT value, so v06 has to agree with it
    # rather than merely ignore it.  This can only newly fail.
    _aff_keys = ("sx", "sy", "tx", "ty")
    _audit_aff = audit.get("affine", None)
    if not isinstance(_audit_aff, dict) or any(k not in _audit_aff
                                               for k in _aff_keys):
        checks.append(check("the affine the engine wrote into the audit equals "
                            "the affine recomputed from the spec", False,
                            f"audit['affine'] is "
                            f"{type(_audit_aff).__name__}, expected a dict "
                            f"carrying {list(_aff_keys)}"))
    else:
        _aerr = max(abs(float(_audit_aff[k]) - float(aff[k]))
                    for k in _aff_keys)
        checks.append(check("the affine the engine wrote into the audit equals "
                            "the affine recomputed from the spec",
                            _aerr <= 1e-9,
                            f"audit {[float(_audit_aff[k]) for k in _aff_keys]} "
                            f"vs recomputed {[aff[k] for k in _aff_keys]}; max "
                            f"error {_aerr:.3e} (tolerance 1e-9)"))

    target_delivered = spec["target_frame_td"]
    # P0: the emitted page is a LOCAL zero-origin window.  `axis_segments` uses
    # the file's own `out_h` as the y-flip constant, so the measured y is
    # already a delivered-page top-down y while the measured x is LOCAL.  The
    # DECLARED expectations are therefore shifted by `-origin_x`, never the
    # measurement.
    frame = vcommon.output_frame(audit)
    origin_x, out_h = frame["origin_x"], frame["out_h"]
    target = [target_delivered[0] - origin_x, target_delivered[1],
              target_delivered[2] - origin_x, target_delivered[3]]

    pdf = pikepdf.open(out_pdf)
    try:
        boxes = []
        for pg_obj in pdf.pages:
            o = pg_obj.obj
            m = [float(v) for v in o["/MediaBox"]]
            c = o.get("/CropBox", None)
            boxes.append((m, None if c is None else [float(v) for v in c]))
    finally:
        pdf.close()
    # S4: `mb` now comes from the SAME per-page loop instead of a separate
    # page-0-only read, so the box the geometry is measured against cannot
    # diverge from the boxes the zero-origin check inspects.
    mb = boxes[0][0]

    doc = pymupdf.open(out_pdf)
    pg = doc[0]
    drawings = pg.get_drawings()

    horiz, vert = vcommon.axis_segments(drawings, mb, out_h)

    # ---- 1. frame ---------------------------------------------------------
    fr = vcommon.axes_frame(horiz, vert)
    if fr is None:
        checks.append(check("output axes frame equals target_frame_td", False,
                            f"horiz segments={len(horiz)} vert segments={len(vert)}"))
        return finish(report_path, checks, {"output_pdf": out_pdf})

    # M2: the bottom spine is identified EXPLICITLY (the long horizontal at the
    # largest top-down y), not by a max(length) tie-break.  The two gridlines
    # are exactly as long as the spine, so the tie-break never compared the
    # spine's own y and a shifted bottom spine went completely undetected.
    bottom, left = fr["bottom_spine"], fr["left_spine"]
    frame_found = fr["frame_td"]
    err = max(abs(frame_found[0] - target[0]), abs(frame_found[1] - target[1]),
              abs(frame_found[2] - target[2]), abs(frame_found[3] - target[3]))
    checks.append(check("output axes frame equals target_frame_td within 0.01 pt",
                        err <= TOL,
                        f"found {tuple(round(v, 4) for v in frame_found)} vs target "
                        f"{tuple(round(v, 4) for v in target)} (declared "
                        f"{tuple(target_delivered)} shifted by -origin_x "
                        f"{origin_x:.6f}); max error {err:.6f} pt "
                        f"(bottom spine y={bottom['y']:.6f}, left spine "
                        f"x={left['x']:.6f}; {fr['n_long_horiz']} long horizontals, "
                        f"{fr['n_long_vert']} long verticals)"))

    # the left spine must actually meet the bottom spine at the corner
    corner_err = abs(left["y1"] - bottom["y"])
    checks.append(check("the left spine meets the bottom spine at the corner "
                        "within 0.01 pt", corner_err <= TOL,
                        f"left spine bottom y={left['y1']:.6f} vs bottom spine "
                        f"y={bottom['y']:.6f}; error {corner_err:.6f} pt"))

    # ---- 2. x-tick positions ---------------------------------------------
    src = vcommon.parse(spec["source_pdf"], spec["source_page"])
    cls = r02_classify.classify(src, spec)
    sframe = spec["source_frame_td"]
    gtol = float(spec["geom_tolerance_pt"])
    src_xt = []
    for p in cls["cell_prims"]:
        if getattr(p, "role", None) != "L2_TICK":
            continue
        pts = p.pts_td(src.page_h)
        if len(pts) != 2:
            continue
        if abs(pts[0][1] - sframe[3]) <= gtol or abs(pts[1][1] - sframe[3]) <= gtol:
            src_xt.append(0.5 * (pts[0][0] + pts[1][0]))
    src_xt = sorted(set(round(x, 6) for x in src_xt))
    expected = [aff["sx"] * x + aff["tx"] - origin_x for x in src_xt]

    out_xt = []
    for s in vert:
        if s["len"] <= float(spec["tick_max_len_pt"]) + 1e-6 \
                and abs(s["y0"] - bottom["y"]) <= 0.5:
            out_xt.append(round(s["x"], 4))
    out_xt = sorted(set(out_xt))

    ok = len(out_xt) == len(expected)
    detail = f"source x-ticks {src_xt} -> expected {tuple(round(v, 4) for v in expected)}; " \
             f"found {tuple(out_xt)}"
    if ok:
        e2 = max(abs(a - b) for a, b in zip(out_xt, expected))
        ok = e2 <= TOL
        detail += f"; max error {e2:.6f} pt"
    checks.append(check(f"the {len(expected)} x-tick positions equal the affine images "
                        f"of the source x-ticks within 0.01 pt", ok, detail))

    # ---- 3. zero-origin boxes --------------------------------------------
    bad_boxes = []
    n_cropbox = 0
    for i, (m, c) in enumerate(boxes):
        if abs(m[0]) > TOL or abs(m[1]) > TOL:
            bad_boxes.append(f"page {i}: /MediaBox origin ({m[0]}, {m[1]})")
        if c is not None:
            n_cropbox += 1
            if abs(c[0]) > TOL or abs(c[1]) > TOL:
                bad_boxes.append(f"page {i}: /CropBox origin ({c[0]}, {c[1]})")
    checks.append(check("every page has a zero-origin /MediaBox and /CropBox",
                        not bad_boxes,
                        bad_boxes[:3] or
                        f"{len(boxes)} page(s); /MediaBox origin (0, 0) on every "
                        f"page and /CropBox present and zero-origin on "
                        f"{n_cropbox} of them (tolerance {TOL} pt)"))

    # S4: `r07_emit` always writes /CropBox == /MediaBox, so this equality is
    # satisfiable - but nothing MEASURED it before, so a file could carry a
    # CropBox that clipped the panel and every other check would still pass.
    bad_crop = []
    n_crop_pairs = 0
    for i, (m, c) in enumerate(boxes):
        if c is None:
            bad_crop.append(f"page {i}: no /CropBox")
            continue
        n_crop_pairs += 1
        cerr = max(abs(a - b) for a, b in zip(m, c))
        if cerr > TOL:
            bad_crop.append(f"page {i}: /CropBox {c} != /MediaBox {m} "
                            f"(max error {cerr:.6f} pt)")
    checks.append(check("every page's /CropBox equals its /MediaBox within "
                        "0.01 pt", not bad_crop,
                        bad_crop[:3] or
                        f"{n_crop_pairs} page(s); /CropBox == /MediaBox on every "
                        f"page, measured from the file (tolerance {TOL} pt)"))

    # ---- 4. MediaBox, derived INDEPENDENTLY from the spec ------------------
    # L5: the expectation used to be `audit["output"]["mediabox"]`, a value the
    # ENGINE ITSELF wrote, so the check could never fail.  The expected box is
    # now derived through a different path - source_cell_td -> the affine ->
    # the delivered rect -> the zero-origin local box - and the audit value is
    # kept as a SECOND check.
    page_w, page_h = spec["delivered_page_size_pt"]
    if spec.get("out_page") == "delivered":
        derived = [0.0, 0.0, float(page_w), float(page_h)]
        derived_why = "out_page='delivered': the box is the delivered page"
    else:
        cx0, cy0, cx1, cy1 = spec["source_cell_td"]
        ax0 = aff["sx"] * cx0 + aff["tx"]
        ay0 = aff["sy"] * cy0 + aff["ty"]
        ax1 = aff["sx"] * cx1 + aff["tx"]
        ay1 = aff["sy"] * cy1 + aff["ty"]
        drect = [min(ax0, ax1), min(ay0, ay1), max(ax0, ax1), max(ay0, ay1)]
        derived = [0.0, 0.0, drect[2] - drect[0], drect[3] - drect[1]]
        derived_why = (f"source_cell_td -> affine -> delivered rect "
                       f"{[round(v, 6) for v in drect]} -> zero-origin local box")
    derr = max(abs(a - b) for a, b in zip(mb, derived))
    checks.append(check("output MediaBox equals the rect derived independently "
                        "from the spec",
                        derr <= 1e-6,
                        f"MediaBox {mb} vs derived {derived}; max error "
                        f"{derr:.3e} pt ({derived_why})"))

    # ---- 5. MediaBox vs the audit's declared rect (second check) -----------
    declared = audit["output"]["mediabox"]
    merr = max(abs(a - b) for a, b in zip(mb, declared))
    checks.append(check("output MediaBox equals the declared output rect (audit)",
                        merr <= 1e-6,
                        f"MediaBox {mb} vs declared {declared}; max error "
                        f"{merr:.3e} pt"))

    return finish(report_path, checks, {
        "output_pdf": out_pdf,
        "frame_found_td": [round(v, 6) for v in frame_found],
        "target_frame_td": list(target),
        "bottom_spine_y_td": round(bottom["y"], 6),
        "left_spine_x_td": round(left["x"], 6),
        "x_ticks_found_td": out_xt,
        "x_ticks_expected_td": [round(v, 6) for v in expected],
        "mediabox": mb,
    })


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
