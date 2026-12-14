# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""r00_spec.py - spec schema, defaults, validation, CLI merge.

NO PROJECT CONSTANTS LIVE HERE.  Every project value (paths, frames, cell rect,
prune rects, text rules, stroke policy, aspect flags) is a caller argument that
arrives through the spec JSON or the command line.

Fails closed on: unknown key, missing required field, non-absolute path, output
path outside the declared scratch root, out-of-range policy value.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from typing import Any

SPEC_VERSION = 1

#: T13: `spec_version` is a first-class spec field, not `load_spec` metadata.
#: `build_spec` accepts it, validates it against SPEC_VERSION and KEEPS it in
#: the merged spec, so a caller that assembles a spec dict in code can declare
#: a version exactly as a spec file does.
SPEC_VERSION_KEY = "spec_version"

REQUIRED = (
    "source_pdf",
    "source_page",
    "source_frame_td",
    "source_cell_td",
    "prune_rects_td",
    "output_pdf",
    "scratch_root",
    "font_regular_ttf",
    "font_bold_ttf",
)

#: `target_frame_td` is deliberately NOT in REQUIRED.  In `out_page="cell"` a
#: caller may supply the TARGET CELL SIZE (`target_w_pt` / `target_h_pt`)
#: instead of the frame, and `_resolve_target_frame` derives the frame from the
#: source cell's padding proportions.  A spec carrying neither is still refused
#: - by the resolver, which names both ways of satisfying the field.
#: Keeping it in REQUIRED would have made the derivation unreachable, because
#: `validate` runs before any PDF is parsed.

