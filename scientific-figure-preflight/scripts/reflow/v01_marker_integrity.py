# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""v01_marker_integrity.py - catches marker distortion (B3 + B5 rewrite).

B5 changed the representation: markers are INLINE page paths, not `Do` of shared
Form XObjects, so the plan's old check ("the cm before Do is a pure
translation") is meaningless.  B3 showed the old BBox-aspect check is worthless
because all six source /BBox values are square.

This version asserts, for every marker the source classification puts in the
cell:
  1. no `Do` operator survives anywhere in the output;
  2. the EMITTED PDF contains exactly that many paths whose shape matches a
     source marker Form (measured from the file by shape signature, not by
     re-reading the engine's emission log);
  3. the emitted point set RELATIVE TO ITS ANCHOR equals the source Form's point
     set exactly (the source Forms are re-read from the source PDF as reference
     data, never as the emitted representation);
  4. the device-space INK bbox (from the path coordinates, not /BBox) has the
     source aspect and the source size;
  5. the graphics state at the marker reproduces the state the SOURCE FORM
     actually paints with - the Form's own `gs` / `w` / colour / `j` / `J` /
     `M` / `d` override the page state inside the marker's scope (T12), so the
     expectation is derived from the Form, not from the outer `Do` state;
  6. a 600 dpi raster of the MAIN OUTPUT is compared against a copy of the same
     page in which every marker path has been redrawn from the SOURCE Form
     geometry at the same anchor, with the same pen.  Everything else in the
     page is byte-identical, so any pixel difference is attributable to the
     marker geometry alone.

Usage: uv run scripts/v01_marker_integrity.py <out.pdf> <audit.json> <report.json>
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np
import pikepdf
import pymupdf

import r02_classify
import r05_layer2
import vcommon
from r07_emit import _ctor_lines, fmt
from vcommon import check, finish

TOL = 1e-6
DPI = 600.0
PX_TOL = 2          # pixels

_CTOR_OPS = ("m", "l", "c", "v", "y", "re", "h")
_PAINT_OPS = ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n")
_STROKE_PAINTS = ("S", "s", "B", "B*", "b", "b*")


def _near(a, b, tol=1e-6):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_near(x, y, tol) for x, y in zip(a, b))
    if isinstance(a, str) or isinstance(b, str):
        return str(a) == str(b)
    try:
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return str(a) == str(b)


def _parse_line(ln):
    parts = ln.split()
    if not parts:
        return None, None
    op = parts[-1]
    nums = []
    for t in parts[:-1]:
        try:
            nums.append(float(t))
        except ValueError:
            return op, None
    return op, nums


def _flatten_ctor(ctor_ops):
    """[[op, operands], ...] -> [(op, [flat numbers]), ...]."""
    out = []
    for op, pts in ctor_ops:
        if op == "h":
            out.append((op, []))
        elif op == "re":
            out.append((op, [float(v) for v in pts[0]]))
        else:
            out.append((op, [float(c) for p in pts for c in p]))
    return out


def _source_ctor_at_anchor(m, anchor_out, scale):
    """The source Form's construction ops, translated to an output anchor."""
    ctor = []
    for op, pts in m.form_ops:
        if op in ("m", "l", "c", "v", "y"):
            ctor.append((op, tuple((anchor_out[0] + scale * px,
                                    anchor_out[1] + scale * py) for (px, py) in pts)))
        elif op == "re":
            x, y, w, h = r05_layer2._re_xywh(pts, f"marker Form {m.name}")
            ctor.append(("re", ((anchor_out[0] + scale * x, anchor_out[1] + scale * y,
                                 scale * w, scale * h),)))
        elif op == "h":
            ctor.append(("h", ()))
    return ctor


