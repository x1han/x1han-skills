# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""r07_emit.py - one ordered rewrite of the source stream into the output page.

The emitter walks the source event stream ONCE and rewrites each op in place.
"Layer 1/2/3" selects the TRANSFORM, never the emission order, so paint order,
q/Q nesting and clip scoping are preserved 1:1 (PLAN 1.2).

`cm` is dropped: every coordinate is already in device space, so the output has
a uniform identity CTM and no page-level transform.

`w` is NOT replayed from the source stream; it is emitted per primitive from the
re-tiered width, so a role-dependent policy can never be defeated by a shared
source width.  `d` is treated the same way (T07): the source `d` operator is
dropped and the dash is emitted per stroked primitive from that primitive's
device-space `gstate.dash`, so a dash can never leak from one primitive into
the next one through the shared stream-level graphics state.

Fails closed on: a missing resource, an unreferenced emitted resource, an
unknown event kind.
"""
from __future__ import annotations

import os

import pikepdf

from r01_extract import (FormName, MarkerPrim, Page, PathPrim, TextBlock,
                          _plain_resource_value)
from r04_layer1 import (STROKE_PAINTS, Layer1Error, from_td,
                        normalise_paint, retier, rewrite_ctor_ops)
from r05_layer2 import cap_emission, marker_emission, tick_emission
from r06_layer3 import attach_font


class EmitError(Exception):
    """Fail-closed emission error."""


# PDF 1.4 transparency keys.  NOTE: vcommon.py carries its own copy of this
# table for the verification check, on purpose - the check must not be able to
# be satisfied by the writer's own logic.
TRANSPARENCY_1_4_KEYS = ("/CA", "/ca", "/AIS", "/BM", "/SMask")

#: E9: the ONLY ExtGState keys carried from the source into the output.  The
#: old generic `_rebuild` fell through `float(obj)` -> TypeError -> `return obj`,
#: so a `pikepdf.Stream` from the SOURCE pdf was assigned verbatim into the
#: output document.  Dropping `/CA` would render the gridlines opaque and v02
#: check 7 only catches it after the fact, so the whitelist fails closed.
#: T19: `/SA` (stroke adjustment) is a PDF 1.3 key and is carried through; it
#: is deliberately NOT added to `vcommon.TRANSPARENCY_1_4_KEYS`, because a 1.3
#: key does not require a 1.4 header.
EXTGSTATE_KEY_WHITELIST = (
    "/Type", "/CA", "/ca", "/AIS", "/BM", "/SMask",
    "/LW", "/LC", "/LJ", "/ML", "/D", "/RI", "/OP", "/op", "/OPM", "/SA",
)

#: S6: the minimum effective contrast an L1_GRID stroke must keep against the
#: declared backdrop.  contrast = alpha * (backdrop - ink).
#:
#: Two regimes:
#:   * `alpha >= MIN_GRID_EFFECTIVE_CONTRAST`: the INK is darkened, in the
#:     source's own colour space, to `backdrop - FLOOR / alpha`.  The alpha is
#:     data-faithful to the source and is never raised, and darkening the ink
#:     keeps a coloured gridline's hue.
#:   * `0 < alpha < MIN_GRID_EFFECTIVE_CONTRAST`: no ink reaches the floor, not
#:     even pure black (which gives `alpha * backdrop`).  The floor is then met
#:     by BOTH setting the ink to 0.0 AND raising the alpha to
#:     `alpha' = FLOOR / backdrop`; the two are one decision, never independent.
#:     The cost is the hue of a coloured gridline, which is unavoidable here and
#:     is recorded in the audit.  `alpha' > 1.0` is refused.
#:   * `alpha <= 0`: skipped outright; the floor does not apply.
MIN_GRID_EFFECTIVE_CONTRAST = 0.12

#: suffix of an ExtGState derived from a source ExtGState with `/CA` overwritten.
DERIVED_GS_SUFFIX = "_AFLOOR"


def _stroke_grey(colour):
    """Device grey of a recorded stroke colour, or None when unknowable."""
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


def _colour_op_line(colour, luma=None):
    """PDF stroke-colour operator for a recorded colour.

    `luma=None` re-emits the source operator verbatim.  Otherwise the colour is
    darkened to that Rec.709 luma **in its own colour space**, so hue survives:
    RGB components scale linearly in luma, and for CMYK only K rises (luma is
    `(1-k) * luma_at_k0`, also linear).  Emitting a bare `G` instead would
    destroy a coloured gridline's hue.  Returns None when the colour is not one
    the engine understands.

    T09: a PURE-K CMYK colour (`C = M = Y = 0`) carries no hue at all, so it is
    emitted as `G`/`g` with the equivalent grey `1 - K` instead of `K`/`k`.
    That is scoped to THIS function on purpose: the gstate passthrough still
    replays the source operators verbatim, so nothing else in the stream
    changes.
    """
    if not colour:
        return None
    op, vals = colour[0], colour[1]
    if not vals or not all(isinstance(v, (int, float)) for v in vals):
        return None
    v = [float(x) for x in vals]
    if op in ("G", "g") and len(v) == 1:
        g = v[0] if luma is None else max(0.0, min(1.0, luma))
        return f"{fmt(g)} {op}"
    if op in ("RG", "rg") and len(v) == 3:
        if luma is None:
            return f"{fmt(v[0])} {fmt(v[1])} {fmt(v[2])} {op}"
        src = 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
        if src <= 0.0:
            return None
        f = luma / src
        return (f"{fmt(max(0.0, min(1.0, f * v[0])))} "
                f"{fmt(max(0.0, min(1.0, f * v[1])))} "
                f"{fmt(max(0.0, min(1.0, f * v[2])))} {op}")
    if op in ("K", "k") and len(v) == 4:
        if all(abs(c) <= 0.0 for c in v[:3]):
            # T09: pure K has no hue to preserve; DeviceGray is the exact
            # equivalent and is what a 1.3-era consumer renders anyway.
            grey_op = "G" if op == "K" else "g"
            g = (1.0 - v[3]) if luma is None else max(0.0, min(1.0, luma))
            return f"{fmt(g)} {grey_op}"
        if luma is None:
            return f"{fmt(v[0])} {fmt(v[1])} {fmt(v[2])} {fmt(v[3])} {op}"
        l0 = 0.2126 * (1.0 - v[0]) + 0.7152 * (1.0 - v[1]) + 0.0722 * (1.0 - v[2])
        if l0 <= 0.0:
            return None
        k = 1.0 - luma / l0
        return (f"{fmt(v[0])} {fmt(v[1])} {fmt(v[2])} "
                f"{fmt(max(0.0, min(1.0, k)))} {op}")
    return None


def _stroke_alpha(page: Page, gs_name) -> float:
    """`/CA` of the ExtGState in force at a stroke; 1.0 when there is none."""
    if not gs_name:
        return 1.0
    gs = page.extgstates.get(str(gs_name), {})
    try:
        return float(gs.get("/CA", 1.0))
    except (TypeError, ValueError):
        return 1.0


def _grid_floor(prim: PathPrim, page: Page, backdrop: float) -> dict:
    """Decide how one gridline meets the effective-contrast floor.

    Returns a dict with `source_ink`, `emitted_ink`, `source_alpha`,
    `emitted_alpha`, `alpha_raised` and `hue_lost`.  The three regimes are
    documented at MIN_GRID_EFFECTIVE_CONTRAST; note that `emitted_ink == 0.0`
    and `emitted_alpha == FLOOR / backdrop` are ONE decision and are never
    taken independently of each other.
    """
    ink = _stroke_grey(prim.gstate.stroke)
    alpha = _stroke_alpha(page, prim.gstate.gs)
    out = {"source_ink": ink, "emitted_ink": ink, "source_alpha": alpha,
           "emitted_alpha": alpha, "alpha_raised": False, "hue_lost": False}
    if ink is None:
        return out
    if alpha <= 0.0:
        # A fully transparent gridline is invisible whatever the ink, so
        # darkening cannot raise its contrast and the floor does not apply.
        return out
    if alpha * (backdrop - ink) >= MIN_GRID_EFFECTIVE_CONTRAST - 1e-12:
        return out
    if alpha >= MIN_GRID_EFFECTIVE_CONTRAST:
        # Darken the ink in the source's own colour space; the alpha is
        # data-faithful and is never raised.  This is strictly better than
        # touching the alpha because the hue survives.
        out["emitted_ink"] = max(0.0, backdrop - MIN_GRID_EFFECTIVE_CONTRAST / alpha)
        return out
    # 0 < alpha < FLOOR: no ink reaches the floor, not even pure black.
    alpha_prime = MIN_GRID_EFFECTIVE_CONTRAST / backdrop
    if alpha_prime > 1.0:
        raise EmitError(
            f"gridline {prim.idx} has stroke alpha {alpha:.6f}; the "
            f"{MIN_GRID_EFFECTIVE_CONTRAST:.0%} effective-contrast floor needs "
            f"alpha' = {MIN_GRID_EFFECTIVE_CONTRAST}/{backdrop} = {alpha_prime:.6f} "
            f"which exceeds 1.0 and is therefore unreachable at any ink. Set "
            f"`drop_gridlines: true` to drop the gridlines instead.")
    out["emitted_ink"] = 0.0
    out["emitted_alpha"] = alpha_prime
    out["alpha_raised"] = True
    # Forcing the ink to 0 destroys a coloured gridline's hue.  This is
    # unavoidable in this regime and is recorded so the audit says so.
    out["hue_lost"] = prim.gstate.stroke is not None and \
        prim.gstate.stroke[0] not in ("G", "g")
    return out


def _grid_floor_ink(prim: PathPrim, page: Page, backdrop: float):
    """(source_ink, emitted_ink) for a gridline under the contrast floor.

    Thin wrapper over `_grid_floor`, which owns the joint ink/alpha decision.
    """
    r = _grid_floor(prim, page, backdrop)
    return r["source_ink"], r["emitted_ink"]


def fmt(v) -> str:
    s = f"{float(v):.9f}".rstrip("0").rstrip(".")
    if s in ("", "-0"):
        return "0"
    return s


def _dash_line(dash) -> str:
    """PDF `d` operator line for a recorded (array, phase) dash.

    T07: `None` means the primitive carries no dash, and is emitted as the
    explicit `[] 0 d` so the stream-level dash can never leak in from a
    neighbouring primitive.
    """
    if not dash:
        return "[] 0 d"
    arr, phase = dash
    arr = [float(v) for v in arr]
    return f"[{' '.join(fmt(v) for v in arr)}] {fmt(phase)} d"


def _ctor_points(ctor_ops):
    """Flatten emitted ctor ops into a flat list of (x, y) device points."""
    pts = []
    for op, p in ctor_ops:
        if op == "h":
            continue
        if op == "re":
            x, y, w, h = p[0]
            pts.extend([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
        else:
            pts.extend(p)
    return pts


def _ctor_lines(ctor_ops) -> list[str]:
    out = []
    for op, pts in ctor_ops:
        if op == "h":
            out.append("h")
        elif op == "re":
            x, y, w, h = pts[0]
            out.append(f"{fmt(x)} {fmt(y)} {fmt(w)} {fmt(h)} re")
        else:
            coords = " ".join(fmt(c) for p in pts for c in p)
            out.append(f"{coords} {op}")
    return out


def _fmt_operand(v) -> str:
    if isinstance(v, pikepdf.Name):
        return str(v)
    if isinstance(v, str):
        return v if v.startswith("/") else "(" + v.replace("\\", "\\\\") \
            .replace("(", "\\(").replace(")", "\\)") + ")"
    if isinstance(v, pikepdf.String):
        return "(" + str(v).replace("\\", "\\\\").replace("(", "\\(") \
            .replace(")", "\\)") + ")"
    if isinstance(v, (pikepdf.Array, list, tuple)):
        return "[" + " ".join(_fmt_operand(x) for x in v) + "]"
    if isinstance(v, bool):
        return "true" if v else "false"
    try:
        return fmt(float(v))
    except (TypeError, ValueError):
        return str(v)


def _op_lines(op, operands) -> list[str]:
    parts = [_fmt_operand(v) for v in operands]
    return [" ".join(parts + [op]).strip()]


def _copy_extgstate_value(pdf, value, name: str, key: str):
    """Copy one whitelisted ExtGState value into `pdf`.

    Scalars are rebuilt as fresh direct objects; anything structural (array,
    dictionary, stream) is routed through `pdf.copy_foreign` so it is owned by
    the OUTPUT document.  E9: the old generic rebuild returned the SOURCE
    object verbatim whenever `float(obj)` raised, which handed a source
    `pikepdf.Stream` straight to the output document.

    The plain-Python branch handles what `r01_extract._form_resources` now
    carries: the value TYPES survive (`bool`, `int`/`float`, `FormName`, list,
    dict), so a form-local `/AIS true` and `/D [3 2]` are rebuilt as a PDF
    boolean and a PDF array instead of the strings the old `str(v)` produced.
    """
    import pikepdf
    if isinstance(value, pikepdf.Name):
        return pikepdf.Name(str(value))
    if isinstance(value, pikepdf.String):
        return pikepdf.String(str(value))
    if isinstance(value, bool):
        return value
    if isinstance(value, FormName):
        # A Name carried as plain Python; MUST be tested before `str`, because
        # `FormName` IS a `str`.
        return pikepdf.Name(str(value))
    if isinstance(value, str):
        # A genuine text string from the source; a leading "/" is the old
        # stringified-Name fallback and is kept for backwards compatibility.
        if value.startswith("/"):
            return pikepdf.Name(value)
        if value in ("true", "false"):
            return value == "true"
        try:
            return float(value)
        except ValueError:
            return pikepdf.String(value)
    if isinstance(value, (pikepdf.Array, pikepdf.Dictionary, pikepdf.Stream)):
        try:
            return pdf.copy_foreign(value)
        except Exception:
            # A DIRECT array/dictionary (the usual case for `/D [3 2]`) is not an
            # indirect object, so `copy_foreign` refuses it.  Rebuild it natively
            # from its own elements instead.  A stream is always indirect, so
            # this fallback never applies to one.
            if isinstance(value, pikepdf.Stream):
                raise EmitError(
                    f"ExtGState {name}: value of {key} is a stream that cannot "
                    f"be copied into the output document") from None
            if isinstance(value, pikepdf.Array):
                return pikepdf.Array([
                    _copy_extgstate_value(pdf, v, name, key) for v in value])
            d = pikepdf.Dictionary()
            for k, v in value.items():
                d[pikepdf.Name(str(k))] = _copy_extgstate_value(pdf, v, name, key)
            return d
    if isinstance(value, (list, tuple)):
        return pikepdf.Array([
            _copy_extgstate_value(pdf, v, name, key) for v in value])
    if isinstance(value, dict):
        d = pikepdf.Dictionary()
        for k, v in value.items():
            d[pikepdf.Name(str(k))] = _copy_extgstate_value(pdf, v, name, key)
        return d
    if isinstance(value, int):
        # `/OPM` is an INTEGER in the PDF spec; `float()` would write "1.0".
        return int(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        raise EmitError(
            f"ExtGState {name}: value of {key} has an unsupported type "
            f"{type(value).__name__}") from None


def _same_extgstate(a, b) -> bool:
    """True when two plain-Python ExtGState maps carry the same definition.

    Both sides come from `r01_extract._plain_resource_value`, so numbers are
    `int`/`float`, names are `FormName` and arrays are lists; a plain `==` is
    therefore an exact comparison.  `/Type` is ignored: a Form may omit the
    optional `/Type /ExtGState` entry that the page resource carries, and that
    omission cannot change what the state DOES.
    """
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    da = {k: v for k, v in a.items() if k != "/Type"}
    db = {k: v for k, v in b.items() if k != "/Type"}
    return da == db


def _rebuild_extgstate(pdf, obj, name: str):
    """Rebuild a source ExtGState as a fresh object in `pdf`, whitelisted.

    A marker Form's own ExtGState arrives as a plain mapping (T12), a page
    ExtGState as a `pikepdf.Dictionary`; both go through the same whitelist.
    """
    import pikepdf
    if isinstance(obj, pikepdf.Dictionary):
        items = list(obj.items())
    elif isinstance(obj, dict):
        items = list(obj.items())
    else:
        raise EmitError(f"ExtGState {name}: expected a dictionary, got "
                        f"{type(obj).__name__}")
    d = pikepdf.Dictionary()
    for k, v in items:
        key = str(k)
        if key not in EXTGSTATE_KEY_WHITELIST:
            raise EmitError(
                f"ExtGState {name}: key {key} is not in the emitted whitelist "
                f"{list(EXTGSTATE_KEY_WHITELIST)}")
        d[pikepdf.Name(key)] = _copy_extgstate_value(pdf, v, name, key)
    return d


def output_rect(spec: dict, aff: dict) -> dict:
    """MediaBox (PDF bottom-up) and the frame the emitted content lives in.

    Every emitted page is ZERO-ORIGIN: `/MediaBox` and `/CropBox` are both
    `[0, 0, W, H]`.  For `out_page == "cell"` the box is the LOCAL window
    `[0, 0, rect_w, rect_h]` and the content is re-expressed in that local
    frame by `r04_layer1.from_td`:

        x_pdf = x_delivered - origin_x
        y_pdf = out_h - y_delivered

    which is a pure ORIGIN change with NO `cm` operator, so the emitted content
    stream keeps the identity matrix.  (`q 1 0 0 1 -llx -lly cm` would be the
    cheap alternative and is explicitly refused by the author.)

    `out_h` is a y-FLIP CONSTANT - the PDF y that maps to top-down 0 - and is
    NOT a box height: for a cell build the box height is
    `rect_td[3] - rect_td[1]`, which differs from `out_h` by `rect_td[1]`.
    `rect_td` stays the DELIVERED-PAGE rect for traceability; `rect_td_local`
    is the rect in the emitted file's own frame.
    """
    page_w, page_h = spec["delivered_page_size_pt"]
    if spec["out_page"] == "delivered":
        return {"mediabox": [0.0, 0.0, float(page_w), float(page_h)],
                "rect_td": [0.0, 0.0, float(page_w), float(page_h)],
                "rect_td_local": [0.0, 0.0, float(page_w), float(page_h)],
                "out_h": float(page_h),
                "origin_x": 0.0,
                "delivered_origin_pt": [0.0, 0.0]}
    x0, y0, x1, y1 = spec["source_cell_td"]
    tx0 = aff["sx"] * x0 + aff["tx"]
    ty0 = aff["sy"] * y0 + aff["ty"]
    tx1 = aff["sx"] * x1 + aff["tx"]
    ty1 = aff["sy"] * y1 + aff["ty"]
    rect_td = [min(tx0, tx1), min(ty0, ty1), max(tx0, tx1), max(ty0, ty1)]
    w = rect_td[2] - rect_td[0]
    h = rect_td[3] - rect_td[1]
    return {"mediabox": [0.0, 0.0, w, h],
            "rect_td": rect_td,
            "rect_td_local": [0.0, 0.0, w, h],
            "out_h": float(rect_td[3]),
            "origin_x": float(rect_td[0]),
            "delivered_origin_pt": [float(rect_td[0]),
                                    float(page_h - rect_td[3])]}


def build_emission(page: Page, spec: dict, aff: dict, cls: dict, stroke_tbl: dict,
                   text_plan: dict, text_resolved: dict, out_h: float,
                   origin_x: float) -> dict:
    """Produce the ordered op list plus the per-primitive emission log.

    `origin_x` is REQUIRED (no default): a missed call site must be a TypeError
    rather than a silently under-subtracted, wrong file.
    """
    src_h = page.page_h
    cell_prims = cls["cell_prims"]
    in_cell_ids = {id(p) for p in cell_prims}
    frame = spec["source_frame_td"]
    drop_grid = bool(spec.get("drop_gridlines", False))
    backdrop = float(spec["contrast_backdrop_grey"])

    # ---- per-primitive Layer-2 emissions ---------------------------------
    l2: dict[int, dict] = {}
    for p in cell_prims:
        if isinstance(p, MarkerPrim):
            l2[id(p)] = marker_emission(p, aff, src_h, out_h, origin_x, spec)
        elif isinstance(p, PathPrim) and p.role == "L2_CAP":
            l2[id(p)] = cap_emission(p, aff, src_h, out_h, origin_x, spec)
        elif isinstance(p, PathPrim) and p.role == "L2_TICK":
            l2[id(p)] = tick_emission(p, aff, src_h, out_h, origin_x, spec, frame)

    text_records = {r["bt_index"]: r for r in text_resolved["records"]}
    pruned_ids = {d["bt_index"] for d in text_plan["dropped"]}

    def emits(ev) -> bool:
        kind, payload = ev
        if kind not in ("path", "do", "text"):
            return False
        if id(payload) not in in_cell_ids:
            return False
        if kind == "path" and payload.role.startswith("DROP_"):
            return False
        if drop_grid and kind == "path" and payload.role == "L1_GRID":
            return False
        if kind == "text" and payload.idx in pruned_ids:
            return False
        if kind == "text" and payload.idx not in text_records:
            return False
        return True

    # ---- scope liveness pre-pass ----------------------------------------
    live: dict[int, bool] = {}
    stack_idx: list[int] = []
    for i, ev in enumerate(page.events):
        if ev[0] == "q":
            live[i] = False
            stack_idx.append(i)
        elif ev[0] == "Q":
            if stack_idx:
                stack_idx.pop()
        elif emits(ev):
            for k in stack_idx:
                live[k] = True

    # Only ExtGStates that some EMITTED primitive actually uses are emitted, so
    # a dropped primitive (e.g. the white axes backdrop) cannot leave a dead
    # resource and a dead `gs` operator behind.
    used_gs_names: set[str] = set()
    for p in cell_prims:
        if isinstance(p, PathPrim):
            kind = "path"
        elif isinstance(p, MarkerPrim):
            kind = "do"
        else:
            kind = "text"
        if not emits((kind, p)):
            continue
        gs = getattr(getattr(p, "gstate", None), "gs", None)
        if gs:
            used_gs_names.add(str(gs))

    # ---- ordered rewrite -------------------------------------------------
    lines: list[str] = []
    log: list[dict] = []
    used_gs: set[str] = set()
    #: T08: ExtGStates DERIVED from a source ExtGState with `/CA` overwritten.
    #: `write_pdf` builds them from the source object, so the shared object for
    #: the SOURCE name stays a separate dictionary and no other primitive that
    #: uses it is touched.
    derived_gs: dict[str, dict] = {}
    #: T12: ExtGStates a marker Form declares in its OWN /Resources.  They are
    #: not in the page resources, so they are carried here and written by
    #: `write_pdf`.
    form_gs: dict[str, dict] = {}
    used_fonts: dict[int, str] = {}
    skip_depth = 0
    font_counter = 0
    font_res_for_key: dict[str, str] = {}
    key_to_res: dict[str, str] = {}

    for i, ev in enumerate(page.events):
        kind, payload = ev
        if kind == "q":
            if skip_depth > 0:
                skip_depth += 1
            elif live.get(i, False):
                lines.append("q")
            else:
                skip_depth = 1
            continue
        if kind == "Q":
            if skip_depth > 0:
                skip_depth -= 1
            else:
                lines.append("Q")
            continue
        if skip_depth > 0:
            continue
        if kind == "cm":
            continue
        if kind == "gstate":
            op, operands = payload
            if op == "w":
                continue                     # re-emitted per primitive
            if op == "d":
                continue                     # T07: re-emitted per primitive
            if op == "gs":
                if str(operands[0]) not in used_gs_names:
                    continue                 # no emitted primitive uses it
                used_gs.add(str(operands[0]))
            lines.extend(_op_lines(op, operands))
            continue
        if kind == "path":
            if not emits(ev):
                continue
            p: PathPrim = payload
            stroked = p.paint in STROKE_PAINTS
            # E8 / T18: a missing line width must surface as an EmitError - but
            # only for a primitive that is actually STROKED.  A fill-only or
            # no-op path with `lw=None` used to raise a bare float(None)
            # TypeError that escaped reflow_panel's `except EmitError` and
            # reached the top-level handler as a traceback with exit 3.
            w = None
            if p.gstate.lw is not None:
                try:
                    w = retier(p, float(p.gstate.lw), spec, aff)
                except Layer1Error as e:
                    raise EmitError(str(e)) from None
            elif stroked:
                raise EmitError(f"path {p.idx} ({p.role}) is painted with {p.paint!r} "
                                f"but has no line width; the re-tiered width cannot "
                                f"be computed")
            if w is not None:
                lines.append(f"{fmt(w)} w")
            if stroked:
                # T07: the dash comes from THIS primitive's device-space
                # `gstate.dash`, never from the shared stream-level state.
                lines.append(_dash_line(p.gstate.dash))
            if p.role in ("L2_CAP", "L2_TICK"):
                e = l2[id(p)]
                lines.extend(_ctor_lines(e["emitted_ctor_ops_pdf"]))
                lines.append(e["paint"])
                log.append({"kind": e["kind"], "role": p.role,
                            "source_index": p.idx,
                            "emitted_width_pt": w,
                            "emitted_ink_grey": _stroke_grey(p.gstate.stroke),
                            "emitted_alpha": _stroke_alpha(page, p.gstate.gs),
                            "detail": e})
            else:
                ctor = rewrite_ctor_ops(p, aff, src_h, out_h, origin_x)
                floor = None
                if p.role == "L1_GRID":
                    floor = _grid_floor(p, page, backdrop)
                    src_ink, emit_ink = floor["source_ink"], floor["emitted_ink"]
                else:
                    src_ink = emit_ink = _stroke_grey(p.gstate.stroke)
                darken = (src_ink is not None and emit_ink is not None
                          and abs(emit_ink - src_ink) > 1e-12)
                alpha_raised = bool(floor is not None and floor["alpha_raised"])
                pre: list[str] = []
                post: list[str] = []
                if darken:
                    # Darken IN THE SOURCE'S COLOUR SPACE so a coloured
                    # gridline keeps its hue, and restore the ORIGINAL operator
                    # afterwards -- restoring a bare `G` would repaint every
                    # later primitive in the enclosing scope grey.
                    dark_line = _colour_op_line(p.gstate.stroke, emit_ink)
                    src_line = _colour_op_line(p.gstate.stroke)
                    if dark_line is None or src_line is None:
                        raise EmitError(
                            f"gridline {p.idx} has a stroke colour the floor "
                            f"cannot darken: {p.gstate.stroke!r}")
                    pre.append(dark_line)
                    post.append(src_line)
                if alpha_raised:
                    # T08: the alpha floor is met by a DERIVED ExtGState built
                    # from the source object with `/CA` overwritten, so the
                    # shared object for the source name is untouched.
                    src_gs = p.gstate.gs
                    if not src_gs:
                        raise EmitError(
                            f"gridline {p.idx} needs the alpha floor but has no "
                            f"ExtGState in force; the derived state has nothing "
                            f"to be derived from")
                    derived_name = f"{src_gs}{DERIVED_GS_SUFFIX}"
                    if derived_name in used_gs_names:
                        raise EmitError(
                            f"derived ExtGState {derived_name} collides with a source "
                            f"resource name; refusing to shadow it")
                    prev = derived_gs.get(derived_name)
                    if prev is not None and prev["source"] != str(src_gs):
                        raise EmitError(
                            f"derived ExtGState {derived_name} is already derived "
                            f"from {prev['source']!r}; refusing to reuse it for "
                            f"{src_gs!r}")
                    derived_gs[derived_name] = {"source": str(src_gs),
                                                "ca": floor["emitted_alpha"]}
                    used_gs.add(derived_name)
                    pre.append(f"{derived_name} gs")
                    # Restore by re-emitting the ORIGINAL gs.  When the original
                    # `gs` event was skipped (its name is not in
                    # `used_gs_names`) there is nothing to restore, and emitting
                    # the derived state unscoped would clobber the enclosing
                    # scope for every later primitive - fail closed instead.
                    if p.clip_op is not None and str(src_gs) not in used_gs_names:
                        raise EmitError(
                            f"gridline {p.idx} installs a clip and needs the derived "
                            f"ExtGState {derived_name}, but its original gs {src_gs!r} "
                            f"is not emitted, so the derived state cannot be scoped "
                            f"or restored without clobbering the enclosing scope")
                    post.append(f"{src_gs} gs")
                # Colour / gs operators are stream-level, not per-primitive, so
                # the override has to be scoped.  When the primitive also
                # installs a clip the q/Q would pop that clip again, so the
                # override is emitted without the scope and restored by
                # re-emitting the original operators.  Inside a q/Q scope the
                # restore is redundant (the `Q` already pops it), so it is only
                # emitted in the unscoped branch.
                scoped = (p.clip_op is None) and bool(pre or post)
                if scoped:
                    lines.append("q")
                lines.extend(pre)
                lines.extend(_ctor_lines(ctor))
                if p.clip_op:
                    lines.append(p.clip_op)
                paint = normalise_paint(p)
                lines.append(paint)
                if not scoped:
                    lines.extend(post)
                if scoped:
                    lines.append("Q")
                log.append({
                    "kind": "path", "role": p.role, "source_index": p.idx,
                    "emitted_width_pt": w, "paint": paint,
                    "emitted_ink_grey": emit_ink,
                    "emitted_alpha": (floor["emitted_alpha"] if floor is not None
                                      else _stroke_alpha(page, p.gstate.gs)),
                    "source_alpha": _stroke_alpha(page, p.gstate.gs),
                    "alpha_raised": alpha_raised,
                    "hue_lost": bool(floor is not None and floor["hue_lost"]),
                    "derived_extgstate": (f"{p.gstate.gs}{DERIVED_GS_SUFFIX}"
                                          if alpha_raised else None),
                    "source_paint": p.paint,
                    "source_pts_td": [[round(x, 9), round(y, 9)]
                                      for x, y in p.pts_td(src_h)],
                    "emitted_pts_pdf": [[round(x, 9), round(y, 9)]
                                        for (x, y) in _ctor_points(ctor)],
                    "emitted_ctor_ops": [op for op, _ in ctor],
                })
            continue
        if kind == "do":
            if not emits(ev):
                continue
            m: MarkerPrim = payload
            e = l2[id(m)]
            stroked = bool(e.get("stroked", e["paint"] in STROKE_PAINTS))
            w = None
            if m.gstate.lw is not None:
                try:
                    w = retier(m, float(m.gstate.lw), spec, aff)
                except Layer1Error as e2:
                    raise EmitError(str(e2)) from None
            elif stroked:
                raise EmitError(f"marker {m.idx} ({m.name}) is painted with "
                                f"{e['paint']!r} but has no line width; the "
                                f"re-tiered width cannot be computed")
            lines.append("q")
            if w is not None:
                lines.append(f"{fmt(w)} w")
            if stroked:
                lines.append(_dash_line(m.gstate.dash))
            # T12: the Form's OWN graphics state is emitted per subpath inside
            # the marker's scope, so a Form that sets its own pen / colour /
            # ExtGState is reproduced instead of silently inheriting the page's.
            for sp in e["subpaths"]:
                if sp["form_lw_pt"] is not None:
                    lines.append(f"{fmt(sp['form_lw_pt'])} w")
                if sp["form_gs"] is not None:
                    name = sp["form_gs"]
                    src_obj = e["form_extgstates"].get(name)
                    if src_obj is None:
                        raise EmitError(
                            f"marker {m.idx} ({m.name}) sets ExtGState {name!r} but "
                            f"its Form declares no such resource")
                    if name in derived_gs:
                        raise EmitError(
                            f"marker Form ExtGState {name!r} collides with a DERIVED "
                            f"ExtGState of the same name; refusing to shadow it")
                    page_def = page.extgstates.get(name)
                    if page_def is not None:
                        # T12: the Form RE-DECLARES a page resource.  An
                        # IDENTICAL re-declaration has nothing to shadow, so the
                        # page's own object is reused and the name is emitted
                        # once - refusing here made the whole form-local path
                        # unreachable, because the probe blocks exactly the only
                        # other case (a name absent from the page dictionary).
                        # A DIFFERENT value would change the meaning of the page
                        # resource for every other primitive that uses it, so
                        # that still refuses.
                        if _same_extgstate(page_def, src_obj):
                            used_gs.add(name)
                            lines.append(f"{name} gs")
                        else:
                            raise EmitError(
                                f"marker Form {m.name} re-declares ExtGState {name!r} "
                                f"with a DIFFERENT value from the page resource "
                                f"({page_def!r} vs {src_obj!r}); refusing to shadow it")
                    else:
                        if name in used_gs_names:
                            raise EmitError(
                                f"marker Form ExtGState {name!r} is used by an emitted "
                                f"page primitive but is not in the page /ExtGState; "
                                f"refusing to shadow it")
                        form_gs[name] = dict(src_obj)
                        used_gs.add(name)
                        lines.append(f"{name} gs")
                for key in ("form_stroke", "form_fill"):
                    col = sp[key]
                    if col is None:
                        continue
                    line = _colour_op_line(col)
                    if line is None:
                        raise EmitError(
                            f"marker {m.idx} ({m.name}) has a Form colour the engine "
                            f"cannot re-emit: {col!r}")
                    lines.append(line)
                if sp["form_join"] is not None:
                    lines.append(f"{int(sp['form_join'])} j")
                if sp["form_cap"] is not None:
                    lines.append(f"{int(sp['form_cap'])} J")
                if sp["form_miter"] is not None:
                    lines.append(f"{fmt(sp['form_miter'])} M")
                if sp["form_dash"] is not None:
                    lines.append(_dash_line(sp["form_dash"]))
                lines.extend(_ctor_lines(sp["emitted_ctor_ops_pdf"]))
                lines.append(sp["paint"])
            lines.append("Q")
            log.append({"kind": "marker", "role": m.role, "source_index": m.idx,
                        "emitted_width_pt": w,
                        "emitted_ink_grey": _stroke_grey(m.gstate.stroke),
                        "emitted_alpha": _stroke_alpha(page, m.gstate.gs),
                        "detail": e})
            continue
        if kind == "text":
            if not emits(ev):
                continue
            tb: TextBlock = payload
            rec = text_records[tb.idx]
            # F1: ONE FONT OBJECT PER font_key (i.e. per PostScript name), not
            # per BT block.  Every block using the same face shares one object,
            # so a mid-line font switch is still impossible by construction and
            # the file no longer carries eight same-named subsets.
            key = rec["font_key"]
            res = key_to_res.get(key)
            if res is None:
                res = f"/F{font_counter}"
                font_counter += 1
                key_to_res[key] = res
                font_res_for_key[res] = key
            used_fonts[tb.idx] = res
            lines.append("BT")
            if rec["horizontal"]:
                lines.append(f"{res} {fmt(rec['runs'][0]['size'])} Tf")
                ox, oy = rec["origin_pdf"]
                lines.append(f"{fmt(ox)} {fmt(oy)} Td")
            else:
                dx, dy = rec["direction_td"]
                lines.append(f"{res} {fmt(rec['runs'][0]['size'])} Tf")
                ox, oy = rec["origin_pdf"]
                lines.append(f"{fmt(dx)} {fmt(-dy)} {fmt(dy)} {fmt(dx)} "
                             f"{fmt(ox)} {fmt(oy)} Tm")
            for k, r in enumerate(rec["runs"]):
                if k > 0:
                    lines.append(f"{res} {fmt(r['size'])} Tf")
                    lines.append(f"{fmt(r['dx_pt'])} {fmt(-r['dy_pt'])} Td")
                lines.append(f"<{r['gid_hex']}> Tj")
            lines.append("ET")
            log.append({"kind": "text", "role": tb.role, "source_index": tb.idx,
                        "bt_index": tb.idx, "font_resource": res,
                        "detail": rec})
            continue
        raise EmitError(f"unknown event kind {kind!r}")

    return {"lines": lines, "log": log, "used_gs": sorted(used_gs),
            "derived_gs": derived_gs, "form_gs": form_gs,
            "font_res_for_key": font_res_for_key, "used_fonts": used_fonts}


def required_pdf_version(resources, page_dict=None) -> str:
    """Minimum PDF header version the emitted resources actually require.

    `/CA`, `/ca`, `/AIS`, `/BM` and `/SMask` are PDF 1.4 transparency keys.  A
    %PDF-1.3 header alongside them is a lie about the content: a strict 1.3
    consumer ignores `/CA` and renders the gridlines at full strength instead of
    at the source's 35 % alpha.  The alpha is data-faithful to the source, so it
    is the HEADER that is wrong, not the alpha.

    S4: a page-level `/Group` (transparency group) is a PAGE-dict key, not a
    resource, so it must be tested against the page dict.  The old code tested
    it against `resources` and the branch was unreachable.
    """
    need = "1.3"
    gs = resources.get("/ExtGState", None)
    if gs is not None:
        for name in gs.keys():
            for k in gs[name].keys():
                if str(k) in TRANSPARENCY_1_4_KEYS:
                    need = "1.4"
    if page_dict is not None and "/Group" in page_dict:
        need = "1.4"
    if "/Group" in resources:
        need = "1.4"
    return need


def write_pdf(out_path: str, page_ir: Page, spec: dict, emission: dict,
              text_resolved: dict, rect: dict, extra_resources=None) -> dict:
    """Write the output PDF atomically.  Returns the resource inventory."""
    src = pikepdf.open(page_ir.src_path)
    out = pikepdf.Pdf.new()
    try:
        src_res = src.pages[page_ir.page_index].obj.get("/Resources", pikepdf.Dictionary())
        src_gs = src_res.get("/ExtGState", pikepdf.Dictionary())

        gs_out = pikepdf.Dictionary()
        derived = emission.get("derived_gs", {}) or {}
        form_gs_map = emission.get("form_gs", {}) or {}
        for name in emission["used_gs"]:
            if name in derived:
                # T08: a DERIVED ExtGState is built from the source object with
                # `/CA` overwritten.  The source name keeps its own separate
                # dictionary, so no other primitive that uses it is touched.
                spec_d = derived[name]
                src_name = spec_d["source"]
                if name in src_gs:
                    raise EmitError(
                        f"derived ExtGState {name} collides with a source resource "
                        f"of the same name; refusing to shadow it")
                if src_name not in src_gs:
                    raise EmitError(
                        f"derived ExtGState {name} is derived from {src_name}, which "
                        f"is not in the source resources")
                obj = _rebuild_extgstate(out, src_gs[src_name], name)
                obj[pikepdf.Name("/CA")] = float(spec_d["ca"])
                gs_out[pikepdf.Name(name)] = obj
            elif name in form_gs_map:
                # T12: a marker Form's OWN ExtGState, which is normally not a
                # page resource at all.  `build_emission` already dedupes an
                # identical re-declaration (so the name never reaches here) and
                # refuses a differing one; this is the backstop, and it dedupes
                # rather than refuses too so the two writers cannot disagree.
                if name in src_gs:
                    page_def = {
                        str(k): _plain_resource_value(
                            v, f"page /ExtGState {name} {k}")
                        for k, v in src_gs[name].items()}
                    if not _same_extgstate(page_def, form_gs_map[name]):
                        raise EmitError(
                            f"marker Form ExtGState {name} collides with a page "
                            f"resource of the same name and a DIFFERENT value; "
                            f"refusing to shadow it")
                    gs_out[pikepdf.Name(name)] = _rebuild_extgstate(
                        out, src_gs[name], name)
                else:
                    gs_out[pikepdf.Name(name)] = _rebuild_extgstate(
                        out, form_gs_map[name], name)
            else:
                if name not in src_gs:
                    raise EmitError(f"emitted gs {name} is not in the source resources")
                gs_out[pikepdf.Name(name)] = _rebuild_extgstate(out, src_gs[name], name)

        font_out = pikepdf.Dictionary()
        font_inventory = []
        for res, key in emission["font_res_for_key"].items():
            font = text_resolved["fonts"][key]
            rname, fobj = attach_font(out, font, res)
            font_out[pikepdf.Name(res)] = fobj
            font_inventory.append({
                "resource": res, "ps_name": font.ps_name,
                "n_glyphs": len(font.glyph_order),
                "codepoints": [f"U+{c:04X}" for c in sorted(font.cmap)],
            })

        resources = pikepdf.Dictionary({
            "/ExtGState": gs_out,
            "/Font": font_out,
            "/ProcSet": pikepdf.Array([pikepdf.Name("/PDF"),
                                       pikepdf.Name("/Text"),
                                       pikepdf.Name("/ImageB"),
                                       pikepdf.Name("/ImageC"),
                                       pikepdf.Name("/ImageI")]),
        })
        if extra_resources:
            for k, v in extra_resources.items():
                resources[pikepdf.Name(k)] = v

        content = ("\n".join(emission["lines"]) + "\n").encode("ascii")
        stream = out.make_stream(content)

        page_dict = pikepdf.Dictionary({
            "/Type": pikepdf.Name("/Page"),
            "/MediaBox": pikepdf.Array([float(v) for v in rect["mediabox"]]),
            # The frozen rule covers EVERY output PDF, both branches: an
            # explicit /CropBox equal to the /MediaBox.  A reader that honours
            # /CropBox and one that does not must show the same page.
            "/CropBox": pikepdf.Array([float(v) for v in rect["mediabox"]]),
            "/Resources": resources,
            "/Contents": stream,
        })
        out.pages.append(pikepdf.Page(page_dict))

        tmp = out_path + ".tmp"
        # M3: the emitted ExtGStates carry /CA and /ca, which are PDF 1.4
        # transparency keys.  A %PDF-1.3 header is a lie about the content: a
        # strict 1.3 consumer would ignore /CA and render the gridlines at full
        # strength.  Bump the header to the version the content actually needs.
        min_version = required_pdf_version(resources, page_dict)
        # S5.1: `deterministic_id` makes the document identifier a hash of the
        # content instead of a fresh random value, so two consecutive builds of
        # the same spec are BYTE-IDENTICAL.  pikepdf still writes an /ID array;
        # only its value stops being random.  A caller that hashes the output
        # no longer needs to normalise it.
        out.save(tmp, compress_streams=True, min_version=min_version,
                 deterministic_id=True)
        os.replace(tmp, out_path)
        return {"fonts": font_inventory,
                "extgstates": sorted(emission["used_gs"]),
                "n_content_lines": len(emission["lines"]),
                "mediabox": list(rect["mediabox"]),
                "cropbox": list(rect["mediabox"]),
                "rect_td": list(rect["rect_td"]),
                "pdf_version": min_version}
    finally:
        out.close()
        src.close()
