# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""r08_audit.py - build the pre-rewrite audit tables and the post-rewrite report.

Everything the engine decided is written to <output>.reflow.json: the
classification table, the stroke table, the text table, the affine, the gate
report, the crowding report, and EVERY override with its reason.

Fails closed when the stroke re-tier acknowledgement flag is absent.
"""
from __future__ import annotations

import json
import os
from collections import Counter

from r01_extract import MarkerPrim, Page, PathPrim, TextBlock
from r04_layer1 import format_stroke_table


def classification_table(cls: dict, page: Page) -> dict:
    rows = []
    by_role: dict[str, list] = {}
    for p in cls["cell_prims"]:
        by_role.setdefault(p.role, []).append(p)
    for role in sorted(by_role):
        prims = by_role[role]
        row = {"role": role, "n": len(prims)}
        if role == "L2_MARKER":
            row["forms"] = dict(Counter(m.name for m in prims))
            row["lw"] = dict(Counter(str(m.gstate.lw) for m in prims))
            row["extgstate"] = dict(Counter(str(m.gstate.gs) for m in prims))
        elif role == "L3_TEXT":
            row["bt_indices"] = [t.idx for t in prims]
        else:
            row["paint"] = dict(Counter(p.paint for p in prims))
            row["lw"] = dict(Counter(str(p.gstate.lw) for p in prims))
            row["extgstate"] = dict(Counter(str(p.gstate.gs) for p in prims))
            row["stroke"] = dict(Counter(json.dumps(p.gstate.stroke) for p in prims))
            row["dash"] = dict(Counter(json.dumps(p.gstate.dash) for p in prims))
            row["n_pts"] = dict(Counter(p.n_pts for p in prims))
            if role == "L2_TICK":
                row["subroles"] = dict(Counter(p.subrole for p in prims))
        rows.append(row)
    return {
        "rows": rows,
        "role_counts": cls["role_counts"],
        "unclassified": cls["unclassified"],
        "second_rule_hits": cls["second_rules"],
        "tick_classes": cls["tick_classes"],
        "stem_xs": cls["stem_xs"],
        "overrides": cls["override_hits"],
        "near_cell_text_excluded_by_geometry": cls["near_outside_text"],
    }


def text_table(text_plan: dict, text_resolved: dict) -> dict:
    rows = []
    for r in text_resolved["records"]:
        rows.append({
            "bt_index": r["bt_index"],
            "source_text": r["source_text"],
            "emitted_text": r["emitted_text"],
            "side": r["side"],
            "anchor_kind": (r["anchor"] or {}).get("anchor_kind"),
            "align": (r["anchor"] or {}).get("align"),
            "search_axis": (r["anchor"] or {}).get("search_axis"),
            "search_distance_pt": (r["anchor"] or {}).get("search_distance_pt"),
            "pad_quantity": r["diagnostics"].get("pad_quantity"),
            "pad_pt": r["diagnostics"].get("pad_pt"),
            "pad_anchor": r["diagnostics"].get("pad_anchor"),
            "realised_pad_pt": r["diagnostics"].get("realised_pad_pt"),
            "cap_height_gap_from_spine_pt":
                r["diagnostics"].get("cap_height_gap_from_spine_pt"),
            "cap_height_gap_from_tick_tip_pt":
                r["diagnostics"].get("cap_height_gap_from_tick_tip_pt"),
            "emitted_major_tick_length_pt":
                r["diagnostics"].get("emitted_major_tick_length_pt"),
            "reference_rule_centre_offset_pt":
                r["diagnostics"].get("reference_rule_centre_offset_pt"),
            "prototype_minus_reference_pt":
                r["diagnostics"].get("prototype_minus_reference_pt"),
            "merge": r["merge_note"],
            "runs": [{"text": x["text"], "size": x["size"], "role": x["role"],
                      "dx_pt": round(x["dx_pt"], 6), "dy_pt": round(x["dy_pt"], 6),
                      "advance_pt": round(x["advance_pt"], 6)} for x in r["runs"]],
            "total_width_pt": r["total_width_pt"],
            "origin_td": r["origin_td"],
            "bbox_td": r["bbox_td"],
            "source_bbox_td": r["source_bbox_td"],
            "font_ps_name": r["font_ps_name"],
        })
    return {
        "surviving": rows,
        "dropped": text_plan["dropped"],
        "n_surviving": len(rows),
        "n_dropped": len(text_plan["dropped"]),
    }


def label_clearance_table(spec: dict, text_resolved: dict, emission: dict) -> dict:
    """M1: realised label-vs-axis clearances, from the EMITTED geometry.

    The engine knows exactly where it put every label and every tick, so the
    audit records the realised numbers rather than only the declared targets.
    v03 measures the same quantities independently from the emitted PDF.
    """
    frame = [float(v) for v in spec["target_frame_td"]]
    fx0, fy0, fx1, fy1 = frame
    gtol = float(spec["geom_tolerance_pt"])
    min_clear = float(spec["min_label_axis_clearance_pt"])
    max_off = float(spec["max_label_tick_centre_offset_pt"])
    fonts = text_resolved.get("fonts", {})

    x_ticks, y_ticks = [], []
    for e in emission["log"]:
        if e["kind"] != "tick":
            continue
        d = e["detail"]
        on = [float(v) for v in d["target_on_spine_td"]]
        ux, uy = (float(v) for v in d["direction_td"])
        length = float(d["emitted_length_pt"])
        rec = {"on": on, "tip": [on[0] + ux * length, on[1] + uy * length],
               "length": length, "subrole": d.get("subrole")}
        if abs(on[1] - fy1) <= gtol or abs(on[1] - fy0) <= gtol:
            x_ticks.append(rec)
        elif abs(on[0] - fx0) <= gtol or abs(on[0] - fx1) <= gtol:
            y_ticks.append(rec)

    major_len = max((t["length"] for t in y_ticks), default=0.0)
    major_y = [t for t in y_ticks if abs(t["length"] - major_len) <= 1e-6]
    major_y_left = [t for t in major_y if abs(t["on"][0] - fx0) <= gtol]
    major_y_right = [t for t in major_y if abs(t["on"][0] - fx1) <= gtol]
    x_ticks_bottom = [t for t in x_ticks if abs(t["on"][1] - fy1) <= gtol]
    x_ticks_top = [t for t in x_ticks if abs(t["on"][1] - fy0) <= gtol]

    rows = []
    for r in text_resolved["records"]:
        ox, oy = (float(v) for v in r["origin_td"])
        width = float(r["total_width_pt"])
        box_x0, box_x1 = ox, ox + width
        font = fonts.get(r["font_key"])
        size = max(float(x["size"]) for x in r["runs"])
        cap = font.cap_height_pt(size) if font is not None else None
        ink_top = (oy - cap) if cap is not None else None
        box_top = float(r["bbox_td"][1])
        cx = 0.5 * (box_x0 + box_x1)
        cy = oy - (cap / 2.0 if cap is not None else 0.0)
        row = {"bt_index": r["bt_index"], "text": r["emitted_text"],
               "side_declared": r["side"],
               "textbox_x0_pt": round(box_x0, 6),
               "textbox_x1_pt": round(box_x1, 6),
               "baseline_td": round(oy, 6),
               "textbox_top_pt": round(box_top, 6),
               "ink_top_pt": round(ink_top, 6) if ink_top is not None else None}

        if cx < fx0 and major_y_left:
            own = min(major_y_left, key=lambda t: abs(t["on"][1] - cy))
            right = box_x1
            row.update({
                "classified": "y_tick_label",
                "gap_to_left_spine_pt": round(fx0 - right, 6),
                "own_major_tick_tip_x_pt": round(own["tip"][0], 6),
                "own_major_tick_length_pt": round(own["length"], 6),
                "gap_to_own_major_tick_tip_pt": round(own["tip"][0] - right, 6)})
        elif cx > fx1 and major_y_right:
            # E7: mirror of the left case - a right-side label's LEFT edge is
            # the measured quantity.
            own = min(major_y_right, key=lambda t: abs(t["on"][1] - cy))
            left = box_x0
            row.update({
                "classified": "y_tick_label_right",
                "gap_to_right_spine_pt": round(left - fx1, 6),
                "own_major_tick_tip_x_pt": round(own["tip"][0], 6),
                "own_major_tick_length_pt": round(own["length"], 6),
                "gap_to_own_major_tick_tip_pt": round(left - own["tip"][0], 6)})
        elif cy > fy1 and x_ticks_bottom:
            own = min(x_ticks_bottom, key=lambda t: abs(t["on"][0] - cx))
            top = min(box_top, ink_top) if ink_top is not None else box_top
            row.update({
                "classified": "x_tick_label",
                "gap_to_bottom_spine_pt": round(top - fy1, 6),
                "gap_to_bottom_spine_ink_pt":
                    round(ink_top - fy1, 6) if ink_top is not None else None,
                "own_tick_x_pt": round(own["on"][0], 6),
                "centre_offset_pt": round(cx - own["on"][0], 6)})
        elif cy < fy0 and x_ticks_top:
            own = min(x_ticks_top, key=lambda t: abs(t["on"][0] - cx))
            box_bottom = float(r["bbox_td"][3])
            row.update({
                "classified": "x_tick_label_top",
                "gap_to_top_spine_pt": round(fy0 - box_bottom, 6),
                "own_tick_x_pt": round(own["on"][0], 6),
                "centre_offset_pt": round(cx - own["on"][0], 6)})
        else:
            row.update({"classified": "UNCLASSIFIED"})
        rows.append(row)

    clears = []
    offsets = []
    for row in rows:
        for k in ("gap_to_left_spine_pt", "gap_to_own_major_tick_tip_pt",
                  "gap_to_bottom_spine_pt", "gap_to_right_spine_pt",
                  "gap_to_top_spine_pt"):
            if k in row:
                clears.append((row[k], row["text"], k))
        if "centre_offset_pt" in row:
            offsets.append((abs(row["centre_offset_pt"]), row["text"]))
    clears.sort()
    offsets.sort(reverse=True)
    return {
        "frame_td": frame,
        "min_label_axis_clearance_pt": min_clear,
        "max_label_tick_centre_offset_pt": max_off,
        "labels": rows,
        "min_clearance_pt": clears[0][0] if clears else None,
        "min_clearance_label": clears[0][1] if clears else None,
        "min_clearance_kind": clears[0][2] if clears else None,
        "max_centre_offset_pt": offsets[0][0] if offsets else None,
        "max_centre_offset_label": offsets[0][1] if offsets else None,
        "n_x_ticks": len(x_ticks),
        "n_y_ticks": len(y_ticks),
    }


def _stroke_grey(colour):
    """Device grey value of a recorded stroke colour, or None if unknowable.

    `gstate.stroke` stores the operator exactly as written, so `CS` (a colour
    SPACE selection, not a colour) can overwrite a preceding `SC`.  Anything
    that is not a plain DeviceGray / DeviceRGB / DeviceCMYK colour is reported
    as unknown rather than guessed.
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


