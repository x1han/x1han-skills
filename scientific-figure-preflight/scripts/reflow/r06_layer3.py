# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""r06_layer3.py - Layer 3 text recast.

B1: anchor search is AXIS-AWARE.  For a horizontal label below the bottom spine
the search runs along x only against the bottom spine's x-ticks; for a label
left of the left spine it runs along x only against the left spine and its
y-ticks.  No Euclidean radius is used anywhere.  A group that sits near a frame
edge and finds no anchor is a HARD ERROR, not a `free` fallback.

B2: exactly ONE pad quantity per axis is preserved - the BASELINE OFFSET from
the anchor feature - and the resulting cap-height gap for the new font/size is
reported as a derived diagnostic.  The old mixed "4.15 y / 3.74 x" numbers are
gone.

Superscript merging is a DECLARED rule and is never inferred (coordinator
tightening 1).  A (base, script) pair absent from the declared list is preserved
as-is; if its script size cannot reach the declared script_size_pt (>= 6.0) that
is a hard error, not a silent merge.

T10: a text group is a SEQUENCE of consecutive (base, script) PAIRS over its
(font, size) segments, up to the declared `max_text_segments`.  Segments are
consumed TWO AT A TIME: segment 2k is a base and segment 2k+1 is its script, so
a 4-segment group is [base, script, base, script] ("H2O2").  When the segment
count is ODD the trailing segment is a STANDALONE base emitted at
`tick_size_pt` with no raise and no origin of its own ("H2O" -> [base, script,
base]); it is NOT the script of its predecessor and no pair is formed for it.
Each pair is gated on its own and each pair consults `superscript_rules`.
This is deliberately NOT a nested chain (base > script > script): the emitted
run model has no representation for a script that is itself a base (a run is
either `base` at tick size or `script` at script size with a raise), and the
overwhelmingly common odd-count shape in a figure label is a second base
("H2O", "10-3 M"), not a doubly-raised exponent.

