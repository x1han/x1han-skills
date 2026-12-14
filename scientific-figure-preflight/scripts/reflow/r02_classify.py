# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""r02_classify.py - assign every IR primitive a role from an ordered rule table.

The rules are DATA: a generic, frame-relative default table lives here, and the
spec may replace it with its own ordered list (same named-predicate registry).
No project knowledge appears in any predicate.

N1 fix: R3 (spine) requires the segment to lie ON a frame edge and R4 (grid)
requires it NOT to lie on a frame edge, so the two are disjoint by predicate
rather than only by rule order.

Fails closed on: any UNCLASSIFIED primitive whose bbox overlaps the cell.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Callable

from r01_extract import MarkerPrim, Page, PathPrim, TextBlock


class ClassifyError(Exception):
    """Fail-closed classification error."""


# --------------------------------------------------------------- default rules
#: Ordered, first match wins.  `pred` names a function in PREDICATES.
DEFAULT_RULES: list[dict[str, Any]] = [
    {"id": "R0", "role": "DROP_PAGE_BACKDROP", "layer": 0,
     "pred": "white_fill_area_ge_page"},
    {"id": "R1", "role": "DROP_AXES_BACKDROP", "layer": 0,
     "pred": "white_fill_area_ge_frame"},
    {"id": "R2", "role": "L1_CLIP", "layer": 1, "pred": "paint_n"},
    {"id": "R3", "role": "L1_SPINE", "layer": 1,
     "pred": "two_pt_axis_aligned_on_frame_edge_long"},
    {"id": "R4", "role": "L1_GRID", "layer": 1,
     "pred": "two_pt_axis_aligned_off_frame_edge_full"},
    {"id": "R5", "role": "L2_TICK", "layer": 2, "pred": "two_pt_short_tick"},
    {"id": "R6", "role": "L2_CAP", "layer": 2, "pred": "two_pt_short_cap_on_stem"},
    {"id": "R7", "role": "L1_STEM", "layer": 1, "pred": "two_pt_vertical_strictly_inside"},
    {"id": "R8", "role": "L1_DATA", "layer": 1, "pred": "multi_pt_strictly_inside"},
    {"id": "R9", "role": "L2_MARKER", "layer": 2, "pred": "do_form"},
    {"id": "R10", "role": "L3_TEXT", "layer": 3, "pred": "bt_block"},
]

ROLE_LAYER = {r["role"]: r["layer"] for r in DEFAULT_RULES}

#: role -> stroke-policy family (used only by the "role-tier" stroke policy)
ROLE_FAMILY = {
    "L1_DATA": "data",
    "L1_SPINE": "axes",
    "L1_GRID": "grid",
    "L1_STEM": "error",
    "L2_CAP": "error",
    "L2_TICK": "ticks",
    "L2_MARKER": "marker_stroke",
    "L1_CLIP": "axes",
}


class Ctx:
    """Everything a predicate may look at.  All values are top-down pt."""

    def __init__(self, page: Page, spec: dict):
        self.page = page
        self.spec = spec
        self.tol = float(spec["geom_tolerance_pt"])
        self.fx0, self.fy0, self.fx1, self.fy1 = spec["source_frame_td"]
        self.fw = self.fx1 - self.fx0
        self.fh = self.fy1 - self.fy0
        self.page_area = page.page_w * page.page_h
        self.frame_area = self.fw * self.fh
        self.tick_max = float(spec["tick_max_len_pt"])
        self.cap_max = float(spec["cap_max_len_pt"])
        self.stem_xs: set[float] = set()

    # -- helpers -----------------------------------------------------------
    def near(self, v, t, tol=None):
        return abs(v - t) <= (self.tol if tol is None else tol)

    def on_edge_x(self, x):
        return self.near(x, self.fx0) or self.near(x, self.fx1)

    def on_edge_y(self, y):
        return self.near(y, self.fy0) or self.near(y, self.fy1)

    def inside_frame(self, bb, tol=None):
        t = self.tol if tol is None else tol
        return (bb[0] >= self.fx0 - t and bb[2] <= self.fx1 + t
                and bb[1] >= self.fy0 - t and bb[3] <= self.fy1 + t)

    def strictly_inside_frame(self, bb, tol=0.05):
        return (bb[0] > self.fx0 + tol and bb[2] < self.fx1 - tol
                and bb[1] > self.fy0 + tol and bb[3] < self.fy1 - tol)