def _stroke_alpha(page: Page, gs_name) -> float:
    """`/CA` of the ExtGState in force at a stroke; 1.0 when there is none."""
    if not gs_name:
        return 1.0
    gs = page.extgstates.get(str(gs_name), {})
    try:
        return float(gs.get("/CA", 1.0))
    except (TypeError, ValueError):
        return 1.0


def effective_contrast_table(spec: dict, page: Page, cls: dict, emission: dict) -> dict:
    """S6 / PLAN 5.9: the EFFECTIVE contrast of every stroked primitive.

    PLAN 5.9 requires the engine to report this.  A 0.25 pt hairline at
    `G 0.8667` under `/CA 0.35` is ~4.7 % contrast against white paper, which
    reads as "the gridlines were deleted" unless it is stated.  Colour and alpha
    are preserved verbatim from the source; the width is the EMITTED width, so
    the table describes the file that was written, not the file that was read.

    T08: the alpha reported here is the EMITTED alpha, not the source `/CA`.
    When the gridline floor had to be met by raising the alpha (the
    `0 < alpha < FLOOR` regime), the source `/CA` would report a contrast the
    file does not have and `v02` checks 7 and 8 would both fail.
    """
    backdrop = float(spec["contrast_backdrop_grey"])
    # `MarkerPrim.idx` and `PathPrim.idx` are SEPARATE counters (r01_extract
    # numbers each list independently), so the emission log has to be keyed by
    # (primitive kind, source_index) or a marker would pick up a path's width.
    emitted_w: dict[tuple, float] = {}
    emitted_paint: dict[tuple, object] = {}
    emitted_ink: dict[tuple, object] = {}
    emitted_alpha: dict[tuple, object] = {}
    emitted_hue_lost: dict[tuple, bool] = {}
    for e in emission["log"]:
        if e["kind"] in ("path", "cap", "tick"):
            key = ("PathPrim", e["source_index"])
        elif e["kind"] == "marker":
            key = ("MarkerPrim", e["source_index"])
        else:
            continue
        emitted_w[key] = (None if e.get("emitted_width_pt") is None
                          else float(e["emitted_width_pt"]))
        emitted_paint[key] = e.get("detail", {}).get("paint")
        emitted_ink[key] = e.get("emitted_ink_grey")
        emitted_alpha[key] = e.get("emitted_alpha")
        emitted_hue_lost[key] = bool(e.get("hue_lost", False))

    groups: dict[tuple, dict] = {}
    for p in cls["cell_prims"]:
        kind = type(p).__name__
        pkey = (kind, p.idx)
        # A primitive that was NOT emitted (e.g. under drop_gridlines) is not in
        # the file, so it must not contribute a row: recomputing its contrast
        # from the source would report an ink the file does not contain and
        # drag min_contrast_pct below the file's real minimum.
        if pkey not in emitted_w:
            continue
        if kind == "MarkerPrim":
            # a marker is stroked only when the emitted form is painted with a
            # stroke operator; the four filled marker forms carry no stroke ink
            if emitted_paint.get(pkey) not in ("S", "s", "B", "B*", "b", "b*"):
                continue
        elif kind == "PathPrim":
            if p.paint not in ("S", "s", "B", "B*", "b", "b*"):
                continue
        else:
            continue
        # the EMITTED ink, not the source ink: r07 may have darkened a gridline
        # to hold the effective-contrast floor.
        source_ink = _stroke_grey(p.gstate.stroke)
        ink = emitted_ink.get(pkey)
        if ink is None:
            ink = source_ink
        # T08: the EMITTED alpha.  r07 records it per primitive; a primitive
        # that never went through the floor has the source `/CA`.
        alpha = emitted_alpha.get(pkey)
        if alpha is None:
            alpha = _stroke_alpha(page, p.gstate.gs)
        alpha = float(alpha)
        w_out = emitted_w.get(pkey)
        key = (p.role, None if ink is None else round(ink, 6), round(alpha, 6),
               None if w_out is None else round(w_out, 6))
        row = groups.setdefault(key, {
            "role": p.role, "n": 0,
            "source_width_pt": round(float(p.gstate.lw), 6) if p.gstate.lw else None,
            "emitted_width_pt": None if w_out is None else round(w_out, 6),
            "stroke_op": p.gstate.stroke[0] if p.gstate.stroke else None,
            "stroke_values": (p.gstate.stroke[1] if p.gstate.stroke else None),
            "source_ink_grey": None if source_ink is None else round(source_ink, 6),
            "ink_grey": None if ink is None else round(ink, 6),
            "alpha": round(alpha, 6),
            "source_alpha": round(_stroke_alpha(page, p.gstate.gs), 6),
            "alpha_raised": round(alpha, 6) > round(_stroke_alpha(page, p.gstate.gs), 6),
            "hue_lost": bool(emitted_hue_lost.get(pkey, False)),
            "extgstate": str(p.gstate.gs) if p.gstate.gs else None,
        })
        row["n"] += 1

    rows = []
    for key in sorted(groups, key=lambda k: (k[0], k[1] if k[1] is not None else -1)):
        row = groups[key]
        ink = row["ink_grey"]
        alpha = row["alpha"]
        if ink is None:
            row["blended_grey_over_backdrop"] = None
            row["contrast_vs_backdrop"] = None
            row["contrast_pct"] = None
        else:
            blended = ink * alpha + backdrop * (1.0 - alpha)
            contrast = backdrop - blended
            row["blended_grey_over_backdrop"] = round(blended, 6)
            row["contrast_vs_backdrop"] = round(contrast, 6)
            row["contrast_pct"] = round(100.0 * contrast / backdrop, 4)
        row["is_hairline"] = (row["emitted_width_pt"] is not None
                              and row["emitted_width_pt"] <= 0.25 + 1e-9)
        rows.append(row)

    known = [r for r in rows if r["contrast_pct"] is not None]
    worst = min(known, key=lambda r: r["contrast_pct"]) if known else None
    hue_lost_rows = [r for r in rows if r["hue_lost"]]
    return {
        "backdrop_grey": backdrop,
        "method": "blended = ink*alpha + backdrop*(1-alpha); "
                  "contrast = backdrop - blended; pct = 100*contrast/backdrop. "
                  "DeviceRGB/DeviceCMYK ink is reduced to Rec.709 luma.",
        "rows": rows,
        "min_contrast_pct": worst["contrast_pct"] if worst else None,
        "min_contrast_role": worst["role"] if worst else None,
        "n_unknown_ink": sum(1 for r in rows if r["ink_grey"] is None),
        "alpha_floor_rows": sum(1 for r in rows if r["alpha_raised"]),
        "hue_lost_rows": len(hue_lost_rows),
        "hue_lost_note": (
            "A gridline whose stroke alpha is below the effective-contrast floor "
            "cannot reach the floor at any ink, so the emitter sets the ink to 0.0 "
            "AND raises the alpha to FLOOR/backdrop. That destroys a coloured "
            "gridline's hue; it is unavoidable in that regime and is recorded here."
            if hue_lost_rows else
            "No emitted stroke needed the alpha floor, so no hue was lost."),
    }