#: every optional field and its default.  Nothing here is project specific.
DEFAULTS: dict[str, Any] = {
    "spec_version": SPEC_VERSION,
    # --- aspect gates -------------------------------------------------------
    "aspect_lock": True,
    "allow_decouple_axes": False,
    "aspect_tolerance": 0.02,
    "data_aspect": "free",            # "free" | "isotropic"
    # --- stroke policy ------------------------------------------------------
    "stroke_policy": "role-tier",  # "scale-quantize" | "keep-quantize" | "role-tier"
    "accept_stroke_retier": False,
    "stroke_tiers": [0.25, 0.5, 0.75, 1.0],
    "stroke_breakpoints": [[0.375, 0.25], [0.625, 0.5], [0.875, 0.75], [2.50, 1.0]],
    "stroke_role_tiers": {"data": 1.0, "axes": 0.5, "ticks": 0.5,
                          "error": 0.5, "grid": 0.25, "minor": 0.25,
                          "marker_stroke": 0.5},
    "stroke_role_overrides": [],      # see STROKE_OVERRIDE_MATCH_KEYS below
    "line_width_tolerance_pt": 0.02,
    # --- classification -----------------------------------------------------
    "tick_max_len_pt": 4.0,
    "cap_max_len_pt": 4.0,
    "classification_rules": None,      # None -> the generic default table in r02
    "cap_height_ratio_fallback": 0.70,
    "neighbourhood_pt": 40.0,
    # --- layer 2 ------------------------------------------------------------
    "marker_inline": True,            # B5: emit markers as inline paths, not Form Do
    "marker_scale": 1.0,
    "tick_length_policy": "profile",  # "profile" | "source"
    "major_tick_length_pt": 3.0,
    "minor_tick_length_pt": 1.5,
    "cap_length_policy": "source",    # "source" | "fixed"
    "cap_length_pt": None,            # only used when cap_length_policy == "fixed"
    # --- layer 3 ------------------------------------------------------------
    "tick_size_pt": 8.0,
    "merge_superscripts": False,
    "superscript_rules": [],          # [{"base_text":..,"script_text":..,"emit":..,"reason":..}]
    "script_size_pt": 6.0,
    # T10: a text group is a SEQUENCE of consecutive (base, script) PAIRS over
    # its (font, size) segments.  Segments are consumed two at a time: segment
    # 2k is a base, segment 2k+1 its script, and a trailing ODD segment is a
    # standalone base emitted at tick_size_pt with no raise.  This is not a
    # nested chain (see r06_layer3's module docstring).  More segments than
    # this is a hard error, not a silent truncation.
    "max_text_segments": 4,
    "font_regular": "ArialMT",
    "font_bold": "Arial-BoldMT",
    # D6: the OPTIONAL third and fourth faces.  Both default to None, so every
    # spec that exists today still validates and still refuses an oblique
    # source face.  A spec that declares `font_italic` / `font_italic_ttf`
    # gets every oblique source block emitted on that face; a spec that
    # declares nothing keeps the refusal.
    # `font_bold_italic` / `font_bold_italic_ttf` are the BOLD-ITALIC face:
    # a block that is bold AND oblique needs a face of its own, because one
    # TrueType file cannot be both the italic and the bold-italic face.
    "font_italic": None,
    "font_italic_ttf": None,
    "font_bold_italic": None,
    "font_bold_italic_ttf": None,
    "font_name_ids": [0, 1, 2, 3, 4, 5, 6],
    "anchor_search_pt": 12.0,
    "edge_proximity_pt": 30.0,
    "tick_pad_policy": "source",      # "source" | "profile"
    "profile_tick_pad_pt": 2.0,
    "min_label_gap_pt": 1.5,
    # M1: label-vs-axis clearance, asserted per surviving text group by v03 and
    # recorded (realised values) by r08.  These are the declared MINIMA; a
    # realised clearance below them is a hard verification failure.
    "min_label_axis_clearance_pt": 1.0,
    "max_label_tick_centre_offset_pt": 0.5,
    # F4: the clearance is a BAND, not a minimum.  A label moved AWAY from its
    # axis (or perpendicular to it) grows the gap and used to pass every check.
    # The realised pad must also match the DECLARED pad within the tolerance.
    "max_label_axis_clearance_pt": 12.0,
    "label_baseline_offset_tolerance_pt": 0.05,
    "text_grouping": "bt_block",
    "prune_match": "bbox",            # "bbox" | "origin"  (N2: bbox is unambiguous here)
    # S6 (PLAN 5.9): the engine must REPORT the effective contrast of every
    # translucent stroke, or the author reads a hairline gridline as deleted.
    # The backdrop is a caller declaration - the engine never assumes paper
    # white on its own.
    "contrast_backdrop_grey": 1.0,
    # S6 (PLAN 5.4): the delta against the DELIVERED figure must be reported for
    # y-labels as well as x-labels.  The delivered numbers are caller-supplied
    # measurements; the engine only compares, it never reads a deliverable.
    "delivered_reference_labels": [],
    # --- output -------------------------------------------------------------
    "out_page": "cell",               # "cell" | "delivered"
    "delivered_page_size_pt": [595.276, 841.890],
    # --- target frame --------------------------------------------------------
    # Explicit OR derived (see `_resolve_target_frame`).  `target_w_pt` /
    # `target_h_pt` are the TARGET CELL size; when they are given without a
    # frame, the frame is derived so that the emitted zero-origin cell is
    # exactly that size.  `target_pad_policy` selects how the padding between
    # cell edge and frame edge is decided:
    #   "source-proportional" (default) - the source cell's padding is carried
    #       over as a FRACTION of the cell, so the derived affine reproduces the
    #       delivered figure's own frame mapping exactly;
    #   "explicit" - `target_pad_td` = [left, top, right, bottom] in pt.
    "target_frame_td": None,
    "target_w_pt": None,
    "target_h_pt": None,
    "target_pad_policy": "source-proportional",
    "target_pad_td": None,
    # Drop every L1_GRID primitive instead of emitting it.  The verification
    # harness reads this switch so a gridline-free file is measured against a
    # gridline-free expectation rather than reported as a missing-ink defect.
    "drop_gridlines": False,
    "audit_json": None,
    "classification_overrides": [],
    "dry_run": False,
    # --- tolerances ---------------------------------------------------------
    "geom_tolerance_pt": 0.02,
    "point_parity_tolerance_pt": 1e-6,
}

_ENUM = {
    "data_aspect": ("free", "isotropic"),
    "stroke_policy": ("scale-quantize", "keep-quantize", "role-tier"),
    "tick_length_policy": ("profile", "source"),
    "cap_length_policy": ("source", "fixed"),
    "tick_pad_policy": ("source", "profile"),
    "text_grouping": ("bt_block",),
    "prune_match": ("bbox", "origin"),
    "out_page": ("cell", "delivered"),
    "target_pad_policy": ("source-proportional", "explicit"),
}


class SpecError(Exception):
    """Raised for any spec problem.  The engine never continues past one."""


# ------------------------------------------------------- stroke override schema
#: T15: the ONLY keys a `stroke_role_overrides[].match` object may carry.  The
#: discipline matches `r02_classify._match_overrides`: an unrecognized key
#: makes the entry match NOTHING rather than being ignored, so a typo can never
#: silently widen a rule.  Here it fails closed one level earlier, as a
#: SpecError, because the override is a spec-level declaration.
STROKE_OVERRIDE_MATCH_KEYS = ("role", "subrole", "source_width_pt",
                              "stroke_grey", "name", "paint")

