# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""v02_stroke_audit.py - catches off-tier strokes.

Checks, against the EMITTED file:
  1. every effective stroke width reported by PyMuPDF `get_drawings()` is one of
     the declared tiers within `line_width_tolerance_pt` (or > 2.50, exempt);
  2. the marker outline widths are measured from the FILE - the marker paths are
     identified by shape signature against the source Forms, not by re-reading
     the engine's emission log;
  3. the emitted width histogram is exactly the histogram the DECLARED policy
     predicts for the SOURCE widths.  The policy is re-implemented here from the
     spec, so this measures the file against the source rather than against the
     engine's own bookkeeping.  It replaces the old "re-tier was acknowledged"
     check, which could not fail: the acknowledgement is a build-time gate
     enforced by r04_layer1.require_acknowledgement, not a property of the file;
  4. no zero-area B/B*/b/b* path survives (they were normalised to S);
  5. N7: no duplicate degenerate path pairs are emitted;
  6. M3: the output's %PDF header version is >= the version required by the
     ExtGState keys actually present (ca / CA / AIS / BM / SMask are 1.4).

Usage: uv run scripts/v02_stroke_audit.py <out.pdf> <audit.json> <report.json>
"""
from __future__ import annotations

import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pikepdf
import pymupdf

import r02_classify
import vcommon
from vcommon import check, finish

ZERO_AREA_PAINTS = ("B", "B*", "b", "b*")
STROKE_PAINTS = ("S", "s", "B", "B*", "b", "b*")


def _stroke_grey(colour):
    """Device grey of a recorded stroke colour, or None when unknowable.

    Deliberately duplicated from r08_audit so this check can fail even if the
    engine's own reduction is wrong.
    """
    if not colour:
        return None
    op, vals = colour[0], colour[1]
    if op not in ("G", "g", "RG", "rg", "K", "k"):
        return None
    if not vals or not all(isinstance(v, (int, float)) for v in vals):
        return None
    v = [float(x) for x in vals]
    if op in ("G", "g") and len(v) == 1:
        return v[0]
    if op in ("RG", "rg") and len(v) == 3:
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
    if op in ("K", "k") and len(v) == 4:
        r = (1.0 - v[0]) * (1.0 - v[3])
        g = (1.0 - v[1]) * (1.0 - v[3])
        b = (1.0 - v[2]) * (1.0 - v[3])
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    return None


def _stroke_alpha(page, gs_name) -> float:
    if not gs_name:
        return 1.0
    gs = page.extgstates.get(str(gs_name), {})
    try:
        return float(gs.get("/CA", 1.0))
    except (TypeError, ValueError):
        return 1.0


def _contrast(ink, alpha, backdrop):
    blended = ink * alpha + backdrop * (1.0 - alpha)
    return backdrop - blended, 100.0 * (backdrop - blended) / backdrop


def _form_paints(prim):
    """EVERY paint operator of a marker Form (independent of r05's own scan).

    Deliberately re-implemented rather than imported, so this check can fail
    even if the engine's own copy drifts.  It must agree with the ENGINE on
    when a marker is stroked: `r05.marker_emission` sets `stroked` to "ANY
    subpath strokes" and `r07_emit` acts on that, so a Form painted `[S, f]`
    IS emitted with a re-tiered width.  Reading only the LAST paint op here
    would drop such a marker from `predicted` while the file still contains a
    stroked path, and check 3 below would desynchronise.
    """
    return [op for op, _ in getattr(prim, "form_ops", ())
            if op in ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n")]


def _in_range(value, rng) -> bool:
    if value is None:
        return False
    lo, hi = float(rng[0]), float(rng[1])
    return lo <= float(value) <= hi


def _override_match(prim, match: dict) -> bool:
    """Independent re-implementation of the declared override match schema.

    T15: recognized keys are role / subrole / source_width_pt / stroke_grey /
    name / paint.  An unrecognized key matches nothing, exactly as the engine's
    spec validation refuses it.  `source_width_pt` is tested against the DEVICE
    width (the paint-time CTM scale is folded in by the extractor).
    """
    for k, v in match.items():
        if k == "role":
            ok = getattr(prim, "role", None) == v
        elif k == "subrole":
            ok = getattr(prim, "subrole", None) == v
        elif k == "name":
            ok = getattr(prim, "name", None) == v
        elif k == "paint":
            ok = getattr(prim, "paint", None) == v
        elif k == "source_width_pt":
            ok = _in_range(getattr(getattr(prim, "gstate", None), "lw", None), v)
        elif k == "stroke_grey":
            ok = _in_range(_stroke_grey(getattr(getattr(prim, "gstate", None),
                                                "stroke", None)), v)
        else:
            ok = False
        if not ok:
            return False
    return bool(match)


def _normalize_override(ov: dict) -> dict:
    """An entry with `role` and no `match` normalizes to {"match": {"role": ...}}."""
    if isinstance(ov.get("match"), dict):
        return dict(ov["match"])
    if "role" in ov:
        return {"role": ov["role"]}
    return {}


def _policy_width(prim, w_src, spec, aff):
    """Independent re-implementation of the declared stroke policy.

    T15: this MUST be updated identically to `r04_layer1.role_override`, and
    must NOT import it - the verifier has to be able to fail independently of
    the engine.  `tests/test_engine_gates.py::OverrideMirror` feeds the same
    (override, primitive) matrix to both implementations and asserts they
    agree.
    """
    for ov in spec["stroke_role_overrides"]:
        if _override_match(prim, _normalize_override(ov)):
            return float(ov["width_pt"])
    policy = spec["stroke_policy"]
    if policy == "role-tier":
        fam = r02_classify.ROLE_FAMILY.get(getattr(prim, "role", ""))
        if fam == "ticks" and getattr(prim, "subrole", None) == "minor":
            fam = "minor"
        tiers = spec["stroke_role_tiers"]
        if fam is None or fam not in tiers:
            return None
        return float(tiers[fam])
    eff = (w_src * min(abs(aff["sx"]), abs(aff["sy"]))
           if policy == "scale-quantize" else w_src)
    bp = sorted(spec["stroke_breakpoints"], key=lambda b: b[0])
    for upper, tier in bp:
        if eff <= upper:
            return float(tier)
    return float(bp[-1][1])


def main(argv) -> int:
    out_pdf, audit_path, report_path = argv[1], argv[2], argv[3]
    audit = vcommon.load_audit(audit_path)
    spec = audit["spec"]
    tiers = [float(t) for t in spec["stroke_tiers"]]
    tol = float(spec["line_width_tolerance_pt"])
    checks = []

    # ---- 1. effective widths from get_drawings ----------------------------
    doc = pymupdf.open(out_pdf)
    pg = doc[0]
    drawings = pg.get_drawings()
    widths = Counter()
    off_tier = []
    n_none = 0
    for d in drawings:
        w = d.get("width")
        if w is None:
            n_none += 1
            continue
        w = float(w)
        widths[round(w, 4)] += 1
        if w > 2.50:
            continue
        if min(abs(w - t) for t in tiers) > tol:
            off_tier.append({"width": w, "type": d.get("type"),
                             "rect": [round(v, 4) for v in d["rect"]]})
    checks.append(check("every effective stroke width is a declared tier",
                        not off_tier,
                        f"{len(drawings)} drawings, {n_none} with no width; "
                        f"width histogram {dict(sorted(widths.items()))}; "
                        f"off-tier {off_tier[:3]}"))

    # ---- 2. marker outline widths, measured from the file -----------------
    page = vcommon.parse_output(out_pdf, audit)
    src = vcommon.parse(spec["source_pdf"], spec["source_page"])
    cls = r02_classify.classify(src, spec)
    shapes = vcommon.source_form_shapes(src)
    marker_matches = vcommon.emitted_marker_paths(page, shapes)
    # T16: the expected marker count is DERIVED from the source classification
    # rather than hard-coded, so a different panel is measured against its own
    # expectation instead of failing at a figure-specific constant.
    n_markers_expected = sum(1 for p in cls["cell_prims"]
                             if type(p).__name__ == "MarkerPrim")
    mw = Counter()
    bad_mw = []
    for m in marker_matches:
        p = page.paths[m["path_index"]]
        w = p.gstate.lw
        if w is None:
            bad_mw.append(f"{m['form']} path {m['path_index']}: no line width")
            continue
        mw[round(float(w), 4)] += 1
        if min(abs(float(w) - t) for t in tiers) > tol:
            bad_mw.append(f"{m['form']} path {m['path_index']}: lw={w}")
    checks.append(check(f"the {n_markers_expected} marker paths in the file carry "
                        f"declared-tier outline widths",
                        len(marker_matches) == n_markers_expected and not bad_mw,
                        f"n={len(marker_matches)} histogram {dict(sorted(mw.items()))}; "
                        f"off-tier {bad_mw[:3]}"))

    # ---- 3. the emitted widths are what the declared policy predicts ------
    aff = audit["affine"]
    drop_grid = bool(spec.get("drop_gridlines", False))
    predicted = Counter()
    predicted_rows = []
    for prim in cls["cell_prims"]:
        tname = type(prim).__name__
        if tname == "PathPrim" and prim.paint not in STROKE_PAINTS:
            continue
        if tname == "MarkerPrim" and not any(
                op in STROKE_PAINTS for op in _form_paints(prim)):
            # T18: a fill-only marker contributes no width to
            # `get_drawings()`, so it must not inflate `predicted` either.
            # "ANY subpath strokes" is the same rule the emitter applies.
            continue
        if tname not in ("PathPrim", "MarkerPrim"):
            continue
        # a primitive the emitter drops (drop_gridlines) is in neither the
        # file nor the prediction, so it must not inflate `predicted`.
        if drop_grid and getattr(prim, "role", "") == "L1_GRID":
            continue
        w_src = prim.gstate.lw
        if w_src is None:
            continue
        exp = _policy_width(prim, float(w_src), spec, aff)
        if exp is None:
            continue
        predicted[round(exp, 4)] += 1
        predicted_rows.append({"role": getattr(prim, "role", "?"),
                               "source_width_pt": round(float(w_src), 6),
                               "emitted_width_pt": round(exp, 6)})
    measured = Counter()
    for d in drawings:
        w = d.get("width")
        if w is not None:
            measured[round(float(w), 4)] += 1
    checks.append(check("the emitted stroke widths are exactly what the declared "
                        "policy predicts for the source widths",
                        predicted == measured,
                        f"policy={spec['stroke_policy']}; predicted "
                        f"{dict(sorted(predicted.items()))}; measured "
                        f"{dict(sorted(measured.items()))}"))

    st = audit["stroke"]
    rows = st["rows"]
    # T15: rows are keyed on (source width, emitted width) now, so several rows
    # can share a source width; aggregate instead of letting the dict collapse.
    before: dict[str, int] = {}
    for r in rows:
        k = f"{r['source_width_pt']:g}"
        before[k] = before.get(k, 0) + int(r["n"])
    table = {
        "policy": st["policy"],
        "acknowledged": st["acknowledged"],
        "before": before,
        "rows": rows,
        "total_stroked_primitives": st["total_stroked_primitives"],
    }

    # ---- 4. zero-area fill+stroke ----------------------------------------
    za = []
    for p in page.paths:
        if p.paint in ZERO_AREA_PAINTS:
            x0, y0, x1, y1 = p.rect
            if (x1 - x0) <= 1e-9 or (y1 - y0) <= 1e-9:
                za.append({"index": p.idx, "paint": p.paint,
                           "rect": [round(v, 6) for v in p.rect]})
    checks.append(check("no zero-area fill+stroke path survives", not za,
                        f"n = {len(za)} {za[:3]}"))

    # ---- 5. N7: no duplicate degenerate path pairs -----------------------
    seen = {}
    dups = []
    for p in page.paths:
        x0, y0, x1, y1 = p.rect
        if (x1 - x0) > 1e-9 and (y1 - y0) > 1e-9:
            continue
        key = tuple(round(v, 3) for v in p.rect)
        if key in seen:
            dups.append({"a": seen[key], "b": p.idx, "rect": list(key)})
        else:
            seen[key] = p.idx
    checks.append(check("no duplicate degenerate path pairs (N7)", not dups,
                        f"n = {len(dups)} {dups[:3]}"))

    # ---- 6. M3: PDF header version vs the ExtGState keys present -----------
    header = vcommon.pdf_version(out_pdf)
    pdf = pikepdf.open(out_pdf)
    try:
        page_obj = pdf.pages[0].obj
        res = page_obj.get("/Resources", pikepdf.Dictionary())
        gs = res.get("/ExtGState", pikepdf.Dictionary())
        gs_keys = set()
        for name in gs.keys():
            for k in gs[name].keys():
                gs_keys.add(str(k))
        if "/Group" in page_obj:
            gs_keys.add("/Group")
    finally:
        pdf.close()
    need = vcommon.required_version_for_keys(gs_keys)
    hv = tuple(int(x) for x in header.split("."))
    nv = tuple(int(x) for x in need.split("."))
    checks.append(check("the output %PDF header version is >= the version required "
                        "by the ExtGState keys actually present",
                        hv >= nv,
                        f"header %PDF-{header}; ExtGState keys {sorted(gs_keys)} "
                        f"require >= {need}"))

    # ---- 7. S6 / PLAN 5.9: effective contrast, recomputed from the FILE ----
    # The audit reports the effective contrast of every stroked primitive; this
    # re-measures it from the emitted content stream so the report cannot drift
    # from the file.  A hairline gridline at ~4.7 % contrast reads as "deleted"
    # unless it is stated.
    backdrop = float(spec["contrast_backdrop_grey"])
    file_triples = set()
    for p in page.paths:
        if p.paint not in STROKE_PAINTS:
            continue
        ink = _stroke_grey(p.gstate.stroke)
        if ink is None or p.gstate.lw is None:
            continue
        file_triples.add((round(ink, 6), round(_stroke_alpha(page, p.gstate.gs), 6),
                          round(float(p.gstate.lw), 6)))
    audit_tbl = audit.get("effective_contrast", {})
    audit_triples = set()
    for r in audit_tbl.get("rows", []):
        if r["ink_grey"] is None or r["emitted_width_pt"] is None:
            continue
        audit_triples.add((round(float(r["ink_grey"]), 6), round(float(r["alpha"]), 6),
                           round(float(r["emitted_width_pt"]), 6)))
    missing_triples = sorted(audit_triples - file_triples)
    file_min = None
    for ink, alpha, _w in file_triples:
        _c, pct = _contrast(ink, alpha, backdrop)
        file_min = pct if file_min is None else min(file_min, pct)
    rep_min = audit_tbl.get("min_contrast_pct")
    # the audit rounds contrast_pct to 4 decimals, so the file-side value can
    # differ from it by up to half a unit in the last reported digit
    ok_contrast = (not missing_triples and bool(file_triples)
                   and rep_min is not None and file_min is not None
                   and abs(file_min - float(rep_min)) <= 5e-4)
    checks.append(check(
        "the effective contrast recomputed from the emitted file matches the "
        "audit's report (PLAN 5.9)",
        ok_contrast,
        f"backdrop {backdrop:g}; {len(file_triples)} (ink, alpha, width) combination(s) "
        f"in the file, {len(audit_triples)} declared; declared-but-absent "
        f"{missing_triples[:3]}; minimum contrast measured {file_min} % vs reported "
        f"{rep_min} % ({audit_tbl.get('min_contrast_role')})"))

    # ---- 8. S6: the gridline contrast FLOOR is actually met ----
    # Check 7 only proves the audit and the file agree with each other; it never
    # asserts the declared floor, so a gridline below it would pass while
    # reading as deleted.  The constant is deliberately duplicated from
    # r07_emit so this check can fail even if the engine's own copy drifts.
    # T08: the floor is met either by darkening the INK (alpha >= FLOOR, the
    # alpha is never raised and a coloured gridline keeps its hue) or, when
    # 0 < alpha < FLOOR and no ink can reach the floor, by setting the ink to 0
    # AND raising the alpha to FLOOR/backdrop - which costs a coloured
    # gridline's hue and is recorded in the audit's `hue_lost_note`.
    GRID_FLOOR_PCT = 12.0
    grid_rows = [r for r in audit_tbl.get("rows", [])
                 if r.get("role") == "L1_GRID"
                 and r.get("contrast_pct") is not None]
    if grid_rows:
        worst = min(grid_rows, key=lambda r: float(r["contrast_pct"]))
        ok_floor = float(worst["contrast_pct"]) >= GRID_FLOOR_PCT - 5e-4
        floor_detail = (f"{len(grid_rows)} gridline row(s); lowest "
                        f"{worst['contrast_pct']} % (alpha {worst['alpha']}, "
                        f"ink {worst['ink_grey']}) against floor {GRID_FLOOR_PCT} %")
    else:
        ok_floor = True
        floor_detail = "no L1_GRID rows emitted (gridlines dropped or absent)"
    checks.append(check(
        "every emitted gridline meets the declared effective-contrast floor",
        ok_floor, floor_detail))

    return finish(report_path, checks, {
        "output_pdf": out_pdf,
        "stroke_table": table,
        "get_drawings_width_histogram": {f"{k:g}": v for k, v in sorted(widths.items())},
        "predicted_width_histogram": {f"{k:g}": v for k, v in sorted(predicted.items())},
        "pdf_header_version": header,
        "pdf_version_required": need,
        "extgstate_keys": sorted(gs_keys),
        "effective_contrast": {
            "backdrop_grey": backdrop,
            "file_combinations": sorted(file_triples),
            "declared_combinations": sorted(audit_triples),
            "file_min_contrast_pct": file_min,
            "reported_min_contrast_pct": rep_min,
        },
    })


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