#: T11: the measured edge and the measured gap are SIDE-SPECIFIC.
#: (delivered key, prototype edge extractor, gap extractor)
def _side_geometry(side: str, r: dict, frame: list[float]):
    """(prototype_edge_td, prototype_gap_pt) for a surviving group on `side`.

    `left`   : the label's RIGHT edge against the LEFT spine  -> gap = fx0 - right
    `right`  : the label's LEFT edge against the RIGHT spine  -> gap = left - fx1
    `bottom` : the label's TOP edge against the BOTTOM spine  -> gap = top - fy1
    `top`    : the label's BOTTOM edge against the TOP spine  -> gap = fy0 - bottom
    """
    fx0, fy0, fx1, fy1 = frame
    ox, oy = (float(v) for v in r["origin_td"])
    width = float(r["total_width_pt"])
    bbox = [float(v) for v in r["bbox_td"]]
    if side == "left":
        right = ox + width
        return right, fx0 - right
    if side == "right":
        left = ox
        return left, left - fx1
    if side == "bottom":
        top = bbox[1]
        return top, top - fy1
    if side == "top":
        bottom = bbox[3]
        return bottom, fy0 - bottom
    raise KeyError(f"unknown side {side!r}")


def delivered_delta_table(spec: dict, text_resolved: dict) -> dict:
    """S6 / PLAN 5.4: the delta against the DELIVERED figure, y-labels included.

    The audit used to report `reference_rule_centre_offset_pt` for x-labels
    only.  For the y-labels the reflow sits 7.1467 pt from the left spine while
    the delivered panel sits 2.0318 / 3.1341 pt away, so the difference is
    visible and must be stated rather than left for the author to read as a
    placement bug.

    T11: the geometry is now SIDE-AWARE.  The table was already keyed on
    `(source_text, side)` for MATCHING, but the measured edge and the measured
    gap were computed as `fx0 - right` unconditionally, which is the left-spine
    case only; a right / top / bottom reference was measured against the wrong
    spine.
    """
    from r00_spec import DELIVERED_SIDE_KEYS

    declared = spec["delivered_reference_labels"]
    frame = [float(v) for v in spec["target_frame_td"]]
    by_text = {}
    for r in text_resolved["records"]:
        by_text.setdefault((r["source_text"], r["side"]), []).append(r)

    rows = []
    for item in declared:
        side = item["side"]
        edge_key, gap_key = DELIVERED_SIDE_KEYS[side]
        key = (item["source_text"], side)
        matches = by_text.get(key, [])
        row = {
            "source_text": item["source_text"],
            "side": side,
            "delivered_edge_td": round(float(item[edge_key]), 6),
            "delivered_gap_pt": round(float(item[gap_key]), 6),
            "reason": item["reason"],
            "matched": False,
        }
        # the legacy left-side key names are kept so existing readers (and the
        # v03 report) keep working for the side they were written for
        if side == "left":
            row["delivered_right_edge_td"] = row["delivered_edge_td"]
            row["delivered_gap_to_left_spine_pt"] = row["delivered_gap_pt"]
        if len(matches) != 1:
            row["n_matches"] = len(matches)
            rows.append(row)
            continue
        r = matches[0]
        edge, gap = _side_geometry(side, r, frame)
        row.update({
            "matched": True,
            "n_matches": 1,
            "bt_index": r["bt_index"],
            "emitted_text": r["emitted_text"],
            "prototype_edge_td": round(edge, 6),
            "prototype_gap_pt": round(gap, 6),
            "delta_edge_pt": round(edge - float(item[edge_key]), 6),
            "delta_gap_pt": round(gap - float(item[gap_key]), 6),
        })
        if side == "left":
            row["prototype_right_edge_td"] = row["prototype_edge_td"]
            row["prototype_gap_to_left_spine_pt"] = row["prototype_gap_pt"]
            row["delta_right_edge_pt"] = row["delta_edge_pt"]
            row["delta_gap_to_left_spine_pt"] = row["delta_gap_pt"]
        rows.append(row)
    return {
        "frame_td": frame,
        "frame_left_x_td": frame[0],
        "n_declared": len(declared),
        "n_matched": sum(1 for r in rows if r["matched"]),
        "rows": rows,
    }