#: `source_width_pt` / `stroke_grey` are INCLUSIVE [lo, hi] ranges.  The width
#: range is applied to the DEVICE width (r01_extract folds the paint-time CTM
#: scale into `gstate.lw`), the grey range to the Rec.709 grey of the stroke
#: colour.
STROKE_OVERRIDE_RANGE_KEYS = ("source_width_pt", "stroke_grey")

#: T11: the delivered-reference geometry keys are SIDE-SPECIFIC.  A left-side
#: label is measured by its RIGHT edge against the LEFT spine, a right-side
#: label by its LEFT edge against the RIGHT spine, and so on; the old schema
#: demanded `delivered_right_edge_td` / `delivered_gap_to_left_spine_pt` for
#: every side, which made a right/top/bottom reference unrepresentable.
DELIVERED_SIDE_KEYS: dict[str, tuple[str, str]] = {
    "left": ("delivered_right_edge_td", "delivered_gap_to_left_spine_pt"),
    "right": ("delivered_left_edge_td", "delivered_gap_to_right_spine_pt"),
    "bottom": ("delivered_top_edge_td", "delivered_gap_to_bottom_spine_pt"),
    "top": ("delivered_bottom_edge_td", "delivered_gap_to_top_spine_pt"),
}


def normalize_stroke_override(ov: Any, where: str = "stroke_role_overrides") -> dict:
    """Validate one `stroke_role_overrides` entry and return its canonical form.

    Canonical form is `{"match": {...}, "width_pt": ..., "reason": ...}`.  An
    entry that declares the legacy top-level `role` and no `match` normalizes to
    `{"match": {"role": role}}`, so the v2.0 specs keep working; an entry that
    declares BOTH uses `match` (the legacy `role` is then redundant and is not
    consulted, because a second condition that is silently ignored would be a
    silent widening of the rule).
    """
    if not isinstance(ov, dict):
        raise SpecError(f"{where} must be an object, got {ov!r}")
    unknown_top = set(ov) - {"role", "match", "width_pt", "reason"}
    if unknown_top:
        raise SpecError(f"{where}: unknown key(s) {sorted(unknown_top)}; recognized "
                        f"keys are ['match', 'role', 'reason', 'width_pt']")
    for key in ("width_pt", "reason"):
        if key not in ov:
            raise SpecError(f"{where} needs '{key}'")
    if not str(ov["reason"]).strip():
        raise SpecError(f"{where} has an empty reason")

    if "match" in ov:
        if not isinstance(ov["match"], dict):
            raise SpecError(f"{where}.match must be an object, got {ov['match']!r}")
        match = dict(ov["match"])
    elif "role" in ov:
        match = {"role": ov["role"]}
    else:
        raise SpecError(f"{where} needs 'match' (or the legacy 'role')")

    unknown = sorted(set(match) - set(STROKE_OVERRIDE_MATCH_KEYS))
    if unknown:
        raise SpecError(f"{where}.match: unknown key(s) {unknown}; recognized keys "
                        f"are {list(STROKE_OVERRIDE_MATCH_KEYS)}")
    if not match:
        raise SpecError(f"{where}.match must carry at least one condition; an empty "
                        f"match would apply to every stroked primitive")
    for k in STROKE_OVERRIDE_RANGE_KEYS:
        if k in match:
            r = match[k]
            if not (isinstance(r, (list, tuple)) and len(r) == 2
                    and all(_is_num(x) for x in r) and float(r[0]) <= float(r[1])):
                raise SpecError(f"{where}.match.{k} must be an inclusive [lo, hi] "
                                f"range of numbers with lo <= hi, got {r!r}")
    for k in ("role", "subrole", "name", "paint"):
        if k in match and not isinstance(match[k], str):
            raise SpecError(f"{where}.match.{k} must be a string, got {match[k]!r}")
    return {"match": match, "width_pt": ov["width_pt"], "reason": ov["reason"]}


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _rect4(v: Any, field: str) -> list[float]:
    if not (isinstance(v, (list, tuple)) and len(v) == 4 and all(_is_num(x) for x in v)):
        raise SpecError(f"{field}: expected [x0, y0, x1, y1] of numbers, got {v!r}")
    r = [float(x) for x in v]
    if not (r[0] < r[2] and r[1] < r[3]):
        raise SpecError(f"{field}: degenerate rect {r}")
    return r


# ------------------------------------------------------- target-frame derivation
#: A source frame may sit flush against its cell edge (a measured panel has a
#: 0.0004 pt top pad), so containment needs a tolerance.  Anything beyond it is a
#: real inversion and is refused rather than clamped silently.
_PAD_TOL_PT = 1e-6

