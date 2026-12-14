# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""r03_affine.py - frames -> (sx, sy, tx, ty); aspect-lock / decouple gates; detectors.

The affine is computed from the two declared frames and is never hardcoded.

Gates, in order, all fail-closed:
  aspect_lock        default LOCKED; refuses when aniso > aspect_tolerance
  decouple flag      required to proceed when aspect_lock would refuse
  data_aspect        "isotropic" refuses decoupling regardless of the flag
  D1 diagonal        any Layer-1 STRAIGHT edge within 5 deg of 45/135 deg and
                     >= 10 pt.  A stroked path is tested directly; a filled
                     path only after a thin-polygon pre-filter on the ORIENTED
                     min-area bounding rect.
  D2 data circle     any Layer-1 path, bbox aspect ~1.0, >= 4 curve segments
                     and no significant straight edge
  D3 raster          any /Image XObject referenced inside the cell

D1-D3 are reasons to REFUSE, never reasons to allow.  The decouple flag cannot
override them (coordinator tightening 2).  They are evaluated only when the
transform is actually anisotropic (aniso > aspect_tolerance): an isotropic
reflow cannot distort a diagonal, a circle or a raster, so refusing there would
block font standardisation and stroke re-tiering for no reason.
"""
from __future__ import annotations

import math

from r01_extract import MarkerPrim, Page, PathPrim, TextBlock


class GateError(Exception):
    """Fail-closed aspect/detector gate."""


def compute_affine(spec: dict) -> dict:
    sx0, sy0, sx1, sy1 = spec["source_frame_td"]
    tx0, ty0, tx1, ty1 = spec["target_frame_td"]
    sx = (tx1 - tx0) / (sx1 - sx0)
    sy = (ty1 - ty0) / (sy1 - sy0)
    tx = tx0 - sx * sx0
    ty = ty0 - sy * sy0
    aniso = abs(sx - sy) / max(abs(sx), abs(sy))
    return {"sx": sx, "sy": sy, "tx": tx, "ty": ty, "anisotropy": aniso,
            "source_frame_td": list(spec["source_frame_td"]),
            "target_frame_td": list(spec["target_frame_td"])}


def map_pt(aff: dict, x: float, y: float):
    return (aff["sx"] * x + aff["tx"], aff["sy"] * y + aff["ty"])


def map_rect(aff: dict, r):
    x0, y0 = map_pt(aff, r[0], r[1])
    x1, y1 = map_pt(aff, r[2], r[3])
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


# ------------------------------------------------------------------- detectors
def _segments(p: PathPrim, page: Page):
    """Yield ((x0,y0),(x1,y1)) device-PDF segments of a path, in order.

    This is the CONTROL-POLYGON walk: consecutive construction points are
    treated as a polyline, so the legs of `c` / `v` / `y` are yielded as if
    they were edges.  That is correct for the N4 apparent-slope report below
    (`run_gates`, the only other consumer) and WRONG for `detect_diagonal`,
    where a curved path whose control leg happens to sit at 45 degrees would
    false-positive.  The two definitions are deliberately NOT unified: the
    detector uses `_straight_edges`, which yields real edges only.
    """
    pts = list(p.pts)
    if len(pts) < 2:
        return
    ops = [o for o, _ in p.ctor_ops]
    # DELIBERATELY KEPT, unlike the identical shortcut that used to sit in
    # `_straight_edges`: deleting this one would drop the N4 apparent-slope
    # report from 4 edges to 3 for a `re`-first path.  The two walks are not
    # unified on purpose; do not "fix" them into agreement.
    if ops and ops[0] == "re":
        for i in range(4):
            a, b = pts[i], pts[(i + 1) % 4]
            yield a, b
        return
    # m/l/c/v/y: treat consecutive construction points as a polyline
    for i in range(len(pts) - 1):
        yield pts[i], pts[i + 1]
    if any(o == "h" for o in ops):
        yield pts[-1], pts[0]


#: Paints whose path is implicitly closed by the fill.
FILL_PAINTS = ("f", "f*", "F")
STROKE_PAINTS = ("S", "s", "B", "B*", "b", "b*")

#: Thin-polygon pre-filter for admitting a FILL to `detect_diagonal`.  A filled
#: 45-degree reference line is a thin polygon; a filled scatter marker or a
#: filled confidence band is not.
THIN_MAX_SHORT_PT = 3.0
THIN_MIN_ASPECT = 4.0


def _straight_edges(p: PathPrim):
    """Yield ((x0,y0),(x1,y1)) genuinely STRAIGHT edges of a path, in order.

    Yielded:
      * every `l` segment (current point -> the `l` endpoint);
      * the four sides of an `re`;
      * the closing edge of an explicit `h`;
      * the IMPLICIT last->first edge of every open subpath of a path closed by
        a FILL paint op - a filled 45-degree thin triangle would otherwise lose
        its closing edge and could pass the detector on one edge alone.

    NOT yielded: the control-polygon legs of `c` / `v` / `y`.  `p.pts` is the
    flat list of construction points, so a naive consecutive-point walk treats
    a Bezier control point as a vertex; `_segments` above still does that on
    purpose for the N4 report.

    An `re` is handled by the main-loop `re` branch, NOT by an early return:
    an early return dropped every op after a leading `re` (measured: `re` + `m`
    + `l` at 45 degrees, 70.7 pt, made `detect_diagonal` return `[]`).
    """
    ops = p.ctor_ops
    if not ops:
        return

    filled = p.paint in FILL_PAINTS
    cur = None
    start = None
    for op, pts in ops:
        if op == "m":
            if filled and cur is not None and start is not None and cur != start:
                yield cur, start
            cur = start = pts[0]
        elif op == "l":
            for q in pts:
                if cur is not None:
                    yield cur, q
                cur = q
        elif op in ("c", "v", "y"):
            if pts:
                cur = pts[-1]
        elif op == "h":
            if cur is not None and start is not None and cur != start:
                yield cur, start
            cur = start
        elif op == "re":
            for i in range(4):
                yield pts[i], pts[(i + 1) % 4]
            cur = start = pts[0]
    if filled and cur is not None and start is not None and cur != start:
        yield cur, start


def _oriented_min_area_rect(pts):
    """`(ux, uy, u0, u1, v0, v1)` of the min-area bounding rect of `pts`.

    Brute-force rotating calipers over every point-pair direction, which is
    exact for a convex hull (the hull's edge directions are a subset of the
    point pairs).  `PathPrim.rect` is AXIS-ALIGNED and therefore useless for a
    45-degree line, whose axis-aligned bbox is a square.
    """
    n = len(pts)
    if n < 2:
        return None
    best = None
    seen = set()
    for i in range(n):
        for j in range(i + 1, n):
            dx = pts[j][0] - pts[i][0]
            dy = pts[j][1] - pts[i][1]
            L = math.hypot(dx, dy)
            if L <= 1e-12:
                continue
            ux, uy = dx / L, dy / L
            key = (round(ux, 9), round(uy, 9))
            if key in seen:
                continue
            seen.add(key)
            us = [ux * x + uy * y for (x, y) in pts]
            vs = [-uy * x + ux * y for (x, y) in pts]
            u0, u1, v0, v1 = min(us), max(us), min(vs), max(vs)
            area = (u1 - u0) * (v1 - v0)
            if best is None or area < best[0]:
                best = (area, (ux, uy), (u0, u1), (v0, v1))
    if best is None:
        return None
    _, (ux, uy), (u0, u1), (v0, v1) = best
    return (ux, uy, u0, u1, v0, v1)


def _rect_long_short(rect):
    ux, uy, u0, u1, v0, v1 = rect
    du, dv = u1 - u0, v1 - v0
    return (max(du, dv), min(du, dv))


def _edge_is_long_side(a, b, rect) -> bool:
    """True when edge `(a, b)` lies on one of the two LONG sides of `rect`."""
    ux, uy, u0, u1, v0, v1 = rect
    ua, va = ux * a[0] + uy * a[1], -uy * a[0] + ux * a[1]
    ub, vb = ux * b[0] + uy * b[1], -uy * b[0] + ux * b[1]
    if (u1 - u0) >= (v1 - v0):
        # the long sides are the constant-v ones
        if abs(va - vb) > 1e-6:
            return False
        return abs(va - v0) <= 1e-6 or abs(va - v1) <= 1e-6
    if abs(ua - ub) > 1e-6:
        return False
    return abs(ua - u0) <= 1e-6 or abs(ua - u1) <= 1e-6


def _is_closed_path(p: PathPrim) -> bool:
    """A path that is closed, either explicitly or by its fill."""
    if p.paint in FILL_PAINTS:
        # a fill implicitly closes every open subpath
        return True
    if any(o == "h" for o, _ in p.ctor_ops):
        return True
    pts = list(p.pts)
    return len(pts) >= 2 and pts[0] == pts[-1]


def detect_diagonal(cell_prims, page: Page, angle_tol_deg=5.0, min_len_pt=10.0):
    """D1: a Layer-1 45/135-degree reference line inside the cell.

    A STROKED L1 path is tested on its real straight edges.  A FILLED L1 path
    is admitted ONLY through a thin-polygon pre-filter on the ORIENTED min-area
    bounding rect: long side >= `min_len_pt`, short side <= 3 pt, aspect >= 4,
    closed path, and the tested edge must be one of the two long sides.  That
    is what keeps a 45-degree-rotated diamond scatter marker and a triangular
    confidence band silent while a filled 45-degree reference line still fires.
    """
    hits = []
    for p in cell_prims:
        if not isinstance(p, PathPrim) or not p.role.startswith("L1_"):
            continue
        if p.paint in STROKE_PAINTS:
            edges = list(_straight_edges(p))
        elif p.paint in FILL_PAINTS:
            if len(p.pts) < 3 or not _is_closed_path(p):
                continue
            rect = _oriented_min_area_rect(list(p.pts))
            if rect is None:
                continue
            long_len, short_len = _rect_long_short(rect)
            if long_len < min_len_pt or short_len > THIN_MAX_SHORT_PT:
                continue
            aspect = float("inf") if short_len <= 0 else long_len / short_len
            if aspect < THIN_MIN_ASPECT:
                continue
            edges = [e for e in _straight_edges(p)
                     if _edge_is_long_side(e[0], e[1], rect)]
        else:
            continue
        for (a, b) in edges:
            dx, dy = b[0] - a[0], b[1] - a[1]
            L = math.hypot(dx, dy)
            if L < min_len_pt:
                continue
            ang = math.degrees(math.atan2(abs(dy), abs(dx)))
            for ref in (45.0, 135.0):
                if abs(ang - ref) <= angle_tol_deg:
                    hits.append({"index": p.idx, "role": p.role,
                                 "paint": p.paint,
                                 "angle_deg": round(ang, 4),
                                 "length_pt": round(L, 4)})
    return hits


#: A path that reaches D2 has >= 4 curve ops.  A genuine circle has NO straight
#: edge at all; a rounded rectangle / FancyBboxPatch / squircle always has four.
#: The guard refuses a hit when any single straight edge is at least this
#: fraction of the bbox diagonal.  The earlier 0.25 x diagonal per-edge guard
#: only fired for a corner radius r <= 0.323*S on a square of side S (straight
#: edge S-2r against diagonal S*sqrt(2)), so a ROUNDER box slipped through and
#: was wrongly refused as a data circle.
#:
#: CROSSOVER: with `STRAIGHT_EDGE_DIAGONAL_FRACTION == 0.02` a rounded square
#: of side S flips from refused to admitted at r/S = 0.485858, the analytic
#: root of S-2r = 0.02*S*sqrt(2), i.e. `(1 - 0.02*sqrt(2))/2`.  Do NOT read the
#: constant as 0.495 - that number is a misreading and is wrong.
#: The fraction is a DETECTOR-level threshold, evaluated inside
#: `detect_data_circle` on each path's own bbox diagonal; it is NOT a
#: gate-level / spec-level / anisotropy tolerance.
STRAIGHT_EDGE_DIAGONAL_FRACTION = 0.02


def detect_data_circle(cell_prims, page: Page, aspect_tol=0.02, min_curves=4):
    """D2: a Layer-1 closed path whose bbox aspect is ~1.0 and that is curved.

    `min_curves` was 8, which missed a circle drawn with FOUR cubic Beziers.
    It is now 4, and a curve-dominance guard keeps a rounded rectangle / square
    frame / rounder FancyBboxPatch out: every straight-edge length comes from
    `_straight_edges`, so a Bezier control leg is never mistaken for an edge.
    """
    hits = []
    for p in cell_prims:
        if not isinstance(p, PathPrim) or not p.role.startswith("L1_"):
            continue
        ncurves = sum(1 for o, _ in p.ctor_ops if o in ("c", "v", "y"))
        if ncurves < min_curves:
            continue
        bb = p.rect_td(page.page_h)
        w, h = bb[2] - bb[0], bb[3] - bb[1]
        if w <= 0 or h <= 0:
            continue
        if abs(w / h - 1.0) > aspect_tol:
            continue
        diag = math.hypot(w, h)
        longest_straight = 0.0
        for (a, b) in _straight_edges(p):
            longest_straight = max(longest_straight,
                                   math.hypot(b[0] - a[0], b[1] - a[1]))
        if longest_straight >= STRAIGHT_EDGE_DIAGONAL_FRACTION * diag:
            continue
        hits.append({"index": p.idx, "role": p.role, "n_curves": ncurves,
                     "longest_straight_edge_pt": round(longest_straight, 4),
                     "bbox_td": [round(v, 4) for v in bb]})
    return hits


def detect_raster(cell_prims, page: Page):
    hits = []
    for m in cell_prims:
        if isinstance(m, MarkerPrim):
            sub = page.xobject_subtypes.get(m.name, "?")
            if sub == "/Image":
                hits.append({"name": m.name, "subtype": sub})
    return hits


# ---------------------------------------------------------------------- gates
def run_gates(spec: dict, aff: dict, page: Page, cell_prims) -> dict:
    """Return a gate report; raise GateError when the engine must refuse."""
    report: dict = {
        "aspect_lock": bool(spec["aspect_lock"]),
        "aspect_tolerance": float(spec["aspect_tolerance"]),
        "anisotropy": aff["anisotropy"],
        "allow_decouple_axes": bool(spec["allow_decouple_axes"]),
        "data_aspect": spec["data_aspect"],
        "data_aspect_is_assertion": True,
        "warnings": [],
    }
    if spec["data_aspect"] == "free":
        report["warnings"].append(
            "data_aspect='free' is a CALLER ASSERTION, not a measurement: whether the "
            "source axes used an equal-aspect data space is not recoverable from a PDF.")

    d1 = detect_diagonal(cell_prims, page)
    d2 = detect_data_circle(cell_prims, page)
    d3 = detect_raster(cell_prims, page)
    report["D1_diagonal_hits"] = d1
    report["D2_data_circle_hits"] = d2
    report["D3_raster_hits"] = d3

    aniso = aff["anisotropy"]
    tol = float(spec["aspect_tolerance"])
    locked = bool(spec["aspect_lock"])
    decouple = bool(spec["allow_decouple_axes"])

    # A2: the detectors are gated on the ANISOTROPY ALONE, never on
    # `locked and aniso > tol` (that would let aspect_lock=false skip the
    # detectors entirely, a safety regression from the old unconditional
    # behaviour) and never unconditionally (that refused an ISOTROPIC reflow,
    # which cannot distort a 45-degree reference line, a data circle or a
    # raster, and so blocked font standardisation and stroke re-tiering).
    if aniso > tol:
        if d1:
            raise GateError(f"D1 diagonal reference line detected: {d1[:3]}")
        if d2:
            raise GateError(f"D2 data circle detected: {d2[:3]}")
        if d3:
            raise GateError(f"D3 raster XObject inside the cell: {d3[:3]}")

        if locked:
            if not decouple:
                raise GateError(
                    f"aspect_lock is ON and anisotropy {aniso:.6f} > tolerance {tol}: "
                    f"refusing. Pass --allow-decouple-axes to proceed "
                    f"(sx={aff['sx']:.8f}, sy={aff['sy']:.8f}).")
            if spec["data_aspect"] == "isotropic":
                raise GateError(
                    "data_aspect='isotropic' declared: decoupling is refused regardless "
                    "of --allow-decouple-axes.")
            report["aspect_gate"] = "decoupled_by_explicit_flag"
        else:
            report["aspect_gate"] = "passed"
    else:
        report["aspect_gate"] = "passed"

    # N4: report the apparent slope change of the Layer-1 data polylines
    slopes = []
    for p in cell_prims:
        if not isinstance(p, PathPrim) or p.role != "L1_DATA":
            continue
        for (a, b) in _segments(p, page):
            dx, dy = b[0] - a[0], b[1] - a[1]
            L = math.hypot(dx, dy)
            if L < 1e-9:
                continue
            src_ang = math.degrees(math.atan2(abs(dy), abs(dx)))
            mdx, mdy = dx * aff["sx"], dy * aff["sy"]
            out_ang = math.degrees(math.atan2(abs(mdy), abs(mdx)))
            slopes.append({"index": p.idx, "length_pt": round(L, 4),
                           "source_angle_deg": round(src_ang, 4),
                           "reflow_angle_deg": round(out_ang, 4)})
    if slopes:
        worst = max(slopes, key=lambda s: abs(s["reflow_angle_deg"] - s["source_angle_deg"]))
        report["apparent_slope_change"] = {
            "max_source_angle_deg": round(max(s["source_angle_deg"] for s in slopes), 4),
            "max_reflow_angle_deg": round(max(s["reflow_angle_deg"] for s in slopes), 4),
            "worst_segment": worst,
            "note": ("Anisotropic axis scaling steepens every data segment. This is a "
                     "legitimate consequence of the declared frames, not a placement bug."),
        }
    return report