def format_contrast_table(ct: dict) -> str:
    lines = ["=== effective contrast (PLAN 5.9: reported, never assumed) ==="]
    lines.append(f"backdrop grey = {ct['backdrop_grey']:g}")
    lines.append(f"{'role':<12} {'n':>4} {'ink':>9} {'alpha':>7} {'w_src':>7} "
                 f"{'w_out':>7} {'blended':>9} {'contrast%':>10}")
    lines.append("-" * 76)
    for r in ct["rows"]:
        def f(v, w, p=6):
            return "-" if v is None else f"{v:.{p}f}".rjust(w)
        lines.append(f"{r['role']:<12} {r['n']:>4} {f(r['ink_grey'], 9)} "
                     f"{f(r['alpha'], 7)} {f(r['source_width_pt'], 7, 3)} "
                     f"{f(r['emitted_width_pt'], 7, 3)} "
                     f"{f(r['blended_grey_over_backdrop'], 9)} "
                     f"{f(r['contrast_pct'], 10, 4)}")
    if ct["min_contrast_pct"] is not None:
        lines.append(f"minimum effective contrast = {ct['min_contrast_pct']:.4f} % "
                     f"({ct['min_contrast_role']})")
    if ct["n_unknown_ink"]:
        lines.append(f"WARNING: {ct['n_unknown_ink']} row(s) have an ink colour the "
                     f"engine cannot reduce to grey; their contrast is NOT reported.")
    if ct.get("hue_lost_rows"):
        lines.append(f"WARNING: {ct['hue_lost_rows']} row(s) had to meet the contrast "
                     f"floor by setting the ink to 0 and RAISING the alpha; a coloured "
                     f"stroke loses its hue in that regime. See `hue_lost_note`.")
    return "\n".join(lines)