#: Tolerance between an explicit frame and a declared target cell size.  Products
#: of ~500 pt values carry ~1e-13 rounding, so 1e-6 pt never rejects a frame that
#: was itself derived from the same numbers - which is what makes re-validation
#: of an already-merged spec idempotent.
_CELL_SIZE_TOL_PT = 1e-6


def _mapped_cell_size(spec: dict[str, Any], frame: list[float]) -> tuple[float, float]:
    """Size of `source_cell_td` pushed through the affine the frame pair defines."""
    sx0, sy0, sx1, sy1 = spec["source_frame_td"]
    tx0, ty0, tx1, ty1 = frame
    sx = (tx1 - tx0) / (sx1 - sx0)
    sy = (ty1 - ty0) / (sy1 - sy0)
    cell = spec["source_cell_td"]
    return abs(cell[2] - cell[0]) * abs(sx), abs(cell[3] - cell[1]) * abs(sy)


def _derive_target_frame(spec: dict[str, Any], w: float, h: float):
    """Derive `target_frame_td` so the emitted zero-origin cell is exactly w x h.

    The source cell's padding is carried over as a FRACTION of the cell, which
    makes the derived affine identical to the delivered figure's own frame
    mapping: measured on the supplementary panel A1, the proportional padding
    reproduces the delivered frame to the last printed digit.
    """
    cell = spec["source_cell_td"]
    frame = spec["source_frame_td"]
    cw = cell[2] - cell[0]
    ch = cell[3] - cell[1]
    pads = [frame[0] - cell[0], frame[1] - cell[1],
            cell[2] - frame[2], cell[3] - frame[3]]
    if min(pads) < -_PAD_TOL_PT:
        raise SpecError(
            f"source_frame_td {frame} is not contained in source_cell_td {cell} "
            f"(padding {pads}); a target frame cannot be derived from an inverted pair")
    pads = [max(0.0, p) for p in pads]

    policy = spec.get("target_pad_policy")
    if policy == "source-proportional":
        if spec.get("target_pad_td") is not None:
            raise SpecError(
                "target_pad_td is only read when target_pad_policy='explicit'; "
                "it is declared but would be silently ignored")
        tp = [pads[0] * w / cw, pads[1] * h / ch,
              pads[2] * w / cw, pads[3] * h / ch]
    elif policy == "explicit":
        ep = spec.get("target_pad_td")
        if not (isinstance(ep, (list, tuple)) and len(ep) == 4
                and all(_is_num(x) and float(x) >= 0 for x in ep)):
            raise SpecError(
                "target_pad_policy='explicit' requires target_pad_td = "
                f"[left, top, right, bottom] of non-negative numbers, got {ep!r}")
        tp = [float(x) for x in ep]
    else:
        raise SpecError(f"target_pad_policy: expected one of "
                        f"{('source-proportional', 'explicit')}, got {policy!r}")

    rect = [tp[0], tp[1], w - tp[2], h - tp[3]]
    if not (rect[0] < rect[2] and rect[1] < rect[3]):
        raise SpecError(
            f"the derived target_frame_td {rect} is degenerate: the padding {tp} "
            f"consumes the target cell {w} x {h} pt")
    return rect, {"policy": policy, "source_pad_pt": pads, "target_pad_pt": tp,
                  "target_cell_pt": [w, h]}


def _resolve_target_frame(spec: dict[str, Any]) -> None:
    """Settle `target_frame_td`: explicit, derived, or refused.

    Three outcomes, all fail-closed:
      * frame only            -> used as given;
      * cell size only        -> derived (cell mode only);
      * both                  -> the frame must map `source_cell_td` to exactly
                                 the declared cell size, otherwise refused.
    The third case is what makes an already-merged spec re-validate: the host
    re-serialises the merged spec and runs the engine over it again, so a
    derived frame and its own inputs arrive together.
    """
    explicit = spec.get("target_frame_td")
    w = spec.get("target_w_pt")
    h = spec.get("target_h_pt")
    for name, v in (("target_w_pt", w), ("target_h_pt", h)):
        if v is not None and (not _is_num(v) or float(v) <= 0):
            raise SpecError(f"{name} must be a positive number, got {v!r}")

    if explicit is not None:
        frame = _rect4(explicit, "target_frame_td")
        if w is not None or h is not None:
            if w is None or h is None:
                raise SpecError("target_w_pt and target_h_pt must be given together")
            mw, mh = _mapped_cell_size(spec, frame)
            if (abs(mw - float(w)) > _CELL_SIZE_TOL_PT
                    or abs(mh - float(h)) > _CELL_SIZE_TOL_PT):
                raise SpecError(
                    f"target_frame_td {frame} maps source_cell_td to "
                    f"{mw:.6f} x {mh:.6f} pt, which is not the declared target cell "
                    f"{float(w):.6f} x {float(h):.6f} pt; supply the frame OR the "
                    f"cell size, or make the two agree")
        spec["target_frame_td"] = frame
        return

    if w is None or h is None:
        raise SpecError(
            "missing required field(s): ['target_frame_td'] - supply it explicitly, "
            "or supply BOTH target_w_pt and target_h_pt to derive it in "
            "out_page='cell'")
    if spec.get("out_page") != "cell":
        raise SpecError(
            f"target_w_pt/target_h_pt derive a frame only in out_page='cell'; "
            f"out_page={spec.get('out_page')!r} needs an explicit target_frame_td, "
            f"because a cell size cannot say where on the delivered page the frame "
            f"sits")
    frame, info = _derive_target_frame(spec, float(w), float(h))
    spec["target_frame_td"] = frame
    # Underscore-prefixed so a re-serialised merged spec passes the unknown-key
    # test in `build_spec`.
    spec["_target_frame_derivation"] = info


