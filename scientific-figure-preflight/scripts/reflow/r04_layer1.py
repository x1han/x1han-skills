# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""r04_layer1.py - Layer-1 coordinate rewrite, stroke re-tier, degenerate B->S.

Layer 1 owns the DATA SKELETON: every construction point of an L1_* path is
pushed through the declared affine.  The emitted CTM is identity, so the stroke
is isotropic by construction.

Stroke re-tier is NOT neutral: `stroke_table()` prints the full per-width
before/after table and the caller must pass --accept-stroke-retier before any
width is rewritten (coordinator tightening 4).

T06: the old E2 refusal (`assert_unit_ctm_scale`) is GONE.  `r01_extract` now
folds the paint-time CTM scale into `gstate.lw` and `gstate.dash`, so both are
already DEVICE-space when they reach this module and a primitive painted under
a non-unit CTM scale is handled rather than refused.  Nothing here may multiply
a width by the paint-time CTM again - that would be the double scale the fold
exists to prevent.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from r01_extract import MarkerPrim, Page, PathPrim
from r00_spec import normalize_stroke_override

STROKE_PAINTS = ("S", "s", "B", "B*", "b", "b*")
DEGENERATE_MAP = {"B": "S", "B*": "S", "b": "s", "b*": "s"}
_PAINT_OPS = ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n")


class Layer1Error(Exception):
    """Fail-closed Layer-1 error."""


# ------------------------------------------------------------------ coordinates
def to_td(page_h: float, p):
    return (p[0], page_h - p[1])


def from_td(out_h: float, origin_x: float, p):
    """Output-PDF coordinates of a DELIVERED-PAGE top-down point.

    The emitted page is a LOCAL window onto the delivered page, so the x
    origin has to be subtracted as well as the y flipped:

        x_pdf = x_delivered - origin_x
        y_pdf = out_h - y_delivered

    `origin_x` is REQUIRED and has NO DEFAULT on purpose.  A default of 0.0
    would let a missed call site silently under-subtract and emit a wrong file
    with no error at all; a missed site must be a TypeError.
    """
    return (p[0] - origin_x, out_h - p[1])


def map_td(aff: dict, p):
    return (aff["sx"] * p[0] + aff["tx"], aff["sy"] * p[1] + aff["ty"])


def rewrite_ctor_ops(prim: PathPrim, aff: dict, src_h: float, out_h: float,
                     origin_x: float):
    """Rewrite a path's construction points into output PDF coordinates.

    `re` stays a rectangle: the two opposite corners are mapped and the
    (x, y, w, h) form is rebuilt with the sign preserved, so all four corners
    map exactly.
    """
    out = []
    for op, pts in prim.ctor_ops:
        if op == "h":
            out.append(("h", ()))
            continue
        mapped = [from_td(out_h, origin_x, map_td(aff, to_td(src_h, p)))
                  for p in pts]
        if op == "re":
            (x0, y0), (x1, y1) = mapped[0], mapped[2]
            out.append(("re", ((x0, y0, x1 - x0, y1 - y0),)))
        else:
            out.append((op, tuple(mapped)))
    return out


def is_zero_area(prim: PathPrim, tol: float = 1e-9) -> bool:
    x0, y0, x1, y1 = prim.rect
    return (x1 - x0) <= tol or (y1 - y0) <= tol


def normalise_paint(prim: PathPrim) -> str:
    """Every zero-area fill+stroke becomes a pure stroke (no pixel change)."""
    if prim.paint in DEGENERATE_MAP and is_zero_area(prim):
        return DEGENERATE_MAP[prim.paint]
    return prim.paint


# ----------------------------------------------------------------- stroke tiers
def effective_width(w: float, policy: str, aff: dict) -> float:
    """Width the stroke would have in the OUTPUT space, before quantisation.

    `w` is DEVICE-space: `r01_extract` already folded the paint-time CTM scale
    into `gstate.lw`, so this function must NOT apply that scale a second time.
    The only scale still outstanding is the REFLOW affine that maps the source
    page onto the output page, and `scale-quantize` is exactly the policy that
    applies it (`w * min(|sx|, |sy|)` - the isotropic choice, so a compressed
    panel does not get an anisotropic pen).  Every other policy returns the
    device width unchanged.
    """
    if policy == "scale-quantize":
        return w * min(abs(aff["sx"]), abs(aff["sy"]))
    return w


def quantize(eff: float, breakpoints) -> float:
    for upper, tier in sorted(breakpoints, key=lambda b: b[0]):
        if eff <= upper:
            return float(tier)
    return float(sorted(breakpoints, key=lambda b: b[0])[-1][1])


def role_family(prim) -> str | None:
    from r02_classify import ROLE_FAMILY
    fam = ROLE_FAMILY.get(getattr(prim, "role", ""), None)
    if fam == "ticks" and getattr(prim, "subrole", None) == "minor":
        return "minor"
    return fam