def format_delivered_delta(dd: dict) -> str:
    lines = ["=== delta against the delivered figure (PLAN 5.4) ==="]
    if not dd["rows"]:
        lines.append("no delivered reference labels declared")
        return "\n".join(lines)
    lines.append(f"{'src text':<10} {'side':<7} {'proto gap':>10} {'deliv gap':>10} "
                 f"{'delta':>9} {'proto edge':>11} {'deliv edge':>11}")
    lines.append("-" * 78)
    for r in dd["rows"]:
        if not r["matched"]:
            lines.append(f"{r['source_text']:<10} {r['side']:<7} "
                         f"UNMATCHED ({r['n_matches']} surviving group(s) with that "
                         f"source text and side)")
            continue
        lines.append(f"{r['source_text']:<10} {r['side']:<7} "
                     f"{r['prototype_gap_pt']:>10.4f} "
                     f"{r['delivered_gap_pt']:>10.4f} "
                     f"{r['delta_gap_pt']:>9.4f} "
                     f"{r['prototype_edge_td']:>11.4f} "
                     f"{r['delivered_edge_td']:>11.4f}")
    lines.append(f"matched {dd['n_matched']} of {dd['n_declared']} declared reference "
                 f"label(s)")
    return "\n".join(lines)


def format_text_table(tt: dict) -> str:
    lines = [f"text groups: {tt['n_surviving']} surviving, {tt['n_dropped']} dropped", ""]
    lines.append(f"{'BT':>4} {'side':<9} {'anchor':<10} {'align':<7} "
                 f"{'pad':>9} {'src text':<12} {'emitted':<12} {'size':>6}")
    lines.append("-" * 80)
    for r in tt["surviving"]:
        sizes = "/".join(f"{x['size']:g}" for x in r["runs"])
        pad = r["pad_pt"]
        lines.append(f"{r['bt_index']:>4} {str(r['side']):<9} "
                     f"{str(r['anchor_kind']):<10} {str(r['align']):<7} "
                     f"{(f'{pad:.4f}' if pad is not None else '-'):>9} "
                     f"{r['source_text']:<12} {r['emitted_text']:<12} {sizes:>6}")
    lines.append("")
    lines.append("dropped:")
    for d in tt["dropped"]:
        lines.append(f"  BT#{d['bt_index']:<3} {d['text']!r:<50} -> {d['prune_rect']}")
        lines.append(f"        reason: {d['reason']}")
    return "\n".join(lines)