def build_spec(data: dict[str, Any], overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge a raw spec dict with DEFAULTS and CLI overrides, then validate.

    T13: `spec_version` is accepted here (it used to be `load_spec`-only
    metadata that `load_spec` popped before the unknown-key test ran).  A caller
    that assembles a spec dict in code can now declare a version exactly as a
    spec file does; an explicit JSON `null` is treated as "not declared" so a
    file that carries the key with no value keeps loading.
    """
    if not isinstance(data, dict):
        raise SpecError("spec must be a JSON object")
    if data.get(SPEC_VERSION_KEY, SPEC_VERSION) is None:
        data = {k: v for k, v in data.items() if k != SPEC_VERSION_KEY}
    unknown = {k for k in data if not k.startswith("_")} - set(REQUIRED) - set(DEFAULTS)
    if unknown:
        hint = ""
        if "decouple_axes_scale" in unknown:
            hint = ("  `decouple_axes_scale` was renamed to `allow_decouple_axes`"
                    " in v2.0 Step 1.")
        raise SpecError(f"unknown spec key(s): {sorted(unknown)}.{hint}")
    spec = dict(DEFAULTS)
    spec.update(data)
    if overrides:
        bad = set(overrides) - set(DEFAULTS) - set(REQUIRED)
        if bad:
            raise SpecError(f"unknown CLI override(s): {sorted(bad)}")
        for k, v in overrides.items():
            if v is not None:
                spec[k] = v
    validate(spec)
    return spec


def validate(spec: dict[str, Any]) -> None:
    missing = [k for k in REQUIRED if spec.get(k) in (None, "")]
    if missing:
        raise SpecError(f"missing required field(s): {missing}")

    if spec.get(SPEC_VERSION_KEY) != SPEC_VERSION:
        raise SpecError(f"unsupported spec_version {spec.get(SPEC_VERSION_KEY)!r}; "
                        f"this engine reads spec_version {SPEC_VERSION}")

    mts = spec.get("max_text_segments")
    if not isinstance(mts, int) or isinstance(mts, bool) or mts < 2:
        raise SpecError(f"max_text_segments must be an int >= 2, got {mts!r}")

    # A quoted "false" is a truthy string, so an unvalidated boolean field would
    # silently enable the behaviour it names (e.g. `drop_gridlines: "false"`
    # would drop the gridlines).  Reject anything that is not a real bool.
    for k in ("aspect_lock", "allow_decouple_axes", "accept_stroke_retier",
              "marker_inline", "merge_superscripts", "drop_gridlines", "dry_run"):
        if not isinstance(spec.get(k), bool):
            raise SpecError(
                f"{k} must be a JSON boolean, got {spec.get(k)!r} "
                f'(a quoted "false" is truthy and would be honoured as true)')

    for k in ("source_pdf", "output_pdf", "scratch_root", "font_regular_ttf", "font_bold_ttf"):
        p = spec[k]
        if not isinstance(p, str) or not os.path.isabs(p):
            raise SpecError(f"{k}: must be an absolute path, got {p!r}")
    if not os.path.exists(spec["source_pdf"]):
        raise SpecError(f"source_pdf does not exist: {spec['source_pdf']}")
    for k in ("font_regular_ttf", "font_bold_ttf"):
        if not os.path.exists(spec[k]):
            raise SpecError(f"{k} does not exist: {spec[k]}")

    # D6: the two OPTIONAL faces.  Each is declared as a PAIR - a PostScript
    # name AND the TrueType file - because the name is what the emitted
    # /BaseFont carries and the file is what the subset is built from; half
    # a declaration cannot be honoured, so it is refused rather than guessed.
    for ps_key, ttf_key in (("font_italic", "font_italic_ttf"),
                            ("font_bold_italic", "font_bold_italic_ttf")):
        ps_name = spec.get(ps_key)
        ttf = spec.get(ttf_key)
        if (ps_name is None) != (ttf is None):
            raise SpecError(
                f"{ps_key} and {ttf_key} must be declared together: the "
                f"PostScript name and the TrueType file of an optional face "
                f"are one declaration")
        if ps_name is None:
            continue
        if not isinstance(ps_name, str) or not ps_name.strip():
            raise SpecError(f"{ps_key} must be a non-empty PostScript name")
        if not isinstance(ttf, str) or not os.path.isabs(ttf):
            raise SpecError(f"{ttf_key}: must be an absolute path, got {ttf!r}")
        if not os.path.exists(ttf):
            raise SpecError(f"{ttf_key} does not exist: {ttf}")

    root = os.path.normcase(os.path.abspath(spec["scratch_root"]))
    out = os.path.normcase(os.path.abspath(spec["output_pdf"]))
    if not (out == root or out.startswith(root + os.sep)):
        raise SpecError(f"output_pdf must live under scratch_root ({root}); got {out}")

    if not isinstance(spec["source_page"], int) or spec["source_page"] < 0:
        raise SpecError("source_page must be a non-negative int")

    spec["source_frame_td"] = _rect4(spec["source_frame_td"], "source_frame_td")
    spec["source_cell_td"] = _rect4(spec["source_cell_td"], "source_cell_td")
    _resolve_target_frame(spec)

    pr = spec["prune_rects_td"]
    if not isinstance(pr, list):
        raise SpecError("prune_rects_td must be a list")
    _seen_prune_names = set()
    for i, item in enumerate(pr):
        if not isinstance(item, dict) or "rect" not in item or "reason" not in item:
            raise SpecError(f"prune_rects_td[{i}] needs 'rect' and 'reason'")
        if not str(item["reason"]).strip():
            raise SpecError(f"prune_rects_td[{i}] has an empty reason")
        # `name` is REQUIRED.  `r06_layer3` stamps the exemption report with
        # `hit["name"]`, and `plan_text` catches only `Layer3Error`, so a
        # missing name escapes `main` as a bare KeyError instead of a typed
        # refusal.  Requiring it here converts a late crash into an early,
        # precise SpecError.  Names must also be UNIQUE, or the exemption
        # report is ambiguous about which rect dropped a block.
        if "name" not in item:
            raise SpecError(f"prune_rects_td[{i}] needs a 'name'")
        nm = str(item["name"]).strip()
        if not nm:
            raise SpecError(f"prune_rects_td[{i}] has an empty name")
        if nm in _seen_prune_names:
            raise SpecError(
                f"prune_rects_td[{i}] duplicates the name {nm!r}: prune rect "
                f"names must be unique so the exemption report is unambiguous")
        _seen_prune_names.add(nm)
        _rect4(item["rect"], f"prune_rects_td[{i}].rect")

    for k, allowed in _ENUM.items():
        if spec[k] not in allowed:
            raise SpecError(f"{k}: expected one of {allowed}, got {spec[k]!r}")

    if not _is_num(spec["aspect_tolerance"]) or spec["aspect_tolerance"] < 0:
        raise SpecError("aspect_tolerance must be a non-negative number")
    if not _is_num(spec["marker_scale"]) or spec["marker_scale"] <= 0:
        raise SpecError("marker_scale must be > 0")
    if not _is_num(spec["tick_size_pt"]) or spec["tick_size_pt"] < 6.0:
        raise SpecError("tick_size_pt must be >= 6.0 (hard floor)")
    if not _is_num(spec["script_size_pt"]) or spec["script_size_pt"] < 6.0:
        raise SpecError("script_size_pt must be >= 6.0 (hard floor)")
    if not _is_num(spec["min_label_axis_clearance_pt"]) \
            or spec["min_label_axis_clearance_pt"] <= 0:
        raise SpecError("min_label_axis_clearance_pt must be > 0")
    if not _is_num(spec["max_label_tick_centre_offset_pt"]) \
            or spec["max_label_tick_centre_offset_pt"] <= 0:
        raise SpecError("max_label_tick_centre_offset_pt must be > 0")
    if not _is_num(spec["max_label_axis_clearance_pt"]) \
            or spec["max_label_axis_clearance_pt"] <= 0:
        raise SpecError("max_label_axis_clearance_pt must be > 0")
    if spec["max_label_axis_clearance_pt"] < spec["min_label_axis_clearance_pt"]:
        raise SpecError("max_label_axis_clearance_pt must be >= "
                        "min_label_axis_clearance_pt")
    if not _is_num(spec["label_baseline_offset_tolerance_pt"]) \
            or spec["label_baseline_offset_tolerance_pt"] <= 0:
        raise SpecError("label_baseline_offset_tolerance_pt must be > 0")

    if not _is_num(spec["contrast_backdrop_grey"]) \
            or not (0.0 < float(spec["contrast_backdrop_grey"]) <= 1.0):
        raise SpecError("contrast_backdrop_grey must be a number in (0, 1]")

    drl = spec["delivered_reference_labels"]
    if not isinstance(drl, list):
        raise SpecError("delivered_reference_labels must be a list")
    for i, item in enumerate(drl):
        if not isinstance(item, dict):
            raise SpecError(f"delivered_reference_labels[{i}] must be an object")
        if "reason" not in item:
            raise SpecError(f"delivered_reference_labels[{i}] missing 'reason'")
        if not str(item["reason"]).strip():
            raise SpecError(f"delivered_reference_labels[{i}] has an empty reason")
        if not isinstance(item["source_text"], str) or not item["source_text"]:
            raise SpecError(f"delivered_reference_labels[{i}].source_text must be "
                            f"a non-empty string")
        if item.get("side") not in DELIVERED_SIDE_KEYS:
            raise SpecError(f"delivered_reference_labels[{i}].side must be one of "
                            f"{sorted(DELIVERED_SIDE_KEYS)}, got {item.get('side')!r}")
        # T11: the measured edge and the measured gap are SIDE-SPECIFIC.  A
        # right-side label is measured by its LEFT edge against the RIGHT spine,
        # so demanding the left-side keys for it made the reference
        # unrepresentable.
        for key in DELIVERED_SIDE_KEYS[item["side"]]:
            if key not in item:
                raise SpecError(f"delivered_reference_labels[{i}] (side "
                                f"{item['side']!r}) missing '{key}'")
            if not _is_num(item[key]):
                raise SpecError(f"delivered_reference_labels[{i}].{key} must be a number")

    tiers = spec["stroke_tiers"]
    if not (isinstance(tiers, list) and tiers and all(_is_num(t) and t > 0 for t in tiers)):
        raise SpecError("stroke_tiers must be a non-empty list of positive numbers")
    bp = spec["stroke_breakpoints"]
    if not (isinstance(bp, list) and bp and all(
            isinstance(b, (list, tuple)) and len(b) == 2 and _is_num(b[0]) and _is_num(b[1])
            for b in bp)):
        raise SpecError("stroke_breakpoints must be a list of [upper, tier] pairs")
    for b in bp:
        if b[1] not in tiers:
            raise SpecError(f"stroke_breakpoints tier {b[1]} is not in stroke_tiers {tiers}")

    # A4/P1: a spec that overrides stroke_role_tiers must still cover EVERY
    # family r02_classify.ROLE_FAMILY can produce (plus the "minor" subrole
    # family r04_layer1.role_family derives from the ticks family).  Without
    # this the build would die later at r04_layer1.retier with a Layer1Error
    # that no stage reports as a spec problem.
    srt = spec["stroke_role_tiers"]
    if not isinstance(srt, dict):
        raise SpecError("stroke_role_tiers must be an object")
    for fam, w in srt.items():
        if not _is_num(w) or w <= 0:
            raise SpecError(f"stroke_role_tiers[{fam!r}] must be a positive number")
    from r02_classify import ROLE_FAMILY
    required_families = set(ROLE_FAMILY.values()) | {"minor"}
    missing_families = sorted(required_families - set(srt))
    if missing_families:
        raise SpecError(
            f"stroke_role_tiers is missing the role families {missing_families} that "
            f"r02_classify.ROLE_FAMILY can produce (have {sorted(srt)})")

    for i, ov in enumerate(spec["stroke_role_overrides"]):
        norm = normalize_stroke_override(ov, f"stroke_role_overrides[{i}]")
        if norm["width_pt"] not in tiers:
            raise SpecError(f"stroke_role_overrides[{i}].width_pt "
                            f"{ov['width_pt']} not a tier")

    for i, ov in enumerate(spec["classification_overrides"]):
        if not isinstance(ov, dict) or "match" not in ov or "role" not in ov \
                or not str(ov.get("reason", "")).strip():
            raise SpecError(f"classification_overrides[{i}] needs match, role and a reason")

    for i, rule in enumerate(spec["superscript_rules"]):
        if not isinstance(rule, dict):
            raise SpecError(f"superscript_rules[{i}] must be an object")
        for key in ("base_text", "script_text", "emit", "reason"):
            if key not in rule:
                raise SpecError(f"superscript_rules[{i}] missing '{key}'")
        if not str(rule["reason"]).strip():
            raise SpecError(f"superscript_rules[{i}] has an empty reason")
        # A4: the declared `emit` must be the VALUE the (base, script) pair
        # denotes, i.e. base ** script - NOT base * script.  U+2212 MINUS SIGN
        # is normalised to ASCII '-' first.  Every operand must be numeric and
        # anything else fails closed with SpecError: load_spec only catches
        # SpecError, so a bare ValueError from float() would escape uncaught.
        def _num(text, field):
            try:
                return float(str(text).replace("\u2212", "-"))
            except (TypeError, ValueError):
                raise SpecError(
                    f"superscript_rules[{i}].{field} must be numeric so the rule can "
                    f"be validated, got {text!r}") from None

        base = _num(rule["base_text"], "base_text")
        script = _num(rule["script_text"], "script_text")
        emit = _num(rule["emit"], "emit")
        try:
            want = base ** script
        except (TypeError, ValueError, OverflowError, ZeroDivisionError) as exc:
            raise SpecError(
                f"superscript_rules[{i}]: {rule['base_text']!r} ** "
                f"{rule['script_text']!r} is not a real number ({exc})") from None
        if isinstance(want, complex) or not math.isclose(want, emit, rel_tol=1e-9):
            raise SpecError(
                f"superscript_rules[{i}]: emit {rule['emit']!r} is not "
                f"{rule['base_text']!r} ** {rule['script_text']!r} = {want!r}")

    if spec["cap_length_policy"] == "fixed" and not _is_num(spec["cap_length_pt"]):
        raise SpecError("cap_length_policy='fixed' requires a numeric cap_length_pt")

    if spec["audit_json"] is None:
        spec["audit_json"] = spec["output_pdf"] + ".reflow.json"
    if not os.path.isabs(spec["audit_json"]):
        raise SpecError("audit_json must be an absolute path")
    a = os.path.normcase(os.path.abspath(spec["audit_json"]))
    if not a.startswith(root + os.sep):
        raise SpecError(f"audit_json must live under scratch_root ({root})")


# --------------------------------------------------------------------------- CLI
def add_cli_arguments(p: argparse.ArgumentParser) -> None:
    """Flags that override spec fields.  None of them carry a project value."""
    p.add_argument("--spec", required=True)
    p.add_argument("-o", "--output", dest="output_pdf")
    p.add_argument("--audit-json", dest="audit_json")
    p.add_argument("--dry-run", dest="dry_run", action="store_true", default=None)
    p.add_argument("--allow-decouple-axes", "--decouple-axes-scale",
                   dest="allow_decouple_axes", action="store_true", default=None)
    p.add_argument("--no-aspect-lock", dest="aspect_lock", action="store_false", default=None)
    p.add_argument("--aspect-tolerance", dest="aspect_tolerance", type=float)
    p.add_argument("--data-aspect", dest="data_aspect")
    p.add_argument("--stroke-policy", dest="stroke_policy")
    p.add_argument("--accept-stroke-retier", dest="accept_stroke_retier",
                   action="store_true", default=None)
    p.add_argument("--marker-scale", dest="marker_scale", type=float)
    p.add_argument("--tick-length-policy", dest="tick_length_policy")
    p.add_argument("--cap-length-policy", dest="cap_length_policy")
    p.add_argument("--tick-pad-policy", dest="tick_pad_policy")
    p.add_argument("--tick-size-pt", dest="tick_size_pt", type=float)
    p.add_argument("--merge-superscripts", dest="merge_superscripts",
                   action="store_true", default=None)
    p.add_argument("--no-merge-superscripts", dest="merge_superscripts",
                   action="store_false")
    p.add_argument("--out-page", dest="out_page")
    p.add_argument("--anchor-search-pt", dest="anchor_search_pt", type=float)
    p.add_argument("--min-label-gap-pt", dest="min_label_gap_pt", type=float)


def load_spec(path: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    if not os.path.exists(path):
        raise SpecError(f"spec file not found: {path}")
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    # T13: the version check and the retention both live in `build_spec` now, so
    # a spec assembled in code and a spec read from a file validate identically.
    return build_spec(data, overrides)


def _main() -> int:
    import sys
    p = argparse.ArgumentParser(description="validate a reflow spec and print the merged result")
    add_cli_arguments(p)
    ns = p.parse_args()
    overrides = {k: v for k, v in vars(ns).items() if k != "spec"}
    try:
        spec = load_spec(ns.spec, overrides)
    except SpecError as e:
        print(f"SPEC ERROR: {e}", file=sys.stderr)
        return 2
    print(json.dumps(spec, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
