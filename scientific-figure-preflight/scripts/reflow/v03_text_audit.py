# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""v03_text_audit.py - catches font and text-box defects.

Checks, against the EMITTED file:
  0. every page is zero-origin with /CropBox == /MediaBox;
  1. every font object is a Type0 / Identity-H / CIDFontType2 with
     /CIDToGIDMap /Identity, /DW, /W, /ToUnicode and an embedded /FontFile2;
  2. /BaseFont is ArialMT or Arial-BoldMT, and the object is a subset;
  3. /W agrees with the embedded hmtx at width_tolerance_thousandths = 0.25;
  4. every effective size is >= 6.0 pt (measured with PyMuPDF over ALL spans,
     not the tool's min_font_pt, which excludes formula fonts);
  5. Td single-glyph stepping = 0; TJ arrays = 0; mid-line font switches = 0;
     single-character runs = 0 (an isolated combining-mark overlay `BT` with a
     1-glyph `Tj` is the frozen skill's own convention and is exempt);
     combining Mn inside a multi-char run = 0;
  6. no DejaVu / Liberation / forbidden fallback font anywhere;
  7. M1: label-vs-axis clearance.  Per surviving text group, measured on the
     EMITTED file, with the spines and ticks located from the emitted drawings:
       * y-tick labels: right edge vs the left spine, and right edge vs that
         label's own MAJOR tick tip;
       * x-tick labels: top edge vs the bottom spine, and centre offset from
         its own tick.
     Every clearance must be >= min_label_axis_clearance_pt and every centre
     offset <= max_label_tick_centre_offset_pt.  Fails closed: a text block that
     cannot be classified as a tick label is itself a failure.
  8. Phase 4 external anchor: every emitted label's LEFT edge, RIGHT edge and
     BASELINE, measured from the file by PyMuPDF `get_text("rawdict")` - a
     reader that shares no code with r01 - agree with the engine's own
     `_block_extents` box within `geom_tolerance_pt` (edges) and
     `max(label_baseline_offset_tolerance_pt, geom_tolerance_pt)` (baseline).
     The bbox's VERTICAL extent is deliberately not compared: MuPDF derives it
     from the PDF /FontDescriptor /Ascent //Descent normalised to 1 em while
     `_block_extents` uses the embedded font's hhea metrics, a constant
     convention difference ~20x the tolerance.  See `_label_external_anchor`.

Usage: uv run scripts/v03_text_audit.py <out.pdf> <audit.json> <report.json>
"""
from __future__ import annotations

import io
import os
import sys
import unicodedata
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pikepdf
import pymupdf
from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont

import vcommon
from vcommon import check, finish

FORBIDDEN_PREFIXES = ("DejaVu", "Liberation", "Nimbus", "FreeSans", "Bitstream")
WIDTH_TOL = 0.25          # thousandths


def _strip_subset_tag(name: str) -> str:
    """`/ABCDEF+ArialMT` -> `ArialMT`, matching the frozen skill's own helper.

    The skill's builder prefixes a 6-letter subset tag derived from the font
    bytes (`fig_preflight.py:6833-6835`).  This check used to demand the bare
    PostScript name and therefore FORBADE the skill's own convention; it now
    accepts either, while still rejecting any other face.
    """
    n = str(name).lstrip("/")
    if len(n) > 7 and n[6] == "+" and n[:6].isalpha() and n[:6].isupper():
        return n[7:]
    return n


def _font_ink_metrics(rec):
    """Per-font glyph bounds (font units) and vertical metrics.

    Read from the EMBEDDED font, so a label's ink edge is measured from the
    glyph outlines rather than from a font-wide box.
    """
    ttf = TTFont(io.BytesIO(rec["fontfile2_bytes"]))
    try:
        upem = float(ttf["head"].unitsPerEm)
        cmap = ttf.getBestCmap() or {}
        gs = ttf.getGlyphSet()
        bounds = {}
        for cp, name in cmap.items():
            bp = BoundsPen(gs)
            try:
                gs[name].draw(bp)
            except Exception:
                continue
            if bp.bounds:
                bounds[int(cp)] = tuple(float(v) for v in bp.bounds)
        hhea = ttf["hhea"]
        hmtx = ttf["hmtx"]
        advances = {}
        for cp, name in cmap.items():
            try:
                advances[int(cp)] = float(hmtx[name][0])
            except KeyError:
                continue
        return {"upem": upem, "bounds": bounds, "advances": advances,
                "ascent": float(hhea.ascent), "descent": float(hhea.descent)}
    finally:
        ttf.close()


def _block_extents(page, tb, metrics):
    """Text-box and ink extents of one emitted text block, delivered top-down.

    Returns (box, ink) as [x0, y0, x1, y1], or (None, None) if the block cannot
    be measured - the caller turns that into a failure rather than skipping it.
    """
    box = [None, None, None, None]
    ink = [None, None, None, None]

    def upd(arr, i, v, lo):
        arr[i] = v if arr[i] is None else (min(arr[i], v) if lo else max(arr[i], v))

    for r in tb.runs:
        m = metrics.get(r.font_res)
        if m is None:
            return None, None
        ox, oy = page.td(r.origin)
        adv = float(r.advance)
        size = float(r.size)
        k = size / m["upem"]
        upd(box, 0, ox, True)
        upd(box, 2, ox + adv, False)
        upd(box, 1, oy - m["ascent"] * k, True)
        upd(box, 3, oy + abs(m["descent"]) * k, False)
        # glyph ink: the pen advances by the font's own advance, so walk the
        # run character by character using the embedded hmtx widths
        pen = ox
        n_bounds = 0
        for ch in r.text:
            b = m["bounds"].get(ord(ch))
            if b is not None:
                n_bounds += 1
                upd(ink, 0, pen + b[0] * k, True)
                upd(ink, 2, pen + b[2] * k, False)
                upd(ink, 1, oy - b[3] * k, True)
                upd(ink, 3, oy - b[1] * k, False)
            pen += m["advances"].get(ord(ch), 0.0) * k
        if n_bounds == 0:
            return None, None
    return box, ink


def _size_segments(runs):
    """Concatenated text of each consecutive (font, size) segment."""
    segs = []
    for r in runs:
        key = (r.font_res, r.size)
        if segs and segs[-1][0] == key:
            segs[-1][1].append(r.text)
        else:
            segs.append([key, [r.text]])
    return ["".join(t) for _, t in segs]


def _expected_text(runs, spec):
    """The string a source BT block must produce, derived independently.

    F3: the expected string is the SOURCE text, or the DECLARED
    `superscript_rules[].emit` when a rule matched this (base, script) pair and
    merging is on.  An undeclared pair is preserved as-is - never merged.

    T10: this mirrors `r06_layer3.plan_text`'s chain walk exactly.  A group is
    a chain of CONSECUTIVE (base, script) pairs over its (font, size) segments;
    a pair that has a declared rule collapses to `rule["emit"]` and consumes
    both segments, any other pair is preserved as a base run plus a script run.
    For the two-segment case this is exactly the old behaviour.
    """
    segs = _size_segments(runs)
    merge = bool(spec["merge_superscripts"])
    rules = {(r["base_text"], r["script_text"]): r
             for r in spec["superscript_rules"]}
    out = []
    why = "source text"
    i = 0
    while i < len(segs):
        if i + 1 >= len(segs):
            out.append(segs[i])
            i += 1
            continue
        base, script = segs[i], segs[i + 1]
        rule = rules.get((base, script)) if merge else None
        if rule is not None:
            out.append(str(rule["emit"]))
            why = "declared superscript rule"
            i += 2
            continue
        if merge:
            why = "undeclared pair preserved as-is"
        out.append(base)
        out.append(script)
        i += 2
    return "".join(out), why


def _text_content(out_pdf, audit, page):
    """F2 + F3: block count and emitted strings, measured against the source."""
    spec = audit["spec"]
    src = vcommon.parse(spec["source_pdf"], spec["source_page"])
    src_by_idx = {tb.idx: tb for tb in src.text_blocks}
    surviving = audit["text"]["surviving"]

    emitted = ["".join(r.text for r in tb.runs) for tb in page.text_blocks]
    pool = Counter(emitted)

    missing, expected_rows = [], []
    for rec in surviving:
        tb = src_by_idx.get(rec["bt_index"])
        if tb is None:
            missing.append(f"bt#{rec['bt_index']}: no source BT block with that index")
            continue
        expected, why = _expected_text(tb.runs, spec)
        expected_rows.append({"bt_index": rec["bt_index"], "expected": expected,
                              "derived_from": why,
                              "audit_emitted_text": rec["emitted_text"]})
        if rec["emitted_text"] != expected:
            missing.append(f"bt#{rec['bt_index']}: the audit records emitted_text "
                           f"{rec['emitted_text']!r} but the source text implies "
                           f"{expected!r} ({why})")
        if pool[expected] <= 0:
            missing.append(f"bt#{rec['bt_index']}: expected {expected!r} "
                           f"({why}); emitted blocks are {sorted(pool)!r}")
        else:
            pool[expected] -= 1
    leftover = [s for s, n in pool.items() for _ in range(n)]

    count_ok = len(page.text_blocks) == len(surviving)
    return count_ok, missing, leftover, expected_rows, emitted


def _page_boxes(path: str):
    """`[(mediabox, cropbox_or_None), ...]` for EVERY page, read from the file.

    S4: v03 used to read only page 0's `/MediaBox`.  The emitted file is a
    LOCAL zero-origin window, so a non-zero origin - on any page - or a CropBox
    that differs from the MediaBox would move or clip every label measured
    here without any check noticing.
    """
    pdf = pikepdf.open(path)
    try:
        boxes = []
        for pg_obj in pdf.pages:
            o = pg_obj.obj
            m = [float(v) for v in o["/MediaBox"]]
            c = o.get("/CropBox", None)
            boxes.append((m, None if c is None else [float(v) for v in c]))
        return boxes
    finally:
        pdf.close()


def _label_clearance(out_pdf, audit, page, fonts):
    """M1 + F4: per-label clearance against the axes, measured on the emitted file.

    The clearance is a BAND, not a minimum: a label pushed AWAY from its axis
    grows the gap and used to pass every check, which is the same anchoring-bug
    class as pre-work B1.  The realised pad is additionally compared against the
    DECLARED pad within `label_baseline_offset_tolerance_pt`.
    """
    spec = audit["spec"]
    # P0: the emitted page is a local zero-origin window, so the y-flip constant
    # is `audit["output"]["out_h"]`, NOT the delivered page height.  Everything
    # measured here comes from the same file, so the x values are all LOCAL and
    # the y values are all delivered top-down - internally consistent, and every
    # compared quantity is a difference.
    fr = vcommon.output_frame(audit)
    out_h = fr["out_h"]
    gtol = float(spec["geom_tolerance_pt"])
    min_clear = float(spec["min_label_axis_clearance_pt"])
    max_clear = float(spec["max_label_axis_clearance_pt"])
    max_off = float(spec["max_label_tick_centre_offset_pt"])
    pad_tol = float(spec["label_baseline_offset_tolerance_pt"])
    tick_max = float(spec["tick_max_len_pt"])

    pad_by_text = {}
    for r in audit["text"]["surviving"]:
        pad_by_text[r["emitted_text"]] = (r.get("pad_quantity"), r.get("pad_pt"))

    # S4: every page's boxes are read, not just page 0's /MediaBox.  `mb` is
    # still the page-0 box the geometry below is measured against (the emitted
    # file is one page), but it now comes from the same per-page sweep the
    # zero-origin check in `main` inspects.
    mb = _page_boxes(out_pdf)[0][0]

    doc = pymupdf.open(out_pdf)
    try:
        # The emitted file is ONE page, so `doc[0]` is deliberate here.
        drawings = doc[0].get_drawings()
    finally:
        doc.close()

    horiz, vert = vcommon.axis_segments(drawings, mb, out_h)
    fr = vcommon.axes_frame(horiz, vert)
    if fr is None:
        return False, {"error": "no axes frame in the emitted file"}, \
            ["no axes frame in the emitted file"]
    frame = fr["frame_td"]
    fx0, fy0, fx1, fy1 = frame
    x_ticks, y_ticks = vcommon.axis_ticks(horiz, vert, frame, tick_max, gtol)
    if not x_ticks or not y_ticks:
        return False, {"frame_td": frame}, \
            [f"ticks not found in the emitted file (x={len(x_ticks)}, "
             f"y={len(y_ticks)})"]

    major_len = max(t["length"] for t in y_ticks)
    major_y = [t for t in y_ticks if abs(t["length"] - major_len) <= 1e-6]
    # E7: a right-side label must be measured against the RIGHT spine's ticks,
    # and a top-side label against the TOP spine's ticks.  vcommon.axis_ticks
    # only reports the bottom/left spines, so the other two are derived here.
    major_y_right = [t for t in major_y if abs(t["on"][0] - fx1) <= gtol]
    x_ticks_top = []
    for s in vert:
        if s["len"] > tick_max + 1e-6:
            continue
        if abs(s["y0"] - fy0) <= gtol or abs(s["y1"] - fy0) <= gtol:
            tip_y = s["y1"] if abs(s["y0"] - fy0) <= gtol else s["y0"]
            x_ticks_top.append({"on": (s["x"], fy0), "tip": (s["x"], tip_y),
                                "length": s["len"], "width": s["width"]})

    metrics = {}
    for res, rec in fonts.items():
        if rec.get("fontfile2_bytes"):
            metrics[res] = _font_ink_metrics(rec)

    problems = []
    rows = []
    for tb in page.text_blocks:
        box, ink = _block_extents(page, tb, metrics)
        if box is None:
            problems.append(f"BT#{tb.idx}: label extents could not be measured")
            continue
        text = "".join(r.text for r in tb.runs)
        cx = 0.5 * (box[0] + box[2])
        cy = 0.5 * (box[1] + box[3])
        baseline = page.td(tb.runs[0].origin)[1]
        row = {"bt_index": tb.idx, "text": text, "baseline_td": round(baseline, 6)}
        pad_q, pad_declared = pad_by_text.get(text, (None, None))
        realised_pad = None

        if cx < fx0:
            # ---- y-tick label: right edge vs spine and vs its own major tick
            right = max(box[2], ink[2])
            gap_spine = fx0 - right
            own = min(major_y, key=lambda t: abs(t["on"][1] - cy))
            gap_tip = own["tip"][0] - right
            row.update({
                "side": "y_tick_label",
                "right_edge_textbox_pt": round(box[2], 6),
                "right_edge_ink_pt": round(ink[2], 6),
                "gap_to_left_spine_pt": round(gap_spine, 6),
                "own_major_tick_tip_x_pt": round(own["tip"][0], 6),
                "own_major_tick_length_pt": round(own["length"], 6),
                "gap_to_own_major_tick_tip_pt": round(gap_tip, 6)})
            if gap_spine < min_clear:
                problems.append(f"'{text}': right edge is {gap_spine:.6f} pt from the "
                                f"left spine (< {min_clear} pt)")
            if gap_spine > max_clear:
                problems.append(f"'{text}': right edge is {gap_spine:.6f} pt from the "
                                f"left spine (> {max_clear} pt)")
            if gap_tip < min_clear:
                problems.append(f"'{text}': right edge is {gap_tip:.6f} pt from its own "
                                f"major tick tip (< {min_clear} pt)")
            if gap_tip > max_clear:
                problems.append(f"'{text}': right edge is {gap_tip:.6f} pt from its own "
                                f"major tick tip (> {max_clear} pt)")
            if pad_q == "right_edge_gap_to_tick_tip_pt":
                realised_pad = gap_tip
        elif cx > fx1 and major_y_right:
            # ---- E7: right-side label: LEFT edge vs the right spine / own tick
            left = min(box[0], ink[0])
            gap_spine = left - fx1
            own = min(major_y_right, key=lambda t: abs(t["on"][1] - cy))
            gap_tip = left - own["tip"][0]
            row.update({
                "side": "y_tick_label_right",
                "left_edge_textbox_pt": round(box[0], 6),
                "left_edge_ink_pt": round(ink[0], 6),
                "gap_to_right_spine_pt": round(gap_spine, 6),
                "own_major_tick_tip_x_pt": round(own["tip"][0], 6),
                "own_major_tick_length_pt": round(own["length"], 6),
                "gap_to_own_major_tick_tip_pt": round(gap_tip, 6)})
            if gap_spine < min_clear:
                problems.append(f"'{text}': left edge is {gap_spine:.6f} pt from the "
                                f"right spine (< {min_clear} pt)")
            if gap_spine > max_clear:
                problems.append(f"'{text}': left edge is {gap_spine:.6f} pt from the "
                                f"right spine (> {max_clear} pt)")
            if gap_tip < min_clear:
                problems.append(f"'{text}': left edge is {gap_tip:.6f} pt from its own "
                                f"major tick tip (< {min_clear} pt)")
            if gap_tip > max_clear:
                problems.append(f"'{text}': left edge is {gap_tip:.6f} pt from its own "
                                f"major tick tip (> {max_clear} pt)")
            if pad_q == "left_edge_gap_to_tick_tip_pt":
                realised_pad = gap_tip
        elif cy > fy1:
            # ---- x-tick label: top edge vs bottom spine, centre vs its own tick
            top = min(box[1], ink[1])
            gap_spine = top - fy1
            own = min(x_ticks, key=lambda t: abs(t["on"][0] - cx))
            off = cx - own["on"][0]
            row.update({
                "side": "x_tick_label",
                "top_edge_textbox_pt": round(box[1], 6),
                "top_edge_ink_pt": round(ink[1], 6),
                "gap_to_bottom_spine_pt": round(gap_spine, 6),
                "own_tick_x_pt": round(own["on"][0], 6),
                "centre_offset_pt": round(off, 6)})
            if gap_spine < min_clear:
                problems.append(f"'{text}': top edge is {gap_spine:.6f} pt below the "
                                f"bottom spine (< {min_clear} pt)")
            if gap_spine > max_clear:
                problems.append(f"'{text}': top edge is {gap_spine:.6f} pt below the "
                                f"bottom spine (> {max_clear} pt)")
            if abs(off) > max_off:
                problems.append(f"'{text}': centre is {off:.6f} pt from its own tick "
                                f"(> {max_off} pt)")
            if pad_q == "baseline_offset_below_spine_pt":
                realised_pad = baseline - fy1
        elif cy < fy0 and x_ticks_top:
            # ---- E7: top-side label: bottom edge vs the top spine
            bottom = max(box[3], ink[3])
            gap_spine = fy0 - bottom
            own = min(x_ticks_top, key=lambda t: abs(t["on"][0] - cx))
            off = cx - own["on"][0]
            row.update({
                "side": "x_tick_label_top",
                "bottom_edge_textbox_pt": round(box[3], 6),
                "bottom_edge_ink_pt": round(ink[3], 6),
                "gap_to_top_spine_pt": round(gap_spine, 6),
                "own_tick_x_pt": round(own["on"][0], 6),
                "centre_offset_pt": round(off, 6)})
            if gap_spine < min_clear:
                problems.append(f"'{text}': bottom edge is {gap_spine:.6f} pt above the "
                                f"top spine (< {min_clear} pt)")
            if gap_spine > max_clear:
                problems.append(f"'{text}': bottom edge is {gap_spine:.6f} pt above the "
                                f"top spine (> {max_clear} pt)")
            if abs(off) > max_off:
                problems.append(f"'{text}': centre is {off:.6f} pt from its own tick "
                                f"(> {max_off} pt)")
            if pad_q == "baseline_offset_above_spine_pt":
                realised_pad = fy0 - baseline
        else:
            problems.append(f"'{text}' (BT#{tb.idx}): not classifiable as a tick label "
                            f"(centre {cx:.4f},{cy:.4f}; frame {frame})")
            row.update({"side": "UNCLASSIFIED"})

        # F4: the realised pad must equal the DECLARED pad, so a label displaced
        # away from its axis (or perpendicular to it) cannot pass.
        row["pad_quantity"] = pad_q
        row["declared_pad_pt"] = pad_declared
        row["realised_pad_pt"] = (round(realised_pad, 6)
                                  if realised_pad is not None else None)
        if pad_q is None or pad_declared is None:
            problems.append(f"'{text}': no declared pad in the audit for this label")
        elif realised_pad is None:
            problems.append(f"'{text}': declared pad quantity {pad_q!r} could not be "
                            f"measured from the file")
        elif abs(realised_pad - float(pad_declared)) > pad_tol:
            problems.append(
                f"'{text}': realised {pad_q} = {realised_pad:.6f} pt, declared "
                f"{float(pad_declared):.6f} pt, difference "
                f"{abs(realised_pad - float(pad_declared)):.6f} pt "
                f"(> {pad_tol} pt)")
        rows.append(row)

    if not rows:
        problems.append("no emitted text blocks to check")
    detail = {"frame_td": [round(v, 6) for v in frame],
              "min_label_axis_clearance_pt": min_clear,
              "max_label_axis_clearance_pt": max_clear,
              "max_label_tick_centre_offset_pt": max_off,
              "label_baseline_offset_tolerance_pt": pad_tol,
              "labels": rows}
    return not problems, detail, problems


def _label_external_anchor(out_pdf, audit, page, fonts, page_index: int = 0):
    """Phase 4: every emitted label, measured by a SECOND reader.

    `_block_extents` measures a label from the engine's OWN parse of the emitted
    file (r01) plus the embedded font's hhea metrics.  This reads the SAME file
    with PyMuPDF's `get_text("rawdict")` - a reader that shares no code with
    r01 - and compares the two, so a label r01 mis-reads is still caught.

    The vertical EXTENT of a PyMuPDF span bbox cannot be compared against
    `_block_extents`'s box.  MuPDF builds it from the PDF `/FontDescriptor`
    `/Ascent` / `/Descent`, normalised so that ascent - descent = 1 em, while
    `_block_extents` uses the embedded font program's hhea ascent / descent
    over its own unitsPerEm.  On the emitted ArialMT subset that is 728/938 em
    above the baseline against 1854/2048 em, and 210/938 em below against
    434/2048 em - a CONSTANT 0.129154 em / 0.011967 em (1.033232 pt / 0.095732
    pt at 8 pt) that is a metric CONVENTION difference, not a placement error,
    and ~20x the declared tolerance.  Both boxes are right for their own
    convention; comparing them would fail every correct file.

    So the anchor compares the quantities that carry no vertical font metric at
    all: the two HORIZONTAL bbox edges (glyph advances) within
    `geom_tolerance_pt`, and the BASELINE - rawdict's `origin`, which is the pen
    position - within `max(label_baseline_offset_tolerance_pt,
    geom_tolerance_pt)`.

    A PURE DISPLACEMENT of the emitted text does NOT fail here: both readers
    read the SAME emitted file, so a 1 pt shift moves them together and the
    anchor stays green.  Measured on the four +-1 pt x / +-1 pt y displacement
    controls, this check reports max edge error 2.311e-03 pt and max baseline
    error 4.000e-06 pt; those controls fail on the tick-centre / declared-pad
    check instead, which is where a placement error is caught.  What this anchor
    catches is a file the two readers read DIFFERENTLY - a `Tc` that
    `r01_extract` ignores while a renderer applies it, a baseline the engine
    mis-parses.  Fails closed: a label with no matching rawdict line, or a
    rawdict line no label accounts for, is a failure.
    """
    spec = audit["spec"]
    fr = vcommon.output_frame(audit)
    out_h = fr["out_h"]
    xtol = float(spec["geom_tolerance_pt"])
    ytol = max(float(spec["label_baseline_offset_tolerance_pt"]), xtol)

    mb = _page_boxes(out_pdf)[page_index][0]
    metrics = {}
    for res, rec in fonts.items():
        if rec.get("fontfile2_bytes"):
            metrics[res] = _font_ink_metrics(rec)

    doc = pymupdf.open(out_pdf)
    try:
        # P2-4 (LATENT): this used to read page 0 only.  `page_index` selects
        # the page the caller parsed, so the two readers stay on the SAME page;
        # `main` calls this once per page of the emitted file.  `r07_emit.py`
        # appends exactly one page, so the loop runs once today and no test
        # claims multi-page coverage.
        raw = doc[page_index].get_text("rawdict")
    finally:
        doc.close()

    pm_lines = []
    for blk in raw.get("blocks", []):
        for ln in blk.get("lines", []):
            spans = ln.get("spans", [])
            text = "".join(ch.get("c", "")
                           for s in spans for ch in s.get("chars", []))
            if not text:
                continue
            bb = ln["bbox"]
            x0, y0 = vcommon.pm_to_td(mb, out_h, bb[0], bb[1])
            x1, y1 = vcommon.pm_to_td(mb, out_h, bb[2], bb[3])
            origin = spans[0]["origin"]
            ox, oy = vcommon.pm_to_td(mb, out_h, origin[0], origin[1])
            pm_lines.append({"text": text,
                             "bbox": (min(x0, x1), min(y0, y1),
                                      max(x0, x1), max(y0, y1)),
                             "baseline": oy})

    problems = []
    rows = []
    used = set()
    for tb in page.text_blocks:
        box, _ink = _block_extents(page, tb, metrics)
        if box is None:
            problems.append(f"BT#{tb.idx}: label extents could not be measured")
            continue
        text = "".join(r.text for r in tb.runs)
        baseline = page.td(tb.runs[0].origin)[1]
        cands = [i for i, l in enumerate(pm_lines)
                 if l["text"] == text and i not in used]
        if not cands:
            problems.append(f"'{text}': PyMuPDF rawdict has no unclaimed line "
                            f"with this text")
            continue
        # identical strings are disambiguated by the left edge, which is the
        # quantity being checked - a displaced label still finds its own line
        # and then fails on the error, rather than silently passing.
        i = min(cands, key=lambda j: abs(pm_lines[j]["bbox"][0] - box[0]))
        used.add(i)
        pm = pm_lines[i]
        ex0 = abs(pm["bbox"][0] - box[0])
        ex1 = abs(pm["bbox"][2] - box[2])
        ey = abs(pm["baseline"] - baseline)
        rows.append({"bt_index": tb.idx, "text": text,
                     "pm_left_edge_pt": round(pm["bbox"][0], 6),
                     "engine_left_edge_pt": round(box[0], 6),
                     "left_edge_error_pt": round(ex0, 6),
                     "pm_right_edge_pt": round(pm["bbox"][2], 6),
                     "engine_right_edge_pt": round(box[2], 6),
                     "right_edge_error_pt": round(ex1, 6),
                     "pm_baseline_td": round(pm["baseline"], 6),
                     "engine_baseline_td": round(baseline, 6),
                     "baseline_error_pt": round(ey, 6)})
        if ex0 > xtol:
            problems.append(f"'{text}': PyMuPDF left edge {pm['bbox'][0]:.6f} pt vs "
                            f"engine {box[0]:.6f} pt (difference {ex0:.6f} pt "
                            f"> {xtol} pt)")
        if ex1 > xtol:
            problems.append(f"'{text}': PyMuPDF right edge {pm['bbox'][2]:.6f} pt vs "
                            f"engine {box[2]:.6f} pt (difference {ex1:.6f} pt "
                            f"> {xtol} pt)")
        if ey > ytol:
            problems.append(f"'{text}': PyMuPDF baseline {pm['baseline']:.6f} pt vs "
                            f"engine {baseline:.6f} pt (difference {ey:.6f} pt "
                            f"> {ytol} pt)")

    leftover = [l["text"] for i, l in enumerate(pm_lines) if i not in used]
    if leftover:
        problems.append(f"PyMuPDF rawdict lines no emitted label accounts for: "
                        f"{leftover[:3]}")
    if not rows:
        problems.append("no emitted text blocks to anchor")

    detail = {"geom_tolerance_pt": xtol,
              "baseline_tolerance_pt": ytol,
              "labels": rows,
              "unclaimed_pymupdf_lines": leftover}
    return not problems, detail, problems


def _w_array_to_dict(w):
    out = {}
    i = 0
    n = len(w)
    while i < n:
        c = int(w[i])
        i += 1
        nxt = w[i]
        try:
            float(nxt)
            is_num = True
        except (TypeError, ValueError):
            is_num = False
        if not is_num:
            for k, wv in enumerate(nxt):
                out[c + k] = float(wv)
            i += 1
        else:
            c_last = int(nxt)
            i += 1
            wv = float(w[i])
            i += 1
            for cid in range(c, c_last + 1):
                out[cid] = wv
    return out


def main(argv) -> int:
    out_pdf, audit_path, report_path = argv[1], argv[2], argv[3]
    audit = vcommon.load_audit(audit_path)
    spec = audit["spec"]
    allowed = {spec["font_regular"], spec["font_bold"]}
    checks = []

    # ---- 0. every page is zero-origin with /CropBox == /MediaBox ----------
    # S4: v03 never looked at the page boxes at all.  The emitted file is a
    # LOCAL zero-origin window, so a non-zero origin or a CropBox that differs
    # from the MediaBox would move or clip every label measured below without
    # any check noticing.
    bad_boxes = []
    n_pages = 0
    for i, (m, c) in enumerate(_page_boxes(out_pdf)):
        n_pages += 1
        if abs(m[0]) > 0.01 or abs(m[1]) > 0.01:
            bad_boxes.append(f"page {i}: /MediaBox origin ({m[0]}, {m[1]})")
        if c is None:
            bad_boxes.append(f"page {i}: no /CropBox")
            continue
        if abs(c[0]) > 0.01 or abs(c[1]) > 0.01:
            bad_boxes.append(f"page {i}: /CropBox origin ({c[0]}, {c[1]})")
        cerr = max(abs(a - b) for a, b in zip(m, c))
        if cerr > 0.01:
            bad_boxes.append(f"page {i}: /CropBox {c} != /MediaBox {m} "
                             f"(max error {cerr:.6f} pt)")
    checks.append(check("every page is zero-origin with /CropBox == /MediaBox",
                        not bad_boxes and n_pages > 0,
                        bad_boxes[:3] or
                        f"{n_pages} page(s); /MediaBox and /CropBox both have "
                        f"origin (0, 0) and are equal within 0.01 pt"))

    fonts = vcommon.font_objects(out_pdf)

    # ---- 1/2. font object shape ------------------------------------------
    bad = []
    inventory = []
    for res, f in sorted(fonts.items()):
        problems = []
        if f["subtype"] != "/Type0":
            problems.append(f"subtype={f['subtype']}")
        if f["encoding"] != "/Identity-H":
            problems.append(f"encoding={f['encoding']}")
        if f.get("descendant_subtype") != "/CIDFontType2":
            problems.append(f"descendant={f.get('descendant_subtype')}")
        if not f.get("cidtogidmap_is_identity"):
            problems.append(f"CIDToGIDMap={f.get('cidtogidmap')}")
        if not f.get("has_dw"):
            problems.append("no /DW")
        if not f.get("has_w"):
            problems.append("no /W")
        if not f["has_tounicode"]:
            problems.append("no /ToUnicode")
        if not f.get("has_fontfile2"):
            problems.append("no /FontFile2")
        if _strip_subset_tag(f["basefont"]) not in allowed:
            problems.append(f"BaseFont={f['basefont']}")
        if problems:
            bad.append({"resource": res, "problems": problems})
        inventory.append({"resource": res, "basefont": f["basefont"],
                          "subtype": f["subtype"], "encoding": f["encoding"],
                          "cidtogidmap": f.get("cidtogidmap"),
                          "has_dw": f.get("has_dw"), "has_w": f.get("has_w"),
                          "has_tounicode": f["has_tounicode"],
                          "has_fontfile2": f.get("has_fontfile2")})
    checks.append(check("every font object is Type0/Identity-H/CIDFontType2 with "
                        "/CIDToGIDMap /Identity, /DW, /W, /ToUnicode, /FontFile2 "
                        "and an allowed /BaseFont",
                        not bad and bool(fonts),
                        f"{len(fonts)} font objects; problems={bad[:2]}"))

    # ---- 3. /W vs embedded hmtx ------------------------------------------
    from fontTools.ttLib import TTFont
    mismatches = []
    n_checked = 0
    glyph_counts = {}
    for res, f in sorted(fonts.items()):
        if not f.get("fontfile2_bytes"):
            continue
        ttf = TTFont(io.BytesIO(f["fontfile2_bytes"]))
        upem = ttf["head"].unitsPerEm
        order = ttf.getGlyphOrder()
        hmtx = ttf["hmtx"]
        glyph_counts[res] = len(order)
        w = _w_array_to_dict(f["w_array"])
        for gid, gname in enumerate(order):
            try:
                adv = hmtx[gname][0]
            except KeyError:
                continue
            expect = adv * 1000.0 / upem
            got = w.get(gid)
            if got is None:
                mismatches.append({"resource": res, "gid": gid, "got": None,
                                   "expected": expect})
                continue
            n_checked += 1
            if abs(got - expect) > WIDTH_TOL:
                mismatches.append({"resource": res, "gid": gid, "got": got,
                                   "expected": expect})
        ttf.close()
    checks.append(check("/W agrees with the embedded hmtx at 0.25 thousandths",
                        not mismatches,
                        f"{n_checked} CID widths checked across {len(fonts)} fonts; "
                        f"mismatches={mismatches[:3]}"))
    checks.append(check("each embedded font is a subset (not the full face)",
                        all(v < 500 for v in glyph_counts.values()) if glyph_counts else False,
                        f"glyph counts per resource: {glyph_counts}"))

    # ---- F1: ONE font object per PostScript name ---------------------------
    by_face = {}
    for res, f in sorted(fonts.items()):
        by_face.setdefault(_strip_subset_tag(f["basefont"]), []).append(res)
    dup_faces = {k: v for k, v in by_face.items() if len(v) > 1}
    checks.append(check(
        "the output carries exactly one font object per PostScript name",
        not dup_faces and bool(fonts),
        f"{len(fonts)} font object(s); faces -> resources {by_face}; "
        f"glyph counts {glyph_counts}"))

    # ---- 4. every effective size >= 6.0 -----------------------------------
    doc = pymupdf.open(out_pdf)
    pg = doc[0]
    spans = []
    for blk in pg.get_text("dict")["blocks"]:
        for line in blk.get("lines", []):
            for sp in line.get("spans", []):
                spans.append(sp)
    sizes = sorted({round(float(s["size"]), 4) for s in spans})
    small = [s for s in spans if float(s["size"]) < 6.0 - 1e-6]
    checks.append(check("every effective span size is >= 6.0 pt",
                        not small and bool(spans),
                        f"{len(spans)} spans, sizes {sizes}, "
                        f"below floor {[ (s['text'], s['size']) for s in small[:3] ]}"))

    # ---- 5. text-op structure --------------------------------------------
    scan = vcommon.scan_text_ops(out_pdf)
    page = vcommon.parse_output(out_pdf, audit)
    # T17: the frozen skill deliberately emits an isolated combining mark as an
    # independent centered overlay `BT` with a 1-glyph `Tj` (SKILL.md:42,
    # fig_preflight.py:1872-1876 per-glyph `Td` stepping; :3367 and :3436
    # exempt runs whose text is entirely `Mn`).  A 1-CID run is 2 bytes, so the
    # old `len(raw) <= 2` test made the Mn case unsatisfiable.  The raw bytes
    # of every run whose decoded text is entirely `Mn` are therefore exempt.
    mn_only_hex = set()
    for tb in page.text_blocks:
        for r in tb.runs:
            if not r.text or not all(unicodedata.category(c) == "Mn" for c in r.text):
                continue
            font = page.fonts.get(r.font_res)
            two_byte = bool(font is not None and font.is_two_byte)
            raw = b"".join(int(c).to_bytes(2, "big") if two_byte else bytes([int(c) & 0xFF])
                           for c in r.cids)
            mn_only_hex.add(raw.hex())
    n_tj = n_td = n_tm = n_bt = 0
    single_char_runs = []
    midline_switch = []
    for b in scan["blocks"]:
        n_bt += 1
        if len(set(b["fonts"])) > 1:
            midline_switch.append(b["fonts"])
        for op, a in b["ops"]:
            if op == "Tj":
                n_tj += 1
                raw = bytes(a[0])
                if len(raw) <= 2 and raw.hex() not in mn_only_hex:
                    single_char_runs.append(raw.hex())
            elif op == "TJ":
                n_tj += 1
            elif op == "Td":
                n_td += 1
            elif op == "Tm":
                n_tm += 1
    checks.append(check("no TJ arrays", n_tj >= 0 and all(
        op != "TJ" for b in scan["blocks"] for op, _ in b["ops"]),
        f"BT={n_bt} Td={n_td} Tm={n_tm} show ops={n_tj}"))
    checks.append(check("no mid-line font switch inside a BT block",
                        not midline_switch, f"blocks with >1 font: {midline_switch[:3]}"))
    checks.append(check("no single-character show runs (per-glyph Td stepping), "
                        "except an isolated combining-mark overlay",
                        not single_char_runs,
                        f"n = {len(single_char_runs)} {single_char_runs[:5]}"))

    # ---- combining Mn -----------------------------------------------------
    mn_bad = []
    for tb in page.text_blocks:
        for r in tb.runs:
            if len(r.text) <= 1:
                continue
            if not any(unicodedata.category(c) == "Mn" for c in r.text):
                continue
            # T17: a run whose text is ENTIRELY Mn is the skill's own isolated
            # overlay and is exempt; only a combining mark INSIDE a run that
            # also carries base characters is a defect.
            if all(unicodedata.category(c) == "Mn" for c in r.text):
                continue
            mn_bad.append(r.text)
    checks.append(check("no combining Mn inside a multi-character run",
                        not mn_bad, f"n = {len(mn_bad)} {mn_bad[:3]}"))

    # ---- F2 / F3: text-block count and emitted strings --------------------
    count_ok, missing, leftover, expected_rows, emitted = _text_content(
        out_pdf, audit, page)
    surviving = audit["text"]["surviving"]
    checks.append(check(
        "the emitted text-block count equals the audit's surviving group count, "
        "and every surviving group produced exactly one emitted block",
        count_ok and not leftover,
        f"emitted blocks={len(page.text_blocks)} surviving groups={len(surviving)}; "
        f"unmatched emitted blocks={leftover[:3]}"))
    checks.append(check(
        "every emitted label string equals the string derived from the source text "
        "(or the declared superscript rule's emit)",
        not missing,
        missing[:3] or f"{len(expected_rows)} groups; "
                      f"{sorted(set(e['expected'] for e in expected_rows))}"))

    # ---- 6. forbidden fallbacks ------------------------------------------
    names = {f["basefont"] for f in fonts.values()}
    forbidden = [n for n in names if any(p in n for p in FORBIDDEN_PREFIXES)]
    checks.append(check("no forbidden fallback font anywhere", not forbidden,
                        f"font names present: {sorted(names)}"))

    # ---- 7. M1: label-vs-axis clearance ----------------------------------
    ok_clear, clear_detail, clear_problems = _label_clearance(
        out_pdf, audit, page, fonts)
    clears, offsets = [], []
    for row in clear_detail.get("labels", []):
        for k in ("gap_to_left_spine_pt", "gap_to_own_major_tick_tip_pt",
                  "gap_to_bottom_spine_pt", "gap_to_right_spine_pt",
                  "gap_to_top_spine_pt"):
            if k in row:
                clears.append((row[k], row["text"], k))
        if "centre_offset_pt" in row:
            offsets.append((abs(row["centre_offset_pt"]), row["text"]))
    clears.sort()
    offsets.sort(reverse=True)
    checks.append(check(
        "every label's clearance to its axis is inside the declared band and its "
        "realised pad equals the declared pad",
        ok_clear,
        clear_problems[:3] or (
            f"{len(clear_detail.get('labels', []))} labels; clearance band "
            f"[{clear_detail['min_label_axis_clearance_pt']}, "
            f"{clear_detail['max_label_axis_clearance_pt']}] pt; minimum realised "
            f"{clears[0][0]:.6f} pt ('{clears[0][1]}' {clears[0][2]}); maximum "
            f"centre offset {offsets[0][0]:.6f} pt ('{offsets[0][1]}')"
            if clears and offsets else "no labels")))

    # ---- 8. Phase 4: the labels, measured by a second reader ---------------
    # P2-4 (LATENT): the anchor used to run on page 0 only.  It now runs over
    # EVERY page of the emitted file, pairing each page's PyMuPDF rawdict with
    # that page's own engine parse (page 0 reuses the `page` parsed above, so a
    # single-page file behaves exactly as before).  `r07_emit.py` appends
    # exactly one page, so this loop runs exactly once today.
    anchor_ok = True
    anchor_problems: list = []
    anchor_labels: list = []
    anchor_unclaimed: list = []
    anchor_geom_tol = float(spec["geom_tolerance_pt"])
    anchor_base_tol = max(float(spec["label_baseline_offset_tolerance_pt"]),
                          anchor_geom_tol)
    for _pidx in range(len(_page_boxes(out_pdf))):
        _pg = page if _pidx == 0 else vcommon.parse_output(out_pdf, audit, _pidx)
        _ok, _det, _probs = _label_external_anchor(out_pdf, audit, _pg, fonts,
                                                   page_index=_pidx)
        anchor_ok = anchor_ok and _ok
        anchor_problems.extend(_probs)
        anchor_labels.extend(_det.get("labels", []))
        anchor_unclaimed.extend(_det.get("unclaimed_pymupdf_lines", []))
    ok_anchor = anchor_ok
    anchor_detail = {"geom_tolerance_pt": anchor_geom_tol,
                     "baseline_tolerance_pt": anchor_base_tol,
                     "labels": anchor_labels,
                     "unclaimed_pymupdf_lines": anchor_unclaimed}
    arows = anchor_labels
    checks.append(check(
        "every emitted label's PyMuPDF rawdict box agrees with the engine's own "
        "text box (left/right edge and baseline)",
        ok_anchor,
        anchor_problems[:3] or (
            f"{len(arows)} labels measured from the file by PyMuPDF "
            f"get_text(\"rawdict\") (independent of r01_extract); max edge error "
            f"{max((max(r['left_edge_error_pt'], r['right_edge_error_pt']) for r in arows), default=float('nan')):.3e} pt "
            f"(tolerance geom_tolerance_pt={anchor_detail.get('geom_tolerance_pt')}); "
            f"max baseline error "
            f"{max((r['baseline_error_pt'] for r in arows), default=float('nan')):.3e} pt "
            f"(tolerance {anchor_detail.get('baseline_tolerance_pt')})")))

    # ---- 9. S6 / PLAN 5.4: the delta against the delivered figure ----------
    dd = audit.get("delivered_delta", {"rows": [], "n_declared": 0, "n_matched": 0})
    unmatched = [r for r in dd.get("rows", []) if not r.get("matched")]
    checks.append(check(
        "every declared delivered-reference label matched a surviving group and "
        "its delta was reported (PLAN 5.4)",
        dd.get("n_declared", 0) == len(dd.get("rows", [])) and not unmatched,
        unmatched[:3] or (
            f"{dd['n_matched']}/{dd['n_declared']} matched; deltas "
            + ", ".join(f"{r['source_text']!r} {r['delta_gap_pt']:+.4f} pt"
                        for r in dd["rows"] if r.get("matched")))))

    return finish(report_path, checks, {
        "output_pdf": out_pdf,
        "font_inventory": inventory,
        "span_sizes_pt": sizes,
        "n_spans": len(spans),
        "text_op_counts": {"BT": n_bt, "Td": n_td, "Tm": n_tm, "show": n_tj},
        "text_content": {"emitted_blocks": emitted, "expected": expected_rows},
        "label_clearance": clear_detail,
        "label_external_anchor": anchor_detail,
        "delivered_delta": dd,
    })


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