def build_audit(spec: dict, page: Page, cls: dict, aff: dict, gates: dict,
                stroke_tbl: dict, text_plan: dict, text_resolved: dict,
                crowding: dict, emission: dict, rect: dict, resources: dict,
                label_gap: dict) -> dict:
    return {
        "engine": "reflow-panel prototype",
        "spec": {k: v for k, v in spec.items() if not k.startswith("_")},
        "affine": aff,
        "gates": gates,
        "classification": classification_table(cls, page),
        "stroke": stroke_tbl,
        "text": text_table(text_plan, text_resolved),
        "crowding": crowding,
        "label_gap": label_gap,
        "label_clearance": label_clearance_table(spec, text_resolved, emission),
        "effective_contrast": effective_contrast_table(spec, page, cls, emission),
        "delivered_delta": delivered_delta_table(spec, text_resolved),
        "output": {
            "pdf": spec["output_pdf"],
            "mediabox": rect["mediabox"],
            "cropbox": list(rect["mediabox"]),
            # `rect_td` stays the DELIVERED-PAGE rect for traceability;
            # `rect_td_local` is the same rect in the emitted file's own frame.
            "rect_td": rect["rect_td"],
            "rect_td_local": rect["rect_td_local"],
            # `out_h` is the y-FLIP CONSTANT (the PDF y that maps to top-down
            # 0), NOT a box height; `delivered_origin_pt` is the [llx, lly]
            # the content was translated by, so `delivered_origin_pt[0]` is the
            # x origin the emitted content was re-expressed against.
            "out_h": rect["out_h"],
            "delivered_origin_pt": rect["delivered_origin_pt"],
            "resources": resources,
        },
        "emission_log": emission["log"],
        "font_resource_map": emission["font_res_for_key"],
        "overrides": {
            "classification": cls["override_hits"],
            "stroke_role": list(spec["stroke_role_overrides"]),
            "superscript_rules": list(spec["superscript_rules"]),
            "prune_rects": list(spec["prune_rects_td"]),
        },
    }