def _substitute_marker_paths(out_pdf, tmp_path, entries, src_by_anchor, y_flip,
                             origin_x):
    """Copy of the MAIN OUTPUT with every marker path redrawn from the source.

    The pen (w / j / J / paint / gstate) and every other primitive are left
    byte-identical, so rendering this page against the real output isolates the
    marker GEOMETRY and nothing else.  Returns the number of paths substituted.

    `target_anchor_td` is a DELIVERED-page top-down point while the emitted
    stream is LOCAL, so the substituted reference anchor is
    `(ax - origin_x, y_flip - ay)`.  Without the x term the reference lands
    `origin_x` pt to the right of the real marker and check 6 fails.
    """
    pdf = pikepdf.open(out_pdf)
    try:
        raw = bytes(pdf.pages[0].Contents.read_bytes()).decode("latin1")
    finally:
        pdf.close()
    lines = raw.split("\n")

    targets = []
    for e in entries:
        d = e["detail"]
        key = (round(d["source_anchor_td"][0], 6), round(d["source_anchor_td"][1], 6))
        m = src_by_anchor.get(key)
        if m is None:
            continue
        scale = r05_layer2._assert_translate_only(m)
        ax, ay = d["target_anchor_td"]
        repl = _source_ctor_at_anchor(m, (ax - origin_x, y_flip - ay), scale)
        targets.append((_flatten_ctor(d["emitted_ctor_ops_pdf"]),
                        _ctor_lines(repl)))

    new_lines = []
    cur_idx = []
    cur_ops = []
    n_sub = 0
    for ln in lines:
        op, nums = _parse_line(ln)
        if op in _CTOR_OPS:
            cur_idx.append(len(new_lines))
            cur_ops.append((op, nums))
            new_lines.append(ln)
            continue
        if op in _PAINT_OPS and cur_ops:
            flat = [(o, n) for (o, n) in cur_ops]
            for emitted_flat, repl_lines in targets:
                if len(emitted_flat) != len(flat):
                    continue
                if all(o1 == o2 and n1 is not None and n2 is not None
                       and len(n1) == len(n2)
                       and all(abs(a - b) <= 1e-6 for a, b in zip(n1, n2))
                       for (o1, n1), (o2, n2) in zip(flat, emitted_flat)):
                    if len(repl_lines) != len(cur_idx):
                        break
                    for k, i in enumerate(cur_idx):
                        new_lines[i] = repl_lines[k]
                    n_sub += 1
                    break
            cur_idx, cur_ops = [], []
            new_lines.append(ln)
            continue
        new_lines.append(ln)

    out = pikepdf.open(out_pdf)
    try:
        out.pages[0].Contents = out.make_stream("\n".join(new_lines).encode("latin1"))
        tmp = tmp_path + ".tmp"
        out.save(tmp)
        os.replace(tmp, tmp_path)
    finally:
        out.close()
    return n_sub


def _render_gray(path):
    doc = pymupdf.open(path)
    pg = doc[0]
    zoom = DPI / 72.0
    pix = pg.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    return arr[:, :, 0].copy()


def _dash_matches(out_dash, exp_dash, tol: float = 1e-6) -> bool:
    """Compare a dash, treating "no dash" and "empty dash" as the same thing.

    T07: the emitter writes an explicit `[] 0 d` for a primitive that carries
    no dash, so the emitted file records `([], 0.0)` where the source Form
    records nothing at all.  Both mean "solid", and comparing them literally
    would fail a marker the engine emits correctly.
    """
    def norm(d):
        if not d:
            return ([], 0.0)
        return ([float(v) for v in d[0]], float(d[1]))

    a, b = norm(out_dash), norm(exp_dash)
    if len(a[0]) != len(b[0]):
        return False
    return (all(abs(x - y) <= tol for x, y in zip(a[0], b[0]))
            and abs(a[1] - b[1]) <= tol)