def _rect(p: PathPrim, ctx: Ctx):
    return p.rect_td(ctx.page.page_h)


def _pts(p: PathPrim, ctx: Ctx):
    return p.pts_td(ctx.page.page_h)


def path_only(fn):
    """Predicate guard: only PathPrim may reach a path predicate."""
    def wrapper(p, ctx):
        return isinstance(p, PathPrim) and fn(p, ctx)
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _is_white_fill(p: PathPrim):
    f = p.gstate.fill
    if not f:
        return False
    op, vals = f
    if op == "g":
        return len(vals) == 1 and abs(vals[0] - 1.0) < 1e-6
    if op == "rg":
        return len(vals) == 3 and all(abs(c - 1.0) < 1e-6 for c in vals)
    return False


def _axis_aligned(bb, ctx: Ctx):
    horiz = ctx.near(bb[1], bb[3])
    vert = ctx.near(bb[0], bb[2])
    return horiz, vert


def _on_frame_edge_segment(p: PathPrim, bb, ctx: Ctx) -> bool:
    """True when the whole segment lies along one of the four frame edges."""
    pts = _pts(p, ctx)
    if len(pts) != 2:
        return False
    (x0, y0), (x1, y1) = pts
    if ctx.near(y0, y1) and (ctx.near(y0, ctx.fy0) or ctx.near(y0, ctx.fy1)):
        return ctx.near(x0, ctx.fx0) or ctx.near(x0, ctx.fx1) or \
            ctx.near(x1, ctx.fx0) or ctx.near(x1, ctx.fx1)
    if ctx.near(x0, x1) and (ctx.near(x0, ctx.fx0) or ctx.near(x0, ctx.fx1)):
        return ctx.near(y0, ctx.fy0) or ctx.near(y0, ctx.fy1) or \
            ctx.near(y1, ctx.fy0) or ctx.near(y1, ctx.fy1)
    return False


def _len(bb):
    return max(bb[2] - bb[0], bb[3] - bb[1])


# ------------------------------------------------------------------ predicates
@path_only
def p_white_fill_area_ge_page(p, ctx: Ctx) -> bool:
    if p.paint not in ("f", "F", "f*") or not _is_white_fill(p):
        return False
    bb = _rect(p, ctx)
    return (bb[2] - bb[0]) * (bb[3] - bb[1]) >= 0.90 * ctx.page_area


@path_only
def p_white_fill_area_ge_frame(p, ctx: Ctx) -> bool:
    if p.paint not in ("f", "F", "f*") or not _is_white_fill(p):
        return False
    bb = _rect(p, ctx)
    return (bb[2] - bb[0]) * (bb[3] - bb[1]) >= 0.90 * ctx.frame_area


@path_only
def p_paint_n(p, ctx: Ctx) -> bool:
    return p.paint == "n"


@path_only
def p_spine(p, ctx: Ctx) -> bool:
    if p.n_pts != 2 or p.paint not in ("S", "s", "B", "B*", "b", "b*"):
        return False
    bb = _rect(p, ctx)
    horiz, vert = _axis_aligned(bb, ctx)
    if not (horiz or vert):
        return False
    if not _on_frame_edge_segment(p, bb, ctx):
        return False
    return _len(bb) >= 0.5 * (ctx.fw if horiz else ctx.fh)


@path_only
def p_grid(p, ctx: Ctx) -> bool:
    if p.n_pts != 2 or p.paint not in ("S", "s", "B", "B*", "b", "b*"):
        return False
    bb = _rect(p, ctx)
    horiz, vert = _axis_aligned(bb, ctx)
    if not (horiz or vert):
        return False
    if _on_frame_edge_segment(p, bb, ctx):
        return False
    if not ctx.inside_frame(bb):
        return False
    return _len(bb) >= 0.98 * (ctx.fw if horiz else ctx.fh)


@path_only
def p_tick(p, ctx: Ctx) -> bool:
    if p.n_pts != 2 or p.paint not in ("S", "s", "B", "B*", "b", "b*"):
        return False
    bb = _rect(p, ctx)
    horiz, vert = _axis_aligned(bb, ctx)
    if not (horiz or vert):
        return False
    if _len(bb) > ctx.tick_max:
        return False
    pts = _pts(p, ctx)
    (x0, y0), (x1, y1) = pts
    e0 = ctx.on_edge_x(x0) or ctx.on_edge_y(y0)
    e1 = ctx.on_edge_x(x1) or ctx.on_edge_y(y1)
    if e0 == e1:
        return False
    seg = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
    return not ctx.inside_frame(seg)