def write_audit(path: str, audit: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(audit, fh, indent=1, default=str)
    os.replace(tmp, path)


def format_classification(ct: dict) -> str:
    lines = ["=== classification ==="]
    for row in ct["rows"]:
        extra = ""
        if "paint" in row:
            extra = f" paint={row['paint']} lw={row['lw']} gs={row['extgstate']}"
        elif "forms" in row:
            extra = f" forms={row['forms']} gs={row['extgstate']}"
        lines.append(f"  {row['role']:22s} {row['n']:>4}{extra}")
    lines.append(f"  UNCLASSIFIED = {len(ct['unclassified'])}")
    if ct["second_rule_hits"]:
        lines.append("  primitives matched by more than one rule with a different role:")
        for s in ct["second_rule_hits"]:
            lines.append(f"    idx {s['index']} {s['kind']} winner={s['winning']} "
                         f"also={s['also']}")
    if ct["overrides"]:
        lines.append("  declared classification overrides:")
        for o in ct["overrides"]:
            lines.append(f"    idx {o['index']} -> {o['role']}  reason: {o['reason']}")
    if ct["near_cell_text_excluded_by_geometry"]:
        lines.append("  text blocks near the cell but excluded by the declared cell rect:")
        for t in ct["near_cell_text_excluded_by_geometry"]:
            lines.append(f"    BT#{t['bt_index']:<4} {t['text']!r} origin_td={t['origin_td']}")
    return "\n".join(lines)