The font is built here with fontTools + pikepdf (never pycairo's show_text):
Type0 / Identity-H / CIDFontType2 with /CIDToGIDMap /Identity, /DW, a /W
computed from the subset hmtx, /FontFile2 and a /ToUnicode CMap.  ONE FONT
OBJECT PER BT BLOCK, so a mid-line font switch is impossible by construction.
"""
from __future__ import annotations

import hashlib
import io
import math
import unicodedata
from collections import defaultdict

from r01_extract import Page, PathPrim, TextBlock
from r04_layer1 import from_td, map_td, to_td


class Layer3Error(Exception):
    """Fail-closed Layer-3 error."""


# ------------------------------------------------------- stacked-baseline guard
# DUPLICATED from `r00b_probe` on purpose (R6: the probe imports only
# `r01_extract`, so no shared module may be introduced).  The values are the
# probe's, and the predicate below is the probe's stacked-label branch, so the
# engine can never refuse less than the probe does.
BASELINE_TOL_PT = 0.5
STACKED_LABEL_MIN_EM = 0.5

#: The ceiling is the approved `2.0 em`, mirroring `r00b_probe`.  The D0
#: measurement gate (`work/measure_dpy_distribution.py`) measured the probe and
#: the engine population as sharing the same maximum |dpy| / size
#: (1.1890756302521006, on the source's two fraction pairs), so the approved
#: ceiling leaves ~1.68x headroom above it; and every qualifying pair has an
#: IDENTICAL size, so the size tolerance has no measured evidence for any
#: non-zero value.
#:
#: The value only chooses the CODE here: `_stacked_baseline_refusal` returns a
#: refusal for EVERY stacked pair, and this constant decides whether it is
#: reported as `UNSUPPORTED_MATHTEXT_FRACTION` or `UNSUPPORTED_STACKED_BASELINE`.
FRACTION_MAX_EM = 2.0
FRACTION_SIZE_TOL_EM = 0.0

#: `abs(dx*ux + dy*uy)` below this is a writing-direction change; the probe
#: `continue`s on it before it ever reaches the stacked branch.
_DIRECTION_DOT_MIN = 1.0 - 1e-6


def _stacked_run_pairs(runs):
    """The probe's stacked-label pairs, on the ENGINE's run model.

    `u` is the BLOCK direction (`runs[0].direction`), exactly as in
    `r00b_probe._multi_label_blocks` / `_fraction_groups`.  For each
    consecutive pair:

        dax   = (ox - px) * ux + (oy - py) * uy
        dpy   = (ox - px) * (-uy) + (oy - py) * ux
        floor = max(BASELINE_TOL_PT, STACKED_LABEL_MIN_EM * size)

    and the pair qualifies when `abs(dpy) > floor and dax <= BASELINE_TOL_PT`
    (SIGNED `dax`, STRICT `>`) - a fraction RESTARTS (`dax ~ 0`) where a
    superscript CONTINUES (`dax > 0`), so the declared superscripts the 150/150
    matrix depends on are not caught.

    Returns `[(j, dax, dpy, size, prev_size), ...]`.
    """
    out = []
    if len(runs) < 2:
        return out
    ux, uy = runs[0].direction
    for j in range(1, len(runs)):
        cur, prev = runs[j], runs[j - 1]
        dx, dy = cur.direction
        if abs(dx * ux + dy * uy) < _DIRECTION_DOT_MIN:
            continue                          # writing direction changed
        ox, oy = cur.origin
        px, py = prev.origin
        dax = (ox - px) * ux + (oy - py) * uy
        dpy = (ox - px) * (-uy) + (oy - py) * ux
        size = float(cur.size)
        floor = max(BASELINE_TOL_PT, STACKED_LABEL_MIN_EM * size)
        if not (abs(dpy) > floor and dax <= BASELINE_TOL_PT):
            continue
        out.append((j, dax, dpy, size, float(prev.size)))
    return out


def _stacked_baseline_refusal(g):
    """The refusal for a stacked / fraction pair, or None when there is none.

    This must run at RUN level: `_size_segments` concatenates same-font /
    same-size text, so a same-font/same-size fraction is already destroyed by
    the time any segment-level guard could look (measured on a real source:
    `/F1 5.95 Tf (1) Tj 0 -7.075 Td (2) Tj` merges into ONE segment).
    """
    pairs = _stacked_run_pairs(g["runs"])
    if not pairs:
        return None
    j, dax, dpy, size, psize = pairs[0]
    fraction = (FRACTION_MAX_EM is not None
                and FRACTION_SIZE_TOL_EM is not None
                and abs(dpy) <= FRACTION_MAX_EM * size
                and abs(size - psize) <= FRACTION_SIZE_TOL_EM * size)
    code = ("UNSUPPORTED_MATHTEXT_FRACTION" if fraction
            else "UNSUPPORTED_STACKED_BASELINE")
    return (f"{code}: BT#{g['bt_index']} run {j - 1}->{j} restarts off the "
            f"baseline (dax {dax:.6f} pt <= {BASELINE_TOL_PT} pt, |dpy| "
            f"{abs(dpy):.6f} pt > floor max({BASELINE_TOL_PT}, "
            f"{STACKED_LABEL_MIN_EM} * {size:.6f}) = "
            f"{max(BASELINE_TOL_PT, STACKED_LABEL_MIN_EM * size):.6f} pt; "
            f"|dpy| / size {abs(dpy) / size:.6f} em); the engine models one BT "
            f"block as exactly one label and cannot reproduce a stacked pair")


# ============================================================== font building
def subset_tag(ttf_bytes: bytes) -> str:
    """V7: the frozen skill's own 6-letter subset tag.

    The tag must be six UPPERCASE LETTERS, not a raw hex digest: both
    `v03_text_audit._strip_subset_tag` and `fig_preflight._strip_subset_tag`
    require `n[:6].isalpha() and n[:6].isupper()`, and a sha1 hexdigest
    contains digits.  Mapping identical to `fig_preflight.py:6831-6833`.
    """
    h_hex = hashlib.sha1(ttf_bytes).hexdigest()[:6].upper()
    return "".join(chr(ord("A") + int(c, 16)) for c in h_hex)


class BuiltFont:
    def __init__(self, ps_name: str, ttf_bytes: bytes, cmap: dict, widths: dict,
                 upem: int, ascent: float, descent: float, capheight: float,
                 glyph_order: list, sub_name: str | None = None,
                 *, family: str, style: str,
                 bbox_units: tuple, hhea_ascent_units: int,
                 hhea_descent_units: int):
        self.ps_name = ps_name
        self.ttf_bytes = ttf_bytes
        self.cmap = cmap                # codepoint -> GID
        self.widths = widths            # GID -> advance in 1000ths
        self.upem = upem
        #: OS/2 sTypoAscender / sTypoDescender in 1000ths - the DIAGNOSTIC
        #: metrics (`ascent` / `descent` are read by r06's diagnostics and by
        #: r08's audit).  The PDF /FontDescriptor does NOT use them; it uses
        #: `hhea_*_units` below, which is what the frozen skill writes.
        self.ascent = ascent            # 1000ths
        self.descent = descent          # 1000ths (negative)
        self.capheight = capheight      # 1000ths
        self.glyph_order = glyph_order
        #: `/ABCDEF+ArialMT` - the tagged name written to /BaseFont and /FontName
        self.sub_name = sub_name or ps_name
        #: the declared family / style, as the caller states them.  They are
        #: NOT parsed back out of `ps_name`: the skill's convention is
        #: `ps_name = f"{family}-{suffix}"`, so stripping the `MT` suffix off an
        #: italic face would yield `Arial-Italic` instead of `Arial`.
        self.family = family
        self.style = style
        #: the EMITTED face's own `head` bbox (xMin, yMin, xMax, yMax) and
        #: `hhea` ascender / descender, in FONT UNITS, read back from the
        #: serialised subset.  These are the /FontBBox, /Ascent and /Descent
        #: the PDF /FontDescriptor carries.
        self.bbox_units = tuple(bbox_units)
        self.hhea_ascent_units = int(hhea_ascent_units)
        self.hhea_descent_units = int(hhea_descent_units)

    @property
    def is_bold(self) -> bool:
        return "Bold" in self.style

    @property
    def is_italic(self) -> bool:
        """True for an oblique face.

        The style is the CALLER's declared value ("Regular" / "Bold" /
        "Italic" / "Bold Italic"), never parsed back out of the PostScript
        name: the skill's convention is `ps_name = f"{family}-{suffix}"`, so
        stripping the `MT` suffix off an italic face would yield
        `Arial-Italic` instead of `Arial`.
        """
        return "Italic" in self.style

    def gid(self, ch: str) -> int:
        g = self.cmap.get(ord(ch))
        if g is None:
            raise Layer3Error(f"glyph for U+{ord(ch):04X} ({ch!r}) missing from the subset")
        return g

    def advance_pt(self, text: str, size: float) -> float:
        return sum(self.widths.get(self.gid(c), 1000.0) for c in text) / 1000.0 * size

    def cap_height_pt(self, size: float) -> float:
        return self.capheight / 1000.0 * size


def build_font(ttf_path: str, ps_name: str, codepoints, name_ids,
               family: str, style: str) -> BuiltFont:
    from fontTools import subset
    from fontTools.ttLib import TTFont

    # `recalcTimestamp=False` pins `head.modified`: with the fontTools default
    # every `f.save()` stamps the CURRENT second into `head.modified`, so the
    # serialised subset - and therefore `subset_tag`, which hashes those bytes
    # and feeds `/BaseFont` - changed once per wall-clock second.  Two builds of
    # the same panel a second apart produced different tags, different output
    # PDFs and a different audit font inventory.  The timestamp is not data, so
    # it is frozen rather than stamped.
    f = TTFont(ttf_path, recalcTimestamp=False)
    opts = subset.Options()
    opts.layout_features = []
    opts.name_IDs = list(name_ids)
    opts.notdef_outline = True
    opts.retain_gids = False
    opts.drop_tables = list(opts.drop_tables) + ["DSIG", "meta"]
    ss = subset.Subsetter(options=opts)
    ss.populate(unicodes=sorted(set(int(c) for c in codepoints)))
    ss.subset(f)

    # force the PostScript / family names so the embedded face identifies as declared.
    # `family` / `style` are the CALLER's declared values, never parsed back out
    # of `ps_name`: the skill's convention is `ps_name = f"{family}-{suffix}"`,
    # so stripping the `MT` suffix would yield `Arial-Italic` for an italic face.
    full = family if style == "Regular" else f"{family} {style}"
    name = f["name"]
    for nid, val in ((1, family), (2, style), (3, f"{ps_name};reflow"),
                     (4, full), (6, ps_name)):
        name.setName(val, nid, 3, 1, 0x409)
        name.setName(val, nid, 1, 0, 0)

    upem = f["head"].unitsPerEm
    order = f.getGlyphOrder()
    hmtx = f["hmtx"]
    widths = {}
    for gid, gname in enumerate(order):
        try:
            adv = hmtx[gname][0]
        except KeyError:
            adv = upem // 2
        widths[gid] = adv * 1000.0 / upem

    best = f.getBestCmap() or {}
    cmap = {}
    for cp, gname in best.items():
        try:
            cmap[cp] = f.getGlyphID(gname)
        except KeyError:
            continue
    for cp in codepoints:
        if int(cp) not in cmap:
            raise Layer3Error(
                f"U+{int(cp):04X} is not covered by {ttf_path}; a formula-whitelist "
                f"fallback would be required and is not implemented")

    os2 = f["OS/2"] if "OS/2" in f else None
    ascent = (os2.sTypoAscender if os2 is not None and hasattr(os2, "sTypoAscender")
              else f["hhea"].ascent)
    descent = (os2.sTypoDescender if os2 is not None and hasattr(os2, "sTypoDescender")
               else f["hhea"].descent)
    capheight = (os2.sCapHeight if os2 is not None and getattr(os2, "sCapHeight", 0)
                 else int(0.716 * upem))

    buf = io.BytesIO()
    f.save(buf)
    # V7: the subset tag is derived from the serialised subset bytes, exactly
    # as the frozen skill does (`fig_preflight.py:6831-6833`).  nameID 6 is then
    # re-stamped with the tagged name and the font re-serialised, so the tag is
    # computed from the pre-tag bytes and stays deterministic for this build.
    tag = subset_tag(buf.getvalue())
    sub_name = f"{tag}+{ps_name}"
    name.setName(sub_name, 6, 3, 1, 0x409)
    name.setName(sub_name, 6, 1, 0, 0)
    buf2 = io.BytesIO()
    f.save(buf2)
    ttf_bytes = buf2.getvalue()
    f.close()

    # The EMITTED face's own metrics, read back from the serialised subset.
    # `head.recalcBBoxes` (TTFont default True) recomputes the bbox ON SAVE, so
    # the in-memory table's bbox is not the one that ships; and the skill's
    # builder reads `head` / `hhea` from the saved bytes too, so reading them
    # here keeps the two /FontDescriptors key-for-key comparable.
    emitted = TTFont(io.BytesIO(ttf_bytes), recalcTimestamp=False)
    try:
        head = emitted["head"]
        bbox_units = (int(head.xMin), int(head.yMin),
                      int(head.xMax), int(head.yMax))
        hhea_ascent_units = int(emitted["hhea"].ascender)
        hhea_descent_units = int(emitted["hhea"].descender)
    finally:
        emitted.close()

    return BuiltFont(ps_name, ttf_bytes, cmap, widths, upem,
                     ascent * 1000.0 / upem, descent * 1000.0 / upem,
                     capheight * 1000.0 / upem, order, sub_name=sub_name,
                     family=family, style=style, bbox_units=bbox_units,
                     hhea_ascent_units=hhea_ascent_units,
                     hhea_descent_units=hhea_descent_units)


def tounicode_cmap(pairs) -> bytes:
    """pairs: [(cid, unicode_str)] -> a /ToUnicode CMap stream."""
    out = [b"/CIDInit /ProcSet findresource begin",
           b"12 dict begin",
           b"begincmap",
           b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
           b"/CMapName /Adobe-Identity-UCS def",
           b"/CMapType 2 def",
           b"1 begincodespacerange",
           b"<0000> <FFFF>",
           b"endcodespacerange"]
    items = sorted(pairs)
    for i in range(0, len(items), 100):
        chunk = items[i:i + 100]
        out.append(f"{len(chunk)} beginbfchar".encode("ascii"))
        for cid, uni in chunk:
            u = "".join(f"{ord(c):04X}" for c in uni)
            out.append(f"<{cid:04X}> <{u}>".encode("ascii"))
        out.append(b"endbfchar")
    out += [b"endcmap",
            b"CMapName currentdict /CMap defineresource pop",
            b"end",
            b"end"]
    return b"\n".join(out) + b"\n"


def attach_font(pdf, font: BuiltFont, res_name: str):
    """Create the Type0 font object chain in `pdf` and return (resource_name, dict)."""
    import pikepdf

    ff = pdf.make_stream(font.ttf_bytes)
    ff["/Length1"] = len(font.ttf_bytes)

    fd = pikepdf.Dictionary({
        "/Type": pikepdf.Name("/FontDescriptor"),
        "/FontName": pikepdf.Name("/" + font.sub_name),
        "/FontFamily": pikepdf.String(font.family),
        "/FontWeight": 700 if font.is_bold else 400,
        "/Flags": 4,
        # The REAL `head` bbox of the emitted subset, scaled to 1000ths.  The
        # synthetic `[0, descent, 1000, ascent]` box this replaces said nothing
        # about the face's ink and disagreed with the frozen skill's builder.
        "/FontBBox": pikepdf.Array([int(round(v * 1000.0 / font.upem))
                                    for v in font.bbox_units]),
        # D6: the skill's own convention - an oblique face carries
        # `/ItalicAngle -12` (`fig_preflight.py:7551`).  `/Flags` stays 4
        # (symbolic): bit 7 (italic) is NOT set, so the only declaration of
        # the face's slant is this angle.
        "/ItalicAngle": -12 if font.is_italic else 0,
        # hhea, not OS/2 sTypo: this is what a reader builds its span bbox
        # from, and what the skill's own builder writes.
        "/Ascent": int(round(font.hhea_ascent_units * 1000.0 / font.upem)),
        "/Descent": int(round(font.hhea_descent_units * 1000.0 / font.upem)),
        "/CapHeight": int(round(font.capheight)),
        "/StemV": 140 if font.is_bold else 88,
        "/FontFile2": ff,
    })

    # /W form: [ c_first [w_c_first w_c_first+1 ...] ]
    w_array = pikepdf.Array([0, pikepdf.Array([font.widths.get(g, 1000.0)
                                               for g in range(len(font.glyph_order))])])
    cid_font = pikepdf.Dictionary({
        "/Type": pikepdf.Name("/Font"),
        "/Subtype": pikepdf.Name("/CIDFontType2"),
        "/BaseFont": pikepdf.Name("/" + font.sub_name),
        "/CIDSystemInfo": pikepdf.Dictionary({
            "/Registry": pikepdf.String("Adobe"),
            "/Ordering": pikepdf.String("Identity"),
            "/Supplement": 0,
        }),
        "/FontDescriptor": fd,
        "/CIDToGIDMap": pikepdf.Name("/Identity"),
        "/DW": 1000,
        "/W": w_array,
    })

    pairs = []
    for cp, gid in sorted(font.cmap.items(), key=lambda kv: kv[1]):
        pairs.append((gid, chr(cp)))
    tu = pdf.make_stream(tounicode_cmap(pairs))

    type0 = pikepdf.Dictionary({
        "/Type": pikepdf.Name("/Font"),
        "/Subtype": pikepdf.Name("/Type0"),
        "/BaseFont": pikepdf.Name("/" + font.sub_name),
        "/Encoding": pikepdf.Name("/Identity-H"),
        "/DescendantFonts": pikepdf.Array([cid_font]),
        "/ToUnicode": tu,
    })
    return res_name, type0


# ============================================================== anchor search
def _side_of(bbox_td, frame_td, horizontal: bool, tol: float):
    x0, y0, x1, y1 = bbox_td
    fx0, fy0, fx1, fy1 = frame_td
    if horizontal:
        if y0 >= fy1 - tol:
            return "bottom"
        if y1 <= fy0 + tol:
            return "top"
        if x1 <= fx0 + tol:
            return "left"
        if x0 >= fx1 - tol:
            return "right"
        return "interior"
    if x1 <= fx0 + tol:
        return "left"
    if x0 >= fx1 - tol:
        return "right"
    if y0 >= fy1 - tol:
        return "bottom"
    if y1 <= fy0 + tol:
        return "top"
    return "interior"


def _tick_geometry(cell_prims, src_h: float, frame_td, tol: float):
    """Return (x_ticks_bottom, x_ticks_top, y_ticks) with on/off-spine points.

    T11: the x-ticks used to come back as ONE combined list, so
    `find_anchor("top")` could anchor a top-side label to the x of a
    BOTTOM-spine tick.  They are split by the spine they hang from and the
    caller passes the set that matches the label's side.
    """
    fx0, fy0, fx1, fy1 = frame_td
    x_ticks_bottom, x_ticks_top, y_ticks = [], [], []
    for p in cell_prims:
        if not isinstance(p, PathPrim) or p.role != "L2_TICK":
            continue
        pts = p.pts_td(src_h)
        if len(pts) != 2:
            continue

        def on_edge(q):
            return (abs(q[0] - fx0) <= tol or abs(q[0] - fx1) <= tol
                    or abs(q[1] - fy0) <= tol or abs(q[1] - fy1) <= tol)

        e0, e1 = on_edge(pts[0]), on_edge(pts[1])
        if e0 == e1:
            continue
        on, off = (pts[0], pts[1]) if e0 else (pts[1], pts[0])
        rec = {"index": p.idx, "subrole": p.subrole, "on": on, "off": off,
               "length": math.hypot(off[0] - on[0], off[1] - on[1])}
        if abs(on[1] - fy1) <= tol:
            x_ticks_bottom.append(rec)
        elif abs(on[1] - fy0) <= tol:
            x_ticks_top.append(rec)
        else:
            y_ticks.append(rec)
    return x_ticks_bottom, x_ticks_top, y_ticks


def find_anchor(group, side: str, frame_td, x_ticks, y_ticks, search_pt: float,
                tol: float):
    """Axis-aware anchor search.  Returns a dict or None.

    No Euclidean radius is used: the horizontal anchor is searched along x only
    and the vertical anchor along y only.
    """
    bb = group["bbox_td"]
    cx = 0.5 * (bb[0] + bb[2])
    cy = 0.5 * (bb[1] + bb[3])
    fx0, fy0, fx1, fy1 = frame_td

    if side == "bottom":
        best = None
        for t in x_ticks:
            d = abs(cx - t["on"][0])                    # x-axis search only
            if d <= search_pt and (best is None or d < best[0]):
                best = (d, t)
        if best is None:
            return None
        t = best[1]
        return {
            "anchor_kind": "x_tick", "anchor_index": t["index"],
            "anchor_x_src": t["on"][0], "anchor_y_src": fy1,
            "anchor_y_kind": "bottom_spine",
            "align": "center",
            "side": "bottom",
            "search_distance_pt": round(best[0], 6),
            "search_axis": "x",
            "pad_quantity": "baseline_offset_below_spine_pt",
            "pad_src_pt": group["baseline_td"] - fy1,
        }

    if side == "top":
        best = None
        for t in x_ticks:
            d = abs(cx - t["on"][0])                    # x-axis search only
            if d <= search_pt and (best is None or d < best[0]):
                best = (d, t)
        if best is None:
            return None
        t = best[1]
        return {
            "anchor_kind": "x_tick", "anchor_index": t["index"],
            "anchor_x_src": t["on"][0], "anchor_y_src": fy0,
            "anchor_y_kind": "top_spine",
            "align": "center",
            "side": "top",
            "search_distance_pt": round(best[0], 6),
            "search_axis": "x",
            "pad_quantity": "baseline_offset_above_spine_pt",
            "pad_src_pt": fy0 - group["baseline_td"],
        }

    if side == "left":
        cands = [("left_spine", fx0, None)]
        for t in y_ticks:
            cands.append(("y_tick", t["off"][0], t))
        best = None
        for kind, ax, t in cands:
            d = abs(bb[2] - ax)                          # x-axis search only
            if d <= search_pt and (best is None or d < best[0]):
                best = (d, kind, ax, t)
        if best is None:
            return None
        d, kind, ax, t = best
        anchor_y = None
        anchor_y_kind = "affine"
        search_y = None
        if kind == "y_tick":
            # vertical anchor: the tick whose y is nearest the label's centre
            besty = None
            for t2 in y_ticks:
                if abs(t2["off"][0] - ax) > tol:
                    continue
                dy = abs(cy - t2["on"][1])              # y-axis search only
                if dy <= search_pt and (besty is None or dy < besty[0]):
                    besty = (dy, t2)
            if besty is None:
                return None
            anchor_y = besty[1]["on"][1]
            anchor_y_kind = "y_tick"
            search_y = round(besty[0], 6)
            t = besty[1]
        return {
            "anchor_kind": kind, "anchor_index": (t["index"] if t else None),
            "anchor_x_src": ax, "anchor_y_src": anchor_y,
            "anchor_y_kind": anchor_y_kind,
            "align": "right",
            "side": "left",
            "search_distance_pt": round(d, 6),
            "search_axis": "x",
            "search_distance_y_pt": search_y,
            "pad_quantity": "right_edge_gap_to_tick_tip_pt",
            "pad_src_pt": (ax - bb[2]) if kind == "y_tick" else (ax - bb[2]),
        }

    if side == "right":
        cands = [("right_spine", fx1, None)]
        for t in y_ticks:
            cands.append(("y_tick", t["off"][0], t))
        best = None
        for kind, ax, t in cands:
            d = abs(bb[0] - ax)                          # x-axis search only
            if d <= search_pt and (best is None or d < best[0]):
                best = (d, kind, ax, t)
        if best is None:
            return None
        d, kind, ax, t = best
        anchor_y = None
        anchor_y_kind = "affine"
        search_y = None
        if kind == "y_tick":
            besty = None
            for t2 in y_ticks:
                if abs(t2["off"][0] - ax) > tol:
                    continue
                dy = abs(cy - t2["on"][1])              # y-axis search only
                if dy <= search_pt and (besty is None or dy < besty[0]):
                    besty = (dy, t2)
            if besty is None:
                return None
            anchor_y = besty[1]["on"][1]
            anchor_y_kind = "y_tick"
            search_y = round(besty[0], 6)
            t = besty[1]
        return {
            "anchor_kind": kind, "anchor_index": (t["index"] if t else None),
            "anchor_x_src": ax, "anchor_y_src": anchor_y,
            "anchor_y_kind": anchor_y_kind,
            "align": "left",
            "side": "right",
            "search_distance_pt": round(d, 6),
            "search_axis": "x",
            "search_distance_y_pt": search_y,
            "pad_quantity": "left_edge_gap_to_tick_tip_pt",
            "pad_src_pt": bb[0] - ax,
        }

    return None


# ================================================================ group planning
def _is_mark_run(text: str) -> bool:
    """True when EVERY character of `text` is a Unicode combining mark (Mn)."""
    return bool(text) and all(unicodedata.category(c) == "Mn" for c in text)


def _size_segments(runs):
    """Group consecutive runs by (font_res, size) into logical segments.

    S7c: a run whose text is entirely a COMBINING MARK (Unicode category Mn)
    is NOT concatenated into the preceding same-(font_res, size) segment's
    emitted text.  A combining mark inside a multi-character run is a defect
    the verifier refuses (`v03_text_audit.py`'s "no combining Mn inside a
    multi-character run"), and the frozen skill's own convention is an
    ISOLATED one-glyph overlay.  The mark therefore becomes an EXTRA EMITTED
    RUN inside the SAME segment, so the SEGMENT COUNT IS UNCHANGED: a block
    whose segment count sits exactly on the declared `max_text_segments` cap
    is not pushed over it by the split.

    Each segment keeps, besides its text:
      * `parts` - the ordered PARTS the segment emits: base text groups and
        the combining marks between them, in SOURCE ORDER, so the emitted
        text concatenates back to the source text exactly;
      * `text`  - the source text of the whole segment (marks included), which
        is what a declared `superscript_rules` entry is matched against;
      * `base_text` - the segment's text WITHOUT the marks, which is what the
        base run shows.

    A segment that is ENTIRELY marks is left alone: an all-Mn run already IS
    the isolated overlay the verifier expects, and there is no base text for
    the mark to hang from.
    """
    segs = []
    for r in runs:
        key = (r.font_res, r.size)
        if segs and segs[-1]["key"] == key:
            segs[-1]["runs"].append(r)
        else:
            segs.append({"key": key, "runs": [r]})
    for s in segs:
        s["parts"] = []
        s["marks"] = []
        base_runs = [r for r in s["runs"] if not _is_mark_run(r.text)]
        mark_runs = [r for r in s["runs"] if _is_mark_run(r.text)]
        if not base_runs or not mark_runs:
            # no mark to split off (or nothing but marks): the segment is
            # emitted as ONE run, exactly as before.
            s["parts"] = [{"kind": "base", "text": "".join(r.text for r in s["runs"])}]
        else:
            # The reference origin is the segment's first BASE run, so the
            # mark's offset is measured from the text it decorates.  The
            # decomposition is the engine's own: `along` is the offset along
            # the writing direction and `perp` the offset PERPENDICULAR to
            # it, positive UP (PDF device space has y growing upwards).
            ref = base_runs[0]
            ux, uy = ref.direction
            ox, oy = ref.origin
            for r in s["runs"]:
                if _is_mark_run(r.text):
                    vx = r.origin[0] - ox
                    vy = r.origin[1] - oy
                    m = {
                        "kind": "mark", "text": r.text, "size": r.size,
                        "along_pt": vx * ux + vy * uy,
                        "perp_pt": vx * (-uy) + vy * ux,
                    }
                    s["marks"].append(m)
                    s["parts"].append(m)
                else:
                    if not s["parts"] or s["parts"][-1]["kind"] != "base":
                        s["parts"].append({"kind": "base", "text": ""})
                    s["parts"][-1]["text"] += r.text
        s["text"] = "".join(r.text for r in s["runs"])
        s["base_text"] = "".join(p["text"] for p in s["parts"] if p["kind"] == "base")
        s["size"] = s["runs"][0].size
        s["font_res"] = s["runs"][0].font_res
        s["origin_td"] = to_td(0.0, (0.0, 0.0))  # placeholder, set by caller
    return segs


def plan_text(page: Page, spec: dict, aff: dict, cell_prims, out_h: float) -> dict:
    src_h = page.page_h
    frame = spec["source_frame_td"]
    tol = float(spec["geom_tolerance_pt"])
    search_pt = float(spec["anchor_search_pt"])
    edge_pt = float(spec["edge_proximity_pt"])
    prune_match = spec["prune_match"]

    x_ticks_bottom, x_ticks_top, y_ticks = _tick_geometry(cell_prims, src_h, frame, tol)

    groups = []
    dropped = []
    for tb in cell_prims:
        if not isinstance(tb, TextBlock):
            continue
        bb_pdf = tb.bbox(page.fonts)
        if bb_pdf is None:
            continue
        bbox_td = (bb_pdf[0], src_h - bb_pdf[3], bb_pdf[2], src_h - bb_pdf[1])
        o = tb.first_origin
        origin_td = to_td(src_h, o)
        dir_pdf = tb.runs[0].direction
        dir_td = (dir_pdf[0], -dir_pdf[1])
        horizontal = abs(dir_td[1]) < 1e-6

        g = {
            "bt_index": tb.idx,
            "text": tb.text,
            "runs": tb.runs,
            "origin_td": origin_td,
            "baseline_td": origin_td[1],
            "bbox_td": bbox_td,
            "direction_td": dir_td,
            "horizontal": horizontal,
            "fonts_used": list(tb.fonts_used),
        }

        # ---- prune -------------------------------------------------------
        hit = None
        for pr in spec["prune_rects_td"]:
            r = pr["rect"]
            if prune_match == "origin":
                inside = (r[0] <= origin_td[0] <= r[2] and r[1] <= origin_td[1] <= r[3])
            else:
                inside = (bbox_td[2] >= r[0] and bbox_td[0] <= r[2]
                          and bbox_td[3] >= r[1] and bbox_td[1] <= r[3])
            if inside:
                hit = pr
                break
        if hit is not None:
            g["pruned_by"] = hit["name"]
            g["prune_reason"] = hit["reason"]
            dropped.append({
                "bt_index": tb.idx, "text": tb.text,
                "origin_td": [round(v, 4) for v in origin_td],
                "bbox_td": [round(v, 4) for v in bbox_td],
                "prune_rect": hit["name"], "reason": hit["reason"],
            })
            continue
        groups.append(g)

    # ---- segments, merge, anchors ----------------------------------------
    tick_size = float(spec["tick_size_pt"])
    script_size = float(spec["script_size_pt"])
    if script_size < 6.0:
        raise Layer3Error(f"script_size_pt {script_size} is below the 6.0 pt hard floor")
    max_segments = int(spec["max_text_segments"])
    rules = {(r["base_text"], r["script_text"]): r for r in spec["superscript_rules"]}
    merge_on = bool(spec["merge_superscripts"])

    plans = []
    present_pairs: set = set()
    for g in groups:
        # D1: the RUN-level stacked / fraction guard.  It is deliberately here -
        # inside the group loop, so a block the prune above already dropped is
        # never refused for a label the engine never emits, and BEFORE
        # `_size_segments`, which concatenates same-font / same-size text and
        # would destroy a fraction before any segment-level guard could see it.
        refusal = _stacked_baseline_refusal(g)
        if refusal:
            raise Layer3Error(refusal)
        segs = _size_segments(g["runs"])
        if len(segs) > max_segments:
            raise Layer3Error(
                f"BT#{g['bt_index']} has {len(segs)} size segments, above the declared "
                f"max_text_segments {max_segments}; the structure must be declared")
        for s in segs:
            s["origin_td"] = to_td(src_h, s["runs"][0].origin)

        emitted_runs = []
        merge_note = None

        def emit_segment(seg, size, role, raise_pt=None, raise_em=None):
            """Emit one segment: its base text group(s) and its marks.

            S7c: a combining mark is an EXTRA EMITTED RUN inside the SAME
            segment.  The mark carries the SOURCE's own text-space offsets -
            `along` along the writing direction and `perp` perpendicular to
            it - expressed as a RATIO of the segment's source size and scaled
            to the EMITTED size, exactly like the script raise: the emitted
            text is re-typeset at the declared size, so a source offset in
            source units must be scaled with it or the mark would drift away
            from the glyph it decorates.

            A mark carries NO raise of its own: it inherits the raise of the
            run it decorates (see `resolve_plans`'s `run_out`).
            """
            scale = float(size) / float(seg["size"])
            for part in seg["parts"]:
                if part["kind"] == "base":
                    run = {"text": part["text"], "size": size, "role": role}
                    if raise_pt is not None:
                        run["raise_pt"] = raise_pt
                        run["raise_em"] = raise_em
                    emitted_runs.append(run)
                else:
                    emitted_runs.append({
                        "text": part["text"], "size": size, "role": "mark",
                        "mark_dx_pt": part["along_pt"] * scale,
                        "mark_dy_pt": part["perp_pt"] * scale,
                    })

        if len(segs) == 1:
            emit_segment(segs[0], tick_size, "base")
        else:
            # T10: a group is a SEQUENCE of consecutive (base, script) PAIRS,
            # consumed two segments at a time (see the module docstring for why
            # this is not a nested chain).  Segment 2k is the base and segment
            # 2k+1 its script; a trailing ODD segment is a standalone base.  Each
            # pair is gated on its own and each pair consults
            # `superscript_rules`, so a group with three or more segments is no
            # longer a hard error.  `present_pairs` therefore collects exactly
            # the pairs that are actually FORMED - (s0, s1) for a 3-segment
            # group, (s0, s1) and (s2, s3) for a 4-segment group.  A declared
            # rule whose (base, script) straddles the odd trailing segment (e.g.
            # (s1, s2) of a 3-segment group) matches no formed pair and IS
            # reported in `inert_rules` below - the truthful outcome, because
            # that rule genuinely is not in force.
            i = 0
            while i < len(segs):
                if i + 1 >= len(segs):
                    # Trailing odd segment: a STANDALONE base at tick size.  It
                    # gets no raise and no origin of its own; the caller's run
                    # cursor places it immediately after the preceding script.
                    emit_segment(segs[i], tick_size, "base")
                    i += 1
                    continue
                base, script = segs[i], segs[i + 1]
                pair = (base["text"], script["text"])
                present_pairs.add(pair)
                if base["size"] <= script["size"]:
                    raise Layer3Error(
                        f"BT#{g['bt_index']}: segment {i} ({base['text']!r}) is not "
                        f"larger than segment {i + 1} ({script['text']!r}); the "
                        f"base/script order must be declared")
                # The `script_size < 6.0` floor is checked ONCE, before this
                # loop, at the top of the segment pass; re-testing it here was
                # unreachable dead code.
                rule = rules.get(pair)
                if merge_on and rule is not None:
                    emitted_runs.append({"text": rule["emit"], "size": tick_size,
                                         "role": "merged"})
                    if merge_note is None:
                        merge_note = {"merged": True, "rule": rule,
                                      "base_text": base["text"],
                                      "script_text": script["text"],
                                      "emit": rule["emit"], "reason": rule["reason"]}
                    i += 2
                    continue
                if merge_on and rule is None:
                    merge_note = merge_note or {
                        "merged": False, "base_text": base["text"],
                        "script_text": script["text"],
                        "reason": "no declared rule for this pair; preserved as-is"}
                else:
                    merge_note = merge_note or {
                        "merged": False, "base_text": base["text"],
                        "script_text": script["text"],
                        "reason": "merge_superscripts is off (default)"}
                raise_em = (script["origin_td"][1] - base["origin_td"][1])
                base_size_src = base["size"]
                raise_em_ratio = -raise_em / base_size_src   # top-down: raise is -y
                emit_segment(base, tick_size, "base")
                emit_segment(script, script_size, "script",
                             raise_pt=raise_em_ratio * tick_size,
                             raise_em=raise_em_ratio)
                i += 2

        # ---- anchor ------------------------------------------------------
        side = _side_of(g["bbox_td"], frame, g["horizontal"], tol)
        g["side"] = side
        # T11: a top-side label must search the TOP spine's x-ticks, a
        # bottom-side label the BOTTOM spine's.
        x_ticks = x_ticks_top if side == "top" else x_ticks_bottom
        anchor = find_anchor(g, side, frame, x_ticks, y_ticks, search_pt, tol)
        near_edge = side != "interior" or _within(bbox_td=g["bbox_td"], frame=frame,
                                                  dist=edge_pt)
        if anchor is None and near_edge:
            raise Layer3Error(
                f"BT#{g['bt_index']} ({g['text']!r}) sits within {edge_pt} pt of a frame "
                f"edge (side={side}) but found no anchor within {search_pt} pt. "
                f"Refusing to fall back to `free` (B1).")
        g["anchor"] = anchor
        plans.append({"group": g, "emitted_runs": emitted_runs,
                      "merge_note": merge_note, "side": side})

    return {
        "groups": groups,
        "dropped": dropped,
        "plans": plans,
        "x_ticks_bottom": x_ticks_bottom,
        "x_ticks_top": x_ticks_top,
        "y_ticks": y_ticks,
        "frame_td": frame,
        # A declared rule whose (base_text, script_text) matches no surviving
        # source text group is silently inert; the caller reports it as a
        # warning rather than letting the author believe it is in force.
        "inert_rules": [r for r in spec["superscript_rules"]
                        if (r["base_text"], r["script_text"]) not in present_pairs],
    }


def _emitted_tick_tip_td(t: dict, spec: dict, aff: dict):
    """Target-space point of the EMITTED tip of a tick.

    The tick's on-spine point maps through the affine, but its LENGTH is held
    fixed by the declared policy, so the emitted tip is NOT the affine image of
    the source tip.  Anchoring a label to the affine image of the source tip
    would declare a pad the file does not have (M4).
    """
    if spec["tick_length_policy"] == "source":
        length = float(t["length"])
    else:
        length = (float(spec["major_tick_length_pt"]) if t["subrole"] == "major"
                  else float(spec["minor_tick_length_pt"]))
    on, off = t["on"], t["off"]
    d = math.hypot(off[0] - on[0], off[1] - on[1])
    if d <= 0:
        raise Layer3Error(f"tick {t['index']} has zero length")
    ux, uy = (off[0] - on[0]) / d, (off[1] - on[1]) / d
    on_t = map_td(aff, on)
    return (on_t[0] + ux * length, on_t[1] + uy * length), length


def _emitted_major_tick_len(plan: dict, spec: dict) -> float:
    """Length the bottom-spine major ticks are emitted at, under the policy."""
    if spec["tick_length_policy"] == "source":
        lens = [float(t["length"]) for t in plan["x_ticks_bottom"]
                if t.get("subrole") == "major"]
        return max(lens) if lens else float(spec["major_tick_length_pt"])
    return float(spec["major_tick_length_pt"])


def _within(bbox_td, frame, dist: float) -> bool:
    x0, y0, x1, y1 = bbox_td
    fx0, fy0, fx1, fy1 = frame
    return (x0 - fx0 <= dist or fx1 - x1 <= dist
            or y0 - fy0 <= dist or fy1 - y1 <= dist)


# ============================================================ resolve + emit
def _source_is_bold(page: Page, res: str) -> bool:
    f = page.fonts.get(res)
    base = (f.basefont if f else "") or ""
    return "Bold" in base


def _source_is_oblique(page: Page, res: str) -> bool:
    f = page.fonts.get(res)
    base = (f.basefont if f else "") or ""
    return ("Oblique" in base) or ("Italic" in base)


def resolve_plans(plan: dict, page: Page, spec: dict, aff: dict, out_h: float,
                  out_origin_x: float) -> dict:
    """Build ONE font object per PostScript name and resolve every group's geometry.

    F1: the subset is keyed on the UNION of the codepoints the whole panel needs,
    so every BT block that uses the same face shares a single font object.  The
    previous one-object-per-block scheme produced 8 font objects with 8
    different glyph subsets all named `ArialMT`, which is the most likely way
    the author's "double-click and check it is Arial" test fails in Illustrator.
    A single shared object makes a mid-line font switch exactly as impossible as
    one-per-block does.

    `out_origin_x` is the x origin of the emitted LOCAL page and is REQUIRED:
    `origin_pdf` below is the ONE absolute text coordinate in the stream, so a
    missed origin would silently place every label at the delivered-page x.
    The per-run `dx_pt` / `dy_pt` `Td` offsets are RELATIVE and are deliberately
    left untouched.
    """
    src_h = page.page_h
    frame = spec["source_frame_td"]
    fx0, fy0, fx1, fy1 = frame
    tick_size = float(spec["tick_size_pt"])

    # ---- pass 1: union of codepoints per PostScript name ------------------
    # D6: the emitted faces.  The regular and bold faces are always present.
    # The ITALIC face is OPTIONAL: a spec that declares none keeps the
    # oblique refusal below, and a spec that declares one gets every oblique
    # source block emitted on that face.  The BOLD-ITALIC face is the fourth
    # combination and is needed only by a block that is bold AND oblique -
    # one TrueType file cannot be both faces.
    faces: dict[str, tuple] = {}
    for ps_name, ttf, style in (
            (spec["font_regular"], spec["font_regular_ttf"], "Regular"),
            (spec["font_bold"], spec["font_bold_ttf"], "Bold"),
            (spec.get("font_italic"), spec.get("font_italic_ttf"), "Italic"),
            (spec.get("font_bold_italic"), spec.get("font_bold_italic_ttf"),
             "Bold Italic")):
        if ps_name is None:
            continue
        if ps_name in faces:
            raise Layer3Error(
                f"the emitted face {ps_name!r} is declared twice; each face "
                f"needs its own PostScript name")
        faces[ps_name] = (ttf, style)

    union: dict[str, set] = {}
    group_face: dict[int, tuple] = {}
    for p in plan["plans"]:
        g = p["group"]
        runs = p["emitted_runs"]
        cps = {ord(c) for r in runs for c in r["text"] if c != " "}
        cps |= {ord(" ")}
        oblique = any(_source_is_oblique(page, res) for res in g["fonts_used"])
        bold = any(_source_is_bold(page, res) for res in g["fonts_used"])
        if oblique:
            # D6: an oblique source face is emitted on the declared ITALIC
            # face.  The refusal is NOT removed - it is made CONDITIONAL:
            # without a declared face there is nothing to emit the block on.
            if bold:
                ps = spec.get("font_bold_italic")
                if ps is None:
                    raise Layer3Error(
                        f"BT#{g['bt_index']} uses a bold oblique source face; the "
                        f"spec declares no bold-italic face and none is emitted")
            else:
                ps = spec.get("font_italic")
                if ps is None:
                    raise Layer3Error(
                        f"BT#{g['bt_index']} uses an oblique source face; the frozen "
                        f"style declares no italic face and none is emitted")
        else:
            ps = spec["font_bold"] if bold else spec["font_regular"]
        union.setdefault(ps, set()).update(cps)
        group_face[g["bt_index"]] = (ps, bold, cps)

    fonts: dict[str, BuiltFont] = {}
    from fontTools.ttLib import TTFont
    for ps in sorted(union):
        ttf, style = faces[ps]
        # The family is the SOURCE FACE's own family (nameID 1), not something
        # parsed back out of the PostScript name: `ps_name[:-2]` would yield
        # `Arial-Italic` for an italic face and `Arial-Bold` for the bold one.
        probe = TTFont(ttf, recalcTimestamp=False, lazy=True)
        try:
            family = (probe["name"].getDebugName(1) or "").strip()
        finally:
            probe.close()
        if not family:
            raise Layer3Error(
                f"{ttf}: the source face declares no family name (nameID 1)")
        # Every face - regular, bold, italic and bold-italic - goes through
        # the SAME descriptor builder: one `/FontBBox` path (the real `head`
        # bbox of the emitted subset), one `hhea` ascent/descent, one
        # canonical 6-letter subset tag.
        fonts[ps] = build_font(ttf, ps, sorted(union[ps]), spec["font_name_ids"],
                               family, style)

    records = []
    for p in plan["plans"]:
        g = p["group"]
        runs = p["emitted_runs"]
        ps, bold, cps = group_face[g["bt_index"]]
        key = ps
        font = fonts[key]

        # --- run advances and offsets (top-down, horizontal text) ---------
        cursor = 0.0
        run_out = []
        # the dx / dy of the run the combining marks hang from: a mark is
        # placed RELATIVE to the run it decorates, and it inherits that run's
        # vertical offset (a mark inside a raised script stays raised).
        base_dx = 0.0
        base_dy = 0.0
        for r in runs:
            if r["role"] == "mark":
                # S7c: the mark is an ISOLATED run.  Its `dx_pt` is the
                # ABSOLUTE-from-origin offset of the mark (the same contract
                # every other run carries), and its `dy_pt` is the vertical
                # offset with the PDF convention (negative is UP).
                dx = base_dx + float(r["mark_dx_pt"])
                dy = base_dy - float(r["mark_dy_pt"])
                adv = font.advance_pt(r["text"], r["size"])
                run_out.append({
                    "text": r["text"], "size": r["size"], "role": r["role"],
                    "dx_pt": dx, "dy_pt": dy, "advance_pt": adv,
                    "gid_hex": "".join(f"{font.gid(c):04X}" for c in r["text"]),
                })
                # A combining mark does NOT advance the cursor: the text
                # that follows it continues after the BASE text, not after
                # the mark.
                continue
            adv = font.advance_pt(r["text"], r["size"])
            dy = 0.0
            if r["role"] == "script":
                dy = -float(r["raise_pt"])       # top-down: raising moves y up
            run_out.append({
                "text": r["text"], "size": r["size"], "role": r["role"],
                "dx_pt": cursor, "dy_pt": dy, "advance_pt": adv,
                "gid_hex": "".join(f"{font.gid(c):04X}" for c in r["text"]),
            })
            base_dx = cursor
            base_dy = dy
            cursor += adv
        total_w = cursor

        # --- origin --------------------------------------------------------
        anchor = g["anchor"]
        baseline_src = g["baseline_td"]
        diag = {}
        if anchor is not None and anchor["align"] == "center":
            # E7: a top-side label is centred on its tick too, but its baseline
            # sits ABOVE the top spine, so the preserved pad quantity is signed.
            a_side = anchor.get("side", "bottom")
            spine_y_src = fy1 if a_side == "bottom" else fy0
            sign = 1.0 if a_side == "bottom" else -1.0
            ax_t, _ = map_td(aff, (anchor["anchor_x_src"], spine_y_src))
            origin_x = ax_t - total_w / 2.0
            spine_t = map_td(aff, (fx0, spine_y_src))[1]
            baseline_t = spine_t + sign * anchor["pad_src_pt"]
            diag["pad_quantity"] = anchor["pad_quantity"]
            diag["pad_pt"] = round(anchor["pad_src_pt"], 6)
            diag["pad_anchor"] = f"{a_side}_spine"
            diag["realised_pad_pt"] = round(sign * (baseline_t - spine_t), 6)
            diag["anchor_target_td"] = [round(ax_t, 6), round(spine_t, 6)]
            diag["prototype_centre_offset_pt"] = 0.0
            # reference-figure rule: left edge = affine image of the source left edge
            src_left = g["bbox_td"][0]
            deliv_left = map_td(aff, (src_left, spine_y_src))[0]
            diag["reference_rule_left_edge_td"] = round(deliv_left, 6)
            diag["reference_rule_centre_offset_pt"] = round(
                (deliv_left + total_w / 2.0) - ax_t, 6)
            diag["prototype_minus_reference_pt"] = round(
                0.0 - diag["reference_rule_centre_offset_pt"], 6)
        elif anchor is not None and anchor["align"] == "right":
            pad_anchor = "left_spine"
            ax_t = map_td(aff, (anchor["anchor_x_src"], fy1))[0]
            if anchor["anchor_kind"] == "y_tick" and anchor["anchor_index"] is not None:
                t = next((q for q in plan["y_ticks"]
                          if q["index"] == anchor["anchor_index"]), None)
                if t is None:
                    raise Layer3Error(
                        f"BT#{g['bt_index']}: anchor tick {anchor['anchor_index']} "
                        f"is not in the planned y-ticks")
                tip_t, _ = _emitted_tick_tip_td(t, spec, aff)
                ax_t = tip_t[0]
                pad_anchor = "emitted_tick_tip"
            right_edge = ax_t - anchor["pad_src_pt"]
            origin_x = right_edge - total_w
            if anchor["anchor_y_src"] is not None:
                ay_t = map_td(aff, (fx0, anchor["anchor_y_src"]))[1]
                baseline_t = ay_t + (baseline_src - anchor["anchor_y_src"])
            else:
                baseline_t = map_td(aff, (fx0, baseline_src))[1]
            diag["pad_quantity"] = anchor["pad_quantity"]
            diag["pad_pt"] = round(anchor["pad_src_pt"], 6)
            diag["pad_anchor"] = pad_anchor
            diag["pad_anchor_target_td"] = [round(ax_t, 6), round(baseline_t, 6)]
            diag["realised_pad_pt"] = round(ax_t - (origin_x + total_w), 6)
            diag["anchor_target_td"] = [round(ax_t, 6), round(baseline_t, 6)]
        elif anchor is not None and anchor["align"] == "left":
            # E7: mirror of the right-edge branch.  A right-side label's LEFT
            # edge is the preserved quantity, so it is anchored to the right
            # spine / the emitted tip of its own y-tick.
            pad_anchor = "right_spine"
            ax_t = map_td(aff, (anchor["anchor_x_src"], fy1))[0]
            if anchor["anchor_kind"] == "y_tick" and anchor["anchor_index"] is not None:
                t = next((q for q in plan["y_ticks"]
                          if q["index"] == anchor["anchor_index"]), None)
                if t is None:
                    raise Layer3Error(
                        f"BT#{g['bt_index']}: anchor tick {anchor['anchor_index']} "
                        f"is not in the planned y-ticks")
                tip_t, _ = _emitted_tick_tip_td(t, spec, aff)
                ax_t = tip_t[0]
                pad_anchor = "emitted_tick_tip"
            origin_x = ax_t + anchor["pad_src_pt"]
            if anchor["anchor_y_src"] is not None:
                ay_t = map_td(aff, (fx1, anchor["anchor_y_src"]))[1]
                baseline_t = ay_t + (baseline_src - anchor["anchor_y_src"])
            else:
                baseline_t = map_td(aff, (fx1, baseline_src))[1]
            diag["pad_quantity"] = anchor["pad_quantity"]
            diag["pad_pt"] = round(anchor["pad_src_pt"], 6)
            diag["pad_anchor"] = pad_anchor
            diag["pad_anchor_target_td"] = [round(ax_t, 6), round(baseline_t, 6)]
            diag["realised_pad_pt"] = round(origin_x - ax_t, 6)
            diag["anchor_target_td"] = [round(ax_t, 6), round(baseline_t, 6)]
        else:
            ox, oy = map_td(aff, (g["origin_td"][0], baseline_src))
            origin_x, baseline_t = ox, oy
            diag["pad_quantity"] = None

        origin_td = (origin_x, baseline_t)
        origin_pdf = from_td(out_h, out_origin_x, origin_td)

        # --- derived diagnostics ------------------------------------------
        cap = font.cap_height_pt(tick_size)
        if anchor is not None and anchor["align"] == "center" \
                and anchor.get("side", "bottom") == "bottom":
            # B2: exactly ONE preserved quantity per axis (the baseline offset
            # below the spine). The cap-height gap for the NEW font/size is a
            # derived diagnostic, reported both from the spine and from the tip
            # of the emitted major tick.
            tick_len = _emitted_major_tick_len(plan, spec)
            diag["cap_height_gap_from_spine_pt"] = round(anchor["pad_src_pt"] - cap, 6)
            diag["cap_height_gap_from_tick_tip_pt"] = round(
                anchor["pad_src_pt"] - tick_len - cap, 6)
            diag["emitted_major_tick_length_pt"] = round(tick_len, 6)
            diag["cap_height_ratio"] = round(font.capheight / 1000.0, 6)
            diag["cap_height_pt"] = round(cap, 6)
        asc = font.ascent / 1000.0 * tick_size
        desc = abs(font.descent) / 1000.0 * tick_size
        bbox_td = (origin_x, baseline_t - asc, origin_x + total_w, baseline_t + desc)

        records.append({
            "bt_index": g["bt_index"],
            "source_text": g["text"],
            "emitted_text": "".join(r["text"] for r in runs),
            "side": p["side"],
            "anchor": anchor,
            "merge_note": p["merge_note"],
            "font_key": key,
            "font_ps_name": font.ps_name,
            "font_codepoints": sorted(union[ps]),
            "group_codepoints": sorted(cps),
            "runs": run_out,
            "total_width_pt": round(total_w, 6),
            "origin_td": [round(v, 6) for v in origin_td],
            "origin_pdf": [round(v, 6) for v in origin_pdf],
            "bbox_td": [round(v, 6) for v in bbox_td],
            "diagnostics": diag,
            "horizontal": g["horizontal"],
            "direction_td": list(g["direction_td"]),
            "source_bbox_td": [round(v, 6) for v in g["bbox_td"]],
            "source_origin_td": [round(v, 6) for v in g["origin_td"]],
        })

    return {"records": records, "fonts": fonts}


def min_label_gap(records) -> dict:
    """Minimum horizontal clear gap between adjacent emitted label bboxes."""
    gaps = []
    for i in range(len(records)):
        for j in range(len(records)):
            if i == j:
                continue
            a, b = records[i]["bbox_td"], records[j]["bbox_td"]
            if a[3] < b[1] or b[3] < a[1]:
                continue                       # not on the same text row
            # clear horizontal gap, independent of left/right order
            gap = max(b[0] - a[2], a[0] - b[2])
            gaps.append((round(gap, 6), records[i]["emitted_text"],
                         records[j]["emitted_text"]))
    gaps.sort()
    return {"min_gap_pt": gaps[0][0] if gaps else None,
            "pair": list(gaps[0][1:]) if gaps else None,
            "all_gaps": [g[0] for g in gaps]}