@path_only
def p_cap(p, ctx: Ctx) -> bool:
    if p.n_pts != 2 or p.paint not in ("S", "s", "B", "B*", "b", "b*"):
        return False
    bb = _rect(p, ctx)
    horiz, _vert = _axis_aligned(bb, ctx)
    if not horiz:
        return False
    if _len(bb) > ctx.cap_max:
        return False
    if not ctx.strictly_inside_frame(bb):
        return False
    mx = round(0.5 * (bb[0] + bb[2]), 3)
    return mx in ctx.stem_xs


@path_only
def p_stem(p, ctx: Ctx) -> bool:
    if p.n_pts != 2 or p.paint not in ("S", "s", "B", "B*", "b", "b*"):
        return False
    bb = _rect(p, ctx)
    _horiz, vert = _axis_aligned(bb, ctx)
    return bool(vert) and ctx.strictly_inside_frame(bb)


@path_only
def p_data(p, ctx: Ctx) -> bool:
    if p.n_pts < 3 or p.paint not in ("S", "s", "B", "B*", "b", "b*"):
        return False
    return ctx.strictly_inside_frame(_rect(p, ctx))


def p_do_form(p, ctx: Ctx) -> bool:
    return isinstance(p, MarkerPrim)


def p_bt_block(p, ctx: Ctx) -> bool:
    return isinstance(p, TextBlock)


PREDICATES: dict[str, Callable[[Any, Ctx], bool]] = {
    "white_fill_area_ge_page": p_white_fill_area_ge_page,
    "white_fill_area_ge_frame": p_white_fill_area_ge_frame,
    "paint_n": p_paint_n,
    "two_pt_axis_aligned_on_frame_edge_long": p_spine,
    "two_pt_axis_aligned_off_frame_edge_full": p_grid,
    "two_pt_short_tick": p_tick,
    "two_pt_short_cap_on_stem": p_cap,
    "two_pt_vertical_strictly_inside": p_stem,
    "multi_pt_strictly_inside": p_data,
    "do_form": p_do_form,
    "bt_block": p_bt_block,
}


# ------------------------------------------------------------------- cell test
def in_cell(prim, ctx: Ctx) -> bool:
    cell = ctx.spec["source_cell_td"]
    t = ctx.tol
    if isinstance(prim, PathPrim):
        bb = prim.rect_td(ctx.page.page_h)
        if bb is None:
            return False
        return (bb[2] >= cell[0] - t and bb[0] <= cell[2] + t
                and bb[3] >= cell[1] - t and bb[1] <= cell[3] + t)
    if isinstance(prim, MarkerPrim):
        ax, ay = ctx.page.td(prim.anchor)
        return (cell[0] - t <= ax <= cell[2] + t and cell[1] - t <= ay <= cell[3] + t)
    if isinstance(prim, TextBlock):
        o = prim.first_origin
        if o is None:
            return False
        ox, oy = ctx.page.td(o)
        return (cell[0] - t <= ox <= cell[2] + t and cell[1] - t <= oy <= cell[3] + t)
    return False


def _match_overrides(prim, ctx: Ctx) -> dict | None:
    for ov in ctx.spec["classification_overrides"]:
        m = ov["match"]
        ok = True
        for k, v in m.items():
            if k == "paint":
                ok = ok and getattr(prim, "paint", None) == v
            elif k == "n_pts":
                ok = ok and getattr(prim, "n_pts", None) == v
            elif k == "role":
                ok = ok and getattr(prim, "role", None) == v
            elif k == "index":
                ok = ok and getattr(prim, "idx", None) == v
            elif k == "name":
                ok = ok and getattr(prim, "name", None) == v
            elif k == "text":
                ok = ok and getattr(prim, "text", None) == v
            else:
                ok = False
        if ok:
            return ov
    return None