def _stroke_grey(colour):
    """Rec.709 grey of a recorded stroke colour, or None when unknowable.

    Kept local (r07/r08/v02 each carry their own copy on purpose) so Layer 1
    can evaluate a `stroke_grey` override condition without importing the
    emitter.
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


def _in_range(value, rng) -> bool:
    """Inclusive [lo, hi] test; an unknown value never matches."""
    if value is None:
        return False
    lo, hi = float(rng[0]), float(rng[1])
    return lo <= float(value) <= hi


def override_matches(prim, match: dict) -> bool:
    """T15: does `prim` satisfy every condition of a normalized `match` dict?

    Every recognized key must hold; an unrecognized key can never appear here
    because `r00_spec.normalize_stroke_override` rejects it at validation time.
    `source_width_pt` is tested against the DEVICE width (the paint-time CTM
    scale is already folded in by r01_extract).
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
            lw = getattr(getattr(prim, "gstate", None), "lw", None)
            ok = _in_range(lw, v)
        elif k == "stroke_grey":
            ok = _in_range(_stroke_grey(getattr(getattr(prim, "gstate", None),
                                                "stroke", None)), v)
        else:                                    # pragma: no cover - spec-validated
            ok = False
        if not ok:
            return False
    return True


def role_override(prim, spec: dict):
    """First declared `stroke_role_overrides` entry that matches `prim`.

    T15: the entry used to be compared against the primitive ROLE string only,
    so a family name such as `data_secondary` could never match and the locked
    "secondary curve 0.75 pt" tier was unrepresented.  The schema is now a
    `match` object; the first entry in list order that matches wins.
    """
    for ov in spec["stroke_role_overrides"]:
        norm = normalize_stroke_override(ov)
        if override_matches(prim, norm["match"]):
            return norm
    return None


def retier(prim, src_w: float, spec: dict, aff: dict) -> float:
    """Return the emitted width for one primitive under the declared policy."""
    policy = spec["stroke_policy"]
    ov = role_override(prim, spec)
    if ov is not None:
        return float(ov["width_pt"])
    if policy == "role-tier":
        fam = role_family(prim)
        tiers = spec["stroke_role_tiers"]
        if fam is None or fam not in tiers:
            raise Layer1Error(f"role-tier policy has no tier for role {prim.role!r}")
        return float(tiers[fam])
    eff = effective_width(src_w, policy, aff)
    return quantize(eff, spec["stroke_breakpoints"])


def _marker_paints(m: MarkerPrim) -> list:
    """EVERY paint operator of a marker Form, in stream order.

    This is Layer-1's local copy of `r05_layer2.form_subpaths`' scan (r05
    imports this module, so the Form scan cannot be imported from there).

    It used to return the LAST paint op only, while `r05.marker_emission`
    decides `stroked` as "ANY subpath strokes" and `r07_emit` acts on that.  For
    a Form painted `[S, f]` the two disagreed: the emitter required a line width
    and emitted a dash (r05's reading), while the primitive never entered
    `stroke_table`, so the `--accept-stroke-retier` table the author must
    approve was missing a primitive that IS emitted with a re-tiered width, and
    v02's multiset comparison could desynchronise.  T12 made multi-subpath
    markers reachable, which is what exposed it.  Layer-1 now follows the
    emitter: a marker is stroked when ANY of its painted subpaths strokes.
    """
    return [op for op, _ in m.form_ops if op in _PAINT_OPS]


def _stroked_prims(cell_prims):
    """Primitives whose EMITTED paint actually strokes.

    T18: a fill-only marker needs no line width, so it must not reach the
    re-tier at all - requiring one raised a bare TypeError for a primitive that
    is never stroked.

    A marker is stroked when ANY of its subpaths strokes, matching
    `r05_layer2.marker_emission`'s `stroked` flag, which is what drives
    emission.
    """
    for p in cell_prims:
        if isinstance(p, PathPrim) and p.paint in STROKE_PAINTS:
            yield p
        elif isinstance(p, MarkerPrim) and any(
                op in STROKE_PAINTS for op in _marker_paints(p)):
            yield p


