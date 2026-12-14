# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""r05_layer2.py - shape-invariant Layer 2: markers, error-bar caps, ticks.

B5: markers are emitted as INLINE page paths with 1:1 geometry and an
affine-mapped anchor.  The source marker Forms are kept as reference data (the
emitted point set relative to the anchor is recorded so v01 can assert it
equals the source Form's point set exactly); they are never emitted as `Do`.

Caps and ticks keep a FIXED length; only their anchor point is mapped.  Their
length is therefore asserted against the declared length, never against the
affine image (B6).

E11 / T12: a marker Form's OWN graphics state is now read per subpath and
emitted inside the marker's `q ... Q`.  `form_paint` used to return only the
LAST paint operator and ignore the Form's `gs` / `w` / colour / `j` / `J` /
`M` / `d`, so a Form with two subpaths painted differently, or with state of
its own, was silently mis-emitted.

Fails closed on: a marker `Do` whose CTM is not a pure translation / uniform
scale, an unknown marker Form paint op, a Form whose own ExtGState cannot be
resolved.
"""
from __future__ import annotations

import math

from r01_extract import MarkerPrim, Page, PathPrim
from r04_layer1 import from_td, map_td, to_td


class Layer2Error(Exception):
    """Fail-closed Layer-2 error."""


STROKE_PAINTS = ("S", "s", "B", "B*", "b", "b*")
_PAINT_OPS = ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n")
_FILL_COLOUR_OPS = ("g", "rg", "k", "sc", "scn", "cs")
_STROKE_COLOUR_OPS = ("G", "RG", "K", "SC", "SCN", "CS")


# ---------------------------------------------------------------------- markers
def _assert_translate_only(m: MarkerPrim) -> float:
    a, b, c, d, e, f = m.gstate.ctm
    if abs(b) > 1e-9 or abs(c) > 1e-9:
        raise Layer2Error(f"marker {m.name} Do CTM is rotated/sheared: {m.gstate.ctm}")
    if abs(a - d) > 1e-9 or a <= 0:
        raise Layer2Error(f"marker {m.name} Do CTM is non-uniform: {m.gstate.ctm}")
    return float(a)


FORM_CTOR_OPS = ("m", "l", "c", "v", "y", "re")


def _re_xywh(p, where: str):
    """Recover (x, y, w, h) from an `re` operand.

    E1: r01_extract stores a source `re` as its FOUR CORNER POINTS, not as the
    (x, y, w, h) operand the PDF syntax uses, so the naive `x, y, w, h = p[0]`
    unpack raised a bare ValueError that escaped the Layer2Error contract.
    Anything that is not a rectangle fails closed as a Layer2Error.
    """
    if isinstance(p, (tuple, list)) and len(p) == 4 and all(
            isinstance(q, (tuple, list)) and len(q) == 2 for q in p):
        (x0, y0), (x1, _y1), (_x2, y2), (x3, _y3) = p
        w = float(x1) - float(x0)
        h = float(y2) - float(y0)
        if abs(float(x3) - float(x0)) > 1e-9 or abs(w) <= 0 or abs(h) <= 0:
            raise Layer2Error(f"{where}: `re` operand is not an axis-aligned "
                              f"rectangle: {p!r}")
        return float(x0), float(y0), w, h
    if isinstance(p, (tuple, list)) and len(p) == 4 and all(
            isinstance(q, (int, float)) for q in p):
        return tuple(float(q) for q in p)
    raise Layer2Error(f"{where}: unexpected `re` operand shape {p!r}")


_IDENTITY_MATRIX = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _assert_no_form_matrix(m: MarkerPrim) -> None:
    """E10: refuse a marker Form that carries a non-identity /Matrix.

    `MarkerPrim.form_matrix` was extracted and then never read, so a Form with
    a non-identity /Matrix would have been flattened with its matrix silently
    dropped.  This round refuses instead of applying it.  An explicit identity
    matrix is a no-op and many producers emit one, so it is allowed through.
    """
    if m.form_matrix is None:
        return
    fm = tuple(float(v) for v in m.form_matrix)
    if len(fm) == 6 and all(abs(a - b) <= 1e-9
                            for a, b in zip(fm, _IDENTITY_MATRIX)):
        return
    raise Layer2Error(
        f"marker Form {m.name} carries a /Matrix {m.form_matrix}; the engine does "
        f"not apply a Form matrix when flattening and refuses rather than drop it")


def form_points(m: MarkerPrim):
    """Flatten a marker Form's construction points (Form space, y up)."""
    _assert_no_form_matrix(m)
    pts = []
    for op, p in m.form_ops:
        if op not in FORM_CTOR_OPS:
            continue
        if op == "re":
            x, y, w, h = _re_xywh(p, f"marker Form {m.name}")
            pts.extend([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
        else:
            pts.extend(p)
    return pts


def form_paint(m: MarkerPrim) -> str:
    for op, _ in reversed(m.form_ops):
        if op in ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"):
            return op
    raise Layer2Error(f"marker Form {m.name} has no paint operator")


def form_join_cap(m: MarkerPrim):
    j = J = None
    for op, p in m.form_ops:
        if op == "j":
            j = int(p[0])
        elif op == "J":
            J = int(p[0])
    return j, J


def form_subpaths(m: MarkerPrim) -> list[dict]:
    """Split a marker Form into painted subpaths, each with the state in force.

    E11 / T12.  The Form's own `w`, `d`, `gs`, `j`, `J`, `M` and colour
    operators are tracked as the stream is walked, so a subpath carries the
    state that was actually in force when it was painted.  A Form with two
    subpaths painted differently is no longer collapsed to the last paint op.

    The recorded state is FORM-space; `marker_emission` converts the lengths
    (`w`, dash array and dash phase) to device space by the Do CTM scale, the
    same scale the construction points are flattened by.
    """
    state = {"lw": None, "dash": None, "gs": None, "join": None, "cap": None,
             "miter": None, "stroke": None, "fill": None}
    subs: list[dict] = []
    cur: list = []
    for op, p in m.form_ops:
        if op in FORM_CTOR_OPS or op == "h":
            cur.append((op, p))
            continue
        if op in _PAINT_OPS:
            subs.append({"state": dict(state), "ctor_ops": tuple(cur), "paint": op})
            cur = []
            continue
        try:
            if op == "w":
                state["lw"] = float(p[0])
            elif op == "d":
                state["dash"] = ([float(v) for v in p[0]], float(p[1]))
            elif op == "gs":
                state["gs"] = str(p[0])
            elif op == "j":
                state["join"] = int(p[0])
            elif op == "J":
                state["cap"] = int(p[0])
            elif op == "M":
                state["miter"] = float(p[0])
            elif op in _FILL_COLOUR_OPS:
                state["fill"] = (op, list(p))
            elif op in _STROKE_COLOUR_OPS:
                state["stroke"] = (op, list(p))
        except (TypeError, ValueError, IndexError) as exc:
            raise Layer2Error(
                f"marker Form {m.name}: operator {op!r} has an operand the engine "
                f"cannot read ({p!r}): {exc}") from None
    if not subs:
        raise Layer2Error(f"marker Form {m.name} has no paint operator")
    if cur:
        raise Layer2Error(
            f"marker Form {m.name} has construction operators after its last paint "
            f"operator; the trailing subpath would never be painted")
    return subs


def form_extgstates(m: MarkerPrim) -> dict:
    """The Form's own /ExtGState resources, or {} when it declares none.

    `MarkerPrim.form_resources` is supplied by r01_extract (implementer A).  It
    is read defensively so the engine keeps working against an extractor that
    does not carry it: the attribute is optional and either a resources
    dictionary or a bare ExtGState map is accepted.
    """
    res = getattr(m, "form_resources", None)
    if not res:
        return {}
    try:
        gs = res.get("/ExtGState", res.get("ExtGState", None))
    except AttributeError:
        return {}
    if gs is None:
        return {}
    return {str(k): v for k, v in gs.items()}


def marker_emission(m: MarkerPrim, aff: dict, src_h: float, out_h: float,
                    origin_x: float, spec: dict) -> dict:
    """Build the inline replacement for one marker `Do`."""
    if not spec["marker_inline"]:
        raise Layer2Error("marker_inline=false is not implemented: B5 requires inline paths")
    _assert_no_form_matrix(m)
    scale = _assert_translate_only(m)
    ms = float(spec["marker_scale"])

    anchor_src_td = to_td(src_h, m.anchor)
    anchor_tgt_td = map_td(aff, anchor_src_td)
    # `anchor_out` is the ONLY absolute coordinate in the flattened marker; the
    # per-subpath form offsets are RELATIVE to it and are therefore translation
    # safe.  Moving the anchor by `-origin_x` moves the whole marker.
    anchor_out = from_td(out_h, origin_x, anchor_tgt_td)

    pts = form_points(m)
    source_rel_td = [(scale * px, -scale * py) for (px, py) in pts]
    emitted_rel_td = [(ms * scale * px, -ms * scale * py) for (px, py) in pts]

    def flatten(ctor_ops):
        out = []
        for op, p in ctor_ops:
            if op in ("m", "l", "c", "v", "y"):
                out.append((op, tuple((anchor_out[0] + ms * scale * px,
                                       anchor_out[1] + ms * scale * py) for (px, py) in p)))
            elif op == "re":
                x, y, w, h = _re_xywh(p, f"marker Form {m.name}")
                out.append(("re", ((anchor_out[0] + ms * scale * x,
                                    anchor_out[1] + ms * scale * y,
                                    ms * scale * w, ms * scale * h),)))
            elif op == "h":
                out.append(("h", ()))
            # j / J / paint / state are handled separately
        return out

    subpaths = form_subpaths(m)
    form_gs = form_extgstates(m)
    emitted_subpaths = []
    for sp in subpaths:
        st = sp["state"]
        # the Form's own `w` and dash are FORM-space; the Do CTM scale is the
        # same scale the construction points are flattened by, so it has to be
        # folded in here or the emitted pen would be off by that factor.
        dash = st["dash"]
        if dash is not None:
            dash = ([scale * float(v) for v in dash[0]], scale * float(dash[1]))
        gs_name = st["gs"]
        if gs_name is not None and str(gs_name) not in form_gs:
            raise Layer2Error(
                f"marker Form {m.name} sets ExtGState {gs_name!r} but declares no such "
                f"resource in its own /Resources; refusing to emit a dangling gs")
        emitted_subpaths.append({
            "paint": sp["paint"],
            "emitted_ctor_ops_pdf": flatten(sp["ctor_ops"]),
            "form_lw_pt": None if st["lw"] is None else scale * float(st["lw"]),
            "form_dash": dash,
            "form_gs": None if gs_name is None else str(gs_name),
            "form_join": st["join"],
            "form_cap": st["cap"],
            "form_miter": st["miter"],
            "form_stroke": st["stroke"],
            "form_fill": st["fill"],
        })

    ctor = flatten(m.form_ops)

    if not emitted_rel_td:
        # A cell-level `Do` with no construction ops (an /Image XObject, say)
        # reaches here with an empty point set; max([]) would raise a bare
        # ValueError and escape as a traceback instead of a clean refusal.
        raise Layer2Error(
            f"marker Form {m.name} yielded no construction points to flatten; "
            f"an /Image or otherwise non-path XObject is not a reflowable marker")
    xs = [p[0] for p in emitted_rel_td]
    ys = [p[1] for p in emitted_rel_td]
    ink_w = max(xs) - min(xs)
    ink_h = max(ys) - min(ys)

    last = emitted_subpaths[-1]
    j, J = form_join_cap(m)
    return {
        "kind": "marker",
        "source_index": m.idx,
        "form": m.name,
        "paint": last["paint"],
        "paints": [sp["paint"] for sp in emitted_subpaths],
        "stroked": any(sp["paint"] in STROKE_PAINTS for sp in emitted_subpaths),
        "join": j,
        "cap": J,
        "miter": last["form_miter"],
        "dash": last["form_dash"],
        "subpaths": emitted_subpaths,
        "form_extgstates": {k: {str(kk): vv for kk, vv in v.items()}
                            for k, v in form_gs.items()},
        "source_anchor_td": [round(v, 9) for v in anchor_src_td],
        "target_anchor_td": [round(v, 9) for v in anchor_tgt_td],
        "source_ctm_scale": scale,
        "marker_scale": ms,
        "source_rel_points_td": [[round(x, 9), round(y, 9)] for x, y in source_rel_td],
        "emitted_rel_points_td": [[round(x, 9), round(y, 9)] for x, y in emitted_rel_td],
        "emitted_ctor_ops_pdf": ctor,
        "ink_bbox_rel_td": [round(min(xs), 9), round(min(ys), 9),
                            round(max(xs), 9), round(max(ys), 9)],
        "ink_width_pt": round(ink_w, 9),
        "ink_height_pt": round(ink_h, 9),
        "ink_aspect": round(ink_w / ink_h, 9) if ink_h > 0 else None,
        "source_gstate": {
            "lw": m.gstate.lw, "fill": m.gstate.fill, "stroke": m.gstate.stroke,
            "dash": m.gstate.dash, "gs": m.gstate.gs,
        },
    }


# ------------------------------------------------------------------------- caps
def cap_emission(p: PathPrim, aff: dict, src_h: float, out_h: float,
                 origin_x: float, spec: dict) -> dict:
    bb = p.rect_td(src_h)
    cx = 0.5 * (bb[0] + bb[2])
    cy = 0.5 * (bb[1] + bb[3])
    src_len = max(bb[2] - bb[0], bb[3] - bb[1])
    if spec["cap_length_policy"] == "fixed":
        length = float(spec["cap_length_pt"])
    else:
        length = src_len

    cx_t, cy_t = map_td(aff, (cx, cy))
    a_td = (cx_t - length / 2.0, cy_t)
    b_td = (cx_t + length / 2.0, cy_t)
    a = from_td(out_h, origin_x, a_td)
    b = from_td(out_h, origin_x, b_td)
    return {
        "kind": "cap",
        "source_index": p.idx,
        "source_centre_td": [round(cx, 6), round(cy, 6)],
        "target_centre_td": [round(cx_t, 6), round(cy_t, 6)],
        "source_length_pt": round(src_len, 9),
        "emitted_length_pt": round(length, 9),
        "length_policy": spec["cap_length_policy"],
        "emitted_ctor_ops_pdf": [("m", (a,)), ("l", (b,))],
        "paint": "S",
    }


# ------------------------------------------------------------------------ ticks
def tick_emission(p: PathPrim, aff: dict, src_h: float, out_h: float,
                  origin_x: float, spec: dict, frame_td) -> dict:
    pts = p.pts_td(src_h)
    if len(pts) != 2:
        raise Layer2Error(f"tick {p.idx} does not have exactly 2 points")
    (x0, y0), (x1, y1) = pts
    fx0, fy0, fx1, fy1 = frame_td
    tol = float(spec["geom_tolerance_pt"])

    def on_edge(x, y):
        return (abs(x - fx0) <= tol or abs(x - fx1) <= tol
                or abs(y - fy0) <= tol or abs(y - fy1) <= tol)

    e0, e1 = on_edge(x0, y0), on_edge(x1, y1)
    if e0 == e1:
        raise Layer2Error(f"tick {p.idx}: expected exactly one endpoint on a frame edge")
    on, off = ((x0, y0), (x1, y1)) if e0 else ((x1, y1), (x0, y0))

    dx, dy = off[0] - on[0], off[1] - on[1]
    L = math.hypot(dx, dy)
    if L <= 0:
        raise Layer2Error(f"tick {p.idx} has zero length")
    ux, uy = dx / L, dy / L

    if spec["tick_length_policy"] == "source":
        length = L
    else:
        length = (float(spec["major_tick_length_pt"]) if p.subrole == "major"
                  else float(spec["minor_tick_length_pt"]))

    on_t = map_td(aff, on)
    off_t = (on_t[0] + ux * length, on_t[1] + uy * length)
    a = from_td(out_h, origin_x, on_t)
    b = from_td(out_h, origin_x, off_t)
    return {
        "kind": "tick",
        "source_index": p.idx,
        "subrole": p.subrole,
        "source_on_spine_td": [round(on[0], 6), round(on[1], 6)],
        "target_on_spine_td": [round(on_t[0], 6), round(on_t[1], 6)],
        "direction_td": [round(ux, 9), round(uy, 9)],
        "source_length_pt": round(L, 9),
        "emitted_length_pt": round(length, 9),
        "length_policy": spec["tick_length_policy"],
        "emitted_ctor_ops_pdf": [("m", (a,)), ("l", (b,))],
        "paint": "S",
    }


# ------------------------------------------------------------ crowding report
def crowding_report(cell_prims, aff: dict, src_h: float, spec: dict,
                    x_ticks=None) -> dict:
    """B4: report before/after overlap for markers and caps. Nothing is hidden.

    "Within a group" means the markers that share one x-tick position, which is
    where the x-compression actually bites: their mutual dx shrinks by |sx|
    while the marker ink and the cap length stay fixed.
    """
    markers = [p for p in cell_prims if isinstance(p, MarkerPrim)]
    caps = [p for p in cell_prims if isinstance(p, PathPrim) and p.role == "L2_CAP"]

    ink_w = {}
    for m in markers:
        pts = form_points(m)
        s = _assert_translate_only(m)
        xs = [s * px for px, _ in pts]
        ink_w[m.name] = max(xs) - min(xs)
    max_ink = max(ink_w.values()) if ink_w else 0.0

    # ---- markers: cluster by nearest x-tick, then adjacent dx ------------
    clusters: dict[int, list] = {}
    if x_ticks:
        centres = sorted({round(t["on"][0], 4) for t in x_ticks})
    else:
        centres = []
    for m in markers:
        ax, ay = to_td(src_h, m.anchor)
        if centres:
            k = min(range(len(centres)), key=lambda i: abs(centres[i] - ax))
        else:
            k = int(ax)
        clusters.setdefault(k, []).append((ax, ay, m.name))
    src_dx, out_dx = [], []
    for _k, items in sorted(clusters.items()):
        items.sort()
        for i in range(len(items) - 1):
            d = abs(items[i + 1][0] - items[i][0])
            src_dx.append(round(d, 4))
            out_dx.append(round(d * abs(aff["sx"]), 4))

    # ---- caps: all distinct centre-x, adjacent gaps minus the cap length --
    cap_len = None
    centres_x = set()
    cap_rows = []
    for p in caps:
        bb = p.rect_td(src_h)
        cx = 0.5 * (bb[0] + bb[2])
        cy = 0.5 * (bb[1] + bb[3])
        centres_x.add(round(cx, 6))
        cap_rows.append((round(cx, 6), round(cy, 6)))
        cap_len = max(bb[2] - bb[0], bb[3] - bb[1])
    cx_sorted = sorted(centres_x)
    src_centre_gaps = [round(cx_sorted[i + 1] - cx_sorted[i], 4)
                       for i in range(len(cx_sorted) - 1)]
    out_centre_gaps = [round(g * abs(aff["sx"]), 4) for g in src_centre_gaps]
    L = cap_len if cap_len is not None else 0.0
    src_clear = [round(g - L, 4) for g in src_centre_gaps]
    out_clear = [round(g - L, 4) for g in out_centre_gaps]

    # y separation between the caps that overlap horizontally after the reflow
    worst = min(out_clear) if out_clear else None
    y_sep = None
    if worst is not None and cap_rows:
        i = out_clear.index(worst)
        a, b = cx_sorted[i], cx_sorted[i + 1]
        ya = [cy for (cx, cy) in cap_rows if cx == a]
        yb = [cy for (cx, cy) in cap_rows if cx == b]
        if ya and yb:
            y_sep = round(min(abs(u - v) for u in ya for v in yb), 4)

    return {
        "marker_ink_width_by_form_pt": {k: round(v, 4) for k, v in sorted(ink_w.items())},
        "max_marker_ink_width_pt": round(max_ink, 4),
        "marker_group_count": len(clusters),
        "within_group_marker_dx_source_pt": sorted(set(src_dx)),
        "within_group_marker_dx_reflow_pt": sorted(set(out_dx)),
        "min_within_group_marker_dx_source_pt": min(src_dx) if src_dx else None,
        "min_within_group_marker_dx_reflow_pt": min(out_dx) if out_dx else None,
        "cap_length_pt": round(L, 4),
        "distinct_cap_centre_x": len(cx_sorted),
        "min_cap_centre_gap_source_pt": min(src_centre_gaps) if src_centre_gaps else None,
        "min_cap_centre_gap_reflow_pt": min(out_centre_gaps) if out_centre_gaps else None,
        "min_cap_clear_gap_source_pt": min(src_clear) if src_clear else None,
        "min_cap_clear_gap_reflow_pt": min(out_clear) if out_clear else None,
        "worst_cap_pair_y_separation_pt": y_sep,
        "note": ("x-compression shrinks within-group spacing while marker ink and cap "
                 "length stay fixed, so markers and caps overlap MORE after the reflow "
                 "than in the source. A negative clear gap means the two caps overlap "
                 "horizontally. This is reported, not hidden."),
    }