def classify(page: Page, spec: dict) -> dict:
    ctx = Ctx(page, spec)
    rules = spec.get("classification_rules") or DEFAULT_RULES
    for r in rules:
        if r["pred"] not in PREDICATES:
            raise ClassifyError(f"rule {r['id']}: unknown predicate {r['pred']!r}")

    cell_prims = [e[1] for e in page.events
                  if e[0] in ("path", "do", "text") and in_cell(e[1], ctx)]
    cell_paths = [p for p in cell_prims if isinstance(p, PathPrim)]

    # stem pre-pass (in-cell only, so it is deterministic and auditable)
    ctx.stem_xs = set()
    for p in cell_paths:
        if p.n_pts != 2 or p.paint not in ("S", "s", "B", "B*", "b", "b*"):
            continue
        bb = p.rect_td(page.page_h)
        if not ctx.strictly_inside_frame(bb):
            continue
        if ctx.near(bb[0], bb[2]):
            ctx.stem_xs.add(round(0.5 * (bb[0] + bb[2]), 3))

    counts: Counter = Counter()
    unclassified: list = []
    second_rules: list = []
    override_hits: list = []

    for prim in cell_prims:
        matches = [r for r in rules if PREDICATES[r["pred"]](prim, ctx)]
        ov = _match_overrides(prim, ctx)
        if ov is not None:
            prim.role = ov["role"]
            override_hits.append({"index": prim.idx, "role": ov["role"],
                                  "reason": ov["reason"], "match": ov["match"]})
        elif matches:
            prim.role = matches[0]["role"]
            others = [r["id"] for r in matches[1:] if r["role"] != matches[0]["role"]]
            prim.second_rule = others[0] if others else None
            if others:
                second_rules.append({
                    "index": prim.idx, "kind": type(prim).__name__,
                    "winning": f"{matches[0]['id']}:{matches[0]['role']}",
                    "also": [f"{r['id']}:{r['role']}" for r in matches[1:]
                             if r["role"] != matches[0]["role"]],
                })
        else:
            prim.role = "UNCLASSIFIED"
        counts[prim.role] += 1

    for prim in cell_prims:
        if prim.role == "UNCLASSIFIED":
            detail = {"index": prim.idx, "kind": type(prim).__name__}
            if isinstance(prim, PathPrim):
                detail.update({"paint": prim.paint,
                               "bbox_td": list(prim.rect_td(page.page_h)),
                               "n_pts": prim.n_pts,
                               "ctor_ops": [o for o, _ in prim.ctor_ops],
                               "lw": prim.gstate.lw})
            unclassified.append(detail)

    # tick major/minor subrole
    maj = float(spec["major_tick_length_pt"])
    mnr = float(spec["minor_tick_length_pt"])
    tick_classes = Counter()
    for prim in cell_prims:
        if isinstance(prim, PathPrim) and prim.role == "L2_TICK":
            bb = prim.rect_td(page.page_h)
            L = _len(bb)
            prim.subrole = "major" if abs(L - maj) <= abs(L - mnr) else "minor"
            tick_classes[(prim.subrole, round(L, 4))] += 1

    # N3: text blocks near the cell but excluded by geometry
    nb = float(spec["neighbourhood_pt"])
    cell = spec["source_cell_td"]
    near_outside = []
    for tb in page.text_blocks:
        if in_cell(tb, ctx):
            continue
        bb = tb.bbox(page.fonts)
        if bb is None:
            continue
        bx0, bx1 = bb[0], bb[2]
        by0, by1 = page.page_h - bb[3], page.page_h - bb[1]
        if (bx1 >= cell[0] - nb and bx0 <= cell[2] + nb
                and by1 >= cell[1] - nb and by0 <= cell[3] + nb):
            near_outside.append({
                "bt_index": tb.idx, "text": tb.text,
                "origin_td": [round(v, 4) for v in page.td(tb.first_origin)],
                "bbox_td": [round(bx0, 4), round(by0, 4), round(bx1, 4), round(by1, 4)],
            })

    return {
        "ctx": ctx,
        "rules": rules,
        "cell_prims": cell_prims,
        "role_counts": dict(counts),
        "unclassified": unclassified,
        "second_rules": second_rules,
        "override_hits": override_hits,
        "tick_classes": {f"{k[0]}@{k[1]}": v for k, v in tick_classes.items()},
        "near_outside_text": near_outside,
        "stem_xs": sorted(ctx.stem_xs),
    }


def assert_clean(result: dict) -> None:
    if result["unclassified"]:
        raise ClassifyError(
            f"{len(result['unclassified'])} UNCLASSIFIED primitive(s) in the cell: "
            f"{result['unclassified'][:3]}")
    if not result["cell_prims"]:
        raise ClassifyError("zero primitives in the declared cell (nothing to reflow)")