def _expected_marker_state(sm):
    """The state the SOURCE FORM actually paints with (T12).

    Inside the marker's `q ... Q` the Form's own operators win over the page
    state, so the expectation is `form value if the Form sets one, else the
    outer `Do` state`.  Returns (fill, stroke, dash, gs, form_lw_pt).
    """
    subs = r05_layer2.form_subpaths(sm)
    scale = r05_layer2._assert_translate_only(sm)
    fill = stroke = dash = gs = None
    form_lw = None
    for sp in subs:
        st = sp["state"]
        if st["fill"] is not None:
            fill = st["fill"]
        if st["stroke"] is not None:
            stroke = st["stroke"]
        if st["dash"] is not None:
            dash = ([scale * float(v) for v in st["dash"][0]],
                    scale * float(st["dash"][1]))
        if st["gs"] is not None:
            gs = str(st["gs"])
        if st["lw"] is not None:
            form_lw = scale * float(st["lw"])
    outer = sm.gstate
    return (fill if fill is not None else outer.fill,
            stroke if stroke is not None else outer.stroke,
            dash if dash is not None else outer.dash,
            gs if gs is not None else outer.gs,
            form_lw)


def _marker_pm_anchor(out_pdf, entries, src_by_anchor, out_h, origin_x, pm_tol):
    """Phase 4 external anchor: every marker's bbox, measured by PyMuPDF.

    The expectation is the SOURCE FORM's own point set (`src_rel`), never an
    r01-derived ink bbox - there is no r01-derived ink bbox in v01.  The
    measurement is taken from the FILE by PyMuPDF's `get_drawings()`, so a
    marker the extractor mis-reads is still caught, and `rel` is expressed in
    the emitted file's OWN frame (x LOCAL + origin_x, y via `out_h`) - the
    frame the r01 measurement in `main` already uses.

    Returns `(errs, missing)`: one error per marker that was measured, and a
    reason for every marker that could not be.
    """
    pm_bboxes = []
    pm_doc = pymupdf.open(out_pdf)
    try:
        with pikepdf.open(out_pdf) as _pm_pdf:
            # P2-4 (LATENT): this used to read page 0 only.  It now walks EVERY
            # page of the emitted file, converting each page's drawings with
            # that page's OWN /MediaBox.  `r07_emit.py` appends exactly one
            # page, so every emitted file is single-page and this loop runs
            # exactly once today; no test claims multi-page coverage.
            for _pi in range(len(_pm_pdf.pages)):
                pm_mb = [float(v) for v in _pm_pdf.pages[_pi].obj["/MediaBox"]]
                for _d in pm_doc[_pi].get_drawings():
                    _r = _d["rect"]
                    _x0, _y0 = vcommon.pm_to_td(pm_mb, out_h, _r.x0, _r.y0)
                    _x1, _y1 = vcommon.pm_to_td(pm_mb, out_h, _r.x1, _r.y1)
                    pm_bboxes.append((min(_x0, _x1) + origin_x, min(_y0, _y1),
                                      max(_x0, _x1) + origin_x, max(_y0, _y1)))
    finally:
        pm_doc.close()

    pm_errs: list[float] = []
    pm_missing: list[str] = []
    for e in entries:
        d = e["detail"]
        a_td = tuple(d["target_anchor_td"])
        key = (round(d["source_anchor_td"][0], 6), round(d["source_anchor_td"][1], 6))
        sm = src_by_anchor.get(key)
        if sm is None:
            pm_missing.append(f"no source marker at {key}")
            continue
        scale = r05_layer2._assert_translate_only(sm)
        src_rel = [(scale * px, -scale * py)
                   for (px, py) in r05_layer2.form_points(sm)]
        if not src_rel:
            pm_missing.append(f"{d['form']}: the source Form has no points")
            continue
        _sx = [s[0] for s in src_rel]
        _sy = [s[1] for s in src_rel]
        want = (a_td[0] + min(_sx), a_td[1] + min(_sy),
                a_td[0] + max(_sx), a_td[1] + max(_sy))
        if not pm_bboxes:
            pm_missing.append(f"{d['form']}: no drawing in the emitted file")
            continue
        pm_errs.append(min(
            max(abs(b[0] - want[0]), abs(b[1] - want[1]),
                abs(b[2] - want[2]), abs(b[3] - want[3]))
            for b in pm_bboxes))
    return pm_errs, pm_missing