def stroke_table(cell_prims, spec: dict, aff: dict) -> dict:
    """Per-(source width, emitted width) before/after table.

    T15: the table used to collapse by SOURCE WIDTH and re-tier ONE sample
    primitive per key, while `r07_emit` re-tiers PER PRIMITIVE.  With a
    per-primitive `match` (subrole / stroke_grey / name / paint) two primitives
    that share a width can legitimately get different emitted widths, and the
    table would then disagree with the file the emitter wrote - which is what
    `v02` check 3 reads.  Rows are therefore keyed on (source width, emitted
    width).
    """
    rows: dict[tuple, dict] = {}
    order: list[tuple] = []
    policy = spec["stroke_policy"]
    for p in _stroked_prims(cell_prims):
        w = p.gstate.lw
        if w is None:
            raise Layer1Error(f"stroked primitive {p.idx} ({p.role}) has no line width")
        src_key = round(float(w), 6)
        emitted = float(retier(p, src_key, spec, aff))
        key = (src_key, round(emitted, 6))
        if key not in rows:
            rows[key] = {"source_width_pt": src_key, "emitted_width_pt": emitted,
                         "n": 0, "roles": Counter(), "subroles": Counter()}
            order.append(key)
        rows[key]["n"] += 1
        rows[key]["roles"][getattr(p, "role", "?")] += 1
        if getattr(p, "subrole", None):
            rows[key]["subroles"][p.subrole] += 1

    out_rows = []
    for key in sorted(order):
        r = rows[key]
        src_key = r["source_width_pt"]
        emitted = r["emitted_width_pt"]
        eff = effective_width(src_key, "scale-quantize", aff)
        tier_sq = quantize(eff, spec["stroke_breakpoints"])
        tier_kq = quantize(src_key, spec["stroke_breakpoints"])
        out_rows.append({
            "source_width_pt": src_key,
            "n": r["n"],
            "roles": dict(r["roles"]),
            "subroles": dict(r["subroles"]),
            "effective_after_scale_pt": round(eff, 6),
            "tier_scale_quantize_pt": tier_sq,
            "delta_scale_quantize_pct": round(100.0 * (tier_sq - eff) / eff, 2),
            "tier_keep_quantize_pt": tier_kq,
            "delta_keep_quantize_pct": round(100.0 * (tier_kq - src_key) / src_key, 2),
            "emitted_width_pt": emitted,
            "delta_emitted_vs_source_pct": round(
                100.0 * (emitted - src_key) / src_key, 2),
        })

    total = sum(r["n"] for r in out_rows)
    return {
        "policy": policy,
        "acknowledged": bool(spec["accept_stroke_retier"]),
        "tiers": list(spec["stroke_tiers"]),
        "breakpoints": [list(b) for b in spec["stroke_breakpoints"]],
        "rows": out_rows,
        "total_stroked_primitives": total,
        "role_overrides": list(spec["stroke_role_overrides"]),
        "note": ("The source encodes a multi-level data-curve linewidth hierarchy; the "
                 "declared tier set caps strokes, so every policy collapses it. This is a "
                 "content change and must be signed off."),
    }


def format_stroke_table(tbl: dict) -> str:
    lines = []
    lines.append(f"stroke policy = {tbl['policy']}   acknowledged = {tbl['acknowledged']}")
    hdr = (f"{'src w':>7} {'n':>4} {'roles':<34} {'eff@scale':>10} "
           f"{'tier sq':>8} {'d%':>8} {'tier kq':>8} {'d%':>8} {'EMIT':>7} {'d%':>8}")
    lines.append(hdr)
    lines.append("-" * len(hdr))
    for r in tbl["rows"]:
        roles = ",".join(f"{k}x{v}" for k, v in sorted(r["roles"].items()))
        if len(roles) > 33:
            roles = roles[:30] + "..."
        lines.append(
            f"{r['source_width_pt']:>7.2f} {r['n']:>4} {roles:<34} "
            f"{r['effective_after_scale_pt']:>10.4f} {r['tier_scale_quantize_pt']:>8.2f} "
            f"{r['delta_scale_quantize_pct']:>8.1f} {r['tier_keep_quantize_pt']:>8.2f} "
            f"{r['delta_keep_quantize_pct']:>8.1f} {r['emitted_width_pt']:>7.2f} "
            f"{r['delta_emitted_vs_source_pct']:>8.1f}")
    lines.append(f"total stroked primitives: {tbl['total_stroked_primitives']}")
    return "\n".join(lines)


def require_acknowledgement(tbl: dict, spec: dict) -> None:
    if not spec["accept_stroke_retier"]:
        raise Layer1Error(
            "stroke re-tier is not neutral and has not been acknowledged: re-run with "
            "--accept-stroke-retier after reading the table above. Nothing was written.")
    for r in tbl["rows"]:
        if r["emitted_width_pt"] not in spec["stroke_tiers"]:
            raise Layer1Error(
                f"emitted width {r['emitted_width_pt']} is not one of the declared tiers "
                f"{spec['stroke_tiers']}")


# --------------------------------------------------------------- point parity
def layer1_point_total(cell_prims) -> dict:
    counts = defaultdict(int)
    for p in cell_prims:
        if isinstance(p, PathPrim) and p.role.startswith("L1_"):
            counts[p.role] += p.n_pts
    return dict(counts)