def main(argv) -> int:
    out_pdf, audit_path, report_path = argv[1], argv[2], argv[3]
    audit = vcommon.load_audit(audit_path)
    spec = audit["spec"]
    page = vcommon.parse_output(out_pdf, audit)
    # P0: the emitted page is a LOCAL zero-origin window.  A y read back with
    # the file's own `out_h` flip is already a delivered-page top-down y, but an
    # x read back from the file is LOCAL, so every comparison against a
    # delivered value (`target_anchor_td`, the affine, the spec) must add
    # `origin_x` back first.
    frame = vcommon.output_frame(audit)
    origin_x = frame["origin_x"]
    checks = []

    scan = vcommon.scan_text_ops(out_pdf)
    checks.append(check("no Do operator in the output", scan["n_do"] == 0,
                        f"n_do = {scan['n_do']}"))

    src = vcommon.parse(spec["source_pdf"], spec["source_page"])
    src_by_anchor = {}
    for m in src.markers:
        a = src.td(m.anchor)
        src_by_anchor[(round(a[0], 6), round(a[1], 6))] = m

    entries = [e for e in audit["emission_log"] if e["kind"] == "marker"]

    # T16: the expected marker count is DERIVED from the source classification
    # rather than hard-coded to this figure's 36.
    cls = r02_classify.classify(src, spec)
    n_markers_expected = sum(1 for p in cls["cell_prims"]
                             if type(p).__name__ == "MarkerPrim")

    # S3: measured from the FILE, not re-read from the engine's log.  A path
    # counts as a marker only if its shape matches a source Form signature, so
    # a squashed or resized marker is not silently counted.
    shapes = vcommon.source_form_shapes(src)
    marker_matches = vcommon.emitted_marker_paths(page, shapes)
    checks.append(check(f"the emitted PDF contains exactly {n_markers_expected} marker "
                        f"paths (shape-matched against the source Forms)",
                        len(marker_matches) == n_markers_expected,
                        f"n = {len(marker_matches)}; forms "
                        f"{sorted(set(m['form'] for m in marker_matches))}; "
                        f"max shape error "
                        f"{max((m['shape_error_pt'] for m in marker_matches), default=0.0):.3e} pt"))

    tiers = set(spec["stroke_tiers"])
    lw_tol = float(spec["line_width_tolerance_pt"])

    n_matched = 0
    max_rel_err = 0.0
    size_errs, aspect_errs = [], []
    state_mismatch, width_off_tier, missing = [], [], []
    shape_bad = []
    ink_by_form = {}

    for e in entries:
        d = e["detail"]
        a_td = tuple(d["target_anchor_td"])
        key = (round(d["source_anchor_td"][0], 6), round(d["source_anchor_td"][1], 6))
        sm = src_by_anchor.get(key)
        if sm is None:
            missing.append(f"no source marker at {key}")
            continue

        scale = r05_layer2._assert_translate_only(sm)
        s_pts = r05_layer2.form_points(sm)
        src_rel = [(scale * px, -scale * py) for (px, py) in s_pts]

        best = None
        for p in page.paths:
            pts_td = [(x + origin_x, y) for (x, y) in p.pts_td(page.y_flip)]
            if len(pts_td) != len(src_rel):
                continue
            rel = [(x - a_td[0], y - a_td[1]) for (x, y) in pts_td]
            err = max(max(abs(r[0] - s[0]), abs(r[1] - s[1]))
                      for r, s in zip(rel, src_rel))
            if best is None or err < best[0]:
                best = (err, p, rel)
        if best is None:
            missing.append(f"no emitted path with {len(src_rel)} points")
            continue
        err, p, rel = best
        max_rel_err = max(max_rel_err, err)
        if err <= TOL:
            n_matched += 1

        # The matched path must also have the source Form's SHAPE.  Without this
        # the ink comparisons below can silently be made against a DIFFERENT
        # primitive of the same point count when the real marker has been
        # squashed, and they then pass for the wrong reason.
        pts_td = [(x + origin_x, y) for (x, y) in p.pts_td(page.y_flip)]
        key_out = vcommon._shape_key(pts_td)
        form_shape = next((s for s in shapes if s["name"] == d["form"]), None)
        shape_err = float("inf")
        if form_shape is not None and form_shape["n_pts"] == len(key_out):
            shape_err = max(max(abs(a[0] - b[0]), abs(a[1] - b[1]))
                            for a, b in zip(key_out, form_shape["key"]))
        if shape_err > TOL:
            size_errs.append(shape_err)
            aspect_errs.append(shape_err)
            shape_bad.append(f"{d['form']}@{a_td}: shape error {shape_err:.3e} pt")

        xs = [r[0] for r in rel]
        ys = [r[1] for r in rel]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        sx_ = [s[0] for s in src_rel]
        sy_ = [s[1] for s in src_rel]
        sw, sh = max(sx_) - min(sx_), max(sy_) - min(sy_)
        size_errs.append(max(abs(w - sw), abs(h - sh)))
        if h > 0 and sh > 0:
            aspect_errs.append(abs((w / h) - (sw / sh)))
        ink_by_form[d["form"]] = (round(sw, 4), round(sh, 4))

        # T12: the expectation is the state the SOURCE FORM paints with, which
        # overrides the outer `Do` state inside the marker's own scope.
        e_fill, e_stroke, e_dash, e_gs, form_lw = _expected_marker_state(sm)
        og = p.gstate
        ok = (_near(og.fill[1] if og.fill else None,
                    e_fill[1] if e_fill else None, 1e-6)
              and str(og.fill[0] if og.fill else "") == str(e_fill[0] if e_fill else "")
              and _near(og.stroke[1] if og.stroke else None,
                        e_stroke[1] if e_stroke else None, 1e-6)
              and str(og.stroke[0] if og.stroke else "") == str(e_stroke[0] if e_stroke else "")
              and _dash_matches(og.dash, e_dash)
              and str(og.gs) == str(e_gs))
        if not ok:
            state_mismatch.append(
                f"{d['form']}@{a_td}: out(fill={og.fill}, stroke={og.stroke}, "
                f"dash={og.dash}, gs={og.gs}) vs form-derived(fill={e_fill}, "
                f"stroke={e_stroke}, dash={e_dash}, gs={e_gs})")
        # T18: a width is only required for a marker that is actually STROKED.
        # A fill-only marker form carries no pen, and requiring one used to fail
        # a marker the engine emits correctly.
        stroked = any(sp["paint"] in _STROKE_PAINTS
                      for sp in r05_layer2.form_subpaths(sm))
        if stroked:
            if og.lw is None:
                width_off_tier.append(f"{d['form']}@{a_td}: stroked but lw is None")
            elif form_lw is None and min(abs(og.lw - t) for t in tiers) > lw_tol:
                # when the Form declares its own `w` the emitted width is
                # source-faithful, not re-tiered, so the tier set does not apply
                width_off_tier.append(f"{d['form']}@{a_td}: lw={og.lw}")

    checks.append(check("every marker's emitted point set equals the source Form's",
                        n_matched == len(entries) and not missing,
                        f"{n_matched}/{len(entries)} matched; max relative error "
                        f"{max_rel_err:.3e} pt (tolerance {TOL:g}); missing={missing[:2]}"))
    checks.append(check("device-space ink bbox size equals the source ink size",
                        bool(size_errs) and max(size_errs) <= TOL,
                        f"max |dw|,|dh| = {max(size_errs) if size_errs else float('nan'):.3e} pt"
                        + (f"; shape mismatches {shape_bad[:2]}" if shape_bad else "")))
    checks.append(check("device-space ink bbox aspect equals the source ink aspect",
                        bool(aspect_errs) and max(aspect_errs) <= TOL,
                        f"max |daspect| = {max(aspect_errs) if aspect_errs else float('nan'):.3e}"
                        + (f"; shape mismatches {shape_bad[:2]}" if shape_bad else "")))
    checks.append(check("marker graphics state reproduces the state the source Form "
                        "paints with",
                        not state_mismatch,
                        state_mismatch[:2] or f"all {len(entries)} match"))
    checks.append(check("marker outline width is a declared tier",
                        not width_off_tier, width_off_tier[:3] or "all on tier"))

    # ---- 5b. marker geometry measured by PyMuPDF, independent of r01 ------
    # Phase 4 external anchor.  The expectation is the SOURCE FORM's own point
    # set (`src_rel`), never an r01-derived ink bbox - there is no r01-derived
    # ink bbox in v01.  The measurement is taken from the FILE by PyMuPDF's
    # `get_drawings()`, so a marker the extractor mis-reads is still caught, and
    # `rel` is expressed in the emitted file's OWN frame (x LOCAL + origin_x,
    # y via `page.y_flip`) - the frame the r01 measurement above already uses.
    #
    # The tolerance is the spec's declared `geom_tolerance_pt`, NOT v01's `TOL`:
    # PyMuPDF carries drawing rects in single precision, so a correct marker
    # measures ~1e-5 pt off, while `TOL` is an exactness tolerance for values
    # both sides compute in double precision.  A 1 pt displacement - the
    # negative control - is still two orders of magnitude outside this.
    pm_tol = float(spec["geom_tolerance_pt"])
    pm_errs, pm_missing = _marker_pm_anchor(out_pdf, entries, src_by_anchor,
                                            frame["out_h"], origin_x, pm_tol)

    checks.append(check("every marker's PyMuPDF-measured bbox equals the source "
                        "Form's own point set",
                        bool(pm_errs) and not pm_missing and max(pm_errs) <= pm_tol,
                        f"{len(pm_errs)}/{len(entries)} measured from the file by "
                        f"PyMuPDF get_drawings() (independent of r01_extract); "
                        f"max bbox error "
                        f"{max(pm_errs) if pm_errs else float('nan'):.3e} pt "
                        f"(tolerance geom_tolerance_pt={pm_tol:g}); "
                        f"missing={pm_missing[:2]}"))

    # ---- 6. raster of the MAIN OUTPUT vs the same page with source markers --
    # S2: the old check rendered the engine's separate `*_markers_only.pdf`, so
    # a marker squashed in the REAL output still reported 0 differing ink
    # pixels.  That artefact has since been deleted outright (T14) - it also
    # always painted `S`, which misrepresented the filled marker forms.
    # This renders the file under test and compares it against a copy of the
    # same page whose marker paths have been redrawn from the SOURCE Form
    # geometry at the same anchor, with the same pen.
    work_dir = os.path.dirname(report_path) or "."
    ref_path = os.path.join(work_dir, "v01_source_marker_substituted.pdf")
    n_sub = _substitute_marker_paths(out_pdf, ref_path, entries, src_by_anchor,
                                     page.y_flip, origin_x)
    a = _render_gray(out_pdf)
    b = _render_gray(ref_path)
    if a.shape != b.shape or n_sub != len(entries):
        checks.append(check("600 dpi raster of the OUTPUT equals the same page with "
                            "the markers redrawn from the source geometry", False,
                            f"shape {a.shape} vs {b.shape}; substituted "
                            f"{n_sub}/{len(entries)} marker paths"))
        render_detail = {"dpi": DPI, "substituted_paths": n_sub,
                         "reference_pdf": ref_path}
    else:
        ia, ib = a < 128, b < 128
        n_ink = int(np.count_nonzero(ia != ib))
        max_grey = int(np.abs(a.astype(np.int16) - b.astype(np.int16)).max())
        render_detail = {"dpi": DPI, "substituted_paths": n_sub,
                         "differing_ink_pixels": n_ink,
                         "max_grey_difference": max_grey,
                         "reference_pdf": ref_path}
        checks.append(check("600 dpi raster of the OUTPUT equals the same page with "
                            "the markers redrawn from the source geometry",
                            n_ink == 0,
                            f"{n_sub} marker paths substituted; {n_ink} differing "
                            f"ink pixels over {a.shape[0]}x{a.shape[1]} px; max grey "
                            f"difference {max_grey}"))

    return finish(report_path, checks, {
        "output_pdf": out_pdf,
        "ink_bbox_by_form_pt": {k: list(v) for k, v in sorted(ink_by_form.items())},
        "max_relative_point_error_pt": max_rel_err,
        "marker_paths_in_file": len(marker_matches),
        "render": render_detail,
    })


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
