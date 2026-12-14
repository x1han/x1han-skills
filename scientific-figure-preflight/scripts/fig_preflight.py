# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "pikepdf>=10.0",
#   "PyMuPDF>=1.24",
#   "fonttools>=4.50",
#   "pyyaml>=6.0",
#   "numpy>=1.26",
#   "pillow>=10.0",
#   "pycairo>=1.25",
# ]
# ///
"""Single-panel & composed scientific PDF preflight, auto-repair, and Illustrator readiness CLI.

Primary workflow (source-available):
  inspect   -> Read-only structure, font, color, DPI, and PNG-drift inspection.
  sanitize  -> Safe Stage 1 structural normalization + Stage 2 conditional auto-repair
               (pure-vector anisotropic CTM baking, chromatic CMYK->sRGB, single-Type0
               consolidation, centered Mn overlay extraction, 4-tier stroke quantization)
               guarded by 4-fold AST/text/pixel/CC verification.
  verify    -> Multi-page preflight check (fixed 12/8/7/6pt typography, 0.25/0.5/0.75/1.0pt
               strokes, errors block, warnings inform) + dynamic clip-release audit.
  gate/run  -> Fail-closed Stage 1 + Stage 2 + Stage 3 pipeline with atomic commit & backup.
  compose   -> Assemble panel PDFs (uniform scale check, Cairo labels, optional AST crop).

Legacy rescue workflow (strictly gated behind `--legacy-no-source --reason "..."`):
  crop-prune -> Physical AST vector/text/resource cropping with `(xref, CTM)` clone
                caching, crossing-curve rejection, and immutable `<stem>.legacy_audit.json`.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import math
import os
import re
import shutil
import statistics
import struct
import sys
import tempfile
import unicodedata
import zlib
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import cairo
import numpy as np
import pikepdf
import pymupdf
import yaml
from fontTools.pens.boundsPen import BoundsPen
from fontTools.subset import Options as FTSubsetOptions, Subsetter as FTSubsetter
from fontTools.ttLib import TTFont
from PIL import Image, ImageCms

DEFAULT_PROFILE_PATH = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "references", "style_profile.yaml")
)

_MAT_ID: Tuple[float, float, float, float, float, float] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_PAINT_STROKE_OPS = {"S", "s", "B", "B*", "b", "b*"}
_PAINT_FILL_OPS = {"f", "F", "f*"}
_PAINT_ALL_OPS = _PAINT_STROKE_OPS | _PAINT_FILL_OPS
_PATH_BUILD_OPS = {"m", "l", "c", "v", "y", "h", "re"}
_TEXT_SHOW_OPS = {"Tj", "TJ", "'", '"'}

MM_TO_PT: float = 72.0 / 25.4
PT_TO_MM: float = 25.4 / 72.0
_DEFAULT_LAYOUT_CFG: Dict[str, Any] = {
    "page_print_width_mm": 180.0,
    "page_margin_mm": 15.0,
    "max_page_height_mm": 257.0,
    "col_gap_mm": 5.0,
    "row_gap_mm": 6.0,
    "min_row_fill_ratio": 0.88,
    "min_solo_panel_aspect": 2.0,
    "min_solo_plot_fill_ratio": 0.72,
    "side_legend_max_plot_fraction": 0.65,
    "max_cross_panel_font_ratio": 1.25,
    "max_edge_align_err_pt": 2.0,
    #: Intra-row equal-height gate (Domain 9).  The tolerance is compared
    #: against the manifest `cell` (`rect_td`) HEIGHTS of the panels in one row,
    #: NOT against the live `eff_rect` heights: the cell is what the planner
    #: promised, the ink box is what the renderer happened to produce.
    "max_intra_row_height_delta_pt": 2.0,
    "trim_outer_whitespace": True,
    "trim_pad_pt": 1.75,
    "policy": {
        "main": {
            "row_fill_below_min": "error",
            "solo_conventional_row": "error",
            "solo_plot_fill_below_min": "error",
            "side_legend_disguised_fill": "error",
            "cross_panel_font_ratio_exceeded": "error",
            "row_overflow_or_margin_violation": "error",
            "edge_alignment_drift": "warning",
            "intra_row_height_mismatch": "error",
        },
        "supp": {
            "row_fill_below_min": "warning",
            "solo_conventional_row": "warning",
            "solo_plot_fill_below_min": "warning",
            "side_legend_disguised_fill": "error",
            "cross_panel_font_ratio_exceeded": "warning",
            "row_overflow_or_margin_violation": "error",
            "edge_alignment_drift": "warning",
            "intra_row_height_mismatch": "warning",
        },
    },
}

#: Ceiling for a reflowed panel's decoupled anisotropy.  A re-cast panel whose
#: affine is anisotropic beyond this ratio distorts the data geometry, so
#: `compose` / `gate` block it unless the caller waives it explicitly with
#: `--waive-anisotropy <stem>:<reason>`.
DEFAULT_MAX_REFLOW_ANISOTROPY_RATIO = 0.40


def _get_layout_cfg(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return _deep_merge(_DEFAULT_LAYOUT_CFG, cfg.get("layout") or {})


def _max_reflow_anisotropy(cfg: Dict[str, Any]) -> float:
    """The anisotropy ceiling a reflowed (re-cast) panel may carry.

    Configured, never hardcoded at the call site: `geometry_and_color.
    max_reflow_anisotropy_ratio`, defaulting to `DEFAULT_MAX_REFLOW_ANISOTROPY_RATIO`.
    """
    gcfg = cfg.get("geometry_and_color") or {}
    try:
        return float(gcfg.get("max_reflow_anisotropy_ratio", DEFAULT_MAX_REFLOW_ANISOTROPY_RATIO))
    except (TypeError, ValueError):
        return DEFAULT_MAX_REFLOW_ANISOTROPY_RATIO


# ---------------------------------------------------------------------------
# Profile Loading & Atomic Safe I/O
# ---------------------------------------------------------------------------
def _deep_merge(base: dict, override: dict) -> dict:
    out = deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = deepcopy(v)
    return out


def load_profile(profile_path: Optional[str]) -> Dict[str, Any]:
    with open(DEFAULT_PROFILE_PATH, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    if profile_path:
        with open(profile_path, "r", encoding="utf-8") as f:
            ov = yaml.safe_load(f) or {}
        cfg = _deep_merge(cfg, ov)
    return cfg


def ensure_writable_target(out_path: str) -> None:
    """Fail fast before doing work if an existing file is write-locked (e.g. Illustrator)."""
    out_dir = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(out_dir, exist_ok=True)
    if os.path.exists(out_path):
        with open(out_path, "r+b"):
            pass


def _is_same_path(p1: str, p2: str) -> bool:
    """Compare filesystem paths safely across Windows case/symlink variants."""
    n1 = os.path.normcase(os.path.realpath(os.path.abspath(p1)))
    n2 = os.path.normcase(os.path.realpath(os.path.abspath(p2)))
    if n1 == n2:
        return True
    try:
        if os.path.exists(p1) and os.path.exists(p2):
            return os.path.samefile(p1, p2)
    except OSError:
        pass
    return False


def _guard_no_silent_inplace(src_path: str, out_path: str, *, in_place: bool = False) -> None:
    """Block unflagged in-place overwrites so failing/raw files cannot silently overwrite sources."""
    if _is_same_path(src_path, out_path) and not in_place:
        raise ValueError(
            f"Refusing silent in-place overwrite of `{out_path}`: write to a distinct `-o` path or use gated `--in-place`."
        )


def _atomic_copy_file(src_path: str, dst_path: str) -> None:
    """Atomically copy `src_path` to `dst_path` using a sibling temp file."""
    dst_dir = os.path.dirname(os.path.abspath(dst_path))
    os.makedirs(dst_dir, exist_ok=True)
    stem = os.path.basename(dst_path)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{stem}.bak.", suffix=".pdf", dir=dst_dir)
    os.close(fd)
    try:
        shutil.copy2(src_path, tmp_path)
        os.replace(tmp_path, dst_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def atomic_save_pdf(pdf: pikepdf.Pdf, out_path: str) -> None:
    """Save PDF to sibling staging file first and replace `out_path` atomically."""
    ensure_writable_target(out_path)
    out_dir = os.path.dirname(os.path.abspath(out_path))
    stem = os.path.basename(out_path)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{stem}.tmp.", suffix=".pdf", dir=out_dir)
    os.close(fd)
    try:
        pdf.save(tmp_path, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
        os.replace(tmp_path, out_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def write_json_report(data: Dict[str, Any], out_json: Optional[str]) -> None:
    if out_json:
        parent = os.path.dirname(os.path.abspath(out_json))
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".report.", suffix=".json", dir=parent)
        os.close(fd)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(tmp, out_json)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# PDF Affine Geometry Helpers (PDF Row-Vector User Space)
# ---------------------------------------------------------------------------
def _mat_mul(m1: Sequence[float], m2: Sequence[float]) -> Tuple[float, float, float, float, float, float]:
    a1, b1, c1, d1, e1, f1 = (float(x) for x in m1)
    a2, b2, c2, d2, e2, f2 = (float(x) for x in m2)
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def _mat_inv(m: Sequence[float]) -> Optional[Tuple[float, float, float, float, float, float]]:
    a, b, c, d, e, f = (float(x) for x in m)
    det = a * d - b * c
    if abs(det) < 1e-12:
        return None
    id_ = 1.0 / det
    return (d * id_, -b * id_, -c * id_, a * id_, (c * f - d * e) * id_, (b * e - a * f) * id_)


def _apply_mat(m: Sequence[float], x: float, y: float) -> Tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _pdf_num(val: float, digits: int = 6) -> Any:
    """Format finite float for PDF content stream without scientific notation."""
    if not math.isfinite(val) or abs(val) < 1e-7:
        return 0
    r = round(float(val), digits)
    if abs(r - round(r)) < 1e-7:
        return int(round(r))
    s = f"{r:.{digits}f}".rstrip("0").rstrip(".")
    return Decimal("0" if s in ("", "-0") else s)


def _mat_scale(m: Sequence[float]) -> float:
    a, b, c, d, _, _ = m
    sx = math.hypot(a, b)
    sy = math.hypot(c, d)
    return 0.5 * (sx + sy) if (sx > 0 or sy > 0) else 1.0


def _mat_svd_scales(m: Sequence[float]) -> Tuple[float, float, float, float]:
    """Return `(s_max, s_min, s_mean, aniso_ratio)` from 2x2 linear part of affine CTM."""
    a, b, c, d, _, _ = (float(x) for x in m)
    p = a * a + b * b + c * c + d * d
    det = abs(a * d - b * c)
    disc = math.sqrt(max(0.0, p * p - 4.0 * det * det))
    s_max = math.sqrt(0.5 * (p + disc))
    s_min = math.sqrt(0.5 * max(0.0, p - disc))
    if s_max <= 1e-12:
        return (1.0, 1.0, 1.0, 0.0)
    aniso = (s_max - s_min) / s_max
    return (s_max, s_min, 0.5 * (s_max + s_min), aniso)


def _is_anisotropic(m: Sequence[float], max_ratio: float = 0.02) -> bool:
    return _mat_svd_scales(m)[3] > max_ratio


def _path_dash_scale(
    cmds: Sequence[Tuple[str, List[float]]],
    ctm: Sequence[float],
    fallback_scale: float,
) -> float:
    """Estimate directional arc-length scale along `cmds` under affine `ctm` for dash phase fidelity."""
    cur_l: Optional[Tuple[float, float]] = None
    sub0_l: Optional[Tuple[float, float]] = None
    len_l = 0.0
    len_t = 0.0

    def add_seg(p0: Tuple[float, float], p1: Tuple[float, float]) -> None:
        nonlocal len_l, len_t
        len_l += math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        q0 = _apply_mat(ctm, p0[0], p0[1])
        q1 = _apply_mat(ctm, p1[0], p1[1])
        len_t += math.hypot(q1[0] - q0[0], q1[1] - q0[1])

    for op, args in cmds:
        if op == "m" and len(args) >= 2:
            cur_l = sub0_l = (args[0], args[1])
        elif op == "l" and len(args) >= 2 and cur_l is not None:
            nxt = (args[0], args[1])
            add_seg(cur_l, nxt)
            cur_l = nxt
        elif op in ("c", "v", "y") and cur_l is not None:
            if op == "c" and len(args) >= 6:
                pts = [cur_l, (args[0], args[1]), (args[2], args[3]), (args[4], args[5])]
            elif op == "v" and len(args) >= 4:
                pts = [cur_l, cur_l, (args[0], args[1]), (args[2], args[3])]
            elif op == "y" and len(args) >= 4:
                pts = [cur_l, (args[0], args[1]), (args[2], args[3]), (args[2], args[3])]
            else:
                continue
            for p0, p1 in zip(pts, pts[1:]):
                add_seg(p0, p1)
            cur_l = pts[-1]
        elif op == "h" and cur_l is not None and sub0_l is not None:
            add_seg(cur_l, sub0_l)
            cur_l = sub0_l
        elif op == "re" and len(args) >= 4:
            x, y, rw, rh = args[:4]
            corners = [(x, y), (x + rw, y), (x + rw, y + rh), (x, y + rh), (x, y)]
            for p0, p1 in zip(corners, corners[1:]):
                add_seg(p0, p1)
            cur_l = sub0_l = (x, y)

    if len_l > 1e-6 and len_t > 1e-6:
        return len_t / len_l
    return fallback_scale


def _topdown_to_pdf_rect(
    page_obj: pikepdf.Object, rect_td: Sequence[float]
) -> Tuple[float, float, float, float]:
    """Convert top-down `(x0, y0, x1, y1)` pt relative to CropBox/MediaBox top into PDF user-space."""
    mb = _get_box(page_obj, "/MediaBox")
    cb = _get_box(page_obj, "/CropBox") if "/CropBox" in page_obj else mb
    x0, y0, x1, y1 = (float(v) for v in rect_td[:4])
    return (
        cb[0] + min(x0, x1),
        cb[3] - max(y0, y1),
        cb[0] + max(x0, x1),
        cb[3] - min(y0, y1),
    )


def _point_in_rect(pt: Tuple[float, float], rect: Tuple[float, float, float, float], tol: float = 0.5) -> bool:
    return (rect[0] - tol) <= pt[0] <= (rect[2] + tol) and (rect[1] - tol) <= pt[1] <= (rect[3] + tol)


def _rect_preserved(
    bbox: Optional[Tuple[float, float, float, float]],
    preserve_rects_pdf: Sequence[Tuple[float, float, float, float]],
    *,
    min_overlap_ratio: float = 0.5,
) -> bool:
    """Return True if `bbox` center or >= `min_overlap_ratio` area lies inside any preserved region."""
    if bbox is None or not preserve_rects_pdf:
        return False
    cx = 0.5 * (bbox[0] + bbox[2])
    cy = 0.5 * (bbox[1] + bbox[3])
    area = _rect_area(bbox)
    for reg in preserve_rects_pdf:
        if _point_in_rect((cx, cy), reg, tol=0.5):
            return True
        if area > 1e-6:
            inter = _rect_intersect(bbox, reg)
            if inter is not None and (_rect_area(inter) / area) >= min_overlap_ratio:
                return True
    return False


def _normalize_xobject_names(names: Optional[Sequence[str]]) -> Set[str]:
    out: Set[str] = set()
    for nm in names or ():
        s = str(nm).strip()
        if s:
            out.add("/" + s.lstrip("/"))
    return out


def _parse_map_stroke_specs(specs: Optional[Sequence[str]]) -> List[Tuple[float, float]]:
    """Parse repeatable `--map-stroke SRC=DST` overrides cleanly."""
    rules: List[Tuple[float, float]] = []
    for raw in specs or ():
        s = str(raw).strip()
        if "=" not in s:
            raise ValueError(f"Invalid --map-stroke `{raw}`: expected `SRC=DST` (e.g. `0.567=0.75`).")
        lhs, rhs = s.split("=", 1)
        src_w = float(lhs.strip())
        dst_w = float(rhs.strip())
        if not (math.isfinite(src_w) and math.isfinite(dst_w) and src_w >= 0.0 and dst_w > 0.0):
            raise ValueError(f"Invalid --map-stroke widths `{raw}`: require SRC >= 0 and DST > 0.")
        rules.append((src_w, dst_w))
    return rules


def _bbox_pts(pts: Sequence[Tuple[float, float]]) -> Optional[Tuple[float, float, float, float]]:
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _rect_union(
    a: Optional[Tuple[float, float, float, float]], b: Optional[Tuple[float, float, float, float]]
) -> Optional[Tuple[float, float, float, float]]:
    if a is None:
        return b
    if b is None:
        return a
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _rect_intersect(
    a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]
) -> Optional[Tuple[float, float, float, float]]:
    x0, y0, x1, y1 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return (x0, y0, x1, y1) if x1 >= x0 - 1e-6 and y1 >= y0 - 1e-6 else None


def _rects_touch(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float], tol: float = 0.0) -> bool:
    return a[2] >= b[0] - tol and a[0] <= b[2] + tol and a[3] >= b[1] - tol and a[1] <= b[3] + tol


def _rect_area(r: Tuple[float, float, float, float]) -> float:
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _get_box(obj: Any, key: str = "/MediaBox") -> Tuple[float, float, float, float]:
    arr = [float(v) for v in obj.get(key, [0, 0, 595.276, 841.89])]
    return (min(arr[0], arr[2]), min(arr[1], arr[3]), max(arr[0], arr[2]), max(arr[1], arr[3]))


#: A page box whose lower-left origin is further than this from (0, 0) is
#: normalised to a zero-origin box.  The same 0.01 pt tolerance the Domain-1
#: blocking Error uses, so a page can never be normalised by one rule and
#: refused by the other.
PAGE_BOX_ORIGIN_TOL = 0.01


def _prepend_content_bytes(pdf: pikepdf.Pdf, page_obj: Any, head: bytes) -> None:
    """Prepend `head` to the page content stream, preserving its structure.

    A single stream keeps its identity (only its bytes grow); an ARRAY of
    streams gains a new first element rather than being flattened, so nothing
    downstream that looks at the stream array sees a structural change.
    """
    contents = page_obj.get("/Contents", None)
    if contents is None:
        page_obj["/Contents"] = pdf.make_stream(head + b"\n")
        return
    if isinstance(contents, pikepdf.Array):
        page_obj["/Contents"] = pikepdf.Array([pdf.make_stream(head + b"\n")]
                                              + list(contents))
        return
    raw = bytes(contents.read_bytes())
    contents.write(head + b"\n" + raw)


#: Annotation keys that carry ABSOLUTE PAGE COORDINATES and must therefore move
#: with the page when the boxes are normalised to zero origin.
#:
#: `/RD` is recognised here but is deliberately NOT translated: PDF 32000-1
#: Table 164 defines it as the rectangle DIFFERENCE between `/Rect` and the
#: actual annotation rectangle (left, bottom, right, top).  A difference vector
#: is invariant under translation - moving it would double-apply the shift to
#: the annotation's real rectangle instead of preserving its inset.
#:
#: Every OTHER annotation key is left untouched and is NOT a refusal: /Type,
#: /Subtype, /F, /P, /Contents, /T, /NM, /M, /Parent, /Popup and friends carry
#: no geometry at all.
_ANNOT_GEOMETRY_KEYS = ("/Rect", "/QuadPoints", "/Vertices", "/InkList",
                        "/CL", "/L", "/RD")

#: Annotation keys that are TRANSLATED (the subset of `_ANNOT_GEOMETRY_KEYS`
#: whose values are absolute page coordinates).
_ANNOT_TRANSLATED_KEYS = ("/Rect", "/QuadPoints", "/Vertices", "/InkList",
                          "/CL", "/L")

#: Action subtypes that carry no page-space coordinate, so they are allowed
#: through untouched.  `/GoToR`'s `/D` is in the REMOTE file's space and must
#: never be translated by this file's delta.
_ANNOT_ALLOWED_ACTIONS = ("/URI", "/GoToR")

#: Explicit-destination fit types -> (x-like operand indices, y-like operand
#: indices).  Indices are into the destination array, where [0] is the page
#: reference and [1] the fit name, so operands start at [2].  `/XYZ`'s zoom
#: (index 4) is deliberately absent: it is a scale factor, not a coordinate.
_ANNOT_DEST_XY = {
    "/XYZ": ((2,), (3,)),          # left, top, zoom
    "/Fit": ((), ()),
    "/FitH": ((), (2,)),           # top
    "/FitV": ((2,), ()),           # left
    "/FitR": ((2, 4), (3, 5)),     # left, bottom, right, top
    "/FitB": ((), ()),
    "/FitBH": ((), (2,)),          # top
    "/FitBV": ((2,), ()),          # left
}


def _translate_number_array(arr, dx: float, dy: float):
    """A NEW array with every (x, y) pair shifted by `(dx, dy)`.

    Flat annotation geometry arrays are x/y pairs throughout, so the even index
    takes `dx` and the odd index takes `dy`.  A non-numeric operand (a `null`,
    say) is carried through untouched.
    """
    out = []
    for i, v in enumerate(arr):
        try:
            f = float(v)
        except (TypeError, ValueError):
            out.append(v)
            continue
        out.append(f + (dx if i % 2 == 0 else dy))
    return pikepdf.Array(out)


def _page_annots(pdf: pikepdf.Pdf, page_idx: int):
    """This page's annotation dictionaries.

    `/Annots` is resolved through the page tree, so a DIRECT array, an
    INDIRECT array and an INHERITED `/Annots` on an ancestor node all work.
    """
    node = pdf.pages[page_idx].obj
    seen = set()
    while node is not None:
        og = tuple(node.objgen)
        if og in seen:
            return []
        seen.add(og)
        if "/Annots" in node:
            annots = node["/Annots"]
            if annots is None:
                return []
            out = []
            for a in annots:
                if a is not None and isinstance(a, pikepdf.Dictionary):
                    out.append(a)
            return out
        node = node.get("/Parent", None)
    return []


def _iter_outline_items(pdf: pikepdf.Pdf):
    """Every item of the `/Outlines` tree, depth-first, cycle-safe."""
    root = pdf.Root.get("/Outlines", None)
    if root is None:
        return
    seen = set()
    stack = [root]
    while stack:
        node = stack.pop()
        first = node.get("/First", None)
        while first is not None:
            og = tuple(first.objgen)
            if og in seen:
                break
            seen.add(og)
            yield first
            child = first.get("/First", None)
            if child is not None:
                stack.append(child)
            first = first.get("/Next", None)


def _resolve_named_destination(pdf, dest):
    """The object a Name / String destination resolves to in `/Names` `/Dests`.

    The `/Dests` value is a NAME TREE, so the walk is the ordinary `/Kids` +
    `/Names` shape (depth-first, cycle-safe on the node objgens).  A value
    stored as a dictionary is followed through its `/D` (PDF 32000-1 12.3.2.3),
    so the return value is the destination itself when one is stored.

    Returns None when there is no `/Names` dictionary, no `/Dests` tree, or no
    entry under this name - the caller treats all three as "unresolvable".
    """
    if pdf is None:
        return None
    try:
        names = pdf.Root.get("/Names", None)
        if names is None:
            return None
        tree = names.get("/Dests", None)
        if tree is None:
            return None
    except Exception:
        return None
    key = str(dest)[1:] if isinstance(dest, pikepdf.Name) else str(dest)
    seen = set()
    stack = [tree]
    while stack:
        node = stack.pop()
        try:
            og = tuple(node.objgen)
        except Exception:
            og = (0, 0)
        if og != (0, 0):
            if og in seen:
                continue
            seen.add(og)
        try:
            kids = node.get("/Kids", None)
            if kids is not None:
                for kid in kids:
                    if kid is not None:
                        stack.append(kid)
            entries = node.get("/Names", None)
        except Exception:
            continue
        if entries is None:
            continue
        for i in range(0, len(entries) - 1, 2):
            try:
                if str(entries[i]) != key:
                    continue
            except Exception:
                continue
            val = entries[i + 1]
            if isinstance(val, pikepdf.Dictionary) and "/D" in val:
                return val["/D"]
            return val
    return None


def _dest_target_objgen(dest) -> Tuple[int, int]:
    """The objgen of a destination's page element, or `(0, 0)` when it has none."""
    first = dest[0]
    try:
        return tuple(first.objgen)
    except Exception:
        return (0, 0)


def _translate_dest_operands(dest, dx: float, dy: float, what: str,
                             translated: List[int]) -> Optional[str]:
    """Translate the coordinate operands of an EXPLICIT destination, in place.

    `dest` has already been resolved to an explicit array and its target page
    has already been checked by the caller; this is the shared fit-type /
    operand machinery.  Returns a refusal reason, or None when translated.
    """
    if len(dest) < 2:
        return f"{what}: explicit destination has no fit-type element"
    fit = str(dest[1])
    if fit not in _ANNOT_DEST_XY:
        return f"{what}: unknown destination fit type {fit}"
    xs, ys = _ANNOT_DEST_XY[fit]
    out = []
    for i, v in enumerate(dest):
        if i == 0:
            out.append(v)
        elif i == 1:
            out.append(v)
        elif i in xs or i in ys:
            try:
                f = float(v)
            except (TypeError, ValueError):
                out.append(v)          # a `null` coordinate stays null
                continue
            out.append(f + (dx if i in xs else dy))
        else:
            out.append(v)              # zoom / unknown operands are untouched
    dest.clear()
    dest.extend(out)
    translated[0] += 1
    return None


def _translate_dest(dest, page_objgen, dx: float, dy: float, moving: bool,
                    what: str, translated: List[int],
                    *, pdf=None) -> Optional[str]:
    """Translate an explicit destination that targets the page being normalised.

    Returns a refusal reason string, or None when the destination is allowed.
    A named destination (a Name or a String) is resolved through
    `/Names` `/Dests`; it is refused ONLY when the name actually resolves to an
    explicit array, because only then does it carry a target page and
    coordinates this page's delta could move.  A name that does not resolve, or
    that resolves to something which is not an explicit array, stays allowed.
    """
    if isinstance(dest, pikepdf.Name) or isinstance(dest, pikepdf.String):
        dest = _resolve_named_destination(pdf, dest)
        if dest is None or not isinstance(dest, pikepdf.Array):
            return None
    if not isinstance(dest, pikepdf.Array) or len(dest) == 0:
        return f"{what}: destination is neither a name nor an explicit array"
    og = _dest_target_objgen(dest)
    if og == (0, 0):
        return (f"{what}: the destination's page element is not an indirect "
                f"page reference, so the target page cannot be resolved")
    if og != page_objgen:
        return (f"{what}: the destination targets page {og}, not the page being "
                f"normalised ({page_objgen}); it cannot be translated by this "
                f"page's delta - refusing")
    if not moving:
        return None
    return _translate_dest_operands(dest, dx, dy, what, translated)


def _translate_action(action, page_objgen, dx: float, dy: float, moving: bool,
                      what: str, translated: List[int],
                      *, pdf=None) -> Optional[str]:
    """Apply the action rule.  Returns a refusal reason, or None when allowed."""
    if not isinstance(action, pikepdf.Dictionary):
        return f"{what}: /A is not an action dictionary"
    sub = str(action.get("/S", ""))
    if sub in _ANNOT_ALLOWED_ACTIONS:
        # /URI carries no coordinate; /GoToR's /D is in the REMOTE file's space.
        return None
    if sub != "/GoTo":
        return (f"{what}: action subtype {sub!r} is not one of the modelled "
                f"types (/GoTo, /URI, /GoToR); refusing rather than leaving an "
                f"unmodelled action's geometry untranslated")
    d = action.get("/D", None)
    if d is None:
        return f"{what}: /GoTo action has no /D"
    return _translate_dest(d, page_objgen, dx, dy, moving, f"{what} /A /D",
                           translated, pdf=pdf)


def _translate_page_annotations(pdf: pikepdf.Pdf, page_idx: int,
                                dx: float, dy: float,
                                seen_objgens: Dict[Tuple[int, int], int],
                                *, include_document_level: bool = True
                                ) -> Dict[str, Any]:
    """Scan this page's annotations and destinations, and translate them.

    Called for EVERY page - including the pages that early-return inside
    `_normalize_page_boxes_to_zero_origin` - so an annotation shared between a
    normalised page and an already-zero-origin page is detected before EITHER
    page is touched.  `seen_objgens` is created by the CALLER and threaded
    through, never module-level: an objgen is `(objnum, gennum)` and collides
    between documents.

    `dx`/`dy` of `(0.0, 0.0)` is the pure pre-pass: objgens are registered and
    refusals collected, but NOTHING is mutated, so an already-zero-origin page
    stays byte-identical.

    `include_document_level` keeps the outline / `/OpenAction` walk inside this
    single-page rule, where a destination to any other page is REFUSED.  That
    is the correct rule for a single-page pass such as `run_crop_prune`, and it
    is the default so no existing call site changes.  `run_sanitize` passes
    False and calls `_translate_document_destinations` once instead, because a
    document-level destination belongs to its TARGET page, not to whichever
    page happens to be in the loop.

    Returns `{"annots_translated": int, "annots_refused": [str, ...]}`.  The
    caller refuses the run when `annots_refused` is non-empty.
    """
    moving = not (dx == 0.0 and dy == 0.0)
    translated = [0]
    refused: List[str] = []
    page_obj = pdf.pages[page_idx].obj
    page_objgen = tuple(page_obj.objgen)

    for annot in _page_annots(pdf, page_idx):
        og = tuple(annot.objgen)
        if og != (0, 0):
            prev = seen_objgens.get(og)
            if prev is not None and prev != page_idx:
                refused.append(
                    f"page {page_idx}: annotation {og} is shared with page "
                    f"{prev}; a shared annotation cannot be translated "
                    f"consistently when the two pages have different box "
                    f"origins - refusing")
                continue
            seen_objgens[og] = page_idx
        what = f"page {page_idx} annotation {og}"
        if "/Dest" in annot:
            r = _translate_dest(annot["/Dest"], page_objgen, dx, dy, moving,
                                f"{what} /Dest", translated, pdf=pdf)
            if r:
                refused.append(r)
        if "/A" in annot:
            r = _translate_action(annot["/A"], page_objgen, dx, dy, moving,
                                  f"{what} /A", translated, pdf=pdf)
            if r:
                refused.append(r)
        if moving:
            for key in _ANNOT_TRANSLATED_KEYS:
                if key not in annot:
                    continue
                val = annot[key]
                if key == "/InkList":
                    annot[key] = pikepdf.Array([
                        _translate_number_array(sub, dx, dy) for sub in val])
                else:
                    annot[key] = _translate_number_array(val, dx, dy)
                translated[0] += 1

    # ---- document-level destinations ------------------------------------
    if include_document_level:
        for item in _iter_outline_items(pdf):
            og = tuple(item.objgen)
            what = f"outline item {og}"
            if "/Dest" in item:
                r = _translate_dest(item["/Dest"], page_objgen, dx, dy, moving,
                                    f"{what} /Dest", translated, pdf=pdf)
                if r:
                    refused.append(r)
            if "/A" in item:
                r = _translate_action(item["/A"], page_objgen, dx, dy, moving,
                                      f"{what} /A", translated, pdf=pdf)
                if r:
                    refused.append(r)

        oa = pdf.Root.get("/OpenAction", None)
        if oa is not None:
            if isinstance(oa, pikepdf.Dictionary):
                r = _translate_action(oa, page_objgen, dx, dy, moving,
                                      "/OpenAction", translated, pdf=pdf)
            else:
                r = _translate_dest(oa, page_objgen, dx, dy, moving,
                                    "/OpenAction", translated, pdf=pdf)
            if r:
                refused.append(r)

    return {"annots_translated": translated[0], "annots_refused": refused}


def _translate_document_dest(pdf: pikepdf.Pdf, dest,
                             page_objgens: Dict[Tuple[int, int], int],
                             deltas: Dict[int, Tuple[float, float]],
                             moving: bool, what: str,
                             translated: List[int]) -> Optional[str]:
    """One document-level destination, resolved against its TARGET page.

    `page_objgens` maps each normalised page's objgen to its index and `deltas`
    maps that index to the `(dx, dy)` that page's box normalisation applies.
    A destination whose target page is not in the map is refused; a destination
    whose target page has a zero delta is allowed UNTRANSLATED; any other
    destination is translated by ITS OWN target page's delta.
    """
    if isinstance(dest, pikepdf.Name) or isinstance(dest, pikepdf.String):
        dest = _resolve_named_destination(pdf, dest)
        if dest is None or not isinstance(dest, pikepdf.Array):
            return None
    if not isinstance(dest, pikepdf.Array) or len(dest) == 0:
        return f"{what}: destination is neither a name nor an explicit array"
    og = _dest_target_objgen(dest)
    if og == (0, 0):
        return (f"{what}: the destination's page element is not an indirect "
                f"page reference, so the target page cannot be resolved")
    idx = page_objgens.get(og)
    if idx is None:
        return (f"{what}: the destination targets page {og}, which is not one "
                f"of the pages being normalised; it cannot be translated - "
                f"refusing")
    dx, dy = deltas.get(idx, (0.0, 0.0))
    if not moving or (dx == 0.0 and dy == 0.0):
        return None
    return _translate_dest_operands(dest, dx, dy, what, translated)


def _translate_document_action(pdf: pikepdf.Pdf, action,
                               page_objgens: Dict[Tuple[int, int], int],
                               deltas: Dict[int, Tuple[float, float]],
                               moving: bool, what: str,
                               translated: List[int]) -> Optional[str]:
    """The action rule for a document-level item.  Same subtypes as the
    page-level rule - `/URI` and `/GoToR` carry no coordinate in this file's
    space, `/GoTo` goes through the target-page rule, anything else is refused.
    """
    if not isinstance(action, pikepdf.Dictionary):
        return f"{what}: /A is not an action dictionary"
    sub = str(action.get("/S", ""))
    if sub in _ANNOT_ALLOWED_ACTIONS:
        return None
    if sub != "/GoTo":
        return (f"{what}: action subtype {sub!r} is not one of the modelled "
                f"types (/GoTo, /URI, /GoToR); refusing rather than leaving an "
                f"unmodelled action's geometry untranslated")
    d = action.get("/D", None)
    if d is None:
        return f"{what}: /GoTo action has no /D"
    return _translate_document_dest(pdf, d, page_objgens, deltas, moving,
                                    f"{what} /A /D", translated)


def _translate_document_destinations(pdf: pikepdf.Pdf,
                                     page_objgens: Dict[Tuple[int, int], int],
                                     deltas: Dict[int, Tuple[float, float]],
                                     translated: List[int],
                                     moving: bool) -> List[str]:
    """Walk the outline tree and `/OpenAction` ONCE and translate by target page.

    This is the multi-page counterpart of the document-level half of
    `_translate_page_annotations`: a bookmark does not belong to "the page being
    normalised", it belongs to the page it points at, so a two-page file whose
    bookmark targets page 0 must be accepted while BOTH pages move.

    `translated` is the caller's `[0]` counter, threaded so the count of
    translated destinations is reported with the annotation count.
    `moving=False` is the pure pre-pass: refusals are collected, nothing is
    mutated.  Returns the list of refusal reasons.
    """
    refused: List[str] = []
    for item in _iter_outline_items(pdf):
        og = tuple(item.objgen)
        what = f"outline item {og}"
        if "/Dest" in item:
            r = _translate_document_dest(pdf, item["/Dest"], page_objgens,
                                         deltas, moving, f"{what} /Dest",
                                         translated)
            if r:
                refused.append(r)
        if "/A" in item:
            r = _translate_document_action(pdf, item["/A"], page_objgens,
                                           deltas, moving, f"{what} /A",
                                           translated)
            if r:
                refused.append(r)

    oa = pdf.Root.get("/OpenAction", None)
    if oa is not None:
        if isinstance(oa, pikepdf.Dictionary):
            r = _translate_document_action(pdf, oa, page_objgens, deltas,
                                           moving, "/OpenAction", translated)
        else:
            r = _translate_document_dest(pdf, oa, page_objgens, deltas, moving,
                                         "/OpenAction", translated)
        if r:
            refused.append(r)
    return refused


def _normalize_page_boxes_to_zero_origin(pdf: pikepdf.Pdf, page_idx: int) -> Dict[str, Any]:
    """Translate the page content so /MediaBox AND /CropBox are zero-origin.

    Every output PDF must carry a `(0, 0)` lower-left origin on BOTH boxes.
    PyMuPDF and ordinary readers shift the viewport by `(llx, lly)`, so a
    non-zero origin silently moves the artwork onto the pasteboard and every
    automated check still passes.

    A page that is ALREADY zero-origin is left byte-identical - no `cm`, no box
    rewrite - so this is a strict no-op for every existing fixture.

    The translation is a pure content translation: a leading
    `1 0 0 1 -llx -lly cm` plus the box reset.  The DEVICE mapping is unchanged
    because a reader already maps the MediaBox lower-left to the device origin
    (including under /Rotate and /UserUnit) - which is exactly what the `cm`
    now does explicitly.  The operands are written with `repr`, i.e. at full
    double precision, so the translation is exact rather than rounded.

    Both boxes are reset to `[0, 0, W, H]` with `W`/`H` taken from the
    /MediaBox.  When an existing /CropBox was a STRICT sub-rect of the
    /MediaBox this widens the visible area; that case is reported through
    `cropbox_was_distinct` so the caller can say so rather than do it silently.
    """
    page_obj = pdf.pages[page_idx].obj
    mb = [float(v) for v in page_obj.get("/MediaBox", [0, 0, 595.276, 841.89])]
    x0, y0 = min(mb[0], mb[2]), min(mb[1], mb[3])
    x1, y1 = max(mb[0], mb[2]), max(mb[1], mb[3])
    info: Dict[str, Any] = {
        "normalized": False,
        "mediabox_before": [x0, y0, x1, y1],
        "mediabox_after": [x0, y0, x1, y1],
        "cropbox_was_distinct": False,
        "had_cropbox": "/CropBox" in page_obj,
    }
    if abs(x0) <= PAGE_BOX_ORIGIN_TOL and abs(y0) <= PAGE_BOX_ORIGIN_TOL:
        return info

    if "/CropBox" in page_obj:
        cb = [float(v) for v in page_obj["/CropBox"]]
        cx0, cy0 = min(cb[0], cb[2]), min(cb[1], cb[3])
        cx1, cy1 = max(cb[0], cb[2]), max(cb[1], cb[3])
        info["cropbox_was_distinct"] = (
            abs(cx0 - x0) > 1e-6 or abs(cy0 - y0) > 1e-6
            or abs(cx1 - x1) > 1e-6 or abs(cy1 - y1) > 1e-6
        )

    w, h = x1 - x0, y1 - y0
    head = f"1 0 0 1 {repr(float(-x0))} {repr(float(-y0))} cm".encode("ascii")
    _prepend_content_bytes(pdf, page_obj, head)
    new_box = pikepdf.Array([0.0, 0.0, w, h])
    page_obj["/MediaBox"] = new_box
    page_obj["/CropBox"] = new_box
    info["normalized"] = True
    info["mediabox_after"] = [0.0, 0.0, w, h]
    info["translation_pt"] = [-x0, -y0]
    return info


def _get_matrix(obj: Any, key: str = "/Matrix") -> Tuple[float, float, float, float, float, float]:
    raw = obj.get(key)
    if raw is not None and len(raw) == 6:
        return tuple(float(v) for v in raw)  # type: ignore[return-value]
    return _MAT_ID


def _clip_segment_lb(
    p0: Tuple[float, float], p1: Tuple[float, float], rect: Tuple[float, float, float, float], eps: float = 1e-4
) -> Optional[Tuple[Tuple[float, float], Tuple[float, float]]]:
    x0, y0 = p0
    x1, y1 = p1
    dx, dy = x1 - x0, y1 - y0
    rx0, ry0, rx1, ry1 = rect[0] - eps, rect[1] - eps, rect[2] + eps, rect[3] + eps
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - rx0), (dx, rx1 - x0), (-dy, y0 - ry0), (dy, ry1 - y0)):
        if abs(p) < 1e-12:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return None
                t0 = max(t0, r)
            else:
                if r < t0:
                    return None
                t1 = min(t1, r)
    return ((x0 + t0 * dx, y0 + t0 * dy), (x0 + t1 * dx, y0 + t1 * dy))


def _is_orthogonal_rect(segs: Sequence[Tuple[str, List[float]]], ctm: Sequence[float]) -> bool:
    a, b, c, d, _, _ = ctm
    if not ((abs(b) < 1e-6 and abs(c) < 1e-6) or (abs(a) < 1e-6 and abs(d) < 1e-6)):
        return False
    if len(segs) == 1 and segs[0][0] == "re":
        return True
    if any(op not in ("m", "l", "h") for op, _ in segs):
        return False
    pts = [_apply_mat(ctm, n[0], n[1]) for _, n in segs if len(n) >= 2]
    if len(pts) < 4:
        return False
    return len({round(p[0], 3) for p in pts}) == 2 and len({round(p[1], 3) for p in pts}) == 2


# ---------------------------------------------------------------------------
# Color, ExtGState, and Resource Helpers
# ---------------------------------------------------------------------------
def _res_subdict(owner: pikepdf.Object, key: str) -> Optional[pikepdf.Dictionary]:
    res = owner.get("/Resources")
    if isinstance(res, pikepdf.Dictionary):
        sub = res.get(key)
        if isinstance(sub, pikepdf.Dictionary):
            return sub
    return None


def _next_unique_name(d: pikepdf.Dictionary, prefix: str, counter: int = 1) -> Tuple[pikepdf.Name, int]:
    """Return a `/prefix_N` pikepdf.Name guaranteed not to collide with existing keys in `d`."""
    while True:
        cand = pikepdf.Name(f"/{prefix}_{counter}")
        if cand not in d:
            return cand, counter + 1
        counter += 1


def _strip_subset_tag(name: str) -> str:
    s = name.lstrip("/")
    if len(s) > 7 and s[6] == "+" and s[:6].isupper() and s[:6].isalpha():
        return s[7:]
    return s


def _split_subset_tag(name: str) -> Tuple[str, str]:
    s = name.lstrip("/")
    if len(s) > 7 and s[6] == "+" and s[:6].isupper() and s[:6].isalpha():
        return (s[:7], s[7:])
    return ("", s)


def _is_white_color(cs: str, vals: Sequence[float]) -> bool:
    if cs == "Gray" and len(vals) >= 1:
        return vals[0] >= 0.999
    if cs == "RGB" and len(vals) >= 3:
        return min(vals[:3]) >= 0.999
    if cs == "CMYK" and len(vals) >= 4:
        return max(vals[:4]) <= 0.001
    return False


def _colorspace_family(res_owner: pikepdf.Object, cs_name: Any) -> str:
    if isinstance(cs_name, pikepdf.Array):
        if len(cs_name) >= 1:
            head = str(cs_name[0])
            if head == "/Indexed" and len(cs_name) >= 2:
                return _colorspace_family(res_owner, cs_name[1])
            if head == "/ICCBased" and len(cs_name) >= 2 and isinstance(cs_name[1], pikepdf.Stream):
                n = int(cs_name[1].get("/N", 0))
                return {1: "Gray", 3: "RGB", 4: "CMYK"}.get(n, "ICC")
            return head.lstrip("/")
        return "Unknown"
    cs_str = str(cs_name)
    if cs_str in ("/DeviceGray", "/G"):
        return "Gray"
    if cs_str in ("/DeviceRGB", "/RGB"):
        return "RGB"
    if cs_str in ("/DeviceCMYK", "/CMYK"):
        return "CMYK"
    if cs_str == "/Pattern":
        return "Pattern"
    cs_dict = _res_subdict(res_owner, "/ColorSpace")
    if isinstance(cs_name, pikepdf.Name) and cs_dict and cs_name in cs_dict:
        entry = cs_dict[cs_name]
        if isinstance(entry, (pikepdf.Array, pikepdf.Name)):
            return _colorspace_family(res_owner, entry)
    return cs_str.lstrip("/")


def _iter_reachable_owners(page: pikepdf.Page) -> List[Tuple[str, pikepdf.Object]]:
    """Return [('Page', page.obj), ('Form:/name', form_obj), ...] without duplicates."""
    seen: Set[Tuple[int, int]] = set()
    out: List[Tuple[str, pikepdf.Object]] = [("Page", page.obj)]
    queue: List[Tuple[str, pikepdf.Object]] = []
    xos = _res_subdict(page.obj, "/XObject")
    if xos:
        for k, v in xos.items():
            if isinstance(v, pikepdf.Stream) and str(v.get("/Subtype")) == "/Form":
                queue.append((str(k), v))
    while queue:
        nm, obj = queue.pop(0)
        og = obj.objgen
        if og != (0, 0):
            if og in seen:
                continue
            seen.add(og)
        out.append((f"Form:{nm}", obj))
        sub_xos = _res_subdict(obj, "/XObject")
        if sub_xos:
            for k, v in sub_xos.items():
                if isinstance(v, pikepdf.Stream) and str(v.get("/Subtype")) == "/Form":
                    queue.append((f"{nm}{k}", v))
    return out


# ---------------------------------------------------------------------------
# Font & ToUnicode Inspection + Safe PostScript Normalization
# ---------------------------------------------------------------------------
def _iter_tounicode_entries(raw_bytes: bytes) -> List[Tuple[str, str]]:
    """Extract lowercase `(src_hex, dst_hex)` mappings across `bfchar` and `bfrange` (Forms A & B)."""
    text = raw_bytes.decode("latin-1", errors="ignore")
    entries: List[Tuple[str, str]] = []
    for blk in re.finditer(r"beginbfchar(.*?)endbfchar", text, flags=re.DOTALL):
        for m in re.finditer(r"<([0-9a-fA-F]+)>\s+<([0-9a-fA-F]+)>", blk.group(1)):
            entries.append((m.group(1).lower(), m.group(2).lower()))
    for blk in re.finditer(r"beginbfrange(.*?)endbfrange", text, flags=re.DOTALL):
        for m in re.finditer(
            r"<([0-9a-fA-F]+)>\s+<([0-9a-fA-F]+)>\s+(?:\[([^\]]*)\]|<([0-9a-fA-F]+)>)",
            blk.group(1),
            flags=re.DOTALL,
        ):
            s0_hex, s1_hex = m.group(1), m.group(2)
            w_s = max(4, len(s0_hex))
            s0, s1 = int(s0_hex, 16), int(s1_hex, 16)
            if s1 < s0 or (s1 - s0) > 4096:
                continue
            arr_body = m.group(3)
            d0_hex = m.group(4)
            if arr_body is not None:
                arr_dests = re.findall(r"<([0-9a-fA-F]+)>", arr_body)
                for idx in range(min(len(arr_dests), s1 - s0 + 1)):
                    entries.append((f"{s0 + idx:0{w_s}x}", arr_dests[idx].lower()))
            elif d0_hex:
                d_low = d0_hex.lower()
                if len(d_low) <= 4:
                    d0 = int(d_low, 16)
                    w_d = max(4, len(d_low))
                    for idx in range(s1 - s0 + 1):
                        val = d0 + idx
                        if val <= 0xFFFF:
                            entries.append((f"{s0 + idx:0{w_s}x}", f"{val:0{w_d}x}"))
                elif len(d_low) % 2 == 0:
                    pfx = d_low[:-4]
                    d_tail = int(d_low[-4:], 16)
                    for idx in range(s1 - s0 + 1):
                        val = d_tail + idx
                        if val <= 0xFFFF:
                            entries.append((f"{s0 + idx:0{w_s}x}", f"{pfx}{val:04x}"))
    return entries


def _decode_tounicode_hex(dst_hex: str) -> str:
    """Decode destination hex glyph code into Unicode text safely."""
    if not dst_hex or not re.fullmatch(r"[0-9a-fA-F]+", dst_hex):
        return ""
    if len(dst_hex) <= 4:
        try:
            cp = int(dst_hex, 16)
            return "\ufffd" if 0xD800 <= cp <= 0xDFFF else chr(cp)
        except ValueError:
            return ""
    if len(dst_hex) % 2 == 0:
        try:
            return bytes.fromhex(dst_hex).decode("utf-16-be", errors="replace")
        except ValueError:
            return ""
    return ""


def _parse_tounicode_cid_map(raw_bytes: bytes) -> Dict[int, str]:
    """Build `{cid_int: decoded_unicode}` mapping from a ToUnicode CMap stream."""
    cid_map: Dict[int, str] = {}
    for src_hex, dst_hex in _iter_tounicode_entries(raw_bytes):
        try:
            cid = int(src_hex, 16)
        except ValueError:
            continue
        ch = _decode_tounicode_hex(dst_hex)
        if ch:
            cid_map[cid] = ch
    return cid_map


def _inspect_tounicode_stream(raw_bytes: bytes, forbid_hex: Set[str]) -> Dict[str, Any]:
    """Parse bfchar & bfrange entries using shared CMap extraction and flag forbidden destinations."""
    bad_mappings: List[Tuple[str, str]] = []
    mapped_dests: Set[int] = set()
    mapped_sources: Set[str] = set()
    for src, dst in _iter_tounicode_entries(raw_bytes):
        mapped_sources.add(src)
        if len(dst) <= 4:
            mapped_dests.add(int(dst, 16))
        if dst in forbid_hex:
            bad_mappings.append((src, dst))
    return {"bad_mappings": bad_mappings, "mapped_dests": mapped_dests, "mapped_sources": mapped_sources}


def _repair_tounicode_stream(raw_bytes: bytes, forbid_hex: Optional[Set[str]] = None) -> Tuple[bytes, int]:
    """Safely normalize destination-column Windows Arial ToUnicode artifacts in bfchar and bfrange."""
    text = raw_bytes.decode("latin-1", errors="ignore")
    eff_forbid = {h.lower() for h in (forbid_hex or {"00a0", "00ad", "037e"})}
    info = _inspect_tounicode_stream(raw_bytes, eff_forbid)
    if not info["bad_mappings"]:
        return raw_bytes, 0

    all_dest_map = {
        "00a0": "0020",
        "00ad": "002d",
        "037e": "003b",
    }
    dest_map = {k: v for k, v in all_dest_map.items() if k in eff_forbid}
    if not dest_map:
        return raw_bytes, 0
    fixes = 0

    def should_fix(dst_hex: str) -> Optional[str]:
        target_hex = dest_map.get(dst_hex.lower())
        if not target_hex:
            return None
        # Preserve intentional NBSP only if standard ASCII 0020 is already mapped elsewhere
        if dst_hex.lower() == "00a0" and 0x0020 in info["mapped_dests"]:
            return None
        return target_hex

    def repl_bfchar(match: re.Match[str]) -> str:
        nonlocal fixes
        head, body, tail = match.group(1), match.group(2), match.group(3)

        def sub_pair(pm: re.Match[str]) -> str:
            nonlocal fixes
            src, dst = pm.group(1), pm.group(2).lower()
            target_hex = should_fix(dst)
            if target_hex:
                fixes += 1
                return f"<{src}> <{target_hex}>"
            return pm.group(0)

        new_body = re.sub(r"<([0-9a-fA-F]+)>[ \t]+<([0-9a-fA-F]+)>", sub_pair, body)
        return f"{head}{new_body}{tail}"

    def repl_bfrange(match: re.Match[str]) -> str:
        nonlocal fixes
        head, body, tail = match.group(1), match.group(2), match.group(3)

        # Form A: `<s0> <s1> <d0>` (split cleanly if any sub-entry needs repair)
        def sub_range(rm: re.Match[str]) -> str:
            nonlocal fixes
            s0_hex, s1_hex, d0_hex = rm.group(1), rm.group(2), rm.group(3)
            w_s = len(s0_hex)
            w_d = len(d0_hex)
            s0, s1, d0 = int(s0_hex, 16), int(s1_hex, 16), int(d0_hex, 16)
            if s1 < s0 or (s1 - s0) > 4096:
                return rm.group(0)
            out_lines: List[str] = []
            run_start: Optional[int] = None
            changed_here = False
            for idx in range(s1 - s0 + 1):
                cur_s = s0 + idx
                cur_d = d0 + idx
                cur_dh = f"{cur_d:0{w_d}x}".lower()
                tgt = should_fix(cur_dh)
                if tgt:
                    if run_start is not None:
                        rs_d = d0 + (run_start - s0)
                        out_lines.append(f"<{run_start:0{w_s}x}> <{cur_s - 1:0{w_s}x}> <{rs_d:0{w_d}x}>")
                        run_start = None
                    out_lines.append(f"<{cur_s:0{w_s}x}> <{cur_s:0{w_s}x}> <{tgt}>")
                    fixes += 1
                    changed_here = True
                else:
                    if run_start is None:
                        run_start = cur_s
            if not changed_here:
                return rm.group(0)
            if run_start is not None:
                rs_d = d0 + (run_start - s0)
                out_lines.append(f"<{run_start:0{w_s}x}> <{s1:0{w_s}x}> <{rs_d:0{w_d}x}>")
            return "\n".join(out_lines)

        new_body = re.sub(r"<([0-9a-fA-F]+)>[ \t]+<([0-9a-fA-F]+)>[ \t]+<([0-9a-fA-F]+)>", sub_range, body)

        # Form B: `<s0> <s1> [ <d0> <d1> ... ]`
        def sub_arr(am: re.Match[str]) -> str:
            nonlocal fixes
            prefix, arr_body, suffix = am.group(1), am.group(2), am.group(3)

            def sub_elem(em: re.Match[str]) -> str:
                nonlocal fixes
                tgt = should_fix(em.group(1))
                if tgt:
                    fixes += 1
                    return f"<{tgt}>"
                return em.group(0)

            return f"{prefix}{re.sub(r'<([0-9a-fA-F]+)>', sub_elem, arr_body)}{suffix}"

        new_body = re.sub(
            r"(<[0-9a-fA-F]+>[ \t]+<[0-9a-fA-F]+>[ \t]*\[)([^\]]*)(\])",
            sub_arr,
            new_body,
            flags=re.DOTALL,
        )
        return f"{head}{new_body}{tail}"

    new_text = re.sub(r"(beginbfchar)(.*?)(endbfchar)", repl_bfchar, text, flags=re.DOTALL)
    new_text = re.sub(r"(beginbfrange)(.*?)(endbfrange)", repl_bfrange, new_text, flags=re.DOTALL)
    return new_text.encode("latin-1"), fixes


def _canon_ps_key(name: str) -> str:
    """Normalize font name for loose matching without corrupting `TimesNewRoman`."""
    s = _strip_subset_tag(name).replace("#20", " ").strip().lower()
    s = re.sub(r"(?:[-_\s]+(?:regular|roman|book))$", "", s)
    s = re.sub(r"[-_\s]+", "", s)
    return s[:-2] if s.endswith("mt") else s


def _parse_cff_weight(raw_w: Any) -> Optional[int]:
    if isinstance(raw_w, (int, float)):
        return int(raw_w)
    if isinstance(raw_w, str):
        lw = raw_w.strip().lower()
        return {
            "thin": 100,
            "extralight": 200,
            "light": 300,
            "regular": 400,
            "normal": 400,
            "book": 400,
            "medium": 500,
            "semibold": 600,
            "demibold": 600,
            "bold": 700,
            "extrabold": 800,
            "black": 900,
        }.get(lw)
    return None


def _read_fontfile_metadata(fd: pikepdf.Dictionary) -> Dict[str, Any]:
    """Read PostScript name & weight safely from `/FontFile2` (TrueType) or `/FontFile3` (OpenType/CFF)."""
    meta: Dict[str, Any] = {"ps_name": None, "weight": None, "family": None, "has_cmap": False}
    for key in ("/FontFile2", "/FontFile3", "/FontFile"):
        stream = fd.get(key)
        if not isinstance(stream, pikepdf.Stream):
            continue
        raw = bytes(stream.read_bytes())
        sub = str(stream.get("/Subtype", ""))
        if key == "/FontFile2" or (key == "/FontFile3" and sub == "/OpenType"):
            try:
                tt = TTFont(io.BytesIO(raw))
                meta["has_cmap"] = "cmap" in tt
                if "name" in tt and tt["name"].getDebugName(6):
                    meta["ps_name"] = _strip_subset_tag(str(tt["name"].getDebugName(6)))
                    meta["family"] = tt["name"].getDebugName(1)
                if "OS/2" in tt:
                    meta["weight"] = int(tt["OS/2"].usWeightClass)
                tt.close()
            except Exception:
                pass
            break
        if key == "/FontFile3" and sub in ("/Type1C", "/CIDFontType0C"):
            try:
                from fontTools.cffLib import CFFFontSet

                cff = CFFFontSet()
                cff.decompile(io.BytesIO(raw), otFont=None)
                if cff.fontNames:
                    fname = str(cff.fontNames[0])
                    meta["ps_name"] = _strip_subset_tag(fname)
                    td = cff[fname]
                    if hasattr(td, "FamilyName") and td.FamilyName:
                        meta["family"] = str(td.FamilyName)
                    if hasattr(td, "Weight"):
                        meta["weight"] = _parse_cff_weight(td.Weight)
            except Exception:
                pass
            break
    return meta


def _parse_cid_w_array(w_obj: Any, max_cid: int) -> Dict[int, float]:
    """Parse PDF CIDFont `/W` width entries (`[c [w...]]` and `[c0 c1 w]`) safely."""
    widths: Dict[int, float] = {}
    if not isinstance(w_obj, pikepdf.Array):
        return widths
    items = list(w_obj)
    i = 0
    while i < len(items):
        try:
            c0 = int(items[i])
        except (TypeError, ValueError):
            break
        if i + 1 >= len(items):
            break
        nxt = items[i + 1]
        if isinstance(nxt, pikepdf.Array):
            for offset, val in enumerate(nxt):
                try:
                    widths[c0 + offset] = float(val)
                except (TypeError, ValueError):
                    pass
            i += 2
        else:
            if i + 2 >= len(items):
                break
            try:
                c1 = int(nxt)
                val = float(items[i + 2])
            except (TypeError, ValueError):
                break
            lo = max(0, c0)
            hi = min(c1, max_cid)
            for cid in range(lo, hi + 1):
                widths[cid] = val
            i += 3
    return widths


def _audit_type0_widths(
    fobj: pikepdf.Dictionary,
    desc_font: Optional[pikepdf.Object],
    fcfg: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Audit Type0 `/CIDFontType2` `/W` widths against embedded `/FontFile2` `hmtx`."""
    if str(fobj.get("/Subtype", "")) != "/Type0":
        return None
    if not isinstance(desc_font, pikepdf.Dictionary) or str(desc_font.get("/Subtype", "")) != "/CIDFontType2":
        return None
    fd = desc_font.get("/FontDescriptor")
    ff2 = fd.get("/FontFile2") if isinstance(fd, pikepdf.Dictionary) else None
    if not isinstance(ff2, pikepdf.Stream):
        return None

    wa_cfg = fcfg.get("type0_width_audit", {})
    max_mismatch_ratio = float(wa_cfg.get("max_mismatch_ratio", 0.20))
    width_tol = float(wa_cfg.get("width_tolerance_thousandths", 0.25))
    min_checked = int(wa_cfg.get("min_checked_glyphs", 4))
    warn_missing_min = int(wa_cfg.get("warn_missing_cidtogid_min_glyphs", 20))

    tt: Optional[TTFont] = None
    try:
        tt = TTFont(io.BytesIO(bytes(ff2.read_bytes())))
        if "head" not in tt or "hmtx" not in tt:
            return None
        upem = float(tt["head"].unitsPerEm)
        if upem <= 0.0:
            return None
        hmtx = tt["hmtx"].metrics
        glyph_order = tt.getGlyphOrder()
    except Exception:
        return None
    finally:
        if tt is not None:
            try:
                tt.close()
            except Exception:
                pass

    cid2gid_obj = desc_font.get("/CIDToGIDMap")
    has_cid2gid = cid2gid_obj is not None
    cid2gid: Optional[Tuple[int, ...]] = None
    if isinstance(cid2gid_obj, pikepdf.Stream):
        raw_map = bytes(cid2gid_obj.read_bytes())
        n_entries = len(raw_map) // 2
        cid2gid = struct.unpack(f">{n_entries}H", raw_map[: n_entries * 2])

    max_cid = (len(cid2gid) - 1) if cid2gid is not None else (len(glyph_order) - 1)
    w_map = _parse_cid_w_array(desc_font.get("/W"), max_cid)

    checked = 0
    mismatches = 0
    for cid, w_pdf in w_map.items():
        if cid2gid is not None:
            if cid < 0 or cid >= len(cid2gid):
                continue
            gid = cid2gid[cid]
        else:
            gid = cid
        if gid < 0 or gid >= len(glyph_order):
            continue
        metric = hmtx.get(glyph_order[gid])
        if metric is None:
            continue
        adv, _ = metric
        w_true = float(adv) * 1000.0 / upem
        checked += 1
        if abs(w_pdf - w_true) > width_tol:
            mismatches += 1

    ratio = round(mismatches / checked, 4) if checked > 0 else 0.0
    missing_err = (not has_cid2gid) and (checked > warn_missing_min or mismatches > 0)
    missing_warn = (not has_cid2gid) and (not missing_err)
    return {
        "checked_glyphs": checked,
        "mismatched_glyphs": mismatches,
        "mismatch_ratio": ratio,
        "has_cidtogidmap": has_cid2gid,
        "width_mismatch_error": (checked >= min_checked and ratio > max_mismatch_ratio),
        "missing_cidtogid_error": missing_err,
        "missing_cidtogid_warning": missing_warn,
        "small_subset_mismatch_warning": (checked < min_checked and mismatches >= 3),
        "all_cid_equal_gid": (not has_cid2gid and checked > 0 and mismatches == 0),
    }


def _collect_preserved_context(
    page: pikepdf.Page,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
) -> Dict[str, Any]:
    """Identify preserved XObject names, regions in PDF space, and protected Form/Font objgens."""
    p_names = _normalize_xobject_names(preserve_xobjects)
    p_rects = [_topdown_to_pdf_rect(page.obj, r) for r in (preserve_regions_td or ())]
    preserved_objgens: Set[Tuple[int, int]] = set()
    non_preserved_objgens: Set[Tuple[int, int]] = set()
    preserved_font_objgens: Set[Tuple[int, int]] = set()
    non_preserved_font_objgens: Set[Tuple[int, int]] = set()
    fmeta_cache: Dict[Tuple[int, int], Dict[str, Any]] = {}

    def mark_fonts(owner: pikepdf.Object) -> None:
        fdict = _res_subdict(owner, "/Font")
        if fdict:
            for fo in fdict.values():
                if isinstance(fo, pikepdf.Dictionary) and fo.objgen != (0, 0):
                    preserved_font_objgens.add(fo.objgen)

    def get_fmeta(fo: pikepdf.Dictionary) -> Dict[str, Any]:
        og = fo.objgen
        if og != (0, 0) and og in fmeta_cache:
            return fmeta_cache[og]
        fm = _parse_font_style_info(fo, ())
        if og != (0, 0):
            fmeta_cache[og] = fm
        return fm

    def walk(
        owner: pikepdf.Object,
        ctm: Tuple[float, float, float, float, float, float],
        in_preserved: bool,
        visited: Set[Tuple[int, int]],
        depth: int,
        init_tf_name: Optional[str] = None,
        init_tl: float = 0.0,
        parent_fdict: Optional[pikepdf.Dictionary] = None,
    ) -> None:
        if depth > 8:
            return
        if in_preserved:
            mark_fonts(owner)
        try:
            insts = pikepdf.parse_content_stream(owner)
        except Exception:
            return
        xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
        fdict = _res_subdict(owner, "/Font") or parent_fdict or pikepdf.Dictionary()
        stack: List[Dict[str, Any]] = [{
            "ctm": ctm,
            "tf_name": init_tf_name,
            "tf_size": 10.0,
            "tl": init_tl,
            "th": 1.0,
        }]
        in_bt = False
        bt_tm = _MAT_ID
        bt_tlm = _MAT_ID
        for it in insts:
            if isinstance(it, pikepdf.ContentStreamInlineImage):
                continue
            top = stack[-1]
            op = str(it.operator)
            args = it.operands
            if op == "q":
                stack.append(dict(top))
            elif op == "Q" and len(stack) > 1:
                stack.pop()
            elif op == "cm" and len(args) == 6:
                top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
            elif op == "Tf" and len(args) >= 2:
                top["tf_name"] = str(args[0])
                top["tf_size"] = float(args[1])
            elif op == "TL" and args:
                top["tl"] = float(args[0])
            elif op == "Tz" and args:
                top["th"] = float(args[0]) / 100.0
            elif op == "BT":
                in_bt = True
                bt_tm = bt_tlm = _MAT_ID
            elif op == "ET":
                in_bt = False
            elif in_bt and op == "Tm" and len(args) == 6:
                bt_tm = bt_tlm = tuple(float(v) for v in args)  # type: ignore[assignment]
            elif in_bt and op in ("Td", "TD") and len(args) == 2:
                if op == "TD":
                    top["tl"] = -float(args[1])
                bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, float(args[0]), float(args[1])), bt_tlm)
            elif in_bt and op == "T*":
                bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -top["tl"]), bt_tlm)
            elif in_bt and op in _TEXT_SHOW_OPS:
                if op in ("'", '"'):
                    bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -top["tl"]), bt_tlm)
                fn = top["tf_name"]
                fo = fdict.get(pikepdf.Name(fn if fn.startswith("/") else f"/{fn}")) if fn else None
                if isinstance(fo, pikepdf.Dictionary):
                    if fo.objgen != (0, 0):
                        orig = _apply_mat(_mat_mul(bt_tm, top["ctm"]), 0.0, 0.0)
                        txt_pres = in_preserved or _rect_preserved((orig[0], orig[1], orig[0], orig[1]), p_rects)
                        (preserved_font_objgens if txt_pres else non_preserved_font_objgens).add(fo.objgen)
                    adv_pt = _compute_show_op_adv_em(op, args, get_fmeta(fo)) * abs(float(top["tf_size"])) * float(top["th"])
                    if abs(adv_pt) > 1e-6:
                        bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, adv_pt, 0.0), bt_tm)
            elif op == "Do" and len(args) >= 1:
                nm = str(args[0])
                xo = xos.get(args[0])
                if not isinstance(xo, pikepdf.Stream) or str(xo.get("/Subtype")) != "/Form":
                    continue
                fm = _get_matrix(xo, "/Matrix")
                fctm = _mat_mul(fm, top["ctm"])
                fb = _get_box(xo, "/BBox")
                pbb = _bbox_pts([
                    _apply_mat(fctm, cx, cy)
                    for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))
                ])
                is_pres = in_preserved or (nm in p_names) or _rect_preserved(pbb, p_rects, min_overlap_ratio=0.80)
                og = xo.objgen
                if og != (0, 0):
                    (preserved_objgens if is_pres else non_preserved_objgens).add(og)
                    if og in visited:
                        continue
                    visited.add(og)
                walk(xo, fctm, is_pres, visited, depth + 1, top["tf_name"], top["tl"], fdict)
                if og != (0, 0):
                    visited.discard(og)

    if p_names or p_rects:
        walk(page.obj, _MAT_ID, False, set(), 0)
    return {
        "preserve_names": p_names,
        "preserve_rects_pdf": p_rects,
        "preserved_only_objgens": preserved_objgens - non_preserved_objgens,
        "preserved_any_objgens": preserved_objgens,
        "preserved_font_objgens": preserved_font_objgens,
        "preserved_only_font_objgens": preserved_font_objgens - non_preserved_font_objgens,
    }


def _clone_font_dict_in_pdf(pdf: pikepdf.Pdf, fobj: pikepdf.Dictionary) -> pikepdf.Dictionary:
    """Create an independent indirect clone of a PDF font dictionary (and descendant/ToUnicode) inside `pdf`."""
    cloned = pikepdf.Dictionary(fobj)
    if "/FontDescriptor" in fobj and isinstance(fobj["/FontDescriptor"], pikepdf.Dictionary):
        cloned["/FontDescriptor"] = pdf.make_indirect(pikepdf.Dictionary(fobj["/FontDescriptor"]))
    if "/DescendantFonts" in fobj and isinstance(fobj["/DescendantFonts"], pikepdf.Array):
        new_descs = []
        for df in fobj["/DescendantFonts"]:
            if isinstance(df, pikepdf.Dictionary):
                cdf = pikepdf.Dictionary(df)
                if "/FontDescriptor" in df and isinstance(df["/FontDescriptor"], pikepdf.Dictionary):
                    cdf["/FontDescriptor"] = pdf.make_indirect(pikepdf.Dictionary(df["/FontDescriptor"]))
                new_descs.append(pdf.make_indirect(cdf))
            else:
                new_descs.append(df)
        cloned["/DescendantFonts"] = pikepdf.Array(new_descs)
    if "/ToUnicode" in fobj and isinstance(fobj["/ToUnicode"], pikepdf.Stream):
        tu = fobj["/ToUnicode"]
        cloned["/ToUnicode"] = pdf.make_stream(bytes(tu.read_bytes()))
    return pdf.make_indirect(cloned)


def _clone_owner_font_dict_unshared(owner: pikepdf.Object) -> Optional[pikepdf.Dictionary]:
    """Ensure owner `/Resources` and `/Resources /Font` are unshared direct copies before mutation."""
    res = owner.get("/Resources")
    if not isinstance(res, pikepdf.Dictionary):
        return None
    fdict = res.get("/Font")
    if not isinstance(fdict, pikepdf.Dictionary):
        return None
    if res.objgen != (0, 0):
        res = pikepdf.Dictionary(res)
        owner["/Resources"] = res
    if fdict.objgen != (0, 0):
        fdict = pikepdf.Dictionary(fdict)
        res["/Font"] = fdict
    return fdict


def _detach_shared_font_on_owner_for_edit(
    pdf: pikepdf.Pdf,
    page: pikepdf.Page,
    owner: pikepdf.Object,
    is_page: bool,
    old_fname: Any,
    fobj: pikepdf.Dictionary,
    base_ctms: Sequence[Tuple[float, float, float, float, float, float]],
    preserve_rects_pdf: Sequence[Tuple[float, float, float, float]],
    shared_clone_map: Dict[Tuple[int, int], pikepdf.Dictionary],
) -> Tuple[bool, pikepdf.Dictionary]:
    """Rebind non-preserved text runs using `old_fname` to an isolated indirect font clone."""
    og = fobj.objgen
    fdict = _res_subdict(owner, "/Font")
    if not fdict:
        return False, fobj
    try:
        insts = pikepdf.parse_content_stream(owner)
    except Exception:
        return False, fobj

    old_fn_str = str(old_fname)
    fm = _parse_font_style_info(fobj, ())
    clone_obj = shared_clone_map.get(og) if og != (0, 0) else None
    new_fn, _ = _next_unique_name(fdict, "PresFixF", 1)

    stack: List[Dict[str, Any]] = [{
        "ctm": _MAT_ID,
        "fn": None,
        "emitted_fn": None,
        "fs": 10.0,
        "tl": 0.0,
        "th": 1.0,
    }]
    in_bt = False
    bt_tm = _MAT_ID
    bt_tlm = _MAT_ID
    out: List[Any] = []
    rebound_count = 0

    for it in insts:
        if isinstance(it, pikepdf.ContentStreamInlineImage):
            out.append(it)
            continue
        top = stack[-1]
        op = str(it.operator)
        args = it.operands
        if op == "q":
            stack.append(dict(top))
            out.append(it)
        elif op == "Q":
            if len(stack) > 1:
                stack.pop()
            out.append(it)
        elif op == "cm" and len(args) == 6:
            top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
            out.append(it)
        elif op == "BT":
            in_bt = True
            bt_tm = bt_tlm = _MAT_ID
            out.append(it)
        elif op == "ET":
            in_bt = False
            out.append(it)
        elif op == "Tf" and len(args) >= 2:
            top["fn"] = str(args[0])
            top["emitted_fn"] = str(args[0])
            top["fs"] = float(args[1])
            out.append(it)
        elif op == "TL" and args:
            top["tl"] = float(args[0])
            out.append(it)
        elif op == "Tz" and args:
            top["th"] = float(args[0]) / 100.0
            out.append(it)
        elif in_bt and op == "Tm" and len(args) == 6:
            bt_tm = bt_tlm = tuple(float(v) for v in args)  # type: ignore[assignment]
            out.append(it)
        elif in_bt and op in ("Td", "TD") and len(args) == 2:
            if op == "TD":
                top["tl"] = -float(args[1])
            bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, float(args[0]), float(args[1])), bt_tlm)
            out.append(it)
        elif in_bt and op == "T*":
            bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -top["tl"]), bt_tlm)
            out.append(it)
        elif in_bt and op in _TEXT_SHOW_OPS:
            if op in ("'", '"'):
                bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -top["tl"]), bt_tlm)
            if top["fn"] == old_fn_str:
                orig_loc = _apply_mat(_mat_mul(bt_tm, top["ctm"]), 0.0, 0.0)
                is_pres_run = bool(
                    preserve_rects_pdf
                    and any(
                        _rect_preserved(
                            (*_apply_mat(bc, orig_loc[0], orig_loc[1]), *_apply_mat(bc, orig_loc[0], orig_loc[1])),
                            preserve_rects_pdf,
                        )
                        for bc in base_ctms
                    )
                )
                want_fn = old_fn_str if is_pres_run else str(new_fn)
                if top["emitted_fn"] != want_fn:
                    out.append(
                        pikepdf.ContentStreamInstruction([pikepdf.Name(want_fn), _pdf_num(top["fs"], 4)], pikepdf.Operator("Tf"))
                    )
                    top["emitted_fn"] = want_fn
                if not is_pres_run:
                    rebound_count += 1
            out.append(it)
            adv_pt = _compute_show_op_adv_em(op, args, fm) * float(top["fs"]) * float(top["th"])
            if abs(adv_pt) > 1e-6:
                bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, adv_pt, 0.0), bt_tm)
        else:
            out.append(it)

    if rebound_count == 0:
        return False, fobj
    fdict_copy = _clone_owner_font_dict_unshared(owner)
    if fdict_copy is None:
        return False, fobj
    if clone_obj is None:
        clone_obj = _clone_font_dict_in_pdf(pdf, fobj)
        if og != (0, 0):
            shared_clone_map[og] = clone_obj
    fdict_copy[new_fn] = clone_obj
    bs = pikepdf.unparse_content_stream(out)
    if is_page:
        page.obj["/Contents"] = pdf.make_stream(bs)
    else:
        owner.write(bs)
    return True, clone_obj


def inspect_and_fix_fonts(
    pdf: pikepdf.Pdf,
    cfg: Dict[str, Any],
    apply_fix: bool = False,
    *,
    apply_fix_ps: Optional[bool] = None,
    apply_fix_tu: Optional[bool] = None,
    page_idx: Optional[int] = None,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
) -> Dict[str, Any]:
    """Audit reachable fonts across selected or all pages; optionally fix PostScript names & ToUnicode."""
    fix_ps = apply_fix if apply_fix_ps is None else bool(apply_fix_ps)
    fix_tu = apply_fix if apply_fix_tu is None else bool(apply_fix_tu)
    fcfg = cfg["fonts"]
    ps_table: Dict[str, Sequence[Any]] = fcfg.get("postscript_normalization", {})
    allowed_txt = tuple(fcfg.get("allowed_text_prefixes", ()))
    allowed_formula = tuple(fcfg.get("allowed_formula_prefixes", ()))
    forbidden_fb = tuple(fcfg.get("forbidden_fallback_prefixes", ()))
    forbid_hex = {h.lower() for h in fcfg.get("forbid_tounicode_dest_hex", ())}

    page_indices = [page_idx] if page_idx is not None else list(range(len(pdf.pages)))
    multi_page = len(pdf.pages) > 1
    seen_fonts: Set[Tuple[int, int]] = set()
    shared_clone_map: Dict[Tuple[int, int], pikepdf.Dictionary] = {}
    doc_pres_fonts: Set[Tuple[int, int]] = set()
    if (fix_ps or fix_tu) and (preserve_xobjects or preserve_regions_td):
        for pg in pdf.pages:
            doc_pres_fonts.update(_collect_preserved_context(pg, preserve_xobjects, preserve_regions_td)["preserved_font_objgens"])
    font_reports: List[Dict[str, Any]] = []
    ps_fixed = 0
    tu_fixed = 0

    for p_idx in page_indices:
        page = pdf.pages[p_idx]
        pctx = _collect_preserved_context(page, preserve_xobjects, preserve_regions_td)
        pres_only = pctx["preserved_only_objgens"]
        pres_any = pctx["preserved_any_objgens"]
        pres_fonts = pctx["preserved_font_objgens"] | doc_pres_fonts
        pres_only_fonts = pctx["preserved_only_font_objgens"]
        pres_rects = pctx["preserve_rects_pdf"]
        placed_ctms = _iter_placed_form_ctms(page) if pres_rects else {}
        owners = _iter_reachable_owners(page)
        for owner_label, owner in owners:
            is_page = owner_label == "Page"
            if not is_page and owner.objgen in pres_only:
                continue
            full_owner_lbl = f"P{p_idx + 1}:{owner_label}" if multi_page else owner_label
            fdict = _res_subdict(owner, "/Font")
            if not fdict:
                continue
            owner_base_ctms = [_MAT_ID] if is_page else (placed_ctms.get(owner.objgen) or [_get_matrix(owner, "/Matrix")])
            for fname, fobj in list(fdict.items()):
                if not isinstance(fobj, pikepdf.Dictionary):
                    continue
                og = fobj.objgen
                if (fix_ps or fix_tu) and og in shared_clone_map and (is_page or owner.objgen not in pres_any):
                    _detach_shared_font_on_owner_for_edit(
                        pdf, page, owner, is_page, fname, fobj, owner_base_ctms, pres_rects, shared_clone_map
                    )
                    continue
                if og != (0, 0) and og in seen_fonts:
                    continue

                raw_bf = str(fobj.get("/BaseFont", ""))
                tag, clean_bf = _split_subset_tag(raw_bf)
                norm_bf = clean_bf.replace("#20", " ")

                desc_arr = fobj.get("/DescendantFonts")
                desc_font = desc_arr[0] if isinstance(desc_arr, pikepdf.Array) and len(desc_arr) > 0 else None
                fd = desc_font.get("/FontDescriptor") if isinstance(desc_font, pikepdf.Dictionary) else fobj.get("/FontDescriptor")
                ff_meta = _read_fontfile_metadata(fd) if isinstance(fd, pikepdf.Dictionary) else {}

                target_ps: Optional[str] = None
                target_weight: Optional[int] = None
                target_family: Optional[str] = None
                if norm_bf in ps_table:
                    target_ps = _strip_subset_tag(str(ps_table[norm_bf][0]))
                    target_weight, target_family = int(ps_table[norm_bf][1]), str(ps_table[norm_bf][2])
                elif ff_meta.get("ps_name") and (" " in norm_bf or norm_bf != ff_meta["ps_name"]):
                    if _canon_ps_key(norm_bf) == _canon_ps_key(str(ff_meta["ps_name"])):
                        target_ps = _strip_subset_tag(str(ff_meta["ps_name"]))
                        target_weight = ff_meta.get("weight")
                        target_family = ff_meta.get("family")

                tu_obj = fobj.get("/ToUnicode")
                tu_bad_pre = (
                    _inspect_tounicode_stream(bytes(tu_obj.read_bytes()), forbid_hex)["bad_mappings"]
                    if (fix_tu and isinstance(tu_obj, pikepdf.Stream))
                    else []
                )
                is_pres_only_font = og in pres_only_fonts
                wants_mut = bool((fix_ps and target_ps) or (fix_tu and tu_bad_pre))
                can_mut = wants_mut and not is_pres_only_font and (is_page or owner.objgen not in pres_any)
                rebound = False
                if can_mut and og in pres_fonts:
                    rebound, clone_f = _detach_shared_font_on_owner_for_edit(
                        pdf, page, owner, is_page, fname, fobj, owner_base_ctms, pres_rects, shared_clone_map
                    )
                    if not rebound:
                        can_mut = False
                    else:
                        fobj = clone_f
                        desc_arr = fobj.get("/DescendantFonts")
                        desc_font = desc_arr[0] if isinstance(desc_arr, pikepdf.Array) and len(desc_arr) > 0 else None
                        fd = desc_font.get("/FontDescriptor") if isinstance(desc_font, pikepdf.Dictionary) else fobj.get("/FontDescriptor")
                        tu_obj = fobj.get("/ToUnicode")

                if og != (0, 0) and not (wants_mut and not can_mut and og in pres_fonts):
                    seen_fonts.add(og)

                if can_mut and fix_ps and target_ps:
                    new_pdf_name = pikepdf.Name(f"/{tag}{target_ps}")
                    fobj["/BaseFont"] = new_pdf_name
                    if isinstance(desc_font, pikepdf.Dictionary):
                        desc_font["/BaseFont"] = new_pdf_name
                    if isinstance(fd, pikepdf.Dictionary):
                        fd["/FontName"] = new_pdf_name
                        if target_family and "/FontFamily" not in fd:
                            fd["/FontFamily"] = pikepdf.String(target_family)
                        if target_weight and "/FontWeight" not in fd:
                            fd["/FontWeight"] = int(target_weight)
                    clean_bf = target_ps
                    norm_bf = target_ps
                    ps_fixed += 1

                tu_bad: List[Tuple[str, str]] = []
                if isinstance(tu_obj, pikepdf.Stream):
                    if can_mut and fix_tu and tu_bad_pre:
                        repaired_bytes, n_fix = _repair_tounicode_stream(bytes(tu_obj.read_bytes()), forbid_hex=forbid_hex)
                        if n_fix:
                            tu_obj.write(repaired_bytes)
                            tu_fixed += n_fix
                    tu_info = _inspect_tounicode_stream(bytes(tu_obj.read_bytes()), forbid_hex)
                    tu_bad = tu_info["bad_mappings"]

                # Evaluate whitelist / fallback classification
                check_name = _strip_subset_tag(str(fobj.get("/BaseFont", ""))).replace("#20", " ")
                if any(check_name.startswith(p) for p in forbidden_fb):
                    cat = "forbidden_fallback"
                elif any(check_name.startswith(p) for p in allowed_txt):
                    cat = "text_whitelisted"
                elif any(check_name.startswith(p) for p in allowed_formula):
                    cat = "formula_whitelisted"
                else:
                    cat = "unrecognized"

                font_reports.append({
                    "page": p_idx + 1,
                    "owner": full_owner_lbl,
                    "resource": str(fname),
                    "basefont": str(fobj.get("/BaseFont", "")),
                    "subtype": str(fobj.get("/Subtype", "")),
                    "encoding": str(fobj.get("/Encoding", "")),
                    "fontfile_ps_name": ff_meta.get("ps_name"),
                    "has_fontfamily": bool(isinstance(fd, pikepdf.Dictionary) and "/FontFamily" in fd),
                    "needs_ps_normalization": bool(target_ps and target_ps != check_name),
                    "tounicode_bad_mappings": tu_bad,
                    "type0_width_audit": _audit_type0_widths(fobj, desc_font, fcfg),
                    "category": cat,
                })

    return {
        "fonts": font_reports,
        "ps_fixed": ps_fixed,
        "tounicode_fixed": tu_fixed,
    }


# ---------------------------------------------------------------------------
# AST Graphics-State Inspector (Colors, Strokes, Blend, Raster DPI, White Boxes)
# ---------------------------------------------------------------------------
def _count_outlined_glyph_clusters(candidates: Sequence[Dict[str, Any]]) -> int:
    """Count suspected outlined text paths using O(N log N) co-baseline sequence filtering.

    Simple closed single-subpath curve circles (`m_count==1, l_count==0`) are excluded upstream.
    For remaining candidates (`l` or multi-subpath contours), rare topologies (`<= 20` repeats) count
    directly, while high-repeat shapes (`> 20`, e.g. marker grids vs repeated tick digits) count only
    when forming a tight co-baseline sequence (`>= 3` close glyphs with `>= 2` distinct topologies).
    """
    if not candidates:
        return 0
    freq: Dict[Any, int] = {}
    for c in candidates:
        freq[c["sig"]] = freq.get(c["sig"], 0) + 1

    if all(v <= 20 for v in freq.values()):
        return len(candidates)

    confirmed: Set[int] = set()
    n = len(candidates)

    for horiz in (True, False):
        order = sorted(range(n), key=lambda idx: candidates[idx]["cy" if horiz else "cx"])
        band: List[int] = []

        def process_band(idxs: List[int]) -> None:
            if len(idxs) < 3:
                return
            idxs.sort(key=lambda idx: candidates[idx]["bbox"][0 if horiz else 1])
            run: List[int] = [idxs[0]]

            def flush_run() -> None:
                if len(run) >= 3 and len({candidates[k]["sig"] for k in run}) >= 2:
                    confirmed.update(run)

            for k in idxs[1:]:
                prev = candidates[run[-1]]
                cur = candidates[k]
                p0_cur = cur["bbox"][0 if horiz else 1]
                p1_prev = prev["bbox"][2 if horiz else 3]
                par_dim = max(prev["w" if horiz else "h"], cur["w" if horiz else "h"])
                ortho_prev = prev["h" if horiz else "w"]
                ortho_cur = cur["h" if horiz else "w"]
                gap = p0_cur - p1_prev
                ratio = ortho_prev / max(1e-3, ortho_cur)
                if -0.35 * par_dim <= gap <= 1.8 * par_dim and 0.65 <= ratio <= 1.54:
                    run.append(k)
                else:
                    flush_run()
                    run = [k]
            flush_run()

        band_anchor = 0.0
        band_ortho = 1.0
        for idx in order:
            c = candidates[idx]
            pos = c["cy" if horiz else "cx"]
            ortho = c["h" if horiz else "w"]
            if not band:
                band = [idx]
                band_anchor = pos
                band_ortho = ortho
            elif abs(pos - band_anchor) <= 0.35 * max(band_ortho, ortho):
                band.append(idx)
            else:
                process_band(band)
                band = [idx]
                band_anchor = pos
                band_ortho = ortho
        process_band(band)

    return sum(1 for idx, c in enumerate(candidates) if freq[c["sig"]] <= 20 or idx in confirmed)


def _subpath_is_zero_area(
    ops: List[Tuple[str, List[float]]],
    ctm: Tuple[float, float, float, float, float, float] = _MAT_ID,
) -> bool:
    """Return True if a single PDF subpath is geometrically zero-area in page user space."""
    if not ops or any(op in ("c", "v", "y") for op, _ in ops):
        return False
    pts: List[Tuple[float, float]] = []
    for op, args in ops:
        if any(not math.isfinite(v) for v in args):
            return False
        if op in ("m", "l") and len(args) >= 2:
            pts.append(_apply_mat(ctm, float(args[0]), float(args[1])))
        elif op == "re" and len(args) == 4:
            x, y, w, h = args
            p0 = _apply_mat(ctm, x, y)
            pw = _apply_mat(ctm, x + w, y)
            ph = _apply_mat(ctm, x, y + h)
            pwh = _apply_mat(ctm, x + w, y + h)
            edge_w = math.hypot(pw[0] - p0[0], pw[1] - p0[1])
            edge_h = math.hypot(ph[0] - p0[0], ph[1] - p0[1])
            cross = abs((pw[0] - p0[0]) * (ph[1] - p0[1]) - (pw[1] - p0[1]) * (ph[0] - p0[0]))
            rect_thickness = cross / max(1e-9, max(edge_w, edge_h))
            if not (edge_w < 1e-4 or edge_h < 1e-4 or rect_thickness < 1e-3):
                return False
            pts.extend([p0, pw, pwh, ph])
    if len(ops) == 1 and ops[0][0] == "re":
        return True
    if len(pts) < 2:
        return True
    # Two-pass O(N) scan: exact diameter endpoints for collinear sets, >= diameter height for non-collinear
    p0x, p0y = pts[0]
    p1 = max(pts, key=lambda pt: (pt[0] - p0x) ** 2 + (pt[1] - p0y) ** 2)
    p1x, p1y = p1
    p2 = max(pts, key=lambda pt: (pt[0] - p1x) ** 2 + (pt[1] - p1y) ** 2)
    max_d2 = (p2[0] - p1x) ** 2 + (p2[1] - p1y) ** 2
    if max_d2 < 1e-8:
        return True
    seg_len = math.sqrt(max_d2)
    x1, y1 = p1
    x2, y2 = p2
    for px, py in pts:
        if abs((x2 - x1) * (y1 - py) - (x1 - px) * (y2 - y1)) / seg_len >= 1e-3:
            return False
    return True


def _is_collinear_zero_area(
    path_cmds: List[Tuple[str, List[float]]],
    ctm: Tuple[float, float, float, float, float, float] = _MAT_ID,
) -> bool:
    """Return True if every subpath in a PDF path instruction list is zero-area in user space."""
    if not path_cmds:
        return False
    subpaths: List[List[Tuple[str, List[float]]]] = []
    cur: List[Tuple[str, List[float]]] = []
    for op, args in path_cmds:
        if op == "m":
            if cur:
                subpaths.append(cur)
            cur = [(op, args)]
        elif op == "re":
            if cur:
                subpaths.append(cur)
                cur = []
            subpaths.append([(op, args)])
        else:
            cur.append((op, args))
    if cur:
        subpaths.append(cur)
    return bool(subpaths) and all(_subpath_is_zero_area(sp, ctm=ctm) for sp in subpaths)


def _is_closed_rect_path(
    path_cmds: List[Tuple[str, List[float]]],
    ctm: Tuple[float, float, float, float, float, float],
) -> bool:
    """Return True if path constructs non-degenerate closed axis-aligned rectangle(s) (>= 0.5pt W/H)."""
    if not path_cmds or any(op in ("c", "v", "y") for op, _ in path_cmds):
        return False
    subpaths: List[List[Tuple[str, List[float]]]] = []
    cur: List[Tuple[str, List[float]]] = []
    for op, args in path_cmds:
        if op == "m":
            if cur:
                subpaths.append(cur)
            cur = [(op, args)]
        elif op == "re":
            if cur:
                subpaths.append(cur)
                cur = []
            subpaths.append([(op, args)])
        else:
            cur.append((op, args))
    if cur:
        subpaths.append(cur)
    if not subpaths:
        return False
    for sp in subpaths:
        if len(sp) == 1 and sp[0][0] == "re":
            args = sp[0][1]
            if len(args) != 4:
                return False
            x, y, w, h = args
            pts = [_apply_mat(ctm, cx, cy) for cx, cy in ((x, y), (x + w, y), (x + w, y + h), (x, y + h))]
        else:
            closed = sp[-1][0] == "h"
            raw_pts = [_apply_mat(ctm, a[0], a[1]) for sop, a in sp if sop in ("m", "l") and len(a) >= 2]
            if any(sop not in ("m", "l", "h") for sop, _ in sp):
                return False
            if len(raw_pts) == 5 and math.hypot(raw_pts[0][0] - raw_pts[-1][0], raw_pts[0][1] - raw_pts[-1][1]) < 1e-3:
                raw_pts = raw_pts[:-1]
                closed = True
            if not closed or len(raw_pts) != 4:
                return False
            pts = raw_pts
        xs = sorted(set(round(p[0], 2) for p in pts))
        ys = sorted(set(round(p[1], 2) for p in pts))
        if len(xs) != 2 or len(ys) != 2 or (xs[1] - xs[0]) < 0.5 or (ys[1] - ys[0]) < 0.5:
            return False
    return True


def _has_illustrator_pieceinfo(pdf: pikepdf.Pdf, page_idx: int) -> bool:
    """True only when Creator matches Adobe Illustrator AND genuine AIPrivateData roundtrip keys exist."""
    try:
        creator = str(pdf.docinfo.get("/Creator", "")) if pdf.docinfo else ""
    except Exception:
        creator = ""
    if "adobe illustrator" not in creator.lower():
        return False
    page_obj = pdf.pages[page_idx].obj
    for owner in (page_obj, pdf.Root):
        try:
            pi = owner.get("/PieceInfo")
            il = pi.get("/Illustrator") if isinstance(pi, pikepdf.Dictionary) else None
            priv = il.get("/Private") if isinstance(il, pikepdf.Dictionary) else None
            if isinstance(priv, pikepdf.Dictionary):
                if "/RoundtripVersion" in priv or any("AIPDFPrivateData" in str(k) for k in priv.keys()):
                    return True
        except Exception:
            continue
    return False


def _build_font_meta_map(
    owner: pikepdf.Object,
    parent_map: Optional[Dict[str, Tuple[bool, bool, bool, Dict[int, str]]]] = None,
    *,
    formula_prefixes: Sequence[str] = (),
    tu_cache: Optional[Dict[Tuple[int, int], Dict[int, str]]] = None,
) -> Dict[str, Tuple[bool, bool, bool, Dict[int, str]]]:
    """Map font resource names to `(is_two_byte_type0, is_type0_identity, is_formula, cid_cmap)`."""
    fmap: Dict[str, Tuple[bool, bool, bool, Dict[int, str]]] = dict(parent_map or {})
    fdict = _res_subdict(owner, "/Font")
    if fdict:
        for fname, fobj in fdict.items():
            if not isinstance(fobj, pikepdf.Dictionary):
                continue
            sub = str(fobj.get("/Subtype", ""))
            enc = str(fobj.get("/Encoding", ""))
            is_two_byte = sub == "/Type0"
            is_type0_id = (sub == "/Type0") and ("Identity" in enc)
            bf_name = str(fobj.get("/BaseFont", ""))
            if not bf_name and isinstance(fobj.get("/DescendantFonts"), pikepdf.Array) and fobj["/DescendantFonts"]:
                try:
                    bf_name = str(fobj["/DescendantFonts"][0].get("/BaseFont", ""))
                except Exception:
                    bf_name = ""
            is_formula = any(_strip_subset_tag(bf_name).startswith(fp) for fp in formula_prefixes)
            cid_cmap: Dict[int, str] = {}
            if is_type0_id and not is_formula:
                tu = fobj.get("/ToUnicode")
                if isinstance(tu, pikepdf.Stream):
                    og = getattr(tu, "objgen", None)
                    has_valid_og = og is not None and og != (0, 0)
                    if tu_cache is not None and has_valid_og and og in tu_cache:
                        cid_cmap = tu_cache[og]
                    else:
                        cid_cmap = _parse_tounicode_cid_map(bytes(tu.read_bytes()))
                        if tu_cache is not None and has_valid_og:
                            tu_cache[og] = cid_cmap
            fmap[str(fname)] = (is_two_byte, is_type0_id, is_formula, cid_cmap)
    return fmap


#: T26: a small square stroked rect is only exempted as a SCATTER MARKER when it
#: belongs to a family of at least this many same-size candidates AND no two
#: members of that family share a bottom edge (vertical bar baseline) or a left
#: edge (horizontal bar baseline) within `_SMALL_SQUARE_EDGE_TOL_PT`.  A genuine
#: small bar -- a singleton, a baseline-aligned row, or a grouped bar chart --
#: fails the test and stays counted.
_SMALL_SQUARE_MIN_FAMILY = 3

#: T26: two same-size small-square candidates "share an edge" when their bottom
#: edges (y0) or their left edges (x0) differ by no more than this many points.
#: A hard equality test exempted a whole three-bar row the moment one baseline
#: jittered by 0.1 pt; 0.5 pt is far below the device-space separation of two
#: distinct bars in a real panel and far above float/quantisation noise.
_SMALL_SQUARE_EDGE_TOL_PT = 0.5


def _max_run_within_tol(values: List[float], tol: float) -> int:
    """Largest number of `values` that all lie within `tol` of each other.

    Sorts and slides a `tol`-wide window, so the returned count describes a set
    whose members are PAIRWISE within `tol` (a chain 0.0 / 0.4 / 0.8 would not
    be reported as 3).  Used by the T26 small-square discriminator.
    """
    if not values:
        return 0
    ordered = sorted(float(v) for v in values)
    best = 1
    left = 0
    for right in range(len(ordered)):
        while ordered[right] - ordered[left] > tol + 1e-9:
            left += 1
        best = max(best, right - left + 1)
    return best


def _stream_ast_diagnostics(
    pdf: pikepdf.Pdf, page_idx: int = 0, cfg: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    gcfg = (cfg or {}).get("geometry_and_color", {})
    fcfg = (cfg or {}).get("fonts", {})
    tcfg = (cfg or {}).get("typography", {})
    frag_cfg = tcfg.get("text_fragmentation", {})
    tj_min_numbers = int(frag_cfg.get("tj_min_numbers", 3))
    tj_min_strings = int(frag_cfg.get("tj_min_strings", 4))
    tj_short_ratio = float(frag_cfg.get("tj_short_ratio", 0.75))
    td_min_steps = int(frag_cfg.get("td_min_steps", 3))
    td_max_dy_em = float(frag_cfg.get("td_max_dy_em", 0.1))
    td_max_dx_em = float(frag_cfg.get("td_max_dx_em", 1.5))
    warn_type0_midline = bool(frag_cfg.get("warn_type0_midline_switches", True))
    forbid_midline_type0 = bool(frag_cfg.get("forbid_midline_type0_switches", True))
    forbid_combining_mn = bool(frag_cfg.get("forbid_combining_mn_in_text_runs", True))
    forbid_type0_ascii = bool(frag_cfg.get("forbid_type0_ascii_words", False))
    type0_min_word_len = int(frag_cfg.get("type0_ascii_min_word_len", 3))
    type0_min_total_alpha = int(frag_cfg.get("type0_ascii_min_total_alpha", 4))
    formula_prefixes = tuple(fcfg.get("allowed_formula_prefixes", ()))
    has_ai_pieceinfo = _has_illustrator_pieceinfo(pdf, page_idx)
    tu_cache: Dict[Tuple[int, int], Dict[int, str]] = {}

    min_err_w = float(gcfg.get("min_line_width_error_pt", 0.25))
    has_min_warn_cfg = "min_line_width_warn_pt" in gcfg
    min_warn_w = float(gcfg.get("min_line_width_warn_pt", min_err_w))
    max_lw = float(gcfg.get("max_line_width_pt", 1.0))
    allowed_lws = [float(v) for v in gcfg.get("allowed_fixed_line_widths_pt", [0.25, 0.5, 0.75, 1.0])]
    lw_tol = float(gcfg.get("line_width_tolerance_pt", 0.02))
    sq_cfg = gcfg.get("stroke_auto_quantize", {})
    exempt_above_pt = float(sq_cfg.get("exempt_above_pt", 2.50))
    aniso_max_ratio = float(sq_cfg.get("anisotropy_max_ratio", 0.02))
    bar_stroke_target = float(gcfg.get("bar_stroke_width_pt", 0.0))

    page = pdf.pages[page_idx]
    page_mb = _get_box(page.obj, "/MediaBox")
    page_area = max(1.0, _rect_area(page_mb))

    paint_stroke_ops = 0
    paint_fill_ops = 0
    text_show_ops = 0
    empty_n_paths = 0
    glyph_candidates: List[Dict[str, Any]] = []
    tj_array_count = 0
    tj_micro_kern_count = 0
    td_char_stepping_count = 0
    type0_midline_switch_count = 0
    type0_ascii_word_runs = 0
    type0_ascii_word_samples: List[str] = []
    mn_in_multichar_runs = 0
    mn_multichar_samples: List[str] = []

    min_stroke_w: Optional[float] = None
    max_stroke_w: Optional[float] = None
    stroke_widths_under_error = 0
    stroke_widths_under_warn = 0
    stroke_widths_over_max = 0
    off_grid_lws_count = 0
    off_grid_lw_values: Set[float] = set()
    stroke_widths_exempt_over_cap = 0
    exempt_over_cap_lw_values: Set[float] = set()
    anisotropic_off_grid_lws_count = 0
    anisotropic_off_grid_lw_values: Set[float] = set()
    stroked_bar_rects = 0
    #: T26: device-space `(x0, y0, w, h)` of every stroked closed rect whose bbox
    #: is a SMALL SQUARE (the briefed shape rule).  Whether such a rect is a
    #: scatter marker or a genuine small bar is decided AFTER the walk, because
    #: the discriminator is a property of the whole family, not of one rect.
    small_square_rects: List[Tuple[float, float, float, float]] = []
    degenerate_fill_stroke_lines = 0
    degenerate_zero_area_fills = 0

    color_counts = {"Gray": 0, "RGB": 0, "CMYK": 0, "Pattern": 0, "Other": 0}
    non_normal_bm: List[str] = []
    knockout_groups: List[str] = []
    oversized_forms: List[Dict[str, Any]] = []
    fzfrm_names: List[str] = []
    image_placements: List[Dict[str, Any]] = []
    white_rects: List[Dict[str, Any]] = []
    artwork_union: Optional[Tuple[float, float, float, float]] = None
    seen_non_white = False

    def inspect_owner(
        owner: pikepdf.Object,
        owner_label: str,
        init_ctm: Tuple[float, float, float, float, float, float],
        depth: int,
        parent_font_map: Optional[Dict[str, Tuple[bool, bool, bool, Dict[int, str]]]] = None,
    ) -> None:
        nonlocal paint_stroke_ops, paint_fill_ops, text_show_ops, empty_n_paths
        nonlocal tj_array_count, tj_micro_kern_count, td_char_stepping_count, type0_midline_switch_count, type0_ascii_word_runs
        nonlocal mn_in_multichar_runs
        nonlocal min_stroke_w, max_stroke_w, stroke_widths_under_error, stroke_widths_under_warn
        nonlocal stroke_widths_over_max, off_grid_lws_count, stroke_widths_exempt_over_cap
        nonlocal anisotropic_off_grid_lws_count, stroked_bar_rects
        nonlocal degenerate_fill_stroke_lines, degenerate_zero_area_fills
        nonlocal artwork_union, seen_non_white

        try:
            insts = pikepdf.parse_content_stream(owner)
        except Exception:
            return

        xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
        gss = _res_subdict(owner, "/ExtGState") or pikepdf.Dictionary()
        font_meta_map = _build_font_meta_map(
            owner, parent_font_map, formula_prefixes=formula_prefixes, tu_cache=tu_cache
        )

        stack: List[Dict[str, Any]] = [{
            "ctm": init_ctm,
            "lw": 1.0,
            "fill_cs": "Gray",
            "fill_vals": [0.0],
            "stroke_cs": "Gray",
            "stroke_vals": [0.0],
            "ca": 1.0,
            "CA": 1.0,
            "bm": "/Normal",
            "tf_name": None,
            "tf_size": None,
            "tl": 0.0,
        }]
        pending_segs: List[Tuple[str, List[float]]] = []
        pending_clip = False
        in_bt = False
        tlm: Tuple[float, float, float, float, float, float] = _MAT_ID
        td_run = 0
        has_prev_show = False
        moved_since_show = False
        last_show_tlm: Optional[Tuple[float, float, float, float, float, float]] = None
        last_show_eff_fs: Optional[float] = None
        last_show_font: Optional[str] = None
        last_show_glyphs = 0

        def flush_td_run() -> None:
            nonlocal td_char_stepping_count, td_run
            if td_run >= td_min_steps:
                td_char_stepping_count += 1
            td_run = 0

        for item in insts:
            top = stack[-1]
            if isinstance(item, pikepdf.ContentStreamInlineImage):
                ii = item.iimage
                cbox = _bbox_pts([_apply_mat(top["ctm"], u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                artwork_union = _rect_union(artwork_union, cbox)
                seen_non_white = True
                w_px = int(ii.obj.get("/Width", ii.obj.get("/W", 0)))
                h_px = int(ii.obj.get("/Height", ii.obj.get("/H", 0)))
                placed_w = max(1e-6, math.hypot(top["ctm"][0], top["ctm"][1]))
                placed_h = max(1e-6, math.hypot(top["ctm"][2], top["ctm"][3]))
                filt = str(ii.obj.get("/Filter", ii.obj.get("/F", "")))
                image_placements.append({
                    "owner": owner_label,
                    "name": "<inline-image>",
                    "width_px": w_px,
                    "height_px": h_px,
                    "eff_dpi_x": round(w_px / (placed_w / 72.0), 1),
                    "eff_dpi_y": round(h_px / (placed_h / 72.0), 1),
                    "filter": filt,
                    "bbox": list(round(v, 2) for v in cbox) if cbox else None,
                })
                pending_segs.clear()
                pending_clip = False
                continue

            op = str(item.operator)
            args = item.operands

            if op == "q":
                stack.append({
                    "ctm": top["ctm"],
                    "lw": top["lw"],
                    "fill_cs": top["fill_cs"],
                    "fill_vals": list(top["fill_vals"]),
                    "stroke_cs": top["stroke_cs"],
                    "stroke_vals": list(top["stroke_vals"]),
                    "ca": top["ca"],
                    "CA": top["CA"],
                    "bm": top["bm"],
                    "tf_name": top["tf_name"],
                    "tf_size": top["tf_size"],
                    "tl": top["tl"],
                })
                continue
            if op == "Q":
                if len(stack) > 1:
                    stack.pop()
                pending_segs.clear()
                pending_clip = False
                continue
            if op == "BT":
                in_bt = True
                tlm = _MAT_ID
                td_run = 0
                has_prev_show = False
                moved_since_show = False
                last_show_tlm = None
                last_show_eff_fs = None
                last_show_font = None
                last_show_glyphs = 0
                continue
            if op == "ET":
                flush_td_run()
                in_bt = False
                has_prev_show = False
                continue
            if op == "Tf" and len(args) >= 2:
                new_fn = str(args[0])
                try:
                    new_fs = float(args[1])
                except (TypeError, ValueError):
                    new_fs = 0.0
                if in_bt and top["tf_size"] is not None:
                    if abs(new_fs - float(top["tf_size"])) > 1e-4 * max(1.0, abs(float(top["tf_size"]))):
                        flush_td_run()
                top["tf_name"] = new_fn
                top["tf_size"] = new_fs
                continue
            if op == "TL" and len(args) >= 1:
                try:
                    top["tl"] = float(args[0])
                except (TypeError, ValueError):
                    pass
                continue
            if in_bt and op == "Tm" and len(args) == 6:
                try:
                    new_tm = tuple(float(v) for v in args)  # type: ignore[assignment]
                    if last_show_tlm is not None and any(
                        abs(new_tm[k] - last_show_tlm[k]) > 1e-4 * max(1.0, abs(last_show_tlm[k])) for k in range(4)
                    ):
                        flush_td_run()
                    tlm = new_tm  # type: ignore[assignment]
                    moved_since_show = True
                except (TypeError, ValueError):
                    pass
                continue
            if in_bt and op in ("Td", "TD") and len(args) == 2:
                try:
                    tx, ty = float(args[0]), float(args[1])
                    if op == "TD":
                        top["tl"] = -ty
                    tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, tx, ty), tlm)
                    moved_since_show = True
                except (TypeError, ValueError):
                    pass
                continue
            if in_bt and op == "T*":
                tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -float(top["tl"])), tlm)
                moved_since_show = True
                continue
            if op == "cm" and len(args) == 6:
                top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
                continue
            if op == "w" and len(args) >= 1:
                top["lw"] = float(args[0])
                continue
            if op == "gs" and len(args) >= 1:
                gso = gss.get(args[0])
                if isinstance(gso, pikepdf.Dictionary):
                    if "/ca" in gso:
                        top["ca"] = float(gso["/ca"])
                    if "/CA" in gso:
                        top["CA"] = float(gso["/CA"])
                    if "/BM" in gso:
                        bm = str(gso["/BM"])
                        top["bm"] = bm
                        if bm != "/Normal":
                            non_normal_bm.append(f"{owner_label}:{args[0]}={bm}")
                    if "/LW" in gso:
                        top["lw"] = float(gso["/LW"])
                continue

            # Color operators
            if op in ("g", "G"):
                k = "fill" if op == "g" else "stroke"
                top[f"{k}_cs"] = "Gray"
                top[f"{k}_vals"] = [float(v) for v in args]
                color_counts["Gray"] += 1
                continue
            if op in ("rg", "RG"):
                k = "fill" if op == "rg" else "stroke"
                top[f"{k}_cs"] = "RGB"
                top[f"{k}_vals"] = [float(v) for v in args]
                color_counts["RGB"] += 1
                continue
            if op in ("k", "K"):
                k = "fill" if op == "k" else "stroke"
                top[f"{k}_cs"] = "CMYK"
                top[f"{k}_vals"] = [float(v) for v in args]
                color_counts["CMYK"] += 1
                continue
            if op in ("cs", "CS") and len(args) >= 1:
                k = "fill" if op == "cs" else "stroke"
                top[f"{k}_cs"] = _colorspace_family(owner, args[0])
                continue
            if op in ("sc", "SC", "scn", "SCN"):
                k = "fill" if op.islower() else "stroke"
                fam = top[f"{k}_cs"]
                color_counts[fam if fam in color_counts else "Other"] += 1
                top[f"{k}_vals"] = [float(v) for v in args if isinstance(v, (int, float, Decimal))]
                continue

            if op in _PATH_BUILD_OPS:
                pending_segs.append((op, [float(v) for v in args]))
                continue
            if op in ("W", "W*"):
                pending_clip = True
                continue

            if op == "n":
                if not pending_clip and pending_segs:
                    empty_n_paths += 1
                pending_segs.clear()
                pending_clip = False
                continue

            if op in _PAINT_ALL_OPS:
                # Calculate path bbox in page user-space
                pts: List[Tuple[float, float]] = []
                for p_op, nums in pending_segs:
                    if p_op == "re" and len(nums) == 4:
                        x, y, w, h = nums
                        for cx, cy in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
                            pts.append(_apply_mat(top["ctm"], cx, cy))
                    else:
                        for i in range(0, len(nums) - 1, 2):
                            pts.append(_apply_mat(top["ctm"], nums[i], nums[i + 1]))
                pbox = _bbox_pts(pts)

                # Collect candidate outlined glyph clusters (unconditionally excluding single-subpath closed curve markers)
                if pbox:
                    bw = pbox[2] - pbox[0]
                    bh = pbox[3] - pbox[1]
                    if (1.5 <= bw <= 12.0) and (2.0 <= bh <= 14.0):
                        m_cnt = sum(1 for p_op, _ in pending_segs if p_op == "m")
                        l_cnt = sum(1 for p_op, _ in pending_segs if p_op == "l")
                        c_cnt = sum(1 for p_op, _ in pending_segs if p_op in ("c", "v", "y"))
                        if (l_cnt + c_cnt) >= 6 and not (m_cnt == 1 and l_cnt == 0 and c_cnt >= 4):
                            sig = (m_cnt, "".join(p_op for p_op, _ in pending_segs[:24]), round(bw, 1), round(bh, 1))
                            glyph_candidates.append({
                                "bbox": pbox,
                                "sig": sig,
                                "w": bw,
                                "h": bh,
                                "cx": 0.5 * (pbox[0] + pbox[2]),
                                "cy": 0.5 * (pbox[1] + pbox[3]),
                            })

                is_stroke = op in _PAINT_STROKE_OPS
                is_fill = op in _PAINT_FILL_OPS or op in ("B", "B*", "b", "b*")
                is_collinear_zero = _is_collinear_zero_area(pending_segs, top["ctm"])
                if not pending_clip and is_collinear_zero:
                    if op in ("B", "B*", "b", "b*"):
                        degenerate_fill_stroke_lines += 1
                    elif op in ("f", "f*", "F") and pending_segs:
                        degenerate_zero_area_fills += 1
                if (
                    op in ("B", "B*", "b", "b*")
                    and not pending_clip
                    and not is_collinear_zero
                    and top["CA"] > 0.0
                    and _is_closed_rect_path(pending_segs, top["ctm"])
                ):
                    eff_bar_w = top["lw"] * _mat_scale(top["ctm"])
                    if eff_bar_w > bar_stroke_target + lw_tol:
                        stroked_bar_rects += 1
                        # T26: record small SQUARE candidates.  `bw`/`bh` are NOT
                        # usable here -- they only exist inside the `if pbox:`
                        # glyph-candidate block above, so a first draft that read
                        # them at this line would raise `NameError` on any path
                        # whose bbox is empty.  The device-space path bbox is
                        # `pbox` (the same source `eff_pbox` is derived from in
                        # the panel-layout extractor).
                        if pbox is not None:
                            _sq_w = float(pbox[2] - pbox[0])
                            _sq_h = float(pbox[3] - pbox[1])
                            if (
                                max(_sq_w, _sq_h) <= 8.0
                                and abs(_sq_w - _sq_h) <= max(0.5, 0.05 * _sq_w)
                            ):
                                small_square_rects.append(
                                    (float(pbox[0]), float(pbox[1]), _sq_w, _sq_h)
                                )
                if is_stroke:
                    paint_stroke_ops += 1
                    # Only track effective width when alpha is visible (> 0)
                    if top["CA"] > 0.0:
                        _, _, s_mean, aniso_ratio = _mat_svd_scales(top["ctm"])
                        eff_w = top["lw"] * s_mean
                        min_stroke_w = eff_w if min_stroke_w is None else min(min_stroke_w, eff_w)
                        max_stroke_w = eff_w if max_stroke_w is None else max(max_stroke_w, eff_w)
                        on_lw_grid = any(abs(eff_w - t) <= lw_tol + 1e-6 for t in allowed_lws) if allowed_lws else False
                        if eff_w < min_err_w - 1e-6:
                            stroke_widths_under_error += 1
                        elif has_min_warn_cfg and eff_w < min_warn_w - 1e-6 and not on_lw_grid:
                            stroke_widths_under_warn += 1
                        if eff_w > exempt_above_pt + 1e-6:
                            stroke_widths_exempt_over_cap += 1
                            exempt_over_cap_lw_values.add(round(eff_w, 3))
                        elif allowed_lws and aniso_ratio > aniso_max_ratio and not on_lw_grid:
                            anisotropic_off_grid_lws_count += 1
                            anisotropic_off_grid_lw_values.add(round(eff_w, 3))
                        else:
                            if eff_w > max_lw + lw_tol + 1e-6:
                                stroke_widths_over_max += 1
                            if allowed_lws and eff_w >= min_err_w - 1e-6 and not on_lw_grid:
                                off_grid_lws_count += 1
                                off_grid_lw_values.add(round(eff_w, 3))
                else:
                    paint_fill_ops += 1

                is_pure_white_rect = (
                    is_fill
                    and not is_stroke
                    and _is_orthogonal_rect(pending_segs, top["ctm"])
                    and _is_white_color(top["fill_cs"], top["fill_vals"])
                )
                if is_pure_white_rect and pbox:
                    white_rects.append({
                        "owner": owner_label,
                        "bbox": [round(v, 2) for v in pbox],
                        "area_ratio_page": round(_rect_area(pbox) / page_area, 4),
                        "bottommost": not seen_non_white,
                        "cs": top["fill_cs"],
                    })
                elif pbox:
                    seen_non_white = True
                    artwork_union = _rect_union(artwork_union, pbox)

                pending_segs.clear()
                pending_clip = False
                continue

            if op in _TEXT_SHOW_OPS:
                text_show_ops += 1
                seen_non_white = True
                pending_segs.clear()
                pending_clip = False

                if in_bt and op in ("'", '"'):
                    tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -float(top["tl"])), tlm)
                    moved_since_show = True

                cur_is_two_byte, cur_is_type0_id, cur_is_formula, cur_cmap = font_meta_map.get(
                    top["tf_name"] or "", (False, False, False, {})
                )
                char_limit = 2 if cur_is_two_byte else 1
                glyph_bytes = b""
                if op == "TJ" and args and isinstance(args[0], pikepdf.Array):
                    arr = args[0]
                    tj_array_count += 1
                    num_cnt = sum(1 for e in arr if not isinstance(e, pikepdf.String))
                    strs = [bytes(e) for e in arr if isinstance(e, pikepdf.String) and len(bytes(e)) > 0]
                    if num_cnt >= tj_min_numbers and len(strs) >= tj_min_strings:
                        short_cnt = sum(1 for s in strs if len(s) <= char_limit)
                        if (short_cnt / len(strs)) >= tj_short_ratio:
                            tj_micro_kern_count += 1
                    glyph_bytes = b"".join(strs)
                else:
                    str_op = args[-1] if (op == '"' and len(args) >= 3) else (args[0] if args else None)
                    if isinstance(str_op, pikepdf.String):
                        glyph_bytes = bytes(str_op)

                decoded_run = ""
                if not cur_is_formula and cur_is_type0_id and cur_cmap and len(glyph_bytes) >= 2:
                    decoded_run = "".join(
                        cur_cmap.get(int.from_bytes(glyph_bytes[idx : idx + 2], "big"), "")
                        for idx in range(0, len(glyph_bytes) - 1, 2)
                    )
                elif not cur_is_formula and not cur_is_two_byte and glyph_bytes:
                    decoded_run = glyph_bytes.decode("cp1252", errors="replace")

                if forbid_combining_mn and len(decoded_run) > 1 and any(unicodedata.category(ch) == "Mn" for ch in decoded_run):
                    mn_in_multichar_runs += 1
                    snippet = " ".join(decoded_run.split())[:64]
                    if snippet and snippet not in mn_multichar_samples and len(mn_multichar_samples) < 8:
                        mn_multichar_samples.append(snippet)

                if (
                    forbid_type0_ascii
                    and not has_ai_pieceinfo
                    and cur_is_type0_id
                    and not cur_is_formula
                    and cur_cmap
                    and len(glyph_bytes) >= 2
                ):
                    ascii_tokens = re.findall(r"[A-Za-z0-9]+", decoded_run)
                    alpha_chars = sum(sum(1 for ch in tok if ch.isalpha()) for tok in ascii_tokens)
                    has_long_word = any(
                        len(tok) >= type0_min_word_len and any(ch.isalpha() for ch in tok) for tok in ascii_tokens
                    )
                    if has_long_word or alpha_chars >= type0_min_total_alpha:
                        type0_ascii_word_runs += 1
                        snippet = " ".join(decoded_run.split())[:64]
                        if snippet and snippet not in type0_ascii_word_samples and len(type0_ascii_word_samples) < 8:
                            type0_ascii_word_samples.append(snippet)

                if in_bt:
                    tlm_scale = math.hypot(tlm[0], tlm[1])
                    tlm_y_scale = math.hypot(tlm[2], tlm[3])
                    cur_fs = float(top["tf_size"]) if top["tf_size"] is not None else 0.0
                    eff_fs = abs(cur_fs) * tlm_scale
                    if has_prev_show and last_show_tlm is not None:
                        same_linear = all(
                            abs(tlm[k] - last_show_tlm[k]) <= 1e-4 * max(1.0, abs(last_show_tlm[k])) for k in range(4)
                        )
                        same_fs = (
                            last_show_eff_fs is not None
                            and abs(eff_fs - last_show_eff_fs) <= 1e-3 * max(1.0, last_show_eff_fs)
                        )
                        check_switch = (warn_type0_midline or forbid_midline_type0) and (top["tf_name"] != last_show_font)
                        _, prev_is_type0_id, prev_is_formula, _ = font_meta_map.get(
                            last_show_font or "", (False, False, False, {})
                        )
                        non_formula_pair = (not cur_is_formula) and (not prev_is_formula)
                        if moved_since_show:
                            if same_linear and same_fs and tlm_scale > 1e-6 and tlm_y_scale > 1e-6 and eff_fs > 1e-6:
                                de = tlm[4] - last_show_tlm[4]
                                df = tlm[5] - last_show_tlm[5]
                                ux, uy = tlm[0] / tlm_scale, tlm[1] / tlm_scale
                                vx, vy = tlm[2] / tlm_y_scale, tlm[3] / tlm_y_scale
                                dx_pt = de * ux + df * uy
                                dy_pt = de * vx + df * vy
                                if (
                                    0 < len(glyph_bytes) <= char_limit
                                    and abs(dy_pt) <= td_max_dy_em * eff_fs
                                    and 0.0 < dx_pt < td_max_dx_em * eff_fs
                                ):
                                    td_run += 1
                                else:
                                    flush_td_run()
                                if (
                                    check_switch
                                    and non_formula_pair
                                    and (cur_is_type0_id or prev_is_type0_id)
                                    and abs(dy_pt) <= 0.2 * eff_fs
                                    and 0.0 <= dx_pt <= max(2.0 * eff_fs, last_show_glyphs * 0.75 * eff_fs + 1.0 * eff_fs)
                                ):
                                    type0_midline_switch_count += 1
                            else:
                                flush_td_run()
                        else:
                            flush_td_run()
                            if (
                                check_switch
                                and non_formula_pair
                                and same_linear
                                and same_fs
                                and (cur_is_type0_id or prev_is_type0_id)
                            ):
                                type0_midline_switch_count += 1
                    last_show_tlm = tlm
                    last_show_eff_fs = eff_fs
                    last_show_font = top["tf_name"]
                    last_show_glyphs = max(1, len(glyph_bytes) // char_limit)
                    has_prev_show = True
                    moved_since_show = False
                continue

            if op == "Do" and len(args) >= 1:
                pending_segs.clear()
                pending_clip = False
                nm = str(args[0])
                xo = xos.get(args[0])
                if not isinstance(xo, pikepdf.Stream):
                    seen_non_white = True
                    continue
                stype = str(xo.get("/Subtype", ""))
                if stype == "/Image":
                    seen_non_white = True
                    cbox = _bbox_pts([_apply_mat(top["ctm"], u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                    artwork_union = _rect_union(artwork_union, cbox)
                    w_px = int(xo.get("/Width", 0))
                    h_px = int(xo.get("/Height", 0))
                    placed_w = max(1e-6, math.hypot(top["ctm"][0], top["ctm"][1]))
                    placed_h = max(1e-6, math.hypot(top["ctm"][2], top["ctm"][3]))
                    filt = xo.get("/Filter")
                    filt_s = str(list(filt)) if isinstance(filt, pikepdf.Array) else str(filt or "")
                    cs_s = _colorspace_family(xo, xo.get("/ColorSpace", "/DeviceRGB"))
                    image_placements.append({
                        "owner": owner_label,
                        "name": nm,
                        "width_px": w_px,
                        "height_px": h_px,
                        "eff_dpi_x": round(w_px / (placed_w / 72.0), 1),
                        "eff_dpi_y": round(h_px / (placed_h / 72.0), 1),
                        "filter": filt_s,
                        "colorspace": cs_s,
                        "bbox": [round(v, 2) for v in cbox] if cbox else None,
                    })
                elif stype == "/Form":
                    if nm.lstrip("/").startswith("fzFrm"):
                        fzfrm_names.append(nm)
                    grp = xo.get("/Group")
                    if isinstance(grp, pikepdf.Dictionary) and str(grp.get("/K", "")) in ("true", "True"):
                        knockout_groups.append(f"{owner_label}:{nm}")
                    fb = _get_box(xo, "/BBox")
                    fm = _get_matrix(xo, "/Matrix")
                    form_ctm = _mat_mul(fm, top["ctm"])
                    placed_bb = _bbox_pts([
                        _apply_mat(form_ctm, cx, cy)
                        for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))
                    ])
                    if placed_bb and (_rect_area(placed_bb) > 0.80 * page_area) and depth >= 0:
                        if not nm.lstrip("/").startswith("fzFrm"):
                            oversized_forms.append({
                                "owner": owner_label,
                                "name": nm,
                                "placed_bbox": [round(v, 2) for v in placed_bb],
                                "form_bbox": [round(v, 2) for v in fb],
                            })
                    if depth < 8:
                        inspect_owner(xo, f"{owner_label}->{nm}", form_ctm, depth + 1, font_meta_map)

        if in_bt:
            flush_td_run()

    inspect_owner(page.obj, "Page", _MAT_ID, 0)

    tiny_glyph_clusters = _count_outlined_glyph_clusters(glyph_candidates)
    art_area = _rect_area(artwork_union) if artwork_union else page_area
    for wr in white_rects:
        r_bb = tuple(wr["bbox"])
        wr["area_ratio_art"] = round(_rect_area(r_bb) / max(1.0, art_area), 4)

    # ---- T26: split small-square stroked rects into markers and real bars ----
    # The briefed shape rule (`max(w, h) <= 8.0` AND
    # `abs(w - h) <= max(0.5, 0.05 * w)`) only says "this is a small square".  On
    # its own it would silently exempt a genuine 6x6 pt bar, so it is NOT the
    # discriminator -- it is only the candidate filter.  Candidates are bucketed
    # into same-size families (`(round(w, 1), round(h, 1))`), and each family is
    # classified by EDGE SHARING measured with a tolerance, NOT by set
    # cardinality.  An all-or-nothing `len(set(...)) == 1` test was wrong twice
    # over: a grouped bar chart (2 groups x 2 bars, baselines {20, 20, 40, 40})
    # produced two distinct baselines and was exempted wholesale, and a single
    # 0.1 pt baseline jitter turned a three-bar row into a "scatter cloud".
    #
    # The rule now, per family of N >= `_SMALL_SQUARE_MIN_FAMILY` candidates:
    #   * BAR FAMILY  -- at least N-1 of the N members share a bottom edge (y0,
    #     vertical bars) or a left edge (x0, horizontal bars) within
    #     `_SMALL_SQUARE_EDGE_TOL_PT`.  Branch B below.  Covers a plain bar row
    #     (all N share) AND a grouped bar chart whose groups are 2+ wide, where
    #     only N-1 are needed so one stray bar still classifies correctly.
    #   * SCATTER CLOUD -- NO two members share an edge within the tolerance on
    #     either axis.  Branch C below.  This is the only branch that grants the
    #     marker exemption, and it is deliberately the strictest.
    #   * anything else (partial sharing that is neither) falls to branch D and
    #     is counted as BARS.  The default is fail-closed: an ambiguous family is
    #     never exempted.
    # A family of fewer than `_SMALL_SQUARE_MIN_FAMILY` candidates is branch A --
    # a lone small square is a genuine small bar.
    # Anything that is not exempted stays in `stroked_bar_rects_count` and is
    # additionally reported in `small_square_bar_rects_count`, so a real small
    # bar is never silently exempted and the "zero hidden small bars" constraint
    # stays enforceable.
    _sq_marker_count = 0
    _sq_bar_count = 0
    if small_square_rects:
        _fam: Dict[Tuple[float, float], List[Tuple[float, float, float, float]]] = {}
        for _r in small_square_rects:
            _fam.setdefault((round(_r[2], 1), round(_r[3], 1)), []).append(_r)
        for _members in _fam.values():
            _n_members = len(_members)
            if _n_members < _SMALL_SQUARE_MIN_FAMILY:
                # Branch A: too few same-size candidates to be a marker cloud.
                _sq_bar_count += _n_members
                continue
            _y0s = [float(_m[1]) for _m in _members]
            _x0s = [float(_m[0]) for _m in _members]
            _max_y0_run = _max_run_within_tol(_y0s, _SMALL_SQUARE_EDGE_TOL_PT)
            _max_x0_run = _max_run_within_tol(_x0s, _SMALL_SQUARE_EDGE_TOL_PT)
            if max(_max_y0_run, _max_x0_run) >= _n_members - 1:
                # Branch B: bar family (baseline-aligned row, or grouped bars).
                _sq_bar_count += _n_members
            elif _max_y0_run <= 1 and _max_x0_run <= 1:
                # Branch C: scatter-marker cloud -- no two members share an edge.
                _sq_marker_count += _n_members
            else:
                # Branch D: partial edge sharing -- ambiguous, fail closed to bars.
                _sq_bar_count += _n_members
    stroked_bar_rects_reported = max(0, stroked_bar_rects - _sq_marker_count)

    return {
        "page_mediabox": [round(v, 2) for v in page_mb],
        "paint_stroke_ops": paint_stroke_ops,
        "paint_fill_ops": paint_fill_ops,
        "total_paint_ops": paint_stroke_ops + paint_fill_ops,
        "text_show_ops": text_show_ops,
        "tj_array_count": tj_array_count,
        "tj_micro_kern_count": tj_micro_kern_count,
        "td_char_stepping_count": td_char_stepping_count,
        "type0_midline_switch_count": type0_midline_switch_count,
        "type0_ascii_word_runs": type0_ascii_word_runs,
        "type0_ascii_word_samples": type0_ascii_word_samples,
        "mn_in_multichar_runs": mn_in_multichar_runs,
        "mn_multichar_samples": mn_multichar_samples,
        "has_illustrator_pieceinfo": has_ai_pieceinfo,
        "empty_n_paths": empty_n_paths,
        "suspected_outlined_glyph_paths": tiny_glyph_clusters,
        "min_stroked_width_pt": round(min_stroke_w, 4) if min_stroke_w is not None else None,
        "max_stroked_width_pt": round(max_stroke_w, 4) if max_stroke_w is not None else None,
        "min_line_width_error_pt": min_err_w,
        "min_line_width_warn_pt": min_warn_w if has_min_warn_cfg else None,
        "max_line_width_pt": max_lw,
        "exempt_above_pt": exempt_above_pt,
        "allowed_fixed_line_widths_pt": allowed_lws,
        "line_width_tolerance_pt": lw_tol,
        "stroke_widths_under_error_count": stroke_widths_under_error,
        "stroke_widths_under_warn_count": stroke_widths_under_warn,
        "stroke_widths_over_max_count": stroke_widths_over_max,
        "line_widths_off_fixed_grid_count": off_grid_lws_count,
        "observed_off_grid_line_widths_pt": sorted(off_grid_lw_values)[:12],
        "stroke_widths_exempt_over_cap_count": stroke_widths_exempt_over_cap,
        "observed_exempt_line_widths_pt": sorted(exempt_over_cap_lw_values)[:12],
        "anisotropic_off_grid_line_widths_count": anisotropic_off_grid_lws_count,
        "observed_anisotropic_line_widths_pt": sorted(anisotropic_off_grid_lw_values)[:12],
        "stroked_bar_rects_count": stroked_bar_rects_reported,
        "small_square_marker_rects_count": _sq_marker_count,
        "small_square_bar_rects_count": _sq_bar_count,
        "degenerate_fill_stroke_lines": degenerate_fill_stroke_lines,
        "degenerate_zero_area_fills": degenerate_zero_area_fills,
        "stroke_widths_under_025_count": stroke_widths_under_error,
        "stroke_widths_under_050_count": stroke_widths_under_warn,
        "color_op_counts": color_counts,
        "non_normal_blend_modes": non_normal_bm,
        "knockout_groups_count": len(knockout_groups),
        "knockout_groups_sample": knockout_groups[:10],
        "fzfrm_wrappers": fzfrm_names,
        "oversized_forms": oversized_forms,
        "image_placements": image_placements,
        "white_rects": white_rects,
        "artwork_union_bbox": [round(v, 2) for v in artwork_union] if artwork_union else None,
    }


# ---------------------------------------------------------------------------
# Pure-NumPy White-Composited SSIM for Paired PDF vs PNG Drift Check
# ---------------------------------------------------------------------------
def _compute_downsampled_ssim(a_gray: np.ndarray, b_gray: np.ndarray, win: int = 7) -> float:
    """Pure-numpy sliding box-window SSIM without heavy scipy/scikit-image dependencies."""
    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    a = a_gray.astype(np.float64)
    b = b_gray.astype(np.float64)

    def box_blur(img: np.ndarray) -> np.ndarray:
        pad = win // 2
        p = np.pad(img, ((pad, pad), (pad, pad)), mode="edge")
        # 2D integral image for O(HW) exact window mean
        cs = np.cumsum(np.cumsum(p, axis=0), axis=1)
        cs = np.pad(cs, ((1, 0), (1, 0)), mode="constant", constant_values=0.0)
        h, w = img.shape
        return (cs[win : win + h, win : win + w] - cs[:h, win : win + w] - cs[win : win + h, :w] + cs[:h, :w]) / (
            win * win
        )

    mu_x = box_blur(a)
    mu_y = box_blur(b)
    sig_x2 = np.maximum(0.0, box_blur(a * a) - mu_x * mu_x)
    sig_y2 = np.maximum(0.0, box_blur(b * b) - mu_y * mu_y)
    sig_xy = box_blur(a * b) - mu_x * mu_y

    num = (2.0 * mu_x * mu_y + c1) * (2.0 * sig_xy + c2)
    den = (mu_x * mu_x + mu_y * mu_y + c1) * (sig_x2 + sig_y2 + c2)
    return float(np.mean(num / den))


def compare_paired_png(pdf_path: str, png_path: str, max_dim: int = 192) -> Dict[str, Any]:
    """Composite PNG over white, render PDF onto white at matched coarse dims, compute luminance SSIM."""
    doc_pdf = pymupdf.open(pdf_path)
    page = doc_pdf[0]
    pix_png = pymupdf.Pixmap(png_path)
    if pix_png.colorspace is None:
        raise ValueError("Reference PNG has no colour data")
    conv = pymupdf.Pixmap(pymupdf.csRGB, pix_png) if pix_png.colorspace.n != 3 else pix_png
    pixels = np.frombuffer(conv.samples, dtype=np.uint8).reshape(conv.height, conv.width, conv.n)
    if conv.alpha:
        # MuPDF provides premultiplied components, including grey+alpha pixmaps.
        rgb_png = pixels[:, :, :3] + (255 - pixels[:, :, 3:4])
    else:
        rgb_png = pixels
    h0, w0 = rgb_png.shape[:2]
    scale = min(1.0, max_dim / max(h0, w0))
    tw, th = max(32, int(round(w0 * scale))), max(32, int(round(h0 * scale)))

    # Render PDF cleanly into (tw, th) on white background
    pix_pdf = page.get_pixmap(matrix=pymupdf.Matrix(tw / page.rect.width, th / page.rect.height), alpha=False)
    tw_act, th_act = pix_pdf.width, pix_pdf.height
    rgb_pdf = np.frombuffer(pix_pdf.samples, dtype=np.uint8).reshape(th_act, tw_act, 3).copy()
    doc_pdf.close()

    # Area/bilinear resample the composited RGB PNG via MuPDF onto exact (tw_act, th_act)
    d_png = pymupdf.open()
    p_png = d_png.new_page(width=float(w0), height=float(h0))
    comp_pm = pymupdf.Pixmap(pymupdf.csRGB, w0, h0, rgb_png.tobytes(), False)
    p_png.insert_image(p_png.rect, pixmap=comp_pm)
    pix_ds = p_png.get_pixmap(matrix=pymupdf.Matrix(tw_act / float(w0), th_act / float(h0)), alpha=False)
    ds_png = np.frombuffer(pix_ds.samples, dtype=np.uint8).reshape(pix_ds.height, pix_ds.width, 3).copy()
    d_png.close()

    hh, ww = min(rgb_pdf.shape[0], ds_png.shape[0]), min(rgb_pdf.shape[1], ds_png.shape[1])
    g_pdf = 0.299 * rgb_pdf[:hh, :ww, 0] + 0.587 * rgb_pdf[:hh, :ww, 1] + 0.114 * rgb_pdf[:hh, :ww, 2]
    g_png = 0.299 * ds_png[:hh, :ww, 0] + 0.587 * ds_png[:hh, :ww, 1] + 0.114 * ds_png[:hh, :ww, 2]
    ssim = _compute_downsampled_ssim(g_pdf, g_png, win=9)
    mtime_diff = abs(os.path.getmtime(pdf_path) - os.path.getmtime(png_path))
    return {"ssim": round(ssim, 4), "mtime_diff_sec": round(mtime_diff, 1), "png_size_px": [w0, h0]}


# ---------------------------------------------------------------------------
# Typography, Layout Overlap & Clip-Release Verification via PyMuPDF + pikepdf AST
# ---------------------------------------------------------------------------
def _count_cross_bt_char_runs(
    dir_buckets: Dict[Tuple[float, float], List[Dict[str, Any]]],
    min_chars: int,
    max_gap_em: float,
) -> int:
    """Count consecutive single-char non-formula span runs on shared baseline/size (cross-BT fallback)."""
    runs = 0
    for b_spans in dir_buckets.values():
        b_spans.sort(key=lambda s: s["perp"])
        clusters: List[List[Dict[str, Any]]] = []
        for s in b_spans:
            placed = False
            for cl in reversed(clusters):
                c0 = cl[0]
                if (
                    abs(s["perp"] - c0["perp"]) <= 0.35 * c0["sz"]
                    and abs(s["sz"] - c0["sz"]) <= 0.1 * max(s["sz"], c0["sz"])
                ):
                    cl.append(s)
                    placed = True
                    break
            if not placed:
                clusters.append([s])

        for cl in clusters:
            cdx, cdy = cl[0]["dx"], cl[0]["dy"]
            cl.sort(key=lambda s: s["ox"] * cdx + s["oy"] * cdy)
            run = 0
            prev_span: Optional[Dict[str, Any]] = None
            is_oblique = abs(cdx * cdy) >= 1e-4
            for cur in cl:
                if len(cur["txt"]) > 1:
                    if run >= min_chars:
                        runs += 1
                    run = 0
                    prev_span = None
                    continue
                if prev_span is None:
                    run = 1
                    prev_span = cur
                    continue
                px0, py0, px1, py1 = prev_span["bbox"]
                if not is_oblique:
                    cx0, cy0, cx1, cy1 = cur["bbox"]
                    cur_min = min(x * cdx + y * cdy for x in (cx0, cx1) for y in (cy0, cy1))
                    prev_max = max(x * cdx + y * cdy for x in (px0, px1) for y in (py0, py1))
                    gap = cur_min - prev_max
                else:
                    h = max(0.0, (prev_span["ascender"] - prev_span["descender"]) * prev_span["sz"])
                    w = max(0.0, (px1 - px0) * abs(cdx) + (py1 - py0) * abs(cdy) - 2.0 * h * abs(cdx * cdy))
                    prev_proj = prev_span["ox"] * cdx + prev_span["oy"] * cdy
                    cur_proj = cur["ox"] * cdx + cur["oy"] * cdy
                    gap = cur_proj - (prev_proj + w)
                ref_sz = max(prev_span["sz"], cur["sz"])
                if -0.35 * ref_sz <= gap <= max_gap_em * ref_sz:
                    run += 1
                    prev_span = cur
                else:
                    if run >= min_chars:
                        runs += 1
                    run = 1
                    prev_span = cur
            if run >= min_chars:
                runs += 1
    return runs


def _get_page_user_unit(page_obj: pikepdf.Object) -> float:
    """Return positive finite `/UserUnit` scale factor for a pikepdf page object (default 1.0)."""
    raw_uu = page_obj.get("/UserUnit")
    if raw_uu is not None:
        try:
            uu = float(raw_uu)
            if math.isfinite(uu) and uu > 0.0:
                return uu
        except (TypeError, ValueError):
            pass
    return 1.0


def _pdf_user_to_topdown_mat(page_obj: pikepdf.Object) -> Tuple[Tuple[float, float, float, float, float, float], float, float]:
    """Return `(to_td_mat, page_w, page_h)` transforming PDF user-space to top-down display pt."""
    mb = _get_box(page_obj, "/MediaBox")
    cb = _get_box(page_obj, "/CropBox") if "/CropBox" in page_obj else mb
    cx0, cy0, cx1, cy1 = cb
    cw = max(1e-6, cx1 - cx0)
    ch = max(1e-6, cy1 - cy0)
    rot = int(page_obj.get("/Rotate", 0)) % 360
    uu = _get_page_user_unit(page_obj)
    if rot == 90:
        mat, pw, ph = (0.0, 1.0, 1.0, 0.0, -cy0, -cx0), ch, cw
    elif rot == 180:
        mat, pw, ph = (-1.0, 0.0, 0.0, 1.0, cx1, -cy0), cw, ch
    elif rot == 270:
        mat, pw, ph = (0.0, -1.0, -1.0, 0.0, cy1, cx1), ch, cw
    else:
        mat, pw, ph = (1.0, 0.0, 0.0, -1.0, -cx0, cy1), cw, ch
    if abs(uu - 1.0) > 1e-9:
        mat = (mat[0] * uu, mat[1] * uu, mat[2] * uu, mat[3] * uu, mat[4] * uu, mat[5] * uu)
        pw *= uu
        ph *= uu
    return mat, pw, ph


_FIG_HEADER_RE = re.compile(
    r"^(?:(?:supplementary|supplemental|extended\s+data|supp\.?)\s+)?fig(?:ure)?\.?\s*(?:s?\d+|[ivx]+)(?:\s*$|\s*[.:;|\-\u2013\u2014])",
    re.IGNORECASE,
)
# Roman-numeral panel labels are a closed set, so they can be matched without
# re-admitting ordinary capitalised words ("Fig", "The", "And") that the looser
# v1.3 predicate accepted. Multi-letter non-roman labels (AB, ABC) stay
# unmatched by default; use a `<stem>.layout.json` manifest for those figures.
_PANEL_LABEL_ROMAN = r"I{1,3}|IV|V|VI{0,3}|IX|XI{0,2}|XII"
_PANEL_LABEL_RE = re.compile(
    r"^(?:[A-Z]|[A-Z]\d{1,2}|\([A-Z]\)|[A-Z][.:)]|" + _PANEL_LABEL_ROMAN + r")$"
)
_PANEL_LABEL_RE_LOWER = re.compile(
    r"^(?:[A-Za-z]|[A-Za-z]\d{1,2}|\([A-Za-z]\)|[A-Za-z][.:)]|" + _PANEL_LABEL_ROMAN + r")$"
)


def _panel_label_re(cfg: Optional[Dict[str, Any]]) -> "re.Pattern[str]":
    """Return the panel-label regex selected by `typography.panel_label_allow_lowercase`."""
    tcfg = (cfg or {}).get("typography", {}) or {}
    if bool(tcfg.get("panel_label_allow_lowercase", False)):
        return _PANEL_LABEL_RE_LOWER
    return _PANEL_LABEL_RE


def _pymupdf_page_user_unit(doc: pymupdf.Document, page: pymupdf.Page) -> float:
    """Return positive finite `/UserUnit` for a PyMuPDF page via `xref_get_key` (default 1.0)."""
    try:
        ktype, kval = doc.xref_get_key(page.xref, "UserUnit")
        if ktype in ("int", "real"):
            uu_val = float(kval)
            if math.isfinite(uu_val) and uu_val > 0.0:
                return uu_val
        elif ktype == "xref":
            xref_num = int(str(kval).split()[0])
            m_uu = re.search(r"([+-]?\d+(?:\.\d+)?)", str(doc.xref_object(xref_num)))
            if m_uu:
                uu_val = float(m_uu.group(1))
                if math.isfinite(uu_val) and uu_val > 0.0:
                    return uu_val
    except Exception:
        pass
    return 1.0


def _extract_text_spans_td(
    pdf_or_path: Any,
    cfg: Dict[str, Any],
    page_idx: int = 0,
) -> Tuple[float, float, List[Dict[str, Any]]]:
    """Extract normalized top-down text spans with style, visibility, figure-header, and panel-label classification."""
    tcfg = cfg.get("typography", {})
    fcfg = cfg.get("fonts", {})
    formula_prefixes = tuple(fcfg.get("allowed_formula_prefixes", ()))
    tol = float(tcfg.get("size_tolerance_pt", 0.05))

    if isinstance(pdf_or_path, (str, os.PathLike)):
        doc = pymupdf.open(str(pdf_or_path))
    else:
        bio = io.BytesIO()
        pdf_or_path.save(bio)
        doc = pymupdf.open("pdf", bio.getvalue())
    try:
        p = doc[page_idx]
        rect = p.rect
        uu = _pymupdf_page_user_unit(doc, p)
        rot = int(p.rotation) % 360
        rm = p.rotation_matrix
        td = p.get_text("dict")
        spans: List[Dict[str, Any]] = []
        for blk in td.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                raw_dir = ln.get("dir", (1.0, 0.0))
                dx0, dy0 = float(raw_dir[0]), float(raw_dir[1])
                if rot != 0:
                    dx_r = dx0 * float(rm.a) + dy0 * float(rm.c)
                    dy_r = dx0 * float(rm.b) + dy0 * float(rm.d)
                    dx0, dy0 = dx_r, dy_r
                dn = math.hypot(dx0, dy0)
                dx, dy = (dx0 / dn, dy0 / dn) if dn > 1e-9 else (1.0, 0.0)
                for sp in ln.get("spans", []):
                    txt = str(sp.get("text", "")).replace("\xa0", " ").strip()
                    if not txt or all(unicodedata.category(c) == "Mn" for c in txt):
                        continue
                    sz = float(sp["size"])
                    font = str(sp["font"])
                    flags = int(sp.get("flags", 0))
                    r_sp = pymupdf.Rect(sp["bbox"])
                    if rot != 0:
                        r_sp = (r_sp / uu) * rm * uu
                    bbox = (float(r_sp.x0), float(r_sp.y0), float(r_sp.x1), float(r_sp.y1))
                    color_int = int(sp.get("color", 0))
                    alpha_int = int(sp.get("alpha", 255))
                    is_invisible = bool(alpha_int <= 0)
                    is_white = bool(
                        ((color_int >> 16) & 0xFF) >= 254
                        and ((color_int >> 8) & 0xFF) >= 254
                        and (color_int & 0xFF) >= 254
                    )
                    is_formula = any(_strip_subset_tag(font).startswith(fp) for fp in formula_prefixes)
                    is_bold = "Bold" in font or (flags & 16) != 0
                    is_italic = "Italic" in font or (flags & 2) != 0
                    if is_formula:
                        style = "formula"
                    elif is_bold:
                        style = "bold"
                    elif is_italic:
                        style = "italic"
                    else:
                        style = "regular"
                    is_figure_header = bool(style == "bold" and sz >= 10.0 - tol and _FIG_HEADER_RE.match(txt))
                    is_panel_lbl_text = (not is_figure_header) and bool(_panel_label_re(cfg).match(txt))
                    is_panel_label = bool(style == "bold" and sz >= 10.0 - tol and is_panel_lbl_text)
                    spans.append({
                        "txt": txt,
                        "sz": sz,
                        "font": font,
                        "style": style,
                        "color": color_int,
                        "alpha": alpha_int,
                        "is_invisible": is_invisible,
                        "is_white": is_white,
                        "is_formula": is_formula,
                        "is_bold": is_bold,
                        "is_italic": is_italic,
                        "is_bold_10plus": bool(style == "bold" and sz >= 10.0 - tol),
                        "is_figure_header": is_figure_header,
                        "is_panel_label": is_panel_label,
                        "bbox": bbox,
                        "dx": dx,
                        "dy": dy,
                    })
        return float(rect.width), float(rect.height), spans
    finally:
        doc.close()


def _extract_panel_layout_primitives(
    pdf_or_path: Any,
    page_idx: int = 0,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    text_spans: Optional[Sequence[Dict[str, Any]]] = None,
    region_td: Optional[Tuple[float, float, float, float]] = None,
) -> Dict[str, Any]:
    """Traverse Page/Form CTMs in pikepdf to collect top-down ink items, images, tick stubs, and axis boxes."""
    eff_cfg = cfg if cfg is not None else _DEFAULT_LAYOUT_CFG
    opened_pdf: Optional[pikepdf.Pdf] = None
    if isinstance(pdf_or_path, (str, os.PathLike)):
        opened_pdf = pikepdf.open(str(pdf_or_path))
        pdf = opened_pdf
    else:
        pdf = pdf_or_path

    try:
        if text_spans is None:
            _, _, text_spans_list = _extract_text_spans_td(
                pdf_or_path if opened_pdf is not None else pdf, eff_cfg, page_idx=page_idx
            )
        else:
            text_spans_list = list(text_spans)

        page = pdf.pages[page_idx]
        to_td, page_w, page_h = _pdf_user_to_topdown_mat(page.obj)
        page_area = max(1.0, page_w * page_h)

        ink_items: List[Dict[str, Any]] = []
        image_boxes: List[Tuple[float, float, float, float]] = []
        cand_closed_rects: List[Tuple[float, float, float, float]] = []
        h_segs: List[Tuple[float, float, float, Tuple[float, float], Tuple[float, float]]] = []
        v_segs: List[Tuple[float, float, float, Tuple[float, float], Tuple[float, float]]] = []
        tick_stubs: List[Tuple[Tuple[float, float], Tuple[float, float], str]] = []

        def walk_owner(
            owner: pikepdf.Object,
            init_ctm: Tuple[float, float, float, float, float, float],
            init_clip: Optional[Tuple[float, float, float, float]],
            depth: int,
        ) -> None:
            if depth > 8:
                return
            try:
                insts = pikepdf.parse_content_stream(owner)
            except Exception:
                return
            xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
            gss = _res_subdict(owner, "/ExtGState") or pikepdf.Dictionary()

            stack: List[Dict[str, Any]] = [{
                "ctm": init_ctm,
                "lw": 1.0,
                "fill_cs": "Gray",
                "fill_vals": [0.0],
                "stroke_cs": "Gray",
                "stroke_vals": [0.0],
                "ca": 1.0,
                "CA": 1.0,
                "dashes": False,
                "clip_box": init_clip,
                "clip_empty": False,
            }]
            pending_segs: List[Tuple[str, List[float]]] = []
            pending_clip = False

            for item in insts:
                top = stack[-1]
                if isinstance(item, pikepdf.ContentStreamInlineImage):
                    if not top["clip_empty"]:
                        m_td = _mat_mul(top["ctm"], to_td)
                        ibb = _bbox_pts([_apply_mat(m_td, u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                        if ibb and top["clip_box"] is not None:
                            ibb = _rect_intersect(ibb, top["clip_box"])
                        if ibb and (region_td is None or _rects_touch(ibb, region_td, tol=0.5)):
                            image_boxes.append(ibb)
                            ink_items.append({"bbox": ibb, "kind": "image", "is_stroke": False, "is_fill": True})
                    pending_segs.clear()
                    pending_clip = False
                    continue

                op = str(item.operator)
                args = item.operands
                if op == "q":
                    stack.append({
                        "ctm": top["ctm"],
                        "lw": top["lw"],
                        "fill_cs": top["fill_cs"],
                        "fill_vals": list(top["fill_vals"]),
                        "stroke_cs": top["stroke_cs"],
                        "stroke_vals": list(top["stroke_vals"]),
                        "ca": top["ca"],
                        "CA": top["CA"],
                        "dashes": top["dashes"],
                        "clip_box": top["clip_box"],
                        "clip_empty": top["clip_empty"],
                    })
                    continue
                if op == "Q":
                    if len(stack) > 1:
                        stack.pop()
                    pending_segs.clear()
                    pending_clip = False
                    continue
                if op == "cm" and len(args) == 6:
                    top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
                    continue
                if op == "w" and args:
                    top["lw"] = float(args[0])
                    continue
                if op == "d" and args:
                    top["dashes"] = len(args[0]) > 0 if isinstance(args[0], pikepdf.Array) else False
                    continue
                if op == "gs" and args:
                    gso = gss.get(args[0])
                    if isinstance(gso, pikepdf.Dictionary):
                        if "/ca" in gso:
                            top["ca"] = float(gso["/ca"])
                        if "/CA" in gso:
                            top["CA"] = float(gso["/CA"])
                        if "/LW" in gso:
                            top["lw"] = float(gso["/LW"])
                    continue
                if op in ("g", "G"):
                    k = "fill" if op == "g" else "stroke"
                    top[f"{k}_cs"] = "Gray"
                    top[f"{k}_vals"] = [float(v) for v in args]
                    continue
                if op in ("rg", "RG"):
                    k = "fill" if op == "rg" else "stroke"
                    top[f"{k}_cs"] = "RGB"
                    top[f"{k}_vals"] = [float(v) for v in args]
                    continue
                if op in ("k", "K"):
                    k = "fill" if op == "k" else "stroke"
                    top[f"{k}_cs"] = "CMYK"
                    top[f"{k}_vals"] = [float(v) for v in args]
                    continue
                if op in ("cs", "CS") and args:
                    k = "fill" if op == "cs" else "stroke"
                    top[f"{k}_cs"] = _colorspace_family(owner, args[0])
                    continue
                if op in ("sc", "SC", "scn", "SCN"):
                    k = "fill" if op.islower() else "stroke"
                    top[f"{k}_vals"] = [float(v) for v in args if isinstance(v, (int, float, Decimal))]
                    continue
                if op in _PATH_BUILD_OPS:
                    pending_segs.append((op, [float(v) for v in args]))
                    continue
                if op in ("W", "W*"):
                    pending_clip = True
                    continue

                if op == "n" or op in _PAINT_ALL_OPS:
                    m_td = _mat_mul(top["ctm"], to_td)
                    pts: List[Tuple[float, float]] = []
                    for p_op, nums in pending_segs:
                        if p_op == "re" and len(nums) == 4:
                            rx, ry, rw_p, rh_p = nums
                            for cx, cy in ((rx, ry), (rx + rw_p, ry), (rx, ry + rh_p), (rx + rw_p, ry + rh_p)):
                                pts.append(_apply_mat(m_td, cx, cy))
                        else:
                            for j in range(0, len(nums) - 1, 2):
                                pts.append(_apply_mat(m_td, nums[j], nums[j + 1]))
                    pbox = _bbox_pts(pts)

                    if op in _PAINT_ALL_OPS and pbox is not None and not top["clip_empty"]:
                        eff_pbox = _rect_intersect(pbox, top["clip_box"]) if top["clip_box"] is not None else pbox
                        if eff_pbox is not None and (region_td is None or _rects_touch(eff_pbox, region_td, tol=0.5)):
                            eff_lw = top["lw"] * _mat_svd_scales(m_td)[2]
                            vis_stroke = (
                                (op in _PAINT_STROKE_OPS)
                                and (top["CA"] > 0.0)
                                and (not _is_white_color(top["stroke_cs"], top["stroke_vals"]))
                                and (eff_lw > 0.05)
                            )
                            vis_fill = (
                                (op in _PAINT_FILL_OPS or op in ("B", "B*", "b", "b*"))
                                and (top["ca"] > 0.0)
                                and (not _is_white_color(top["fill_cs"], top["fill_vals"]))
                            )
                            if vis_stroke or vis_fill:
                                ink_items.append({
                                    "bbox": eff_pbox,
                                    "kind": "vector",
                                    "is_stroke": vis_stroke,
                                    "is_fill": vis_fill,
                                })
                            if vis_stroke:
                                rw_b = eff_pbox[2] - eff_pbox[0]
                                rh_b = eff_pbox[3] - eff_pbox[1]
                                is_closed_r = _is_closed_rect_path(pending_segs, m_td)
                                if is_closed_r and rw_b >= 24.0 - 1e-3 and rh_b >= 20.0 - 1e-3:
                                    cand_closed_rects.append(eff_pbox)
                                elif not top["dashes"] and not is_closed_r:
                                    cur_p: Optional[Tuple[float, float]] = None
                                    sub0_p: Optional[Tuple[float, float]] = None
                                    seg_pairs: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
                                    for sop, snums in pending_segs:
                                        if sop == "m" and len(snums) >= 2:
                                            cur_p = sub0_p = _apply_mat(m_td, snums[0], snums[1])
                                        elif sop == "l" and len(snums) >= 2 and cur_p is not None:
                                            nxt_p = _apply_mat(m_td, snums[0], snums[1])
                                            seg_pairs.append((cur_p, nxt_p))
                                            cur_p = nxt_p
                                        elif sop == "h" and cur_p is not None and sub0_p is not None:
                                            seg_pairs.append((cur_p, sub0_p))
                                            cur_p = sub0_p
                                        else:
                                            cur_p = None
                                    for sp0, sp1 in seg_pairs:
                                        if top["clip_box"] is not None:
                                            clipped_seg = _clip_segment_lb(sp0, sp1, top["clip_box"])
                                            if clipped_seg is None:
                                                continue
                                            sp0, sp1 = clipped_seg
                                        sdx = abs(sp1[0] - sp0[0])
                                        sdy = abs(sp1[1] - sp0[1])
                                        if sdy <= 0.5 and sdx >= 24.0 - 1e-3:
                                            h_segs.append((min(sp0[0], sp1[0]), max(sp0[0], sp1[0]), 0.5 * (sp0[1] + sp1[1]), sp0, sp1))
                                        elif sdx <= 0.5 and sdy >= 20.0 - 1e-3:
                                            v_segs.append((0.5 * (sp0[0] + sp1[0]), min(sp0[1], sp1[1]), max(sp0[1], sp1[1]), sp0, sp1))
                                        elif (sdy <= 0.5 and 1.0 <= sdx <= 10.0) or (sdx <= 0.5 and 1.0 <= sdy <= 10.0):
                                            tick_stubs.append((sp0, sp1, "h" if sdy <= 0.5 else "v"))

                    if pending_clip:
                        if pbox is None:
                            top["clip_empty"] = True
                        else:
                            nc = pbox if top["clip_box"] is None else _rect_intersect(top["clip_box"], pbox)
                            if nc is None:
                                top["clip_empty"] = True
                            else:
                                top["clip_box"] = nc

                    pending_segs.clear()
                    pending_clip = False
                    continue

                if op == "Do" and args:
                    pending_segs.clear()
                    pending_clip = False
                    xo = xos.get(args[0])
                    if not isinstance(xo, pikepdf.Stream) or top["clip_empty"]:
                        continue
                    stype = str(xo.get("/Subtype", ""))
                    if stype == "/Image":
                        m_td = _mat_mul(top["ctm"], to_td)
                        ibb = _bbox_pts([_apply_mat(m_td, u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                        if ibb and top["clip_box"] is not None:
                            ibb = _rect_intersect(ibb, top["clip_box"])
                        if ibb and (region_td is None or _rects_touch(ibb, region_td, tol=0.5)):
                            image_boxes.append(ibb)
                            ink_items.append({"bbox": ibb, "kind": "image", "is_stroke": False, "is_fill": True})
                    elif stype == "/Form":
                        fm = _get_matrix(xo, "/Matrix")
                        fctm = _mat_mul(fm, top["ctm"])
                        walk_owner(xo, fctm, top["clip_box"], depth + 1)

        walk_owner(page.obj, _MAT_ID, None, 0)

        # Pair orthogonal L-spines (h>=24, v>=20) meeting at endpoints within 2.0 pt
        l_spine_boxes: List[Tuple[float, float, float, float]] = []
        for hx0, hx1, hy, hp0, hp1 in h_segs:
            for vx, vy0, vy1, vp0, vp1 in v_segs:
                end_dist = min(
                    math.hypot(hp[0] - vp[0], hp[1] - vp[1])
                    for hp in (hp0, hp1)
                    for vp in (vp0, vp1)
                )
                if end_dist <= 2.0 + 1e-4:
                    lb = (min(hx0, vx), min(hy, vy0), max(hx1, vx), max(hy, vy1))
                    if (lb[2] - lb[0]) >= 24.0 - 1e-3 and (lb[3] - lb[1]) >= 20.0 - 1e-3:
                        l_spine_boxes.append(lb)

        # Filter closed rects: keep frames with ticks/images/long paths; exclude legend boxes & nested insets
        kept_closed: List[Tuple[float, float, float, float]] = []
        for idx_r, rb in enumerate(cand_closed_rects):
            rx0, ry0, rx1, ry1 = rb
            rw = rx1 - rx0
            has_ticks = any(
                (
                    tk == "v"
                    and (rx0 - 2.0 <= 0.5 * (tp0[0] + tp1[0]) <= rx1 + 2.0)
                    and min(abs(tp0[1] - ry0), abs(tp1[1] - ry0), abs(tp0[1] - ry1), abs(tp1[1] - ry1)) <= 2.0
                )
                or (
                    tk == "h"
                    and (ry0 - 2.0 <= 0.5 * (tp0[1] + tp1[1]) <= ry1 + 2.0)
                    and min(abs(tp0[0] - rx0), abs(tp1[0] - rx0), abs(tp0[0] - rx1), abs(tp1[0] - rx1)) <= 2.0
                )
                for tp0, tp1, tk in tick_stubs
            )
            if has_ticks:
                kept_closed.append(rb)
                continue

            # Drop full-page decorative border if smaller boxes exist
            if _rect_area(rb) >= 0.96 * page_area and (l_spine_boxes or len(cand_closed_rects) > 1):
                continue

            # Drop boxes strictly nested inside an L-spine or larger closed frame
            strictly_nested = any(
                (ob[0] - 1.0 <= rx0 and ob[1] - 1.0 <= ry0 and rx1 <= ob[2] + 1.0 and ry1 <= ob[3] + 1.0)
                and (_rect_area(rb) < 0.55 * _rect_area(ob))
                for ob in (l_spine_boxes + [cand_closed_rects[j] for j in range(len(cand_closed_rects)) if j != idx_r])
            )
            if strictly_nested:
                continue

            has_img = any(
                (inter := _rect_intersect(rb, ib)) is not None and (_rect_area(inter) / max(1e-6, _rect_area(rb))) >= 0.15
                for ib in image_boxes
            )
            if has_img:
                kept_closed.append(rb)
                continue

            long_thr = max(24.0, 0.55 * rw)
            has_long_interior = False
            short_swatches = 0
            for it_ink in ink_items:
                ib = it_ink["bbox"]
                if all(abs(ib[k] - rb[k]) <= 1.0 for k in range(4)):
                    continue
                icx, icy = 0.5 * (ib[0] + ib[2]), 0.5 * (ib[1] + ib[3])
                if not ((rx0 + 0.5) <= icx <= (rx1 - 0.5) and (ry0 + 0.5) <= icy <= (ry1 - 0.5)):
                    continue
                iw, ih = ib[2] - ib[0], ib[3] - ib[1]
                if max(iw, ih) > long_thr:
                    has_long_interior = True
                    break
                if 1.5 <= max(iw, ih) <= 22.0 and min(iw, ih) <= 18.0:
                    short_swatches += 1

            if has_long_interior:
                kept_closed.append(rb)
                continue

            txt_inside = sum(
                1 for sp in text_spans_list
                if rx0 <= 0.5 * (sp["bbox"][0] + sp["bbox"][2]) <= rx1
                and ry0 <= 0.5 * (sp["bbox"][1] + sp["bbox"][3]) <= ry1
            )
            if txt_inside >= 1 and short_swatches >= 1:
                continue  # Legend box excluded
            kept_closed.append(rb)

        # Deduplicate near-identical axis boxes within 2.0 pt
        raw_axes = kept_closed + l_spine_boxes
        axis_boxes: List[Tuple[float, float, float, float]] = []
        for ax_b in sorted(raw_axes, key=lambda b: (round(b[1], 1), round(b[0], 1))):
            merged = False
            for k, ex in enumerate(axis_boxes):
                if all(abs(ax_b[i] - ex[i]) <= 2.0 for i in range(4)):
                    axis_boxes[k] = _rect_union(ex, ax_b) or ex
                    merged = True
                    break
            if not merged:
                axis_boxes.append(ax_b)

        return {
            "page_w": page_w,
            "page_h": page_h,
            "axis_boxes": axis_boxes,
            "ink_items": ink_items,
            "image_boxes": image_boxes,
            "tick_stubs": tick_stubs,
            "text_spans": text_spans_list,
        }
    finally:
        if opened_pdf is not None:
            opened_pdf.close()


def _extract_panel_axis_boxes(
    pdf_or_path: Any,
    page_idx: int = 0,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    text_spans: Optional[Sequence[Dict[str, Any]]] = None,
    region_td: Optional[Tuple[float, float, float, float]] = None,
) -> List[Tuple[float, float, float, float]]:
    """Detect closed axis frames (>=24x20pt) and L-spines (h>=24, v>=20 within 2.0pt), excluding ticks & legend boxes."""
    return _extract_panel_layout_primitives(
        pdf_or_path, page_idx=page_idx, cfg=cfg, text_spans=text_spans, region_td=region_td
    )["axis_boxes"]


_NUMERIC_TICK_RE = re.compile(r"^[+\-\u2212]?\d+(?:[.,]\d+)?(?:[eE][+\-\u2212]?\d+)?%?$")


def _row_matched_statistics(spans, ink, axis):
    """A numeric column must match at least three distinct real horizontal bars."""
    ax0, ay0, ax1, ay1 = axis
    rows = []
    for obj in ink:
        x, y, u, v = obj["bbox"]
        if (obj.get("is_fill") and obj.get("kind") == "vector"
                and abs(x-ax0) < 2 and u <= ax1+1 and u-x >= 1.5*(v-y)
                and v-y >= 1 and ay0 <= (y+v)*.5 <= ay1):
            rows.append(((y+v)*.5, v-y))
    if len(rows) < 3:
        return False
    pattern = r"(?:[<>≤≥]?\s*[+−-]?\d+(?:\.\d+)?(?:[eE][+−-]?\d+)?(?:/\d+|%)?\s*\**)"
    columns = []
    for sp in spans:
        text = str(sp.get("txt", "")).strip()
        if not re.fullmatch(pattern, text):
            if not re.fullmatch(r"(?i)(?:hits\s*/\s*set|(?:DET\s+)?BH\s+q|q(?:[ -]?value)?|FDR|count|hits|n)", text):
                return False
            continue
        x, y, u, v = sp["bbox"]
        cy = (y+v)*.5
        if not any(abs(cy-m) <= max(2.0, min(4.0, h*.4)) for m,h in rows):
            return False
        columns.append((x, u, cy))
    return any(len({round(k[2], 1) for k in columns if abs(k[edge]-base[edge]) <= 1.2}) >= 3
               for base in columns for edge in (0, 1))


def _audit_panel_plot_layout(
    axis_boxes: Sequence[Tuple[float, float, float, float]],
    ink_items: Sequence[Dict[str, Any]],
    text_spans: Sequence[Dict[str, Any]],
    *,
    panel_type: str = "plot",
    side_legend_max_plot_fraction: float = 0.65,
) -> Dict[str, Any]:
    """Audit tight ink width, axis union width, and two-condition side-legend disguised fill for a panel."""
    # Compute full ink bbox (excluding outer >=10pt Bold panel labels when axis_union exists)
    axis_union: Optional[Tuple[float, float, float, float]] = None
    for ab in axis_boxes:
        axis_union = _rect_union(axis_union, ab)

    content_box: Optional[Tuple[float, float, float, float]] = axis_union
    for it in ink_items:
        content_box = _rect_union(content_box, it["bbox"])
    for sp in text_spans:
        if sp.get("is_invisible") or sp.get("is_white") or sp.get("is_figure_header"):
            continue
        sbb = sp["bbox"]
        if sp.get("is_bold_10plus"):
            if axis_union is not None and not _rects_touch(sbb, axis_union, tol=0.5):
                continue
            if sp.get("is_panel_label"):
                continue
        content_box = _rect_union(content_box, sbb)

    if panel_type != "plot" or not axis_boxes or axis_union is None or content_box is None:
        return {
            "axis_boxes": list(axis_boxes),
            "axis_union": list(axis_union) if axis_union else None,
            "content_box": list(content_box) if content_box else None,
            "axis_union_w": round(axis_union[2] - axis_union[0], 3) if axis_union else 0.0,
            "content_w": round(content_box[2] - content_box[0], 3) if content_box else 0.0,
            "plot_fill_ratio": None,
            "side_legend": False,
            "side_legend_detail": None,
            "skipped_axis_checks": True,
        }

    ax0, ay0, ax1, ay1 = axis_union
    axis_w = max(0.0, ax1 - ax0)
    content_w = max(1e-6, content_box[2] - content_box[0])
    plot_fill_ratio = axis_w / content_w
    cond_a = plot_fill_ratio < (side_legend_max_plot_fraction - 1e-6)

    cond_b = False
    band_detail: Optional[str] = None
    if cond_a:
        y_lo, y_hi = ay0 - 12.0, ay1 + 12.0
        for side in ("right", "left"):
            if side == "right":
                bx0, bx1 = ax1 + 1.5, content_box[2] + 0.5
                band_w = max(0.0, content_box[2] - ax1)
            else:
                bx0, bx1 = content_box[0] - 0.5, ax0 - 1.5
                band_w = max(0.0, ax0 - content_box[0])
            if band_w < 12.0:
                continue
            band_rect = (bx0, y_lo, bx1, y_hi)
            bw_g = max(1e-6, bx1 - bx0)
            bh_g = max(1e-6, y_hi - y_lo)
            nx = max(1, min(400, math.ceil(bw_g / 2.0)))
            ny = max(1, min(400, math.ceil(bh_g / 2.0)))
            occ = np.zeros((ny, nx), dtype=bool)
            cell_w = bw_g / nx
            cell_h = bh_g / ny

            swatch_boxes: List[Tuple[float, float, float, float]] = []
            cand_large_boxes: List[Tuple[float, float, float, float]] = []
            for it in ink_items:
                ibb = it["bbox"]
                inter_b = _rect_intersect(ibb, band_rect)
                if inter_b is not None:
                    ix0 = max(0, min(nx - 1, int(math.floor((inter_b[0] - bx0) / cell_w))))
                    ix1 = max(ix0 + 1, min(nx, int(math.ceil((inter_b[2] - bx0) / cell_w))))
                    iy0 = max(0, min(ny - 1, int(math.floor((inter_b[1] - y_lo) / cell_h))))
                    iy1 = max(iy0 + 1, min(ny, int(math.ceil((inter_b[3] - y_lo) / cell_h))))
                    iw_i, ih_i = ibb[2] - ibb[0], ibb[3] - ibb[1]
                    is_fill = bool(it.get("is_fill")) or it.get("kind") == "image"
                    if is_fill or iw_i <= 4.0 or ih_i <= 4.0:
                        occ[iy0:iy1, ix0:ix1] = True
                    else:
                        occ[iy0, ix0:ix1] = True
                        occ[iy1 - 1, ix0:ix1] = True
                        occ[iy0:iy1, ix0] = True
                        occ[iy0:iy1, ix1 - 1] = True
                icx, icy = 0.5 * (ibb[0] + ibb[2]), 0.5 * (ibb[1] + ibb[3])
                if not (bx0 <= icx <= bx1 and y_lo <= icy <= y_hi):
                    continue
                iw, ih = ibb[2] - ibb[0], ibb[3] - ibb[1]
                spine_dist = abs(ibb[0] - ax1) if side == "right" else abs(ax0 - ibb[2])
                if 1.5 <= max(iw, ih) <= 24.0 and min(iw, ih) <= 20.0 and spine_dist > 4.0:
                    swatch_boxes.append(ibb)
                if iw >= 30.0 and ih >= 18.0:
                    cand_large_boxes.append(ibb)

            band_horiz_spans: List[Dict[str, Any]] = []
            for sp in text_spans:
                if sp.get("is_invisible") or sp.get("is_white") or sp.get("is_figure_header"):
                    continue
                if sp.get("is_bold_10plus") and sp.get("is_panel_label"):
                    continue
                sbb = sp["bbox"]
                scx, scy = 0.5 * (sbb[0] + sbb[2]), 0.5 * (sbb[1] + sbb[3])
                if not (bx0 <= scx <= bx1 and y_lo <= scy <= y_hi):
                    continue
                if abs(sp.get("dx", 1.0)) < 0.85:
                    continue
                txt_s = str(sp.get("txt", "")).strip()
                if not txt_s or _NUMERIC_TICK_RE.match(txt_s):
                    continue
                band_horiz_spans.append(sp)

            swatches = len(swatch_boxes)
            horiz_labels = len(band_horiz_spans)
            paired_swatches = 0
            for ibb in swatch_boxes:
                icy = 0.5 * (ibb[1] + ibb[3])
                has_right_lbl = False
                for sp in band_horiz_spans:
                    sbb = sp["bbox"]
                    scy = 0.5 * (sbb[1] + sbb[3])
                    enclosed = (
                        ibb[0] - 0.5 <= sbb[0]
                        and sbb[2] <= ibb[2] + 0.5
                        and ibb[1] - 0.5 <= sbb[1]
                        and sbb[3] <= ibb[3] + 0.5
                    )
                    if enclosed:
                        continue
                    gap_r = sbb[0] - ibb[2]
                    if sbb[0] >= ibb[2] - 1.5 and gap_r <= 24.0 and abs(scy - icy) <= max(8.0, 0.8 * (sbb[3] - sbb[1])):
                        has_right_lbl = True
                        break
                if has_right_lbl:
                    paired_swatches += 1

            large_diag_boxes = 0
            for lbb in cand_large_boxes:
                sw_in = any(
                    not all(abs(sw_b[k] - lbb[k]) <= 1.0 for k in range(4))
                    and lbb[0] - 0.5 <= 0.5 * (sw_b[0] + sw_b[2]) <= lbb[2] + 0.5
                    and lbb[1] - 0.5 <= 0.5 * (sw_b[1] + sw_b[3]) <= lbb[3] + 0.5
                    for sw_b in swatch_boxes
                )
                lbl_in = any(
                    lbb[0] - 0.5 <= 0.5 * (sp["bbox"][0] + sp["bbox"][2]) <= lbb[2] + 0.5
                    and lbb[1] - 0.5 <= 0.5 * (sp["bbox"][1] + sp["bbox"][3]) <= lbb[3] + 0.5
                    for sp in band_horiz_spans
                )
                if not (sw_in and lbl_in):
                    large_diag_boxes += 1

            band_ink_ratio = float(np.mean(occ))
            if side == "right":
                is_band_legend = (
                    (swatches >= 1 and horiz_labels >= 1 and band_ink_ratio < 0.45)
                    or (horiz_labels >= 2 and band_w >= 18.0 and band_ink_ratio < 0.45)
                )
            else:
                is_band_legend = (
                    band_ink_ratio < 0.45
                    and swatches >= 1
                    and horiz_labels >= 1
                    and large_diag_boxes <= 1
                    and swatches <= max(20, 3 * horiz_labels)
                    and paired_swatches >= 1
                )
            if (is_band_legend and side == "right" and not swatches and
                    _row_matched_statistics(band_horiz_spans, ink_items, axis_union)):
                continue
            if is_band_legend:
                cond_b = True
                band_detail = (
                    f"{side} lateral band (band_w={band_w:.1f}pt, swatches={swatches}, paired={paired_swatches}, "
                    f"labels={horiz_labels}, diag_boxes={large_diag_boxes}, ink_ratio={band_ink_ratio:.2f})"
                )
                break

    return {
        "axis_boxes": list(axis_boxes),
        "axis_union": [round(v, 3) for v in axis_union],
        "content_box": [round(v, 3) for v in content_box],
        "axis_union_w": round(axis_w, 3),
        "content_w": round(content_w, 3),
        "plot_fill_ratio": round(plot_fill_ratio, 4),
        "side_legend": bool(cond_a and cond_b),
        "side_legend_detail": band_detail,
        "skipped_axis_checks": False,
    }


def _nearby_text_pairs(text_boxes, threshold):
    order = sorted((i for i, row in enumerate(text_boxes)
                    if not all(unicodedata.category(c) == "Mn" for c in row[0])),
                   key=lambda i: text_boxes[i][1].y0)
    active = []
    for i in order:
        _, b, _, line = text_boxes[i]
        active = [j for j in active if text_boxes[j][1].y1 > b.y0 + threshold - 0.001]
        for j in active:
            _, other, _, prev_line = text_boxes[j]
            if line == prev_line or min(b.x1, other.x1) - max(b.x0, other.x0) <= threshold - 0.001:
                continue
            yield (min(i, j), max(i, j))
        active.append(i)


def _inspect_typography_and_layout(pdf_path: str, cfg: Dict[str, Any], page_idx: int = 0) -> Dict[str, Any]:
    tcfg = cfg["typography"]
    lcfg = cfg["layout_and_drift"]
    fcfg = cfg["fonts"]
    frag_cfg = tcfg.get("text_fragmentation", {})
    cross_bt_min_chars = int(frag_cfg.get("cross_bt_min_chars", 4))
    cross_bt_max_gap_em = float(frag_cfg.get("cross_bt_max_gap_em", 0.55))
    forbidden_tokens = list(cfg.get("privacy_and_custom_checks", {}).get("forbidden_tokens", ()))

    doc = pymupdf.open(pdf_path)
    p = doc[page_idx]
    rect = p.rect
    full_txt = p.get_text("text")
    tight_sample_rows = []
    if len(re.findall(r"[A-Za-z][-_][0-9]", full_txt)) >= 3:
        from first_pass import sample_rows
        tight_sample_rows = [row for row in sample_rows(p) if row["min_gap_pt"] < 1.5]

    bad_text_chars = [
        {"char": hex(ord(c)), "count": full_txt.count(c)}
        for c in ("\u00a0", "\u00ad", "\u037e", "\ua78f")
        if c in full_txt
    ]
    unicode_minus_count = full_txt.count("\u2212")
    forbidden_hits = [tok for tok in forbidden_tokens if tok in full_txt]

    formula_prefixes = tuple(fcfg.get("allowed_formula_prefixes", ()))
    hard_min = float(tcfg.get("hard_min_pt", 6.0))
    tol = float(tcfg.get("size_tolerance_pt", 0.05))
    panel_role_sz = float(tcfg.get("fixed_roles", {}).get("panel_label", {}).get("size_pt", 12.0))
    req_bold_pl = bool(tcfg.get("require_bold_panel_labels", True))
    allowed_by_style = tcfg.get("allowed_fixed_sizes_by_style") or {}
    # Legacy profile fallback only when custom overrides specify recommended_* without discrete grid
    use_legacy_band = (
        ("recommended_min_pt" in tcfg or "recommended_max_pt" in tcfg)
        and "allowed_fixed_sizes_by_style" not in tcfg
    )
    rec_min = float(tcfg.get("recommended_min_pt", 6.0))
    rec_max = float(tcfg.get("recommended_max_pt", 8.0))
    pl_min = float(tcfg.get("panel_label_min_pt", panel_role_sz - tol))
    pl_max = float(tcfg.get("panel_label_max_pt", panel_role_sz + tol))
    pt_min = float(tcfg.get("panel_title_min_pt", 8.0 - tol))
    pt_max = float(tcfg.get("panel_title_max_pt", 10.5))

    spans_under_min: List[Dict[str, Any]] = []
    spans_off_fixed_grid: List[Dict[str, Any]] = []
    non_bold_panel_labels: List[Dict[str, Any]] = []
    out_of_bounds: List[Dict[str, Any]] = []
    text_boxes: List[Tuple[str, pymupdf.Rect, float, int]] = []  # text, rect, size, line_id
    dir_buckets: Dict[Tuple[float, float], List[Dict[str, Any]]] = {}
    min_sz = 999.0

    margin = float(lcfg["margin_min_pt"])
    td = p.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
    line_id = 0
    for blk in td.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            line_id += 1
            raw_dir = ln.get("dir", (1.0, 0.0))
            dx0, dy0 = float(raw_dir[0]), float(raw_dir[1])
            d_norm = math.hypot(dx0, dy0)
            dx, dy = (dx0 / d_norm, dy0 / d_norm) if d_norm > 1e-9 else (1.0, 0.0)
            dir_key = (round(dx, 3) + 0.0, round(dy, 3) + 0.0)
            for sp in ln.get("spans", []):
                txt = sp["text"].replace("\xa0", " ").strip()
                if not txt:
                    continue
                sz = float(sp["size"])
                font = str(sp["font"])
                flags = int(sp.get("flags", 0))
                bb = pymupdf.Rect(sp["bbox"])
                is_pure_mn = all(unicodedata.category(c) == "Mn" for c in txt)
                is_formula_font = any(_strip_subset_tag(font).startswith(fp) for fp in formula_prefixes)
                if not is_formula_font:
                    min_sz = min(min_sz, sz)
                    if not is_pure_mn:
                        orig = sp.get("origin", (bb.x0, bb.y1))
                        ox, oy = float(orig[0]), float(orig[1])
                        dir_buckets.setdefault(dir_key, []).append({
                            "txt": txt,
                            "sz": sz,
                            "dx": dx,
                            "dy": dy,
                            "ox": ox,
                            "oy": oy,
                            "perp": ox * (-dy) + oy * dx,
                            "bbox": (bb.x0, bb.y0, bb.x1, bb.y1),
                            "ascender": float(sp.get("ascender", 0.8)),
                            "descender": float(sp.get("descender", -0.2)),
                        })
                is_bold = "Bold" in font or (flags & 16) != 0
                is_italic = "Italic" in font or (flags & 2) != 0

                if is_formula_font:
                    style = "formula"
                elif is_bold:
                    style = "bold"
                elif is_italic:
                    style = "italic"
                else:
                    style = "regular"

                is_panel_txt = bool(_panel_label_re(cfg).match(txt)) and not bool(_FIG_HEADER_RE.match(txt))
                if use_legacy_band:
                    looks_like_panel_lbl = (pl_min <= sz <= pl_max) and is_panel_txt
                else:
                    looks_like_panel_lbl = (abs(sz - panel_role_sz) <= tol) and is_panel_txt

                if looks_like_panel_lbl and req_bold_pl and not is_bold:
                    non_bold_panel_labels.append({"text": txt, "size_pt": round(sz, 2), "font": font})

                if sz < (hard_min - tol) and not is_formula_font:
                    spans_under_min.append({"text": txt, "size_pt": round(sz, 2), "font": font, "bbox": [round(v, 1) for v in bb]})
                elif use_legacy_band:
                    is_panel_title = (pt_min <= sz <= pt_max) and len(txt) > 1 and not txt.replace(".", "").isdigit()
                    if not (looks_like_panel_lbl or is_panel_title or is_formula_font) and not (rec_min - tol <= sz <= rec_max + tol):
                        spans_off_fixed_grid.append({"text": txt, "size_pt": round(sz, 2), "style": style, "font": font})
                elif allowed_by_style and not (looks_like_panel_lbl and not req_bold_pl):
                    allowed_list = [float(v) for v in allowed_by_style.get(style, ())]
                    if allowed_list and not any(abs(sz - target) <= tol for target in allowed_list):
                        spans_off_fixed_grid.append({
                            "text": txt,
                            "size_pt": round(sz, 2),
                            "style": style,
                            "font": font,
                            "allowed_pt": allowed_list,
                        })

                if bb.x0 < margin or bb.x1 > rect.width - margin or bb.y0 < margin or bb.y1 > rect.height - margin:
                    out_of_bounds.append({"text": txt, "bbox": [round(v, 1) for v in bb]})

                text_boxes.append((txt, bb, sz, line_id))

    cross_bt_char_run_count = _count_cross_bt_char_runs(dir_buckets, cross_bt_min_chars, cross_bt_max_gap_em)

    # Text-vs-text collisions (exclude same-line / tiny sub-superscript adjacent spans)
    coll_min = float(lcfg["text_collision_overlap_min_pt"])
    text_collisions: List[Dict[str, Any]] = []
    for i, j in sorted(_nearby_text_pairs(text_boxes, coll_min)):
        t1, b1, s1, l1 = text_boxes[i]
        t2, b2, s2, l2 = text_boxes[j]
        inter = b1 & b2
        if not inter.is_empty and inter.width > coll_min and inter.height > coll_min:
            min_a = max(1.0, min(b1.get_area(), b2.get_area()))
            if (inter.get_area() / min_a) > 0.25 or min(s1, s2) >= 6.0 and (inter.height > 2.5 and inter.width > 2.5):
                text_collisions.append({
                    "a": t1, "b": t2, "inter_wh": [round(inter.width, 1), round(inter.height, 1)]
                })

    # Text-vs-artwork pixel overlaps (rendered at 200 dpi after redacting text)
    art_doc = pymupdf.open()
    art_doc.insert_pdf(doc, from_page=page_idx, to_page=page_idx)
    ap = art_doc[0]
    ap.add_redact_annot(ap.rect, fill=None)
    ap.apply_redactions(images=0, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
    art_px = ap.get_pixmap(dpi=200, alpha=False)
    art_rgb = np.frombuffer(art_px.samples, dtype=np.uint8).reshape(art_px.height, art_px.width, 3)
    art_mask = np.any(art_rgb < 248, axis=2)
    art_doc.close()

    scale = 200.0 / 72.0
    art_overlaps: List[Dict[str, Any]] = []
    ov_px_thr = int(lcfg["text_artwork_overlap_warn_px"])
    for txt, bb, _sz, _lid in text_boxes:
        ix0 = max(0, int((bb.x0 + 0.6) * scale))
        iy0 = max(0, int((bb.y0 + 0.6) * scale))
        ix1 = min(art_mask.shape[1], int((bb.x1 - 0.6) * scale))
        iy1 = min(art_mask.shape[0], int((bb.y1 - 0.6) * scale))
        if ix1 > ix0 and iy1 > iy0:
            hit = int(np.sum(art_mask[iy0:iy1, ix0:ix1]))
            if hit > ov_px_thr:
                art_overlaps.append({"text": txt, "overlap_px": hit, "bbox": [round(v, 1) for v in bb]})

    doc.close()
    # RAW page boxes.  `page_size_pt` above is PyMuPDF's NORMALISED size, which
    # hides a non-zero lower-left origin entirely: a page whose /MediaBox is
    # [16.72, 651.77, 290.92, 815.47] reports the same 274.21x163.70 size as one
    # whose box is [0, 0, 274.21, 163.70], yet every reader that honours the
    # origin places the artwork at a different device position.  The raw boxes
    # are carried so Domain 1 can refuse a non-zero origin.
    with pikepdf.open(pdf_path) as _pk_boxes:
        _pobj = _pk_boxes.pages[page_idx].obj
        mediabox_pt = [round(float(v), 4) for v in _get_box(_pobj, "/MediaBox")]
        cropbox_pt = (
            [round(float(v), 4) for v in _get_box(_pobj, "/CropBox")]
            if "/CropBox" in _pobj else None
        )
    return {
        "page_size_pt": [round(rect.width, 2), round(rect.height, 2)],
        "mediabox_pt": mediabox_pt,
        "cropbox_pt": cropbox_pt,
        "min_font_pt": round(min_sz, 2) if min_sz < 900 else None,
        "bad_text_chars": bad_text_chars,
        "unicode_minus_count": unicode_minus_count,
        "forbidden_text_hits": forbidden_hits,
        "spans_under_hard_min": spans_under_min,
        "spans_off_fixed_grid": spans_off_fixed_grid,
        "spans_outside_recommended_band": spans_off_fixed_grid,
        "non_bold_panel_labels": non_bold_panel_labels,
        "out_of_bounds_spans": out_of_bounds,
        "text_collisions": text_collisions,
        "text_artwork_overlaps": art_overlaps,
        "tight_sample_rows": tight_sample_rows,
        "cross_bt_char_run_count": cross_bt_char_run_count,
    }


def _iter_placed_form_ctms(page: pikepdf.Page) -> Dict[Tuple[int, int], List[Tuple[float, float, float, float, float, float]]]:
    """Collect placement CTMs in page user space for reachable Form XObjects by objgen."""
    ctms: Dict[Tuple[int, int], List[Tuple[float, float, float, float, float, float]]] = {}
    visited_stack: Set[Tuple[int, int]] = set()

    def walk(owner: pikepdf.Object, cur_base: Tuple[float, float, float, float, float, float], depth: int) -> None:
        if depth > 8:
            return
        try:
            insts = pikepdf.parse_content_stream(owner, operators="q Q cm Do")
        except Exception:
            return
        xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
        stack = [cur_base]
        for it in insts:
            if isinstance(it, pikepdf.ContentStreamInlineImage):
                continue
            op = str(it.operator)
            args = it.operands
            if op == "q":
                stack.append(stack[-1])
            elif op == "Q":
                if len(stack) > 1:
                    stack.pop()
            elif op == "cm" and len(args) == 6:
                stack[-1] = _mat_mul([float(v) for v in args], stack[-1])
            elif op == "Do" and len(args) >= 1:
                xo = xos.get(args[0])
                if isinstance(xo, pikepdf.Stream) and str(xo.get("/Subtype", "")) == "/Form":
                    fm = _get_matrix(xo, "/Matrix")
                    fctm = _mat_mul(fm, stack[-1])
                    og = xo.objgen
                    if og != (0, 0):
                        ctms.setdefault(og, []).append(fctm)
                        if og in visited_stack:
                            continue
                        visited_stack.add(og)
                        walk(xo, fctm, depth + 1)
                        visited_stack.discard(og)

    walk(page.obj, _MAT_ID, 0)
    return ctms


def _clip_parity_counts(owner, depth=0):
    """Count the same paint/text operators as diagnostics in each placed Form.
    A combined fill + stroke is a single paint operation. Parse operators through QPDF, never regex.
    """
    paint = text = 0
    xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
    allowed = "S s f F f* B B* b b* Tj TJ ' " + chr(34) + " Do"
    for ins in pikepdf.parse_content_stream(owner, operators=allowed):
        if isinstance(ins, pikepdf.ContentStreamInlineImage):
            continue
        op = str(ins.operator)
        if op == "Do" and depth < 8 and ins.operands:
            xo = xos.get(ins.operands[0])
            if isinstance(xo, pikepdf.Stream) and str(xo.get("/Subtype", "")) == "/Form":
                counts = _clip_parity_counts(xo, depth + 1)
                paint += counts["total_paint_ops"]
                text += counts["text_show_ops"]
        elif op in _TEXT_SHOW_OPS:
            text += 1
        elif op in _PAINT_ALL_OPS:
            paint += 1
    return {"total_paint_ops": paint, "text_show_ops": text}


def _verify_dynamic_clip_release(pdf_path: str, cfg: Dict[str, Any], page_idx: int = 0, *, original_ast=None) -> Dict[str, Any]:
    """Simulate Illustrator clipping release using pikepdf AST (NO regex) on dynamically expanded canvas."""
    crcfg = cfg["clip_release"]
    margin = float(crcfg["canvas_margin_pt"])
    max_dim_px = int(crcfg["max_render_dim_px"])
    min_outer_ratio = float(crcfg.get("outer_clip_min_page_area_ratio", 0.85))
    aa_max = int(crcfg.get("outer_clip_aa_max_delta", 8))
    edge_aa_max = int(crcfg.get("outer_clip_edge_aa_max_delta", 64))
    forbidden_tokens = list(cfg.get("privacy_and_custom_checks", {}).get("forbidden_tokens", ()))

    # Step 1: compute union canvas across Page MediaBox and placed Form BBoxes in page coordinates
    with pikepdf.open(pdf_path) as pdf:
        pg = pdf.pages[page_idx]
        mb = _get_box(pg.obj, "/MediaBox")
        union_box = mb
        placed_ctms = _iter_placed_form_ctms(pg)
        for _, owner in _iter_reachable_owners(pg):
            if owner is not pg.obj and "/BBox" in owner:
                fb = _get_box(owner, "/BBox")
                cts = placed_ctms.get(owner.objgen) or [_get_matrix(owner, "/Matrix")]
                for fctm in cts:
                    pbb = _bbox_pts([
                        _apply_mat(fctm, cx, cy)
                        for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))
                    ])
                    if pbb:
                        union_box = _rect_union(union_box, pbb) or union_box
        exp_box = (union_box[0] - margin, union_box[1] - margin, union_box[2] + margin, union_box[3] + margin)

    # Render helper capping resolution safely for huge expanded canvases
    def load_and_expand(
        mode: str,
    ) -> Tuple[bytes, List[Tuple[float, float, float, float]], bool]:
        # mode in {'ref', 'outer', 'all'}
        # IMPORTANT: 'ref' preserves Form /BBox intact so Form-/BBox-only clipping is STILL caught in 'outer'/'all'!
        stripped_ortho_clips: List[Tuple[float, float, float, float]] = []
        has_non_ortho = False
        with pikepdf.open(pdf_path) as pdf:
            pg = pdf.pages[page_idx]
            pg.obj["/MediaBox"] = pikepdf.Array(list(exp_box))
            if "/CropBox" in pg.obj:
                pg.obj["/CropBox"] = pikepdf.Array(list(exp_box))

            if mode in ("outer", "all"):
                orig_page_area = max(1.0, _rect_area(mb))
                visited_stack: Set[Tuple[int, int]] = set()

                def process_owner(
                    owner: pikepdf.Object,
                    init_ctm: Tuple[float, float, float, float, float, float],
                    is_page: bool,
                    depth: int,
                ) -> None:
                    nonlocal has_non_ortho
                    try:
                        insts = pikepdf.parse_content_stream(owner)
                    except Exception:
                        return
                    orig_res = owner.get("/Resources")
                    raw_xos = orig_res.get("/XObject") if isinstance(orig_res, pikepdf.Dictionary) else None
                    orig_xos = raw_xos if isinstance(raw_xos, pikepdf.Dictionary) else None
                    new_xos: Optional[pikepdf.Dictionary] = None
                    bound_keys: Set[str] = set()
                    clip_counter = 1

                    out: List[Any] = []
                    changed = False
                    ctm_stack: List[Tuple[float, float, float, float, float, float]] = [init_ctm]
                    pending_segs: List[Tuple[str, List[float]]] = []
                    idx = 0
                    while idx < len(insts):
                        it = insts[idx]
                        if isinstance(it, pikepdf.ContentStreamInlineImage):
                            pending_segs.clear()
                            out.append(it)
                            idx += 1
                            continue
                        op = str(it.operator)
                        args = it.operands
                        if op == "q":
                            ctm_stack.append(ctm_stack[-1])
                            out.append(it)
                            idx += 1
                            continue
                        if op == "Q":
                            if len(ctm_stack) > 1:
                                ctm_stack.pop()
                            pending_segs.clear()
                            out.append(it)
                            idx += 1
                            continue
                        if op == "cm" and len(args) == 6:
                            ctm_stack[-1] = _mat_mul([float(v) for v in args], ctm_stack[-1])
                            out.append(it)
                            idx += 1
                            continue
                        if op in _PATH_BUILD_OPS:
                            pending_segs.append((op, [float(v) for v in args]))
                            out.append(it)
                            idx += 1
                            continue
                        if op in ("W", "W*"):
                            should_strip = mode == "all"
                            if mode == "outer":
                                pts: List[Tuple[float, float]] = []
                                ctm = ctm_stack[-1]
                                for p_op, nums in pending_segs:
                                    if p_op == "re" and len(nums) == 4:
                                        rx, ry, rw, rh = nums
                                        for cx, cy in ((rx, ry), (rx + rw, ry), (rx, ry + rh), (rx + rw, ry + rh)):
                                            pts.append(_apply_mat(ctm, cx, cy))
                                    else:
                                        for j in range(0, len(nums) - 1, 2):
                                            pts.append(_apply_mat(ctm, nums[j], nums[j + 1]))
                                cbox = _bbox_pts(pts)
                                inter_mb = _rect_intersect(cbox, mb) if cbox else None
                                cov_ratio = (_rect_area(inter_mb) / orig_page_area) if inter_mb else 0.0
                                should_strip = cov_ratio >= (min_outer_ratio - 1e-6)
                                if should_strip:
                                    non_h = [seg for seg in pending_segs if seg[0] != "h"]
                                    is_axis_aligned_ctm = (
                                        (abs(ctm[1]) < 1e-6 and abs(ctm[2]) < 1e-6)
                                        or (abs(ctm[0]) < 1e-6 and abs(ctm[3]) < 1e-6)
                                    )
                                    if cbox and len(non_h) == 1 and non_h[0][0] == "re" and is_axis_aligned_ctm:
                                        stripped_ortho_clips.append(cbox)
                                    else:
                                        has_non_ortho = True
                            if should_strip:
                                changed = True
                                if (
                                    idx + 1 < len(insts)
                                    and not isinstance(insts[idx + 1], pikepdf.ContentStreamInlineImage)
                                    and str(insts[idx + 1].operator) == "n"
                                ):
                                    out.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("n")))
                                    pending_segs.clear()
                                    idx += 2
                                    continue
                                idx += 1
                                continue
                            out.append(it)
                            idx += 1
                            continue
                        if op == "n" or op in _PAINT_ALL_OPS or op in _TEXT_SHOW_OPS:
                            pending_segs.clear()
                            out.append(it)
                            idx += 1
                            continue
                        if op == "Do" and len(args) >= 1:
                            pending_segs.clear()
                            nm = args[0]
                            orig_xo = orig_xos.get(nm) if orig_xos is not None else None
                            if isinstance(orig_xo, pikepdf.Stream) and str(orig_xo.get("/Subtype", "")) == "/Form":
                                og = orig_xo.objgen
                                if og != (0, 0) and og in visited_stack:
                                    out.append(it)
                                    idx += 1
                                    continue
                                fm = _get_matrix(orig_xo, "/Matrix")
                                fctm = _mat_mul(fm, ctm_stack[-1])
                                clone = _clone_stream_in_pdf(pdf, orig_xo)
                                if "/Resources" in clone and isinstance(clone["/Resources"], pikepdf.Dictionary):
                                    clone["/Resources"] = pikepdf.Dictionary(clone["/Resources"])

                                if "/BBox" in orig_xo:
                                    orig_fb = _get_box(orig_xo, "/BBox")
                                    inv = _mat_inv(fctm)
                                    local_exp = (
                                        _bbox_pts([
                                            _apply_mat(inv, ex, ey)
                                            for ex, ey in (
                                                (exp_box[0], exp_box[1]),
                                                (exp_box[2], exp_box[1]),
                                                (exp_box[0], exp_box[3]),
                                                (exp_box[2], exp_box[3]),
                                            )
                                        ])
                                        if inv is not None
                                        else exp_box
                                    )
                                    if mode == "all":
                                        expanded_fb = _rect_union(orig_fb, local_exp) or orig_fb
                                        clone["/BBox"] = pikepdf.Array(list(expanded_fb))
                                    elif mode == "outer":
                                        placed_bb = _bbox_pts([
                                            _apply_mat(fctm, cx, cy)
                                            for cx, cy in (
                                                (orig_fb[0], orig_fb[1]),
                                                (orig_fb[2], orig_fb[1]),
                                                (orig_fb[0], orig_fb[3]),
                                                (orig_fb[2], orig_fb[3]),
                                            )
                                        ])
                                        inter_mb = _rect_intersect(placed_bb, mb) if placed_bb else None
                                        cov_ratio = (_rect_area(inter_mb) / orig_page_area) if inter_mb else 0.0
                                        if cov_ratio >= (min_outer_ratio - 1e-6):
                                            expanded_fb = _rect_union(orig_fb, local_exp) or orig_fb
                                            actually_expanded = (
                                                expanded_fb[0] < orig_fb[0] - 1e-6
                                                or expanded_fb[1] < orig_fb[1] - 1e-6
                                                or expanded_fb[2] > orig_fb[2] + 1e-6
                                                or expanded_fb[3] > orig_fb[3] + 1e-6
                                            )
                                            if actually_expanded:
                                                clone["/BBox"] = pikepdf.Array(list(expanded_fb))
                                                is_axis_aligned = (
                                                    (abs(fctm[1]) < 1e-6 and abs(fctm[2]) < 1e-6)
                                                    or (abs(fctm[0]) < 1e-6 and abs(fctm[3]) < 1e-6)
                                                )
                                                if placed_bb and is_axis_aligned:
                                                    stripped_ortho_clips.append(placed_bb)
                                                else:
                                                    has_non_ortho = True

                                if depth < 8:
                                    if og != (0, 0):
                                        visited_stack.add(og)
                                    try:
                                        process_owner(clone, fctm, is_page=False, depth=depth + 1)
                                    finally:
                                        if og != (0, 0):
                                            visited_stack.discard(og)

                                if new_xos is None:
                                    new_res = (
                                        pikepdf.Dictionary(orig_res)
                                        if isinstance(orig_res, pikepdf.Dictionary)
                                        else pikepdf.Dictionary()
                                    )
                                    new_xos = (
                                        pikepdf.Dictionary(orig_xos)
                                        if isinstance(orig_xos, pikepdf.Dictionary)
                                        else pikepdf.Dictionary()
                                    )
                                    new_res["/XObject"] = new_xos
                                    owner["/Resources"] = new_res

                                nm_str = str(nm)
                                if nm_str not in bound_keys:
                                    new_xos[nm] = clone
                                    bound_keys.add(nm_str)
                                    out.append(it)
                                else:
                                    fresh_nm, clip_counter = _next_unique_name(new_xos, "ClipFm", clip_counter)
                                    new_xos[fresh_nm] = clone
                                    bound_keys.add(str(fresh_nm))
                                    out.append(pikepdf.ContentStreamInstruction([fresh_nm], pikepdf.Operator("Do")))
                                    changed = True
                                idx += 1
                                continue
                            out.append(it)
                            idx += 1
                            continue
                        out.append(it)
                        idx += 1

                    if changed:
                        bs = pikepdf.unparse_content_stream(out)
                        if is_page:
                            pg.obj["/Contents"] = pdf.make_stream(bs)
                        else:
                            owner.write(bs)

                process_owner(pg.obj, _MAT_ID, is_page=True, depth=0)

            bio = io.BytesIO()
            pdf.save(bio)
            return bio.getvalue(), stripped_ortho_clips, has_non_ortho

    b_ref, _, _ = load_and_expand("ref")
    b_out, outer_ortho_clips, outer_has_non_ortho = load_and_expand("outer")
    b_all, _, _ = load_and_expand("all")

    def eval_buf(b: bytes, zoom: float) -> Tuple[np.ndarray, str, pymupdf.Matrix]:
        d = pymupdf.open("pdf", b)
        p = d[page_idx]
        pix = p.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()
        txt = p.get_text("text", clip=pymupdf.INFINITE_RECT())
        tm = p.transformation_matrix
        d.close()
        return arr, txt, tm

    exp_w = max(1.0, exp_box[2] - exp_box[0])
    exp_h = max(1.0, exp_box[3] - exp_box[1])
    zoom = min(150.0 / 72.0, max_dim_px / max(exp_w, exp_h))

    rgb_ref, txt_ref, exp_tm = eval_buf(b_ref, zoom)
    rgb_out, txt_out, _ = eval_buf(b_out, zoom)
    rgb_all, txt_all, _ = eval_buf(b_all, zoom)

    abs_outer = np.abs(rgb_out.astype(np.int16) - rgb_ref.astype(np.int16))
    if (not outer_has_non_ortho) and outer_ortho_clips:
        clip_inter: Optional[Tuple[float, float, float, float]] = outer_ortho_clips[0]
        for rbox in outer_ortho_clips[1:]:
            clip_inter = _rect_intersect(clip_inter, rbox) if clip_inter else None
        if clip_inter is not None:
            mapped_pts = [
                pymupdf.Point(px, py) * exp_tm
                for px, py in (
                    (clip_inter[0], clip_inter[1]),
                    (clip_inter[2], clip_inter[1]),
                    (clip_inter[0], clip_inter[3]),
                    (clip_inter[2], clip_inter[3]),
                )
            ]
            cx0 = max(0, int(math.ceil(min(pt.x for pt in mapped_pts) * zoom + 2.0)))
            cy0 = max(0, int(math.ceil(min(pt.y for pt in mapped_pts) * zoom + 2.0)))
            cx1 = min(abs_outer.shape[1], int(math.floor(max(pt.x for pt in mapped_pts) * zoom - 2.0)))
            cy1 = min(abs_outer.shape[0], int(math.floor(max(pt.y for pt in mapped_pts) * zoom - 2.0)))
            if cx1 > cx0 and cy1 > cy0:
                ink_ref = np.min(rgb_ref, axis=2) < 252
                ink_out = np.min(rgb_out, axis=2) < 252
                edge = _dilate8(ink_ref) & _dilate8(ink_out)
                edge_roi = edge[cy0:cy1, cx0:cx1]
                roi = abs_outer[cy0:cy1, cx0:cx1]
                pix_max = np.max(roi, axis=2)
                suppress = ((~edge_roi) & (pix_max <= aa_max)) | (edge_roi & (pix_max <= edge_aa_max))
                roi[suppress, :] = 0
    outer_max_diff = int(np.max(abs_outer))
    diff_all = np.max(np.abs(rgb_all.astype(np.int16) - rgb_ref.astype(np.int16)), axis=2) > 2

    # Compute pixel bounds corresponding to original MediaBox inside expanded render
    d_orig = pymupdf.open(pdf_path)
    orig_rect_td = d_orig[page_idx].rect
    a4_to_exp = (~d_orig[page_idx].transformation_matrix) * exp_tm
    d_orig.close()
    r_mb_exp = orig_rect_td * a4_to_exp
    ix0 = max(0, int(math.floor(r_mb_exp.x0 * zoom)))
    iy0 = max(0, int(math.floor(r_mb_exp.y0 * zoom)))
    ix1 = min(diff_all.shape[1], int(math.ceil(r_mb_exp.x1 * zoom)))
    iy1 = min(diff_all.shape[0], int(math.ceil(r_mb_exp.y1 * zoom)))

    outside_mask = diff_all.copy()
    if ix1 > ix0 and iy1 > iy0:
        outside_mask[iy0:iy1, ix0:ix1] = False
    outside_mb_changed_px = int(np.sum(outside_mask))
    inside_mb_changed_px = int(np.sum(diff_all)) - outside_mb_changed_px

    # Check AST operator parity before vs after outer and full W n strip
    ast_orig = original_ast
    if ast_orig is None:
        with pikepdf.open(pdf_path) as p_orig:
            ast_orig = _stream_ast_diagnostics(p_orig, page_idx, cfg=cfg)
    with pikepdf.open(io.BytesIO(b_out)) as p_out, pikepdf.open(io.BytesIO(b_all)) as p_all:
        ast_out = _clip_parity_counts(p_out.pages[page_idx].obj)
        ast_all = _clip_parity_counts(p_all.pages[page_idx].obj)

    # Check hidden text revealed
    new_chars_revealed = max(0, len(txt_all.strip()) - len(txt_ref.strip()))
    leaked_forbidden = [t for t in forbidden_tokens if (t in txt_all or t in txt_out)]

    return {
        "outer_clip_release_max_diff": outer_max_diff,
        "outside_mediabox_changed_px": outside_mb_changed_px,
        "inside_mediabox_changed_px": inside_mb_changed_px,
        "hidden_chars_revealed": new_chars_revealed,
        "leaked_forbidden_tokens": leaked_forbidden,
        "ast_paint_ops_before_after": [ast_orig["total_paint_ops"], ast_all["total_paint_ops"]],
        "ast_text_ops_before_after": [ast_orig["text_show_ops"], ast_all["text_show_ops"]],
        "ast_outer_paint_ops_before_after": [ast_orig["total_paint_ops"], ast_out["total_paint_ops"]],
        "ast_outer_text_ops_before_after": [ast_orig["text_show_ops"], ast_out["text_show_ops"]],
    }


# ---------------------------------------------------------------------------
# Subcommand 1: inspect
# ---------------------------------------------------------------------------
def _inspect_single_page(
    pdf_path: str, pdf: pikepdf.Pdf, page_idx: int, cfg: Dict[str, Any]
) -> Dict[str, Any]:
    font_info = inspect_and_fix_fonts(pdf, cfg, apply_fix=False, page_idx=page_idx)
    ast_info = _stream_ast_diagnostics(pdf, page_idx, cfg=cfg)
    typo_info = _inspect_typography_and_layout(pdf_path, cfg, page_idx=page_idx)
    clip_info = _verify_dynamic_clip_release(pdf_path, cfg, page_idx=page_idx, original_ast=ast_info)
    return {
        "page": page_idx + 1,
        "fonts": font_info["fonts"],
        "ast": ast_info,
        "typography_and_layout": typo_info,
        "clip_release": clip_info,
    }


def _check_single_panel_dimensions(
    page_size_pt: Sequence[float], cfg: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    lcfg = cfg.get("layout_and_drift", {})
    max_w_mm = float(lcfg.get("single_panel_max_width_mm", 200.0))
    max_h_mm = float(lcfg.get("single_panel_max_height_mm", 220.0))
    pt_to_mm = 25.4 / 72.0
    w_mm = round(float(page_size_pt[0]) * pt_to_mm, 2)
    h_mm = round(float(page_size_pt[1]) * pt_to_mm, 2)
    if w_mm >= max_w_mm - 1e-6 or h_mm >= max_h_mm - 1e-6:
        return {
            "width_mm": w_mm,
            "height_mm": h_mm,
            "max_width_mm": max_w_mm,
            "max_height_mm": max_h_mm,
            "message": f"Canvas size {w_mm}x{h_mm}mm reaches/exceeds single-panel limit ({max_w_mm}x{max_h_mm}mm); suspected full-page layout.",
        }
    return None


def run_inspect(
    pdf_path: str,
    cfg: Dict[str, Any],
    png_path: Optional[str] = None,
    *,
    single_panel: bool = False,
) -> Dict[str, Any]:
    with pikepdf.open(pdf_path) as pdf:
        page_count = len(pdf.pages)
        root_meta = {
            "catalog_pieceinfo": "/PieceInfo" in pdf.Root,
            "catalog_metadata": "/Metadata" in pdf.Root,
            "page_pieceinfo": any("/PieceInfo" in pg.obj for pg in pdf.pages),
            "page_count": page_count,
        }
        pages_out = [_inspect_single_page(pdf_path, pdf, idx, cfg) for idx in range(page_count)]

    single_panel_warnings: List[str] = []
    if single_panel:
        for idx, pg_rep in enumerate(pages_out):
            sp_warn = _check_single_panel_dimensions(pg_rep["typography_and_layout"]["page_size_pt"], cfg)
            if sp_warn:
                pfx = f"[Page {idx + 1}] " if page_count > 1 else ""
                single_panel_warnings.append(f"{pfx}{sp_warn['message']}")

    if png_path is not None and not os.path.isfile(png_path):
        raise FileNotFoundError(f"Required paired PNG does not exist: {png_path}")
    paired = None
    if png_path and os.path.exists(png_path):
        paired = compare_paired_png(pdf_path, png_path)

    all_fonts: List[Dict[str, Any]] = []
    for pg in pages_out:
        all_fonts.extend(pg["fonts"])
    p0 = pages_out[0]
    return {
        "file": os.path.abspath(pdf_path),
        "size_bytes": os.path.getsize(pdf_path),
        "metadata": root_meta,
        "fonts": all_fonts,
        "ast": p0["ast"],
        "typography_and_layout": p0["typography_and_layout"],
        "clip_release": p0["clip_release"],
        "paired_png": paired,
        "single_panel_check_enabled": bool(single_panel),
        "single_panel_warnings": single_panel_warnings,
        "pages": pages_out,
    }


# ---------------------------------------------------------------------------
# Subcommand 2: sanitize (Safe Structural Normalization, ZERO Semantic Rewrites)
# ---------------------------------------------------------------------------
def _strip_metadata(pdf: pikepdf.Pdf) -> int:
    removed = 0
    for key in ("/Metadata", "/PieceInfo", "/OCProperties", "/PageLabels"):
        if key in pdf.Root:
            del pdf.Root[key]
            removed += 1
    if "/Info" in pdf.trailer:
        del pdf.trailer["/Info"]
        removed += 1
    for page in pdf.pages:
        for key in ("/Metadata", "/PieceInfo", "/Thumb", "/LastModified", "/B"):
            if key in page.obj:
                del page.obj[key]
                removed += 1
    return removed


def _compute_form_bbox_info(
    owner: pikepdf.Object, base_ctm: Tuple[float, float, float, float, float, float]
) -> Tuple[Optional[Tuple[float, float, float, float]], bool]:
    """Compute vector/image bounding box and detect whether text operators appear in `owner`."""
    try:
        insts = pikepdf.parse_content_stream(owner)
    except Exception:
        return None, True
    xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
    stack = [{"ctm": base_ctm}]
    pending_pts: List[Tuple[float, float]] = []
    bb: Optional[Tuple[float, float, float, float]] = None
    has_text = False

    for item in insts:
        top = stack[-1]
        if isinstance(item, pikepdf.ContentStreamInlineImage):
            cbox = _bbox_pts([_apply_mat(top["ctm"], u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
            bb = _rect_union(bb, cbox)
            continue
        op = str(item.operator)
        args = item.operands
        if op == "q":
            stack.append({"ctm": top["ctm"]})
        elif op == "Q":
            if len(stack) > 1:
                stack.pop()
            pending_pts.clear()
        elif op == "cm" and len(args) == 6:
            top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
        elif op in _PATH_BUILD_OPS:
            nums = [float(v) for v in args]
            if op == "re" and len(nums) == 4:
                x, y, w, h = nums
                for cx, cy in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
                    pending_pts.append(_apply_mat(top["ctm"], cx, cy))
            else:
                for i in range(0, len(nums) - 1, 2):
                    pending_pts.append(_apply_mat(top["ctm"], nums[i], nums[i + 1]))
        elif op in _PAINT_ALL_OPS:
            bb = _rect_union(bb, _bbox_pts(pending_pts))
            pending_pts.clear()
        elif op == "n":
            pending_pts.clear()
        elif op == "Do" and len(args) >= 1:
            xo = xos.get(args[0])
            if isinstance(xo, pikepdf.Stream):
                if str(xo.get("/Subtype")) == "/Image":
                    cbox = _bbox_pts([_apply_mat(top["ctm"], u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                    bb = _rect_union(bb, cbox)
                elif str(xo.get("/Subtype")) == "/Form":
                    fb = _get_box(xo, "/BBox")
                    fm = _get_matrix(xo, "/Matrix")
                    fc = _mat_mul(fm, top["ctm"])
                    cbox = _bbox_pts([_apply_mat(fc, u, v) for u, v in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))])
                    bb = _rect_union(bb, cbox)
        elif op in _TEXT_SHOW_OPS:
            has_text = True
    return bb, has_text


def _compute_stream_geom_bbox(
    owner: pikepdf.Object, base_ctm: Tuple[float, float, float, float, float, float]
) -> Optional[Tuple[float, float, float, float]]:
    return _compute_form_bbox_info(owner, base_ctm)[0]


_RESOURCE_CATS = ("/Font", "/ColorSpace", "/ExtGState", "/Pattern", "/Shading", "/Properties", "/XObject")


def _copy_res_entry(dst_pdf: pikepdf.Pdf, val: Any, cache: Dict[Tuple[int, int], Any]) -> Any:
    if isinstance(val, pikepdf.Object) and val.is_indirect:
        og = val.objgen
        if og in cache:
            return cache[og]
        cloned = dst_pdf.copy_foreign(val)
        cache[og] = cloned
        return cloned
    if isinstance(val, pikepdf.Dictionary):
        return pikepdf.Dictionary({k: _copy_res_entry(dst_pdf, v, cache) for k, v in val.items()})
    if isinstance(val, pikepdf.Array):
        return pikepdf.Array([_copy_res_entry(dst_pdf, v, cache) for v in val])
    return val


def _extract_isolated_form_text_bbox(
    form: pikepdf.Stream,
    ref_box: Tuple[float, float, float, float],
    ancestor_owners: Optional[Sequence[pikepdf.Object]] = None,
) -> Optional[Tuple[float, float, float, float]]:
    """Render Form XObject in isolation (identity Matrix) with recursive multi-level ancestor Resource inheritance."""
    text_bb: Optional[Tuple[float, float, float, float]] = None
    try:
        with pikepdf.new() as iso:
            w = max(10.0, ref_box[2] - ref_box[0])
            h = max(10.0, ref_box[3] - ref_box[1])
            pg = iso.add_blank_page(page_size=(w, h))
            pg.obj["/MediaBox"] = pikepdf.Array(list(ref_box))
            copied = iso.copy_foreign(form)
            copied["/Matrix"] = pikepdf.Array([1, 0, 0, 1, 0, 0])

            # Merge 2 levels deep (/Font, /ColorSpace, ...) oldest->closest ancestor, child overrides parent
            cache: Dict[Tuple[int, int], Any] = {}
            if "/Resources" not in copied or not isinstance(copied["/Resources"], pikepdf.Dictionary):
                copied["/Resources"] = pikepdf.Dictionary()
            c_res = copied["/Resources"]
            merged_inherited: Dict[str, Dict[str, Any]] = {}
            for anc in ancestor_owners or ():
                ares = anc.get("/Resources")
                if not isinstance(ares, pikepdf.Dictionary):
                    continue
                for cat in _RESOURCE_CATS:
                    sub = ares.get(cat)
                    if not isinstance(sub, pikepdf.Dictionary):
                        continue
                    cat_map = merged_inherited.setdefault(cat, {})
                    for rk, rv in sub.items():
                        if cat == "/XObject" and form.objgen != (0, 0) and getattr(rv, "objgen", None) == form.objgen:
                            continue
                        cat_map[str(rk)] = rv

            pg_res = pikepdf.Dictionary()
            for cat in _RESOURCE_CATS:
                own_sub = c_res.get(cat)
                if own_sub is not None and not isinstance(own_sub, pikepdf.Dictionary):
                    own_sub = None
                inh_map = merged_inherited.get(cat, {})
                if inh_map and own_sub is None:
                    own_sub = pikepdf.Dictionary()
                    c_res[cat] = own_sub
                if own_sub is not None:
                    for rk_str, rv in inh_map.items():
                        rk_name = pikepdf.Name(rk_str if rk_str.startswith("/") else f"/{rk_str}")
                        if rk_name not in own_sub:
                            own_sub[rk_name] = _copy_res_entry(iso, rv, cache)
                    if cat == "/XObject":
                        pg_xos = pikepdf.Dictionary({k: v for k, v in own_sub.items()})
                        pg_xos["/Iso"] = copied
                        pg_res["/XObject"] = pg_xos
                    else:
                        pg_res[cat] = own_sub

            if "/XObject" not in pg_res:
                pg_res["/XObject"] = pikepdf.Dictionary({"/Iso": copied})
            pg.obj["/Resources"] = pg_res
            pg.obj["/Contents"] = iso.make_stream(b"/Iso Do")
            bio = io.BytesIO()
            iso.save(bio)
        doc = pymupdf.open("pdf", bio.getvalue())
        p = doc[0]
        inv_tm = ~p.transformation_matrix
        for blk in p.get_text("rawdict").get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                for sp in ln.get("spans", []):
                    chars = [c for c in sp.get("chars", []) if str(c.get("c", "")).strip()]
                    rects = [pymupdf.Rect(c["bbox"]) for c in chars] if chars else (
                        [pymupdf.Rect(sp["bbox"])] if sp.get("text", "").strip() else []
                    )
                    for cr in rects:
                        if cr.is_empty:
                            continue
                        r_pdf = cr * inv_tm
                        tb = (min(r_pdf.x0, r_pdf.x1), min(r_pdf.y0, r_pdf.y1), max(r_pdf.x0, r_pdf.x1), max(r_pdf.y0, r_pdf.y1))
                        text_bb = _rect_union(text_bb, tb)
        doc.close()
    except Exception:
        return None
    return text_bb


def _compute_all_page_form_ref_counts(pdf: pikepdf.Pdf) -> Dict[Tuple[int, int], int]:
    """Count Form XObject resource references across all pages and unique Forms."""
    ref_counts: Dict[Tuple[int, int], int] = {}
    visited_owners: Set[Tuple[int, int]] = set()
    for pg in pdf.pages:
        for label, owner in _iter_reachable_owners(pg):
            og = owner.objgen
            if label != "Page" and og != (0, 0):
                if og in visited_owners:
                    continue
                visited_owners.add(og)
            xos = _res_subdict(owner, "/XObject")
            if xos:
                for _, v in xos.items():
                    if isinstance(v, pikepdf.Stream) and str(v.get("/Subtype", "")) == "/Form" and v.objgen != (0, 0):
                        ref_counts[v.objgen] = ref_counts.get(v.objgen, 0) + 1
    return ref_counts


def _iter_reachable_owners_postorder(page: pikepdf.Page) -> List[Tuple[str, pikepdf.Object]]:
    """Return nested Forms bottom-up (children before parent, excluding Page) without duplicates."""
    seen: Set[Tuple[int, int]] = set()
    post: List[Tuple[str, pikepdf.Object]] = []

    def dfs(owner: pikepdf.Object, lbl: str, is_page: bool) -> None:
        if not is_page:
            og = owner.objgen
            if og != (0, 0):
                if og in seen:
                    return
                seen.add(og)
        xos = _res_subdict(owner, "/XObject")
        if xos:
            for k, v in xos.items():
                if isinstance(v, pikepdf.Stream) and str(v.get("/Subtype")) == "/Form":
                    dfs(v, f"{lbl}{k}" if not is_page else str(k), False)
        if not is_page:
            post.append((f"Form:{lbl}", owner))

    dfs(page.obj, "Page", True)
    return post


def _iter_reachable_owners_postorder_with_ancestors(
    page: pikepdf.Page,
) -> List[Tuple[str, pikepdf.Object, List[pikepdf.Object]]]:
    """Return nested owners bottom-up with full ancestor chains ([Page, ..., direct_parent])."""
    seen: Set[Tuple[int, int]] = set()
    post: List[Tuple[str, pikepdf.Object, List[pikepdf.Object]]] = []

    def dfs(owner: pikepdf.Object, lbl: str, ancestors: List[pikepdf.Object], is_page: bool) -> None:
        if not is_page:
            og = owner.objgen
            if og != (0, 0):
                if og in seen:
                    return
                seen.add(og)
        xos = _res_subdict(owner, "/XObject")
        child_anc = ancestors + [owner]
        if xos:
            for k, v in xos.items():
                if isinstance(v, pikepdf.Stream) and str(v.get("/Subtype")) == "/Form":
                    dfs(v, f"{lbl}{k}" if not is_page else str(k), child_anc, False)
        if not is_page:
            post.append((f"Form:{lbl}", owner, ancestors))

    dfs(page.obj, "Page", [], True)
    return post


def _strip_full_box_clips_in_form(form: pikepdf.Stream, full_box: Tuple[float, float, float, float]) -> bool:
    """Remove redundant full-Form-BBox `re W[*] n` clip commands from inside a Form stream."""
    try:
        insts = pikepdf.parse_content_stream(form)
    except Exception:
        return False
    out: List[Any] = []
    changed = False
    i = 0
    while i < len(insts):
        if (
            i + 2 < len(insts)
            and not isinstance(insts[i], pikepdf.ContentStreamInlineImage)
            and str(insts[i].operator) == "re"
            and len(insts[i].operands) == 4
            and str(insts[i + 1].operator) in ("W", "W*")
            and str(insts[i + 2].operator) == "n"
        ):
            rx, ry, rw, rh = (float(v) for v in insts[i].operands)
            rb = (min(rx, rx + rw), min(ry, ry + rh), max(rx, rx + rw), max(ry, ry + rh))
            if (
                abs(rb[0] - full_box[0]) < 1.0
                and abs(rb[1] - full_box[1]) < 1.0
                and abs(rb[2] - full_box[2]) < 1.0
                and abs(rb[3] - full_box[3]) < 1.0
            ):
                changed = True
                i += 3
                continue
        out.append(insts[i])
        i += 1
    if changed:
        form.write(pikepdf.unparse_content_stream(out))
    return changed


def _clone_stream_in_pdf(pdf: pikepdf.Pdf, src: pikepdf.Stream) -> pikepdf.Stream:
    """Create an independent indirect stream clone inside the same pikepdf.Pdf."""
    cloned = pdf.make_stream(bytes(src.read_bytes()))
    for key in list(src.keys()):
        if str(key) in ("/Length", "/Filter", "/DecodeParms"):
            continue
        if str(key) == "/Resources" and isinstance(src[key], pikepdf.Dictionary):
            res_copy = pikepdf.Dictionary()
            for r_k, r_v in src[key].items():
                res_copy[r_k] = pikepdf.Dictionary(r_v) if isinstance(r_v, pikepdf.Dictionary) else r_v
            cloned[key] = res_copy
        else:
            cloned[key] = src[key]
    return cloned


def _tighten_oversized_form_bboxes(
    pdf: pikepdf.Pdf,
    page_idx: Optional[int] = None,
    global_ref_counts: Optional[Dict[Tuple[int, int], int]] = None,
    *,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
) -> int:
    """Tighten bloated Form /BBox bottom-up (including isolated text bbox union) while preserving clip bounds."""
    page_indices = [page_idx] if page_idx is not None else list(range(len(pdf.pages)))
    ref_counts = global_ref_counts if global_ref_counts is not None else _compute_all_page_form_ref_counts(pdf)
    tightened = 0

    for p_idx in page_indices:
        page = pdf.pages[p_idx]
        pctx = _collect_preserved_context(page, preserve_xobjects, preserve_regions_td)
        pres_any = pctx["preserved_any_objgens"]
        pres_names = pctx["preserve_names"]
        page_mb = _get_box(page.obj, "/MediaBox")
        page_area = max(1.0, _rect_area(page_mb))

        # Bottom-up order ensures nested child Forms tighten before parent Form reads their BBox
        ordered_owners = _iter_reachable_owners_postorder_with_ancestors(page) + [("Page", page.obj, [])]
        for _, owner, owner_ancestors in ordered_owners:
            if owner is not page.obj and owner.objgen in pres_any:
                continue
            xos = _res_subdict(owner, "/XObject")
            if not xos:
                continue
            for k in list(xos.keys()):
                v = xos[k]
                if not isinstance(v, pikepdf.Stream) or str(v.get("/Subtype")) != "/Form":
                    continue
                if str(k) in pres_names or v.objgen in pres_any:
                    continue
                if str(k).lstrip("/").startswith("fzFrm"):
                    continue
                old_bb = _get_box(v, "/BBox")
                if _rect_area(old_bb) <= 0.75 * page_area:
                    continue
                geom_bb, has_text = _compute_form_bbox_info(v, _MAT_ID)
                raw_bb = geom_bb
                if has_text:
                    txt_bb = _extract_isolated_form_text_bbox(v, old_bb, ancestor_owners=owner_ancestors + [owner])
                    if txt_bb is None:
                        continue
                    raw_bb = _rect_union(raw_bb, txt_bb)
                if raw_bb is None:
                    continue
                inter_bb = _rect_intersect((raw_bb[0] - 1.5, raw_bb[1] - 1.5, raw_bb[2] + 1.5, raw_bb[3] + 1.5), old_bb)
                if inter_bb is None or _rect_area(inter_bb) >= 0.85 * _rect_area(old_bb):
                    continue

                if ref_counts.get(v.objgen, 0) > 1:
                    v = _clone_stream_in_pdf(pdf, v)
                    xos[k] = v

                _strip_full_box_clips_in_form(v, old_bb)

                # Check overshoot against un-padded `raw_bb` so safety padding never triggers spurious clips
                exceeds = (
                    raw_bb[0] < old_bb[0] - 0.1
                    or raw_bb[1] < old_bb[1] - 0.1
                    or raw_bb[2] > old_bb[2] + 0.1
                    or raw_bb[3] > old_bb[3] + 0.1
                )
                if exceeds:
                    orig_insts = pikepdf.parse_content_stream(v)
                    pref = [
                        pikepdf.ContentStreamInstruction([], pikepdf.Operator("q")),
                        pikepdf.ContentStreamInstruction(
                            [old_bb[0], old_bb[1], old_bb[2] - old_bb[0], old_bb[3] - old_bb[1]],
                            pikepdf.Operator("re"),
                        ),
                        pikepdf.ContentStreamInstruction([], pikepdf.Operator("W")),
                        pikepdf.ContentStreamInstruction([], pikepdf.Operator("n")),
                    ]
                    suff = [pikepdf.ContentStreamInstruction([], pikepdf.Operator("Q"))]
                    v.write(pikepdf.unparse_content_stream(pref + orig_insts + suff))

                v["/BBox"] = pikepdf.Array([round(x, 4) for x in inter_bb])
                tightened += 1
    return tightened


def _unwrap_fzfrm_wrappers(
    pdf: pikepdf.Pdf,
    page_idx: int = 0,
    *,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
) -> int:
    """Replace outer single-child `/fzFrm*` wrappers cleanly preserving wrapper cm, child Matrix, and BBox."""
    page = pdf.pages[page_idx]
    page_xos = _res_subdict(page.obj, "/XObject")
    if not page_xos:
        return 0
    pres_names = _normalize_xobject_names(preserve_xobjects)
    pres_rects = [_topdown_to_pdf_rect(page.obj, r) for r in (preserve_regions_td or ())]
    insts = pikepdf.parse_content_stream(page.obj)
    out: List[Any] = []
    unwrapped = 0
    counter = 1
    ctm_stack: List[Tuple[float, float, float, float, float, float]] = [_MAT_ID]

    for item in insts:
        if not isinstance(item, pikepdf.ContentStreamInlineImage):
            iop = str(item.operator)
            if iop == "q":
                ctm_stack.append(ctm_stack[-1])
            elif iop == "Q" and len(ctm_stack) > 1:
                ctm_stack.pop()
            elif iop == "cm" and len(item.operands) == 6:
                ctm_stack[-1] = _mat_mul([float(v) for v in item.operands], ctm_stack[-1])
        if not isinstance(item, pikepdf.ContentStreamInlineImage) and str(item.operator) == "Do" and len(item.operands) == 1:
            nm = item.operands[0]
            if str(nm) not in pres_names and str(nm).lstrip("/").startswith("fzFrm") and nm in page_xos:
                wrapper = page_xos[nm]
                if isinstance(wrapper, pikepdf.Stream) and str(wrapper.get("/Subtype", "")) == "/Form":
                    wb_chk = _get_box(wrapper, "/BBox")
                    wm_chk = _get_matrix(wrapper, "/Matrix")
                    w_ctm = _mat_mul(wm_chk, ctm_stack[-1])
                    w_pbb = _bbox_pts([
                        _apply_mat(w_ctm, cx, cy)
                        for cx, cy in ((wb_chk[0], wb_chk[1]), (wb_chk[2], wb_chk[1]), (wb_chk[0], wb_chk[3]), (wb_chk[2], wb_chk[3]))
                    ])
                    if _rect_preserved(w_pbb, pres_rects, min_overlap_ratio=0.80):
                        out.append(item)
                        continue
                if (
                    isinstance(wrapper, pikepdf.Stream)
                    and str(wrapper.get("/Subtype", "")) == "/Form"
                    and "/Group" not in wrapper
                    and "/ExtGState" not in (wrapper.get("/Resources") or {})
                ):
                    w_insts = pikepdf.parse_content_stream(wrapper)
                    w_xos = _res_subdict(wrapper, "/XObject") or pikepdf.Dictionary()
                    valid_wrapper = True
                    stack = [_MAT_ID]
                    inner_cm: Optional[Tuple[float, float, float, float, float, float]] = None
                    child_nm = None
                    do_count = 0
                    for wit in w_insts:
                        if isinstance(wit, pikepdf.ContentStreamInlineImage):
                            valid_wrapper = False
                            break
                        wop = str(wit.operator)
                        if wop == "q":
                            stack.append(stack[-1])
                        elif wop == "Q":
                            if len(stack) > 1:
                                stack.pop()
                        elif wop == "cm" and len(wit.operands) == 6:
                            stack[-1] = _mat_mul([float(v) for v in wit.operands], stack[-1])
                        elif wop == "Do" and len(wit.operands) == 1:
                            do_count += 1
                            child_nm = wit.operands[0]
                            inner_cm = stack[-1]
                        else:
                            valid_wrapper = False
                            break

                    if valid_wrapper and do_count == 1 and inner_cm is not None and child_nm in w_xos:
                        raw_child = w_xos[child_nm]
                        if isinstance(raw_child, pikepdf.Stream) and str(raw_child.get("/Subtype", "")) == "/Form":
                            child_mat = _get_matrix(raw_child, "/Matrix")
                            child_to_wrap = _mat_mul(child_mat, inner_cm)
                            inv = _mat_inv(child_to_wrap)
                            if inv is not None:
                                wb = _get_box(wrapper, "/BBox")
                                cb = _get_box(raw_child, "/BBox")
                                cbox_in_wrap = _bbox_pts([
                                    _apply_mat(child_to_wrap, cx, cy)
                                    for cx, cy in ((cb[0], cb[1]), (cb[2], cb[1]), (cb[0], cb[3]), (cb[2], cb[3]))
                                ])
                                is_axis_aligned = abs(child_to_wrap[1]) < 1e-6 and abs(child_to_wrap[2]) < 1e-6
                                wb_contains_cb = bool(
                                    cbox_in_wrap
                                    and cbox_in_wrap[0] >= wb[0] - 1e-3
                                    and cbox_in_wrap[1] >= wb[1] - 1e-3
                                    and cbox_in_wrap[2] <= wb[2] + 1e-3
                                    and cbox_in_wrap[3] <= wb[3] + 1e-3
                                )
                                if is_axis_aligned or wb_contains_cb:
                                    wb_in_child = _bbox_pts([
                                        _apply_mat(inv, x, y)
                                        for x, y in ((wb[0], wb[1]), (wb[2], wb[1]), (wb[0], wb[3]), (wb[2], wb[3]))
                                    ])
                                    tight_bb = cb if wb_contains_cb else _rect_intersect(cb, wb_in_child)
                                    if tight_bb is not None:
                                        child_form = _clone_stream_in_pdf(pdf, raw_child)
                                        child_form["/BBox"] = pikepdf.Array([round(x, 4) for x in tight_bb])
                                        fresh_nm, counter = _next_unique_name(page_xos, "PanelFm", counter)
                                        page_xos[fresh_nm] = child_form
                                        wmat = _get_matrix(wrapper, "/Matrix")
                                        out.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("q")))
                                        if wmat != _MAT_ID:
                                            out.append(pikepdf.ContentStreamInstruction(list(wmat), pikepdf.Operator("cm")))
                                        for wit in w_insts:
                                            if not isinstance(wit, pikepdf.ContentStreamInlineImage) and str(wit.operator) == "Do":
                                                out.append(pikepdf.ContentStreamInstruction([fresh_nm], pikepdf.Operator("Do")))
                                            else:
                                                out.append(wit)
                                        out.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("Q")))
                                        unwrapped += 1
                                        continue
        out.append(item)

    if unwrapped:
        page.obj["/Contents"] = pdf.make_stream(pikepdf.unparse_content_stream(out))
    return unwrapped


_LEAF_WRAP_SAFE_OPS = {"cm", "g", "G", "rg", "RG", "k", "K", "w", "d", "j", "J", "M", "i"}


def _match_leaf_form_unit(
    insts: List[Any],
    start_idx: int,
    eligible: Dict[str, Tuple[List[Any], Tuple[float, float, float, float, float, float], Tuple[float, float, float, float]]],
) -> Optional[Tuple[int, List[Any], List[Any], Tuple[float, float, float, float]]]:
    """Match `/Leaf Do` or `q <cm/scalar-style ops> /Leaf Do Q` and return unit instructions + series-space BBox."""
    item = insts[start_idx]
    if isinstance(item, pikepdf.ContentStreamInlineImage):
        return None
    op = str(item.operator)
    if op == "Do" and len(item.operands) == 1:
        nm = str(item.operands[0])
        if nm in eligible:
            body, fm, fb = eligible[nm]
            ubb = _bbox_pts([
                _apply_mat(fm, cx, cy)
                for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))
            ]) or fb
            return start_idx + 1, [item], list(body), ubb
        return None

    if op == "q":
        unit_cm = _MAT_ID
        prefix_ops: List[Any] = []
        matched_nm: Optional[str] = None
        limit = min(len(insts), start_idx + 24)
        j = start_idx + 1
        while j < limit:
            it = insts[j]
            if isinstance(it, pikepdf.ContentStreamInlineImage):
                return None
            sop = str(it.operator)
            if sop == "Q":
                if matched_nm is not None:
                    body, fm, fb = eligible[matched_nm]
                    full_ctm = _mat_mul(fm, unit_cm)
                    ubb = _bbox_pts([
                        _apply_mat(full_ctm, cx, cy)
                        for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))
                    ]) or fb
                    orig_slice = insts[start_idx : j + 1]
                    inner_insts = [insts[start_idx]] + prefix_ops + list(body) + [it]
                    return j + 1, orig_slice, inner_insts, ubb
                return None
            if matched_nm is not None:
                # Require Q right after matched Do so side effects cannot leak
                return None
            if sop == "Do" and len(it.operands) == 1:
                nm = str(it.operands[0])
                if nm in eligible:
                    matched_nm = nm
                    j += 1
                    continue
                return None
            if sop in _LEAF_WRAP_SAFE_OPS:
                if sop == "cm" and len(it.operands) == 6:
                    unit_cm = _mat_mul([float(v) for v in it.operands], unit_cm)
                prefix_ops.append(it)
                j += 1
                continue
            return None
    return None


def _bundle_leaf_forms_in_owner(
    pdf: pikepdf.Pdf,
    owner: pikepdf.Object,
    is_page: bool,
    series_counter: List[int],
    *,
    preserve_names: Optional[Set[str]] = None,
    preserved_objgens: Optional[Set[Tuple[int, int]]] = None,
) -> int:
    """Group consecutive single-shape `/K false` leaf Forms directly inside `owner`."""
    owner_xos = _res_subdict(owner, "/XObject")
    if not owner_xos:
        return 0
    try:
        insts = pikepdf.parse_content_stream(owner)
    except Exception:
        return 0

    p_names = preserve_names or set()
    p_ogs = preserved_objgens or set()
    eligible: Dict[str, Tuple[List[Any], Tuple[float, float, float, float, float, float], Tuple[float, float, float, float]]] = {}
    for k, v in list(owner_xos.items()):
        if str(k) in p_names or str(k).lstrip("/").startswith("SeriesGrp_"):
            continue
        if not isinstance(v, pikepdf.Stream) or str(v.get("/Subtype")) != "/Form":
            continue
        if v.objgen in p_ogs:
            continue
        grp = v.get("/Group")
        if isinstance(grp, pikepdf.Dictionary) and str(grp.get("/K", "")) in ("true", "True"):
            continue
        res = v.get("/Resources")
        if isinstance(res, pikepdf.Dictionary):
            if any(rk in res for rk in ("/XObject", "/Font", "/Pattern", "/Shading", "/ColorSpace", "/Properties")):
                continue
        sub_insts = pikepdf.parse_content_stream(v)
        if any(
            isinstance(it, pikepdf.ContentStreamInlineImage) or str(it.operator) in ("BT", "Do", "sh")
            for it in sub_insts
        ):
            continue
        gss = _res_subdict(v, "/ExtGState") or pikepdf.Dictionary()
        if any(
            "/ca" in g and float(g["/ca"]) < 1.0
            or "/CA" in g and float(g["/CA"]) < 1.0
            or "/BM" in g and str(g["/BM"]) != "/Normal"
            for g in gss.values() if isinstance(g, pikepdf.Dictionary)
        ):
            continue
        cleaned = [
            it for it in sub_insts
            if not (not isinstance(it, pikepdf.ContentStreamInlineImage) and str(it.operator) == "gs" and len(it.operands) == 1 and it.operands[0] in gss)
        ]
        fb = _get_box(v, "/BBox")
        gbb = _compute_stream_geom_bbox(v, _MAT_ID)
        needs_clip = bool(gbb and (gbb[0] < fb[0] - 0.1 or gbb[1] < fb[1] - 0.1 or gbb[2] > fb[2] + 0.1 or gbb[3] > fb[3] + 0.1))
        body: List[Any] = [pikepdf.ContentStreamInstruction([], pikepdf.Operator("q"))]
        fm = _get_matrix(v, "/Matrix")
        if fm != _MAT_ID:
            body.append(pikepdf.ContentStreamInstruction(list(fm), pikepdf.Operator("cm")))
        if needs_clip:
            body.extend([
                pikepdf.ContentStreamInstruction([fb[0], fb[1], fb[2] - fb[0], fb[3] - fb[1]], pikepdf.Operator("re")),
                pikepdf.ContentStreamInstruction([], pikepdf.Operator("W")),
                pikepdf.ContentStreamInstruction([], pikepdf.Operator("n")),
            ])
        body.extend(cleaned)
        body.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("Q")))
        eligible[str(k)] = (body, fm, fb)

    if len(eligible) < 2:
        return 0

    out: List[Any] = []
    pending_units: List[Tuple[List[Any], List[Any], Tuple[float, float, float, float]]] = []
    inlined_total = 0

    def flush_series() -> None:
        nonlocal pending_units, inlined_total
        if not pending_units:
            return
        if len(pending_units) < 2:
            for orig_slice, _, _ in pending_units:
                out.extend(orig_slice)
            pending_units = []
            return
        cur_series: List[Any] = []
        cur_bbox: Optional[Tuple[float, float, float, float]] = None
        for _, inner_insts, ubb in pending_units:
            cur_series.extend(inner_insts)
            cur_bbox = _rect_union(cur_bbox, ubb)
        assert cur_bbox is not None
        sname, next_cnt = _next_unique_name(owner_xos, "SeriesGrp", series_counter[0])
        series_counter[0] = next_cnt
        sform = pdf.make_stream(pikepdf.unparse_content_stream(cur_series))
        sform["/Type"] = pikepdf.Name("/XObject")
        sform["/Subtype"] = pikepdf.Name("/Form")
        sform["/FormType"] = 1
        sform["/BBox"] = pikepdf.Array([round(v, 4) for v in cur_bbox])
        owner_xos[sname] = sform
        out.append(pikepdf.ContentStreamInstruction([sname], pikepdf.Operator("Do")))
        inlined_total += len(pending_units)
        pending_units = []

    idx = 0
    while idx < len(insts):
        matched = _match_leaf_form_unit(insts, idx, eligible)
        if matched is not None:
            next_idx, orig_slice, inner_insts, ubb = matched
            pending_units.append((orig_slice, inner_insts, ubb))
            idx = next_idx
            continue
        flush_series()
        out.append(insts[idx])
        idx += 1
    flush_series()

    if inlined_total:
        bs = pikepdf.unparse_content_stream(out)
        if is_page:
            owner["/Contents"] = pdf.make_stream(bs)
        else:
            owner.write(bs)
    return inlined_total


def bundle_leaf_forms_by_series(
    pdf: pikepdf.Pdf,
    page_idx: Optional[int] = None,
    visited_owners: Optional[Set[Tuple[int, int]]] = None,
    *,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
) -> int:
    """Recursively group consecutive single-shape `/K false` leaf Forms across Page and nested sub-Forms."""
    seen = visited_owners if visited_owners is not None else set()
    page_indices = [page_idx] if page_idx is not None else list(range(len(pdf.pages)))
    series_counter = [1]
    total = 0
    for p_idx in page_indices:
        pctx = _collect_preserved_context(pdf.pages[p_idx], preserve_xobjects, preserve_regions_td)
        pres_any = pctx["preserved_any_objgens"]
        pres_names = pctx["preserve_names"]
        for label, owner in _iter_reachable_owners(pdf.pages[p_idx]):
            is_page = label == "Page"
            if not is_page:
                og = owner.objgen
                if og != (0, 0):
                    if og in seen or og in pres_any:
                        continue
                    seen.add(og)
            total += _bundle_leaf_forms_in_owner(
                pdf, owner, is_page, series_counter, preserve_names=pres_names, preserved_objgens=pres_any
            )
    return total


def subset_and_merge_pdfs(
    host_pdf_path: str,
    overlay_placements: Sequence[Tuple[str, Tuple[float, float, float, float]]],
    out_pdf_path: str,
) -> None:
    """Two-stage font-safe merge: subset host fonts first in PyMuPDF, then merge overlays via pikepdf AST.

    Prevents PyMuPDF `subset_fonts()` from zeroing `/Widths` of pre-subsetted WinAnsi external Forms.
    """
    ensure_writable_target(out_pdf_path)
    host_doc = pymupdf.open(host_pdf_path)
    host_doc.subset_fonts(verbose=False)
    host_bytes = host_doc.tobytes(garbage=4, deflate=True, clean=True)
    host_doc.close()

    with pikepdf.open(io.BytesIO(host_bytes)) as main_pdf:
        page = main_pdf.pages[0]
        if "/Resources" not in page.obj:
            page.obj["/Resources"] = pikepdf.Dictionary()
        if "/XObject" not in page.obj["/Resources"]:
            page.obj["/Resources"]["/XObject"] = pikepdf.Dictionary()
        xos = page.obj["/Resources"]["/XObject"]
        insts = pikepdf.parse_content_stream(page.obj)

        for idx, (ov_path, dst_pdf_box) in enumerate(overlay_placements, start=1):
            with pikepdf.open(ov_path) as ov_pdf:
                ov_pg = ov_pdf.pages[0]
                ov_mb = _get_box(ov_pg.obj, "/MediaBox")
                form_obj = ov_pg.as_form_xobject(handle_transformations=True)
                copied_form = main_pdf.copy_foreign(form_obj)
                nm = pikepdf.Name(f"/MergedExt_{idx}")
                xos[nm] = copied_form

                sx = (dst_pdf_box[2] - dst_pdf_box[0]) / max(1e-6, (ov_mb[2] - ov_mb[0]))
                sy = (dst_pdf_box[3] - dst_pdf_box[1]) / max(1e-6, (ov_mb[3] - ov_mb[1]))
                tx = dst_pdf_box[0] - ov_mb[0] * sx
                ty = dst_pdf_box[1] - ov_mb[1] * sy

                insts.extend([
                    pikepdf.ContentStreamInstruction([], pikepdf.Operator("q")),
                    pikepdf.ContentStreamInstruction([sx, 0, 0, sy, tx, ty], pikepdf.Operator("cm")),
                    pikepdf.ContentStreamInstruction([nm], pikepdf.Operator("Do")),
                    pikepdf.ContentStreamInstruction([], pikepdf.Operator("Q")),
                ])

        page.obj["/Contents"] = main_pdf.make_stream(pikepdf.unparse_content_stream(insts))
        inspect_and_fix_fonts(main_pdf, load_profile(None), apply_fix=True)
        atomic_save_pdf(main_pdf, out_pdf_path)


def _doc_placed_form_counts(pdf: pikepdf.Pdf) -> Dict[Tuple[int, int], int]:
    """Count total placement invocations across all pages for each indirect Form objgen."""
    counts: Dict[Tuple[int, int], int] = {}
    for pg in pdf.pages:
        for og, ctms in _iter_placed_form_ctms(pg).items():
            counts[og] = counts.get(og, 0) + len(ctms)
    return counts


def _convert_pure_k_cmyk_to_gray(
    pdf: pikepdf.Pdf,
    page_idx: Optional[int] = None,
    visited_owners: Optional[Set[Tuple[int, int]]] = None,
    *,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
    clone_cache: Optional[Dict[Tuple[Tuple[int, int], Tuple[Any, ...]], Tuple[pikepdf.Stream, bool, int]]] = None,
    doc_og_counts: Optional[Dict[Tuple[int, int], int]] = None,
) -> int:
    """Losslessly convert pure-K DeviceCMYK ops (`C=M=Y=0`) to DeviceGray (`1.0 - K` `g`/`G`).

    Colored CMYK ops (`C/M/Y > 0`) are untouched; any subsequent non-pure-K `sc`/`scn` restores `/DeviceCMYK`.
    """
    seen = visited_owners if visited_owners is not None else set()
    page_indices = [page_idx] if page_idx is not None else list(range(len(pdf.pages)))
    if doc_og_counts is None:
        doc_og_counts = _doc_placed_form_counts(pdf)
    if clone_cache is None:
        clone_cache = {}
    converted = 0

    def _default_k_frame(ctm: Tuple[float, float, float, float, float, float]) -> Dict[str, Any]:
        return {
            "ctm": ctm,
            "fill_cs": "Gray", "stroke_cs": "Gray",
            "fill_cs_op": None, "stroke_cs_op": None,
            "fill_dirty": False, "stroke_dirty": False,
            "fill_pending": False, "stroke_pending": False,
            "fill_orig_ops": [], "stroke_orig_ops": [],
            "fill_conv_ops": [], "stroke_conv_ops": [],
            "fill_emitted": None, "stroke_emitted": None,
            "fill_conv_count": 0, "stroke_conv_count": 0,
            "tf_name": None, "tf_size": 10.0, "tl": 0.0, "th": 1.0,
        }

    def _copy_k_frame(top: Dict[str, Any]) -> Dict[str, Any]:
        fr = dict(top)
        for rk in ("fill_orig_ops", "stroke_orig_ops", "fill_conv_ops", "stroke_conv_ops"):
            fr[rk] = list(top[rk])
        return fr

    for p_idx in page_indices:
        page = pdf.pages[p_idx]
        pctx = _collect_preserved_context(page, preserve_xobjects, preserve_regions_td)
        pres_names = pctx["preserve_names"]
        pres_any = pctx["preserved_any_objgens"]
        pres_rects = pctx["preserve_rects_pdf"]

        def process_owner(
            owner: pikepdf.Object,
            is_page: bool,
            base_ctm: Tuple[float, float, float, float, float, float],
            init_frame: Dict[str, Any],
            depth: int,
        ) -> bool:
            nonlocal converted
            if depth > 8:
                return False
            og = owner.objgen
            if not is_page and og != (0, 0) and not pres_rects and doc_og_counts.get(og, 1) <= 1:
                if og in pres_any or og in seen:
                    return False
                seen.add(og)
            try:
                insts = pikepdf.parse_content_stream(owner)
            except Exception:
                return False
            xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
            fdict = _res_subdict(owner, "/Font") or pikepdf.Dictionary()
            fmetas = {str(fn): _parse_font_style_info(fo, ()) for fn, fo in fdict.items() if isinstance(fo, pikepdf.Dictionary)}

            stack: List[Dict[str, Any]] = [_copy_k_frame(init_frame)]
            stack[0]["ctm"] = base_ctm
            out: List[Any] = []
            pending_insts: List[Any] = []
            pending_cmds: List[Tuple[str, List[float]]] = []
            pending_clips: List[Any] = []
            in_bt = False
            bt_tm = _MAT_ID
            bt_tlm = _MAT_ID
            owner_changed = False
            form_counter = 1

            def flush_role(top: Dict[str, Any], role: str, want_orig: bool) -> None:
                nonlocal converted, owner_changed
                if not top[f"{role}_pending"]:
                    return
                want = "orig" if want_orig else "conv"
                if top[f"{role}_emitted"] != want:
                    out.extend(top[f"{role}_{want}_ops"])
                    top[f"{role}_emitted"] = want
                    if not want_orig and top[f"{role}_conv_count"] > 0:
                        converted += int(top[f"{role}_conv_count"])
                        owner_changed = True

            for item in insts:
                if isinstance(item, pikepdf.ContentStreamInlineImage):
                    if pending_insts or pending_clips:
                        out.extend(pending_insts)
                        out.extend(pending_clips)
                        pending_insts.clear()
                        pending_cmds.clear()
                        pending_clips.clear()
                    out.append(item)
                    continue
                top = stack[-1]
                op = str(item.operator)
                args = item.operands

                if op == "q":
                    stack.append(_copy_k_frame(top))
                    out.append(item)
                elif op == "Q":
                    if len(stack) > 1:
                        stack.pop()
                    pending_insts.clear()
                    pending_cmds.clear()
                    pending_clips.clear()
                    out.append(item)
                elif op == "cm" and len(args) == 6:
                    top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
                    out.append(item)
                elif op == "BT":
                    in_bt = True
                    bt_tm = bt_tlm = _MAT_ID
                    out.append(item)
                elif op == "ET":
                    in_bt = False
                    out.append(item)
                elif op == "Tf" and len(args) >= 2:
                    top["tf_name"] = str(args[0])
                    top["tf_size"] = float(args[1])
                    out.append(item)
                elif op == "TL" and args:
                    top["tl"] = float(args[0])
                    out.append(item)
                elif op == "Tz" and args:
                    top["th"] = float(args[0]) / 100.0
                    out.append(item)
                elif in_bt and op == "Tm" and len(args) == 6:
                    bt_tm = bt_tlm = tuple(float(v) for v in args)  # type: ignore[assignment]
                    out.append(item)
                elif in_bt and op in ("Td", "TD") and len(args) == 2:
                    if op == "TD":
                        top["tl"] = -float(args[1])
                    bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, float(args[0]), float(args[1])), bt_tlm)
                    out.append(item)
                elif in_bt and op == "T*":
                    bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -top["tl"]), bt_tlm)
                    out.append(item)
                elif in_bt and op in _TEXT_SHOW_OPS:
                    if op in ("'", '"'):
                        bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -top["tl"]), bt_tlm)
                    if pres_rects:
                        orig = _apply_mat(_mat_mul(bt_tm, top["ctm"]), 0.0, 0.0)
                        is_pres_t = _rect_preserved((orig[0], orig[1], orig[0], orig[1]), pres_rects)
                        flush_role(top, "fill", is_pres_t)
                        flush_role(top, "stroke", is_pres_t)
                    out.append(item)
                    adv_pt = _compute_show_op_adv_em(op, args, fmetas.get(top["tf_name"] or "")) * abs(float(top["tf_size"])) * float(top["th"])
                    if abs(adv_pt) > 1e-6:
                        bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, adv_pt, 0.0), bt_tm)
                elif pres_rects and op in _PATH_BUILD_OPS:
                    pending_insts.append(item)
                    pending_cmds.append((op, [float(v) for v in args]))
                elif pres_rects and op in ("W", "W*"):
                    pending_clips.append(item)
                elif pres_rects and op == "n":
                    out.extend(pending_insts)
                    out.extend(pending_clips)
                    out.append(item)
                    pending_insts.clear()
                    pending_cmds.clear()
                    pending_clips.clear()
                elif pres_rects and op in _PAINT_ALL_OPS:
                    pbox = _path_cmds_bbox(pending_cmds, top["ctm"])
                    is_pres_p = _rect_preserved(pbox, pres_rects, min_overlap_ratio=0.5)
                    if op in _PAINT_FILL_OPS or op in ("B", "B*", "b", "b*"):
                        flush_role(top, "fill", is_pres_p)
                    if op in _PAINT_STROKE_OPS:
                        flush_role(top, "stroke", is_pres_p)
                    out.extend(pending_insts)
                    out.extend(pending_clips)
                    out.append(item)
                    pending_insts.clear()
                    pending_cmds.clear()
                    pending_clips.clear()
                elif op in ("cs", "CS") and len(args) >= 1:
                    k_role = "fill" if op == "cs" else "stroke"
                    cs_fam = _colorspace_family(owner, args[0])
                    top[f"{k_role}_cs"] = cs_fam
                    top[f"{k_role}_cs_op"] = args[0]
                    top[f"{k_role}_dirty"] = False
                    if pres_rects and cs_fam == "CMYK":
                        top[f"{k_role}_orig_ops"] = [item]
                        top[f"{k_role}_conv_ops"] = [item]
                        top[f"{k_role}_emitted"] = None
                        top[f"{k_role}_pending"] = True
                        top[f"{k_role}_conv_count"] = 0
                    else:
                        top[f"{k_role}_pending"] = False
                        top[f"{k_role}_orig_ops"] = []
                        top[f"{k_role}_conv_ops"] = []
                        top[f"{k_role}_emitted"] = None
                        top[f"{k_role}_conv_count"] = 0
                        out.append(item)
                elif op in ("g", "G", "rg", "RG"):
                    k_role = "fill" if op.islower() else "stroke"
                    is_gray = op in ("g", "G")
                    top[f"{k_role}_cs"] = "Gray" if is_gray else "RGB"
                    top[f"{k_role}_cs_op"] = pikepdf.Name("/DeviceGray" if is_gray else "/DeviceRGB")
                    top[f"{k_role}_dirty"] = False
                    top[f"{k_role}_pending"] = False
                    top[f"{k_role}_orig_ops"] = []
                    top[f"{k_role}_conv_ops"] = []
                    top[f"{k_role}_emitted"] = None
                    top[f"{k_role}_conv_count"] = 0
                    out.append(item)
                elif op in ("k", "K") and len(args) == 4:
                    k_role = "fill" if op == "k" else "stroke"
                    c, m, y, kv = (float(v) for v in args)
                    if abs(c) < 1e-6 and abs(m) < 1e-6 and abs(y) < 1e-6 and -1e-6 <= kv <= 1.0 + 1e-6:
                        gray_v = round(max(0.0, min(1.0, 1.0 - kv)), 6)
                        g_inst = pikepdf.ContentStreamInstruction([gray_v], pikepdf.Operator("g" if op == "k" else "G"))
                        top[f"{k_role}_cs"] = "Gray"
                        top[f"{k_role}_cs_op"] = pikepdf.Name("/DeviceCMYK")
                        top[f"{k_role}_dirty"] = True
                        if pres_rects:
                            top[f"{k_role}_orig_ops"] = [item]
                            top[f"{k_role}_conv_ops"] = [g_inst]
                            top[f"{k_role}_emitted"] = None
                            top[f"{k_role}_pending"] = True
                            top[f"{k_role}_conv_count"] = 1
                        else:
                            out.append(g_inst)
                            converted += 1
                            owner_changed = True
                    else:
                        top[f"{k_role}_cs"] = "CMYK"
                        top[f"{k_role}_cs_op"] = pikepdf.Name("/DeviceCMYK")
                        top[f"{k_role}_dirty"] = False
                        top[f"{k_role}_pending"] = False
                        top[f"{k_role}_orig_ops"] = []
                        top[f"{k_role}_conv_ops"] = []
                        top[f"{k_role}_emitted"] = None
                        top[f"{k_role}_conv_count"] = 0
                        out.append(item)
                elif op in ("sc", "SC", "scn", "SCN"):
                    k_role = "fill" if op.islower() else "stroke"
                    num_vals = [float(v) for v in args if isinstance(v, (int, float, Decimal))]
                    intended_cs = (
                        _colorspace_family(owner, top[f"{k_role}_cs_op"])
                        if (top[f"{k_role}_dirty"] and top[f"{k_role}_cs_op"] is not None)
                        else top[f"{k_role}_cs"]
                    )
                    if intended_cs == "CMYK" and len(num_vals) == 4:
                        c, m, y, kv = num_vals
                        if abs(c) < 1e-6 and abs(m) < 1e-6 and abs(y) < 1e-6 and -1e-6 <= kv <= 1.0 + 1e-6:
                            gray_v = round(max(0.0, min(1.0, 1.0 - kv)), 6)
                            g_inst = pikepdf.ContentStreamInstruction([gray_v], pikepdf.Operator("g" if op.islower() else "G"))
                            top[f"{k_role}_cs"] = "Gray"
                            top[f"{k_role}_dirty"] = True
                            if pres_rects:
                                cs_pre = (
                                    [pikepdf.ContentStreamInstruction([top[f"{k_role}_cs_op"]], pikepdf.Operator("cs" if op.islower() else "CS"))]
                                    if top[f"{k_role}_cs_op"] is not None
                                    else []
                                )
                                top[f"{k_role}_orig_ops"] = cs_pre + [item]
                                top[f"{k_role}_conv_ops"] = [g_inst]
                                top[f"{k_role}_emitted"] = None
                                top[f"{k_role}_pending"] = True
                                top[f"{k_role}_conv_count"] = 1
                            else:
                                out.append(g_inst)
                                converted += 1
                                owner_changed = True
                            continue
                    if pres_rects and top[f"{k_role}_pending"]:
                        if top[f"{k_role}_emitted"] != "orig" and top[f"{k_role}_cs_op"] is not None:
                            out.append(pikepdf.ContentStreamInstruction([top[f"{k_role}_cs_op"]], pikepdf.Operator("cs" if op.islower() else "CS")))
                    elif top[f"{k_role}_dirty"] and top[f"{k_role}_cs_op"] is not None:
                        out.append(
                            pikepdf.ContentStreamInstruction(
                                [top[f"{k_role}_cs_op"]],
                                pikepdf.Operator("cs" if op.islower() else "CS"),
                            )
                        )
                    top[f"{k_role}_cs"] = _colorspace_family(owner, top[f"{k_role}_cs_op"]) if top[f"{k_role}_cs_op"] is not None else top[f"{k_role}_cs"]
                    top[f"{k_role}_dirty"] = False
                    top[f"{k_role}_pending"] = False
                    top[f"{k_role}_orig_ops"] = []
                    top[f"{k_role}_conv_ops"] = []
                    top[f"{k_role}_emitted"] = None
                    top[f"{k_role}_conv_count"] = 0
                    out.append(item)
                elif op == "Do" and args:
                    nm = str(args[0])
                    xo = xos.get(args[0])
                    if isinstance(xo, pikepdf.Stream):
                        stype = str(xo.get("/Subtype", ""))
                        if stype == "/Image" and pres_rects and bool(xo.get("/ImageMask", False)):
                            ibox = _bbox_pts([_apply_mat(top["ctm"], u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                            flush_role(top, "fill", _rect_preserved(ibox, pres_rects, min_overlap_ratio=0.5))
                        elif stype == "/Form":
                            fm = _get_matrix(xo, "/Matrix")
                            fctm = _mat_mul(fm, top["ctm"])
                            fb = _get_box(xo, "/BBox")
                            pbb = _bbox_pts([_apply_mat(fctm, cx, cy) for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))])
                            is_pres_fm = (nm in pres_names) or (xo.objgen in pres_any) or _rect_preserved(pbb, pres_rects, min_overlap_ratio=0.80)
                            if pres_rects:
                                flush_role(top, "fill", is_pres_fm)
                                flush_role(top, "stroke", is_pres_fm)
                            if not is_pres_fm:
                                xog = xo.objgen
                                is_shared = xog != (0, 0) and doc_og_counts.get(xog, 1) > 1
                                if not is_shared and not pres_rects:
                                    process_owner(xo, False, fctm, top, depth + 1)
                                else:
                                    csig = (
                                        top["fill_cs"], top["fill_dirty"], bool(top["fill_pending"]), top["fill_emitted"],
                                        top["stroke_cs"], top["stroke_dirty"], bool(top["stroke_pending"]), top["stroke_emitted"],
                                        tuple(round(v, 4) for v in fctm) if pres_rects else (),
                                    )
                                    ckey = (xog, csig)
                                    if xog != (0, 0) and ckey in clone_cache:
                                        txo, c_mod, c_cnt = clone_cache[ckey]
                                        converted += int(c_cnt)
                                        if c_mod and txo.objgen != xog:
                                            fnm, form_counter = _next_unique_name(xos, "GrayFm", form_counter)
                                            xos[fnm] = txo
                                            out.append(pikepdf.ContentStreamInstruction([fnm], pikepdf.Operator("Do")))
                                            owner_changed = True
                                            continue
                                    else:
                                        prev_conv = converted
                                        txo = _clone_stream_in_pdf(pdf, xo) if is_shared else xo
                                        c_mod = process_owner(txo, False, fctm, top, depth + 1)
                                        d_conv = converted - prev_conv
                                        if xog != (0, 0):
                                            clone_cache[ckey] = (txo, c_mod, d_conv)
                                        if c_mod and txo.objgen != xog:
                                            fnm, form_counter = _next_unique_name(xos, "GrayFm", form_counter)
                                            xos[fnm] = txo
                                            out.append(pikepdf.ContentStreamInstruction([fnm], pikepdf.Operator("Do")))
                                            owner_changed = True
                                            continue
                    out.append(item)
                else:
                    out.append(item)

            if owner_changed:
                bs = pikepdf.unparse_content_stream(out)
                if is_page:
                    page.obj["/Contents"] = pdf.make_stream(bs)
                else:
                    owner.write(bs)
            return owner_changed

        process_owner(page.obj, True, _MAT_ID, _default_k_frame(_MAT_ID), 0)
    return converted


def _remove_bottom_white_backdrops_in_pdf(
    pdf: pikepdf.Pdf,
    page_idx: int,
    cfg: Dict[str, Any],
    rgb_ref: np.ndarray,
    processed_owners: Optional[Set[Tuple[int, int]]] = None,
    *,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
) -> int:
    """Strip bottommost unstroked pure-white rects covering >= coverage_ratio page/art union cleanly in memory."""
    wcfg = cfg["white_background"]
    min_cov = float(wcfg["auto_strip_min_coverage_ratio"])
    max_diff_allowed = int(wcfg["max_pixel_diff_after_strip"])

    ast_pre = _stream_ast_diagnostics(pdf, page_idx, cfg=cfg)
    page = pdf.pages[page_idx]
    pctx = _collect_preserved_context(page, preserve_xobjects, preserve_regions_td)
    pres_any = pctx["preserved_any_objgens"]
    pres_rects = pctx["preserve_rects_pdf"]
    page_mb = _get_box(page.obj, "/MediaBox")
    page_area = max(1.0, _rect_area(page_mb))
    art_bb = tuple(ast_pre["artwork_union_bbox"]) if ast_pre["artwork_union_bbox"] else page_mb
    art_area = max(1.0, _rect_area(art_bb))

    seen = processed_owners if processed_owners is not None else set()
    removed = 0
    for owner_label, owner in _iter_reachable_owners(page):
        if owner_label != "Page":
            og = owner.objgen
            if og != (0, 0):
                if og in seen or og in pres_any:
                    continue
                seen.add(og)
        try:
            insts = pikepdf.parse_content_stream(owner)
        except Exception:
            continue

        stack = [{"ctm": _MAT_ID, "fill_cs": "Gray", "fill_vals": [0.0]}]
        pending_segs: List[Tuple[str, List[float]]] = []
        pending_start_idx: Optional[int] = None
        seen_non_white = False
        remove_ranges: List[Tuple[int, int]] = []

        for idx, it in enumerate(insts):
            if isinstance(it, pikepdf.ContentStreamInlineImage):
                seen_non_white = True
                pending_segs.clear()
                pending_start_idx = None
                continue
            top = stack[-1]
            op = str(it.operator)
            args = it.operands
            if op == "q":
                stack.append({"ctm": top["ctm"], "fill_cs": top["fill_cs"], "fill_vals": list(top["fill_vals"])})
                pending_segs.clear()
                pending_start_idx = None
            elif op == "Q":
                if len(stack) > 1:
                    stack.pop()
                pending_segs.clear()
                pending_start_idx = None
            elif op == "cm" and len(args) == 6:
                top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
            elif op == "g":
                top["fill_cs"], top["fill_vals"] = "Gray", [float(v) for v in args]
            elif op == "rg":
                top["fill_cs"], top["fill_vals"] = "RGB", [float(v) for v in args]
            elif op == "k":
                top["fill_cs"], top["fill_vals"] = "CMYK", [float(v) for v in args]
            elif op == "cs" and len(args) >= 1:
                top["fill_cs"] = _colorspace_family(owner, args[0])
            elif op in ("sc", "scn"):
                top["fill_vals"] = [float(v) for v in args if isinstance(v, (int, float, Decimal))]
            elif op in _PATH_BUILD_OPS:
                if pending_start_idx is None:
                    pending_start_idx = idx
                pending_segs.append((op, [float(v) for v in args]))
            elif op in ("W", "W*", "n"):
                pending_segs.clear()
                pending_start_idx = None
            elif op in _PAINT_FILL_OPS:
                pts: List[Tuple[float, float]] = []
                for p_op, nums in pending_segs:
                    if p_op == "re" and len(nums) == 4:
                        x, y, w, h = nums
                        for cx, cy in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
                            pts.append(_apply_mat(top["ctm"], cx, cy))
                    else:
                        for j in range(0, len(nums) - 1, 2):
                            pts.append(_apply_mat(top["ctm"], nums[j], nums[j + 1]))
                pbox = _bbox_pts(pts)
                if (
                    not seen_non_white
                    and pbox is not None
                    and pending_start_idx is not None
                    and not _rect_preserved(pbox, pres_rects, min_overlap_ratio=0.5)
                    and _is_orthogonal_rect(pending_segs, top["ctm"])
                    and _is_white_color(top["fill_cs"], top["fill_vals"])
                ):
                    area = _rect_area(pbox)
                    if (area / page_area >= min_cov) or (area / art_area >= min_cov):
                        remove_ranges.append((pending_start_idx, idx + 1))
                else:
                    seen_non_white = True
                pending_segs.clear()
                pending_start_idx = None
            elif op in _PAINT_STROKE_OPS or op in _TEXT_SHOW_OPS:
                seen_non_white = True
                pending_segs.clear()
                pending_start_idx = None

        if remove_ranges:
            drop_indices = {k for s, e in remove_ranges for k in range(s, e)}
            cand_insts = [it for k, it in enumerate(insts) if k not in drop_indices]
            orig_bytes = pikepdf.unparse_content_stream(insts)
            cand_bytes = pikepdf.unparse_content_stream(cand_insts)
            if owner_label == "Page":
                page.obj["/Contents"] = pdf.make_stream(cand_bytes)
            else:
                owner.write(cand_bytes)

            bio = io.BytesIO()
            pdf.save(bio)
            chk_doc = pymupdf.open("pdf", bio.getvalue())
            pm_cur = chk_doc[page_idx].get_pixmap(dpi=300, alpha=False)
            rgb_cur = np.frombuffer(pm_cur.samples, dtype=np.uint8).reshape(pm_cur.height, pm_cur.width, 3)
            diff = int(np.max(np.abs(rgb_cur.astype(np.int16) - rgb_ref.astype(np.int16))))
            chk_doc.close()

            if diff <= max_diff_allowed:
                removed += len(remove_ranges)
            else:
                if owner_label == "Page":
                    page.obj["/Contents"] = pdf.make_stream(orig_bytes)
                else:
                    owner.write(orig_bytes)

    return removed


def _count_non_color_ast_ops(pdf: pikepdf.Pdf) -> Dict[str, int]:
    """Count non-color AST instructions across unique reachable streams on all pages."""
    counts = {"paint_ops": 0, "path_build_ops": 0, "text_show_ops": 0, "do_ops": 0, "clip_ops": 0, "inline_images": 0}
    seen: Set[Tuple[int, int]] = set()
    for page in pdf.pages:
        for label, owner in _iter_reachable_owners(page):
            if label != "Page":
                og = owner.objgen
                if og != (0, 0):
                    if og in seen:
                        continue
                    seen.add(og)
            try:
                insts = pikepdf.parse_content_stream(owner)
            except Exception:
                continue
            for item in insts:
                if isinstance(item, pikepdf.ContentStreamInlineImage):
                    counts["inline_images"] += 1
                    continue
                op = str(item.operator)
                if op in _PAINT_ALL_OPS:
                    counts["paint_ops"] += 1
                elif op in _PATH_BUILD_OPS:
                    counts["path_build_ops"] += 1
                elif op in _TEXT_SHOW_OPS:
                    counts["text_show_ops"] += 1
                elif op == "Do":
                    counts["do_ops"] += 1
                elif op in ("W", "W*"):
                    counts["clip_ops"] += 1
    return counts


def _dilate8(mask: np.ndarray) -> np.ndarray:
    padded = np.pad(mask, 1, mode="constant", constant_values=False)
    h, w = mask.shape
    out_m = mask.copy()
    for dy in range(3):
        for dx in range(3):
            out_m |= padded[dy : dy + h, dx : dx + w]
    return out_m


def _path_cmds_bbox(
    path_cmds: Sequence[Tuple[str, List[float]]],
    ctm: Tuple[float, float, float, float, float, float],
) -> Optional[Tuple[float, float, float, float]]:
    pts: List[Tuple[float, float]] = []
    for p_op, nums in path_cmds:
        if p_op == "re" and len(nums) == 4:
            x, y, w, h = nums
            for cx, cy in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
                pts.append(_apply_mat(ctm, cx, cy))
        else:
            for j in range(0, len(nums) - 1, 2):
                pts.append(_apply_mat(ctm, nums[j], nums[j + 1]))
    return _bbox_pts(pts)


def _clean_degenerate_tick_bars_in_owner(
    pdf: pikepdf.Pdf,
    page: pikepdf.Page,
    owner: pikepdf.Object,
    is_page: bool,
    *,
    base_ctms: Optional[Sequence[Tuple[float, float, float, float, float, float]]] = None,
    skip_re: bool = False,
    preserve_rects_pdf: Sequence[Tuple[float, float, float, float]] = (),
) -> Tuple[int, int, bool, Optional[bytes]]:
    """Rewrite collinear B/B*/b/b* tick paths to S/s and strip zero-area fill-only f/f*/F bars using page CTM."""
    try:
        insts = pikepdf.parse_content_stream(owner)
    except Exception:
        return (0, 0, False, None)

    placed_bases = list(base_ctms) if base_ctms else ([_MAT_ID] if is_page else [_get_matrix(owner, "/Matrix")])
    ctm_stack: List[Tuple[float, float, float, float, float, float]] = [_MAT_ID]
    out_insts: List[Any] = list(insts)
    drop_indices: Set[int] = set()
    pending_cmds: List[Tuple[str, List[float]]] = []
    pending_indices: List[int] = []
    just_clipped = False
    ticks_fixed = 0
    bars_removed = 0
    touched_re = False

    for idx, item in enumerate(insts):
        if isinstance(item, pikepdf.ContentStreamInlineImage):
            pending_cmds.clear()
            pending_indices.clear()
            just_clipped = False
            continue
        op = str(item.operator)
        if op == "q":
            ctm_stack.append(ctm_stack[-1])
            pending_cmds.clear()
            pending_indices.clear()
            just_clipped = False
        elif op == "Q":
            if len(ctm_stack) > 1:
                ctm_stack.pop()
            pending_cmds.clear()
            pending_indices.clear()
            just_clipped = False
        elif op == "cm" and len(item.operands) == 6:
            try:
                ctm_stack[-1] = _mat_mul([float(v) for v in item.operands], ctm_stack[-1])
            except (TypeError, ValueError):
                pass
            pending_cmds.clear()
            pending_indices.clear()
            just_clipped = False
        elif op in _PATH_BUILD_OPS:
            try:
                fargs = [float(a) for a in item.operands]
            except (TypeError, ValueError):
                pending_cmds.clear()
                pending_indices.clear()
                just_clipped = False
                continue
            pending_cmds.append((op, fargs))
            pending_indices.append(idx)
        elif op in ("W", "W*"):
            pending_cmds.clear()
            pending_indices.clear()
            just_clipped = True
        elif op in ("B", "B*", "b", "b*"):
            has_re = any(pop == "re" for pop, _ in pending_cmds)
            in_pres_reg = bool(
                preserve_rects_pdf
                and any(_rect_preserved(_path_cmds_bbox(pending_cmds, _mat_mul(ctm_stack[-1], bc)), preserve_rects_pdf) for bc in placed_bases)
            )
            if (
                not just_clipped
                and not in_pres_reg
                and not (skip_re and has_re)
                and all(_is_collinear_zero_area(pending_cmds, _mat_mul(ctm_stack[-1], bc)) for bc in placed_bases)
            ):
                new_op = "S" if op in ("B", "B*") else "s"
                out_insts[idx] = pikepdf.ContentStreamInstruction(item.operands, pikepdf.Operator(new_op))
                ticks_fixed += 1
                touched_re = touched_re or has_re
            pending_cmds.clear()
            pending_indices.clear()
            just_clipped = False
        elif op in ("f", "f*", "F"):
            has_re = any(pop == "re" for pop, _ in pending_cmds)
            in_pres_reg = bool(
                preserve_rects_pdf
                and any(_rect_preserved(_path_cmds_bbox(pending_cmds, _mat_mul(ctm_stack[-1], bc)), preserve_rects_pdf) for bc in placed_bases)
            )
            if (
                not just_clipped
                and not in_pres_reg
                and not (skip_re and has_re)
                and pending_indices
                and all(_is_collinear_zero_area(pending_cmds, _mat_mul(ctm_stack[-1], bc)) for bc in placed_bases)
            ):
                drop_indices.update(pending_indices)
                drop_indices.add(idx)
                bars_removed += 1
                touched_re = touched_re or has_re
            pending_cmds.clear()
            pending_indices.clear()
            just_clipped = False
        else:
            pending_cmds.clear()
            pending_indices.clear()
            just_clipped = False

    orig_bytes: Optional[bytes] = None
    if ticks_fixed > 0 or bars_removed > 0:
        orig_bytes = pikepdf.unparse_content_stream(insts)
        final_insts = [it for i, it in enumerate(out_insts) if i not in drop_indices]
        bs = pikepdf.unparse_content_stream(final_insts)
        if is_page:
            page.obj["/Contents"] = pdf.make_stream(bs)
        else:
            owner.write(bs)
    return (ticks_fixed, bars_removed, touched_re, orig_bytes)


def _clean_degenerate_tick_bars(
    pdf: pikepdf.Pdf,
    page_idx: Optional[int] = None,
    visited_owners: Optional[Set[Tuple[int, int]]] = None,
    rgb_refs: Optional[Sequence[np.ndarray]] = None,
    *,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
) -> Tuple[int, int]:
    """Clean Matplotlib B-tick artifacts and Illustrator degenerate zero-area f/F bars across pages."""
    seen = visited_owners if visited_owners is not None else set()
    global_placed_ctms: Dict[Tuple[int, int], List[Tuple[float, float, float, float, float, float]]] = {}
    for pg in pdf.pages:
        for og, ctms_list in _iter_placed_form_ctms(pg).items():
            global_placed_ctms.setdefault(og, []).extend(ctms_list)

    page_indices = [page_idx] if page_idx is not None else list(range(len(pdf.pages)))
    total_ticks = 0
    total_bars = 0
    for p_idx in page_indices:
        page = pdf.pages[p_idx]
        pctx = _collect_preserved_context(page, preserve_xobjects, preserve_regions_td)
        pres_any = pctx["preserved_any_objgens"]
        pres_rects = pctx["preserve_rects_pdf"]
        re_backups: List[Tuple[pikepdf.Object, bool, Sequence[Tuple[float, float, float, float, float, float]], bytes, int, int]] = []
        p_ticks = 0
        p_bars = 0
        for label, owner in _iter_reachable_owners(page):
            is_page = label == "Page"
            base_ctms: List[Tuple[float, float, float, float, float, float]] = [_MAT_ID]
            if not is_page:
                og = owner.objgen
                if og != (0, 0):
                    if og in seen or og in pres_any:
                        continue
                    seen.add(og)
                    base_ctms = global_placed_ctms.get(og) or [_get_matrix(owner, "/Matrix")]
                else:
                    base_ctms = [_get_matrix(owner, "/Matrix")]
            tf, br, touched_re, orig_b = _clean_degenerate_tick_bars_in_owner(
                pdf, page, owner, is_page, base_ctms=base_ctms, preserve_rects_pdf=pres_rects
            )
            p_ticks += tf
            p_bars += br
            if touched_re and orig_b is not None:
                re_backups.append((owner, is_page, base_ctms, orig_b, tf, br))

        if re_backups and rgb_refs is not None and p_idx < len(rgb_refs):
            bio_chk = io.BytesIO()
            pdf.save(bio_chk)
            doc_chk = pymupdf.open("pdf", bio_chk.getvalue())
            pm_chk = doc_chk[p_idx].get_pixmap(dpi=300, alpha=False)
            arr_chk = np.frombuffer(pm_chk.samples, dtype=np.uint8).reshape(pm_chk.height, pm_chk.width, 3).copy()
            doc_chk.close()
            ref_arr = rgb_refs[p_idx]
            diff = int(np.max(np.abs(arr_chk.astype(np.int16) - ref_arr.astype(np.int16)))) if arr_chk.shape == ref_arr.shape else 255
            if diff > 0:
                for owner, is_page, base_ctms, orig_b, tf_old, br_old in re_backups:
                    p_ticks -= tf_old
                    p_bars -= br_old
                    if is_page:
                        page.obj["/Contents"] = pdf.make_stream(orig_b)
                    else:
                        owner.write(orig_b)
                    tf2, br2, _, _ = _clean_degenerate_tick_bars_in_owner(
                        pdf, page, owner, is_page, base_ctms=base_ctms, skip_re=True, preserve_rects_pdf=pres_rects
                    )
                    p_ticks += tf2
                    p_bars += br2
        total_ticks += p_ticks
        total_bars += p_bars
    return (total_ticks, total_bars)


# ---------------------------------------------------------------------------
# Stage 2 Conditional Auto-Repair (CTM Baking, CMYK->sRGB, Type0/Mn, Stroke Quant)
# ---------------------------------------------------------------------------
_TTF_CACHE: Dict[Tuple[str, bool, bool], Optional[str]] = {}
_ICCMS_XFORM_CACHE: Dict[bytes, Any] = {}


def _unshared_xobject_dict(owner: pikepdf.Object) -> pikepdf.Dictionary:
    """Return an unshared mutable `/Resources[/XObject]` dictionary for `owner`."""
    res_cur = owner.get("/Resources")
    res_copy = pikepdf.Dictionary(res_cur) if isinstance(res_cur, pikepdf.Dictionary) else pikepdf.Dictionary()
    owner["/Resources"] = res_copy
    xod_cur = res_copy.get("/XObject")
    xod_copy = pikepdf.Dictionary(xod_cur) if isinstance(xod_cur, pikepdf.Dictionary) else pikepdf.Dictionary()
    res_copy["/XObject"] = xod_copy
    return xod_copy


def _detach_shared_preserved_forms(
    pdf: pikepdf.Pdf,
    page_idx: int,
    pctx: Dict[str, Any],
    extra_shared: Optional[Set[Tuple[int, int]]] = None,
) -> None:
    """Clone Forms shared between preserved & non-preserved placements before non-preserved edits."""
    shared = (pctx["preserved_any_objgens"] - pctx["preserved_only_objgens"]) | (
        set(extra_shared or ()) - pctx["preserved_any_objgens"]
    )
    if not shared:
        return
    p_names = pctx["preserve_names"]
    p_rects = pctx["preserve_rects_pdf"]
    page = pdf.pages[page_idx]

    def walk(owner: pikepdf.Object, is_page: bool, ctm: Tuple[float, float, float, float, float, float], in_pres: bool) -> None:
        try:
            insts = pikepdf.parse_content_stream(owner)
        except Exception:
            return
        xos = _res_subdict(owner, "/XObject")
        if not xos:
            return
        xos_w: Optional[pikepdf.Dictionary] = None
        stack = [ctm]
        changed = False
        out: List[Any] = []
        counter = 1
        for it in insts:
            if isinstance(it, pikepdf.ContentStreamInlineImage):
                out.append(it)
                continue
            op = str(it.operator)
            args = it.operands
            if op == "q":
                stack.append(stack[-1])
            elif op == "Q" and len(stack) > 1:
                stack.pop()
            elif op == "cm" and len(args) == 6:
                stack[-1] = _mat_mul([float(v) for v in args], stack[-1])
            elif op == "Do" and len(args) >= 1:
                nm = str(args[0])
                xo = xos.get(args[0])
                if isinstance(xo, pikepdf.Stream) and str(xo.get("/Subtype")) == "/Form":
                    fm = _get_matrix(xo, "/Matrix")
                    fctm = _mat_mul(fm, stack[-1])
                    fb = _get_box(xo, "/BBox")
                    pbb = _bbox_pts([_apply_mat(fctm, cx, cy) for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))])
                    is_pres = in_pres or (nm in p_names) or _rect_preserved(pbb, p_rects, min_overlap_ratio=0.80)
                    if not is_pres and xo.objgen in shared:
                        clone = _clone_stream_in_pdf(pdf, xo)
                        if xos_w is None:
                            xos_w = _unshared_xobject_dict(owner)
                        fresh_nm, counter = _next_unique_name(xos_w, "EditFm", counter)
                        xos_w[fresh_nm] = clone
                        out.append(pikepdf.ContentStreamInstruction([fresh_nm], pikepdf.Operator("Do")))
                        changed = True
                        walk(clone, False, fctm, False)
                        continue
                    walk(xo, False, fctm, is_pres)
            out.append(it)
        if changed:
            bs = pikepdf.unparse_content_stream(out)
            if is_page:
                page.obj["/Contents"] = pdf.make_stream(bs)
            else:
                owner.write(bs)

    walk(page.obj, True, _MAT_ID, False)


def _is_pure_vector_form(
    form_stream: pikepdf.Stream,
    depth: int = 0,
    visited: Optional[Set[Tuple[int, int]]] = None,
) -> bool:
    """True when Form contains only vector paths/clips (zero text, images, shadings, or patterns)."""
    if depth > 8:
        return False
    vis = visited if visited is not None else set()
    og = form_stream.objgen
    if og != (0, 0):
        if og in vis:
            return True
        vis.add(og)
    res = form_stream.get("/Resources")
    if isinstance(res, pikepdf.Dictionary):
        for rk in ("/Shading", "/Pattern"):
            if rk in res and res[rk]:
                return False
    try:
        insts = pikepdf.parse_content_stream(form_stream)
    except Exception:
        return False
    xos = _res_subdict(form_stream, "/XObject") or pikepdf.Dictionary()
    for it in insts:
        if isinstance(it, pikepdf.ContentStreamInlineImage):
            return False
        op = str(it.operator)
        if op in ("BT", "ET", "sh") or op in _TEXT_SHOW_OPS:
            return False
        if op in ("cs", "CS") and it.operands and _colorspace_family(form_stream, it.operands[0]) == "Pattern":
            return False
        if op == "Do" and it.operands:
            xo = xos.get(it.operands[0])
            if not isinstance(xo, pikepdf.Stream):
                return False
            sub = str(xo.get("/Subtype", ""))
            if sub == "/Image":
                return False
            if sub == "/Form":
                if not _is_pure_vector_form(xo, depth + 1, vis):
                    return False
            else:
                return False
    return True


def _form_has_internal_aniso_cm(
    form_stream: pikepdf.Stream,
    aniso_max: float,
    depth: int = 0,
    visited: Optional[Set[Tuple[int, int]]] = None,
) -> bool:
    if depth > 8:
        return False
    vis = visited if visited is not None else set()
    if form_stream.objgen != (0, 0):
        if form_stream.objgen in vis:
            return False
        vis.add(form_stream.objgen)
    try:
        insts = pikepdf.parse_content_stream(form_stream)
    except Exception:
        return False
    stack = [_MAT_ID]
    xos = _res_subdict(form_stream, "/XObject") or pikepdf.Dictionary()
    for it in insts:
        if isinstance(it, pikepdf.ContentStreamInlineImage):
            continue
        op = str(it.operator)
        if op == "q":
            stack.append(stack[-1])
        elif op == "Q" and len(stack) > 1:
            stack.pop()
        elif op == "cm" and len(it.operands) == 6:
            stack[-1] = _mat_mul([float(v) for v in it.operands], stack[-1])
            if _is_anisotropic(stack[-1], aniso_max):
                return True
        elif op == "Do" and it.operands:
            xo = xos.get(it.operands[0])
            if isinstance(xo, pikepdf.Stream) and str(xo.get("/Subtype")) == "/Form":
                if _form_has_internal_aniso_cm(xo, aniso_max, depth + 1, vis):
                    return True
    return False


def _transform_path_cmds(
    path_cmds: Sequence[Tuple[str, List[float]]],
    ctm: Tuple[float, float, float, float, float, float],
) -> Tuple[List[Any], int, List[Tuple[str, List[float]]]]:
    """Transform PDF path-building ops by affine `ctm`, expanding `re` to 4 edges if rotated/sheared."""
    a, b, c, d, _, _ = ctm
    is_ortho = (abs(b) < 1e-6 and abs(c) < 1e-6) or (abs(a) < 1e-6 and abs(d) < 1e-6)
    out_insts: List[Any] = []
    out_cmds: List[Tuple[str, List[float]]] = []
    re_expansions = 0

    for pop, nums in path_cmds:
        if pop == "re" and len(nums) == 4:
            x, y, w, h = nums
            if is_ortho:
                p0 = _apply_mat(ctm, x, y)
                p1 = _apply_mat(ctm, x + w, y + h)
                rx, ry = min(p0[0], p1[0]), min(p0[1], p1[1])
                rw, rh = abs(p1[0] - p0[0]), abs(p1[1] - p0[1])
                args = [rx, ry, rw, rh]
                out_insts.append(pikepdf.ContentStreamInstruction([_pdf_num(v, 7) for v in args], pikepdf.Operator("re")))
                out_cmds.append(("re", args))
            else:
                pts = [_apply_mat(ctm, cx, cy) for cx, cy in ((x, y), (x + w, y), (x + w, y + h), (x, y + h))]
                out_insts.append(pikepdf.ContentStreamInstruction([_pdf_num(pts[0][0], 7), _pdf_num(pts[0][1], 7)], pikepdf.Operator("m")))
                out_cmds.append(("m", [pts[0][0], pts[0][1]]))
                for px, py in pts[1:]:
                    out_insts.append(pikepdf.ContentStreamInstruction([_pdf_num(px, 7), _pdf_num(py, 7)], pikepdf.Operator("l")))
                    out_cmds.append(("l", [px, py]))
                out_insts.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("h")))
                out_cmds.append(("h", []))
                re_expansions += 1
        elif pop in ("m", "l", "c", "v", "y") and len(nums) >= 2:
            tnums: List[float] = []
            for i in range(0, len(nums) - 1, 2):
                px, py = _apply_mat(ctm, nums[i], nums[i + 1])
                tnums.extend([px, py])
            out_insts.append(pikepdf.ContentStreamInstruction([_pdf_num(v, 7) for v in tnums], pikepdf.Operator(pop)))
            out_cmds.append((pop, tnums))
        else:
            out_insts.append(pikepdf.ContentStreamInstruction([_pdf_num(v, 7) for v in nums], pikepdf.Operator(pop)))
            out_cmds.append((pop, list(nums)))
    return out_insts, re_expansions, out_cmds


def _bake_pure_vector_form_stream(
    pdf: pikepdf.Pdf,
    form_stream: pikepdf.Stream,
    m_bake: Tuple[float, float, float, float, float, float],
    init_lw: float,
    aniso_max: float,
    clone_cache: Dict[Tuple[Tuple[int, int], Tuple[float, ...]], Tuple[pikepdf.Stream, int, List[Any], List[Any]]],
) -> Tuple[int, List[Any], List[Any]]:
    """Bake `m_bake` and internal `cm`s directly into pure-vector `form_stream` coords & `/BBox`."""
    insts = pikepdf.parse_content_stream(form_stream)
    xos = _res_subdict(form_stream, "/XObject")
    gss = _res_subdict(form_stream, "/ExtGState") or pikepdf.Dictionary()
    stack: List[Dict[str, Any]] = [{
        "ctm": m_bake,
        "lw": init_lw,
        "emitted_lw": None,
        "dash": None,
        "emitted_dash": None,
        "CA": 1.0,
    }]
    pending_cmds: List[Tuple[str, List[float]]] = []
    pending_clip: Optional[str] = None
    out: List[Any] = []
    child_counter = 1
    local_re_exp = 0
    local_stroke_recs: List[Any] = []
    local_dashed_recs: List[Any] = []

    def flush_style_before_path(is_stroke: bool, cmds: Sequence[Tuple[str, List[float]]]) -> Tuple[float, float]:
        top = stack[-1]
        s_scale = _mat_scale(top["ctm"])
        eff_w = top["lw"] * s_scale
        if is_stroke and (top["emitted_lw"] is None or abs(eff_w - top["emitted_lw"]) > 1e-6):
            out.append(pikepdf.ContentStreamInstruction([_pdf_num(eff_w)], pikepdf.Operator("w")))
            top["emitted_lw"] = eff_w
        if is_stroke and top["dash"] is not None:
            d_arr, d_ph = top["dash"]
            d_scale = _path_dash_scale(cmds, top["ctm"], s_scale)
            scaled_arr = [round(v * d_scale, 5) for v in d_arr]
            scaled_ph = round(d_ph * d_scale, 5)
            cur_d = (tuple(scaled_arr), scaled_ph)
            if top["emitted_dash"] != cur_d:
                out.append(
                    pikepdf.ContentStreamInstruction(
                        [pikepdf.Array([_pdf_num(v, 5) for v in scaled_arr]), _pdf_num(scaled_ph, 5)],
                        pikepdf.Operator("d"),
                    )
                )
                top["emitted_dash"] = cur_d
        return s_scale, eff_w

    for it in insts:
        if isinstance(it, pikepdf.ContentStreamInlineImage):
            out.append(it)
            continue
        top = stack[-1]
        op = str(it.operator)
        args = it.operands

        if op == "q":
            stack.append({
                "ctm": top["ctm"],
                "lw": top["lw"],
                "emitted_lw": top["emitted_lw"],
                "dash": top["dash"],
                "emitted_dash": top["emitted_dash"],
                "CA": top["CA"],
            })
            out.append(it)
        elif op == "Q":
            if len(stack) > 1:
                stack.pop()
            pending_cmds.clear()
            pending_clip = None
            out.append(it)
        elif op == "cm" and len(args) == 6:
            top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
        elif op == "w" and args:
            top["lw"] = float(args[0])
        elif op == "d" and len(args) >= 2 and isinstance(args[0], pikepdf.Array):
            top["dash"] = ([float(v) for v in args[0]], float(args[1]))
        elif op == "gs" and args:
            gso = gss.get(args[0])
            if isinstance(gso, pikepdf.Dictionary):
                if "/CA" in gso:
                    top["CA"] = float(gso["/CA"])
                if "/LW" in gso:
                    top["lw"] = float(gso["/LW"])
                    top["emitted_lw"] = None
            out.append(it)
        elif op in _PATH_BUILD_OPS:
            pending_cmds.append((op, [float(v) for v in args]))
        elif op in ("W", "W*"):
            pending_clip = op
        elif op == "n" or op in _PAINT_ALL_OPS:
            is_stroke = op in _PAINT_STROKE_OPS
            _, eff_w = flush_style_before_path(is_stroke, pending_cmds)
            t_insts, re_exp, t_cmds = _transform_path_cmds(pending_cmds, top["ctm"])
            local_re_exp += re_exp
            out.extend(t_insts)
            if pending_clip:
                out.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator(pending_clip)))
            out.append(it)
            if is_stroke and top["CA"] > 0.0 and t_cmds:
                local_stroke_recs.append((t_cmds, _MAT_ID, eff_w))
                if top["dash"] is not None and top["dash"][0] and _is_anisotropic(top["ctm"], aniso_max):
                    s_max_ctm = _mat_svd_scales(top["ctm"])[0]
                    dash_period_pt = sum(abs(v) for v in top["dash"][0]) * s_max_ctm
                    local_dashed_recs.append((t_cmds, _MAT_ID, eff_w, dash_period_pt))
            pending_cmds.clear()
            pending_clip = None
        elif op == "Do" and args and xos is not None:
            xo = xos.get(args[0])
            if isinstance(xo, pikepdf.Stream) and str(xo.get("/Subtype")) == "/Form":
                fm = _get_matrix(xo, "/Matrix")
                child_m = _mat_mul(fm, top["ctm"])
                ckey = (xo.objgen, tuple(round(v, 5) for v in child_m), round(top["lw"], 5))
                if ckey in clone_cache:
                    cform, c_re, c_srecs, c_drecs = clone_cache[ckey]
                else:
                    cform = _clone_stream_in_pdf(pdf, xo)
                    c_re, c_srecs, c_drecs = _bake_pure_vector_form_stream(
                        pdf, cform, child_m, top["lw"], aniso_max, clone_cache
                    )
                    clone_cache[ckey] = (cform, c_re, c_srecs, c_drecs)
                local_re_exp += c_re
                local_stroke_recs.extend(c_srecs)
                local_dashed_recs.extend(c_drecs)
                if cform.objgen != xo.objgen:
                    fnm, child_counter = _next_unique_name(xos, "BakedSub", child_counter)
                    xos[fnm] = cform
                    out.append(pikepdf.ContentStreamInstruction([fnm], pikepdf.Operator("Do")))
                else:
                    out.append(it)
            else:
                out.append(it)
        else:
            out.append(it)

    old_fb = _get_box(form_stream, "/BBox")
    new_fb = _bbox_pts([
        _apply_mat(m_bake, cx, cy)
        for cx, cy in ((old_fb[0], old_fb[1]), (old_fb[2], old_fb[1]), (old_fb[0], old_fb[3]), (old_fb[2], old_fb[3]))
    ])
    if new_fb:
        form_stream["/BBox"] = pikepdf.Array([_pdf_num(v, 4) for v in new_fb])
    form_stream["/Matrix"] = pikepdf.Array([1, 0, 0, 1, 0, 0])
    form_stream.write(zlib.compress(pikepdf.unparse_content_stream(out), level=9), filter=pikepdf.Name("/FlateDecode"))
    return local_re_exp, local_stroke_recs, local_dashed_recs


def _can_neutralize_solo_cm(
    insts: Sequence[Any], do_idx: int, outer_ctm_before_q: Tuple[float, float, float, float, float, float]
) -> Optional[Tuple[int, int]]:
    """Return `(q_idx, Q_idx)` if `Do` is inside a solo `q <cm+> Do Q` under identity outer CTM."""
    if any(abs(outer_ctm_before_q[i] - _MAT_ID[i]) > 1e-6 for i in range(6)):
        return None
    if do_idx + 1 >= len(insts):
        return None
    q_end = do_idx + 1
    if isinstance(insts[q_end], pikepdf.ContentStreamInlineImage) or str(insts[q_end].operator) != "Q":
        return None
    k = do_idx - 1
    while k >= 0:
        it = insts[k]
        if isinstance(it, pikepdf.ContentStreamInlineImage):
            return None
        op = str(it.operator)
        if op == "q":
            return (k, q_end)
        if op != "cm":
            return None
        k -= 1
    return None


def _bake_anisotropic_pure_vector_forms(
    pdf: pikepdf.Pdf,
    page_idx: int,
    cfg: Dict[str, Any],
    pctx: Dict[str, Any],
    state: Dict[str, Any],
) -> int:
    """Bake anisotropic CTMs into pure-vector Form XObjects and reset placement/Form matrices to identity."""
    sq_cfg = cfg.get("geometry_and_color", {}).get("stroke_auto_quantize", {})
    if not bool(sq_cfg.get("bake_pure_vector_anisotropic_forms", True)):
        return 0
    aniso_max = float(sq_cfg.get("anisotropy_max_ratio", 0.02))
    page = pdf.pages[page_idx]
    pres_names = pctx["preserve_names"]
    pres_rects = pctx["preserve_rects_pdf"]
    pres_any = pctx["preserved_any_objgens"]
    clone_cache: Dict[Tuple[Tuple[int, int], Tuple[float, ...]], Tuple[pikepdf.Stream, int, List[Any], List[Any]]] = {}
    baked_count = 0
    doc_og_counts: Dict[Tuple[int, int], int] = {}
    for pg_chk in pdf.pages:
        for _og, _ctms in _iter_placed_form_ctms(pg_chk).items():
            doc_og_counts[_og] = doc_og_counts.get(_og, 0) + len(_ctms)

    def process_owner(owner: pikepdf.Object, is_page: bool, base_ctm: Tuple[float, float, float, float, float, float], depth: int) -> bool:
        nonlocal baked_count
        if depth > 8:
            return False
        try:
            insts = pikepdf.parse_content_stream(owner)
        except Exception:
            return False
        xos = _res_subdict(owner, "/XObject")
        gss = _res_subdict(owner, "/ExtGState") or pikepdf.Dictionary()
        if not xos:
            return False
        xos_w: Optional[pikepdf.Dictionary] = None
        stack: List[Dict[str, Any]] = [{"ctm": base_ctm, "lw": 1.0, "entry_ctm": base_ctm}]
        drop_cm_indices: Set[int] = set()
        replacements: Dict[int, List[Any]] = {}
        xos_changed = False
        counter = 1

        for idx, it in enumerate(insts):
            if isinstance(it, pikepdf.ContentStreamInlineImage):
                continue
            top = stack[-1]
            op = str(it.operator)
            args = it.operands
            if op == "q":
                stack.append({"ctm": top["ctm"], "lw": top["lw"], "entry_ctm": top["ctm"]})
            elif op == "Q" and len(stack) > 1:
                stack.pop()
            elif op == "cm" and len(args) == 6:
                top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
            elif op == "w" and args:
                top["lw"] = float(args[0])
            elif op == "gs" and args:
                gso = gss.get(args[0])
                if isinstance(gso, pikepdf.Dictionary) and "/LW" in gso:
                    top["lw"] = float(gso["/LW"])
            elif op == "Do" and args:
                nm = str(args[0])
                xo = xos.get(args[0])
                if not isinstance(xo, pikepdf.Stream) or str(xo.get("/Subtype")) != "/Form":
                    continue
                if nm in pres_names or xo.objgen in pres_any:
                    continue
                fm = _get_matrix(xo, "/Matrix")
                fb = _get_box(xo, "/BBox")
                m_bake = _mat_mul(fm, top["ctm"])
                pbb = _bbox_pts([_apply_mat(m_bake, cx, cy) for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))])
                if _rect_preserved(pbb, pres_rects, min_overlap_ratio=0.80):
                    continue

                is_aniso = _is_anisotropic(m_bake, aniso_max) or _form_has_internal_aniso_cm(xo, aniso_max)
                if is_aniso:
                    if not _is_pure_vector_form(xo):
                        state["warnings"].append(
                            f"Skipped anisotropic CTM baking on non-pure-vector Form {nm} (contains text/image/shading/pattern)."
                        )
                        continue
                    ckey = (xo.objgen, tuple(round(v, 5) for v in m_bake), round(top["lw"], 5))
                    if ckey in clone_cache:
                        baked_form, c_re, c_srecs, c_drecs = clone_cache[ckey]
                    else:
                        baked_form = _clone_stream_in_pdf(pdf, xo)
                        c_re, c_srecs, c_drecs = _bake_pure_vector_form_stream(
                            pdf, baked_form, m_bake, top["lw"], aniso_max, clone_cache
                        )
                        clone_cache[ckey] = (baked_form, c_re, c_srecs, c_drecs)
                    state["re_to_4edge_expansions"] += c_re
                    state["changed_stroke_records"].extend(c_srecs)
                    state["baked_aniso_dashed_records"].extend(c_drecs)
                    # Reuse name only if globally unique and singly placed, else bind fresh unique name
                    if xos_w is None:
                        xos_w = _unshared_xobject_dict(owner)
                    target_nm = args[0]
                    if (
                        doc_og_counts.get(xo.objgen, 1) > 1
                        or sum(1 for x in insts if not isinstance(x, pikepdf.ContentStreamInlineImage) and str(x.operator) == "Do" and x.operands and x.operands[0] == args[0]) > 1
                    ):
                        target_nm, counter = _next_unique_name(xos_w, "BakedFm", counter)
                    xos_w[target_nm] = baked_form
                    xos_changed = True
                    baked_count += 1

                    # Neutralize placement CTM cleanly
                    if any(abs(top["ctm"][i] - _MAT_ID[i]) > 1e-6 for i in range(6)):
                        outer_entry = stack[-2]["ctm"] if len(stack) >= 2 else base_ctm
                        solo = _can_neutralize_solo_cm(insts, idx, outer_entry)
                        if solo is not None:
                            for ck in range(solo[0] + 1, idx):
                                drop_cm_indices.add(ck)
                            replacements[idx] = [pikepdf.ContentStreamInstruction([target_nm], pikepdf.Operator("Do"))]
                        else:
                            inv = _mat_inv(top["ctm"])
                            if inv is not None:
                                replacements[idx] = [
                                    pikepdf.ContentStreamInstruction([], pikepdf.Operator("q")),
                                    pikepdf.ContentStreamInstruction([_pdf_num(v, 7) for v in inv], pikepdf.Operator("cm")),
                                    pikepdf.ContentStreamInstruction([target_nm], pikepdf.Operator("Do")),
                                    pikepdf.ContentStreamInstruction([], pikepdf.Operator("Q")),
                                ]
                            else:
                                replacements[idx] = [pikepdf.ContentStreamInstruction([target_nm], pikepdf.Operator("Do"))]
                    elif target_nm != args[0]:
                        replacements[idx] = [pikepdf.ContentStreamInstruction([target_nm], pikepdf.Operator("Do"))]
                else:
                    is_shared_parent = doc_og_counts.get(xo.objgen, 1) > 1
                    target_child = _clone_stream_in_pdf(pdf, xo) if is_shared_parent else xo
                    child_mod = process_owner(target_child, False, m_bake, depth + 1)
                    if child_mod and target_child.objgen != xo.objgen:
                        if xos_w is None:
                            xos_w = _unshared_xobject_dict(owner)
                        target_nm, counter = _next_unique_name(xos_w, "BakedPar", counter)
                        xos_w[target_nm] = target_child
                        xos_changed = True
                        replacements[idx] = [pikepdf.ContentStreamInstruction([target_nm], pikepdf.Operator("Do"))]

        if drop_cm_indices or replacements:
            new_insts: List[Any] = []
            for idx, it in enumerate(insts):
                if idx in drop_cm_indices:
                    continue
                if idx in replacements:
                    new_insts.extend(replacements[idx])
                else:
                    new_insts.append(it)
            bs = pikepdf.unparse_content_stream(new_insts)
            if is_page:
                page.obj["/Contents"] = pdf.make_stream(bs)
            else:
                owner.write(bs)
            return True
        return xos_changed

    process_owner(page.obj, True, _MAT_ID, 0)
    return baked_count


def _cmyk_bytes_to_srgb_bytes(raw_cmyk: bytes, w: int, h: int, icc_bytes: Optional[bytes] = None) -> bytes:
    """Convert raw 8-bit CMYK bytes `(w*h*4)` to sRGB bytes `(w*h*3)` via embedded ICC or LittleCMS."""
    if icc_bytes:
        xform = _ICCMS_XFORM_CACHE.get(icc_bytes)
        if xform is None:
            try:
                src_p = ImageCms.ImageCmsProfile(io.BytesIO(icc_bytes))
                dst_p = ImageCms.createProfile("sRGB")
                try:
                    xform = ImageCms.buildTransform(src_p, dst_p, "CMYK", "RGB", renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC)
                except Exception:
                    xform = ImageCms.buildTransform(src_p, dst_p, "CMYK", "RGB", renderingIntent=ImageCms.Intent.PERCEPTUAL)
                _ICCMS_XFORM_CACHE[icc_bytes] = xform
            except Exception:
                xform = False
                _ICCMS_XFORM_CACHE[icc_bytes] = False
        if xform:
            im_cmyk = Image.frombytes("CMYK", (w, h), raw_cmyk)
            im_rgb = ImageCms.applyTransform(im_cmyk, xform)
            return im_rgb.tobytes()
    pix_cmyk = pymupdf.Pixmap(pymupdf.csCMYK, w, h, raw_cmyk, False)
    pix_rgb = pymupdf.Pixmap(pymupdf.csRGB, pix_cmyk)
    return bytes(pix_rgb.samples)


def _cmyk_floats_to_srgb_batch(
    tuples: Sequence[Tuple[float, float, float, float]], icc_bytes: Optional[bytes] = None
) -> Dict[Tuple[float, float, float, float], Tuple[float, float, float]]:
    if not tuples:
        return {}
    raw = bytes(int(round(max(0.0, min(1.0, v)) * 255.0)) for t in tuples for v in t)
    rgb_raw = _cmyk_bytes_to_srgb_bytes(raw, len(tuples), 1, icc_bytes=icc_bytes)
    out: Dict[Tuple[float, float, float, float], Tuple[float, float, float]] = {}
    for idx, t in enumerate(tuples):
        r, g, b = rgb_raw[idx * 3 : idx * 3 + 3]
        out[t] = (round(r / 255.0, 4), round(g / 255.0, 4), round(b / 255.0, 4))
    return out


def _resolve_cmyk_spec(owner: pikepdf.Object, cs_obj: Any) -> Tuple[bool, Optional[bytes], Optional[Tuple[int, Any]]]:
    """Return `(is_cmyk, icc_bytes, indexed_hival_lut)` for DeviceCMYK, 4-ch ICCBased, or Indexed CMYK."""
    if isinstance(cs_obj, pikepdf.Name):
        s = str(cs_obj)
        if s in ("/DeviceCMYK", "/CMYK"):
            return True, None, None
        cs_dict = _res_subdict(owner, "/ColorSpace")
        if cs_dict and cs_obj in cs_dict:
            return _resolve_cmyk_spec(owner, cs_dict[cs_obj])
        return False, None, None
    if isinstance(cs_obj, pikepdf.Array) and len(cs_obj) >= 2:
        head = str(cs_obj[0])
        if head == "/ICCBased" and isinstance(cs_obj[1], pikepdf.Stream):
            if int(cs_obj[1].get("/N", 0)) == 4:
                return True, bytes(cs_obj[1].read_bytes()), None
        elif head == "/Indexed" and len(cs_obj) >= 4:
            is_cmyk, icc_b, _ = _resolve_cmyk_spec(owner, cs_obj[1])
            if is_cmyk:
                return True, icc_b, (int(cs_obj[2]), cs_obj[3])
    return False, None, None


def _convert_cmyk_image_stream(pdf: pikepdf.Pdf, im_stream: pikepdf.Stream, owner: pikepdf.Object) -> bool:
    cs = im_stream.get("/ColorSpace")
    if cs is None:
        return False
    is_cmyk, icc_b, indexed_info = _resolve_cmyk_spec(owner, cs)
    if not is_cmyk:
        return False

    if indexed_info is not None:
        hival, lut_obj = indexed_info
        raw_lut = bytes(lut_obj.read_bytes()) if isinstance(lut_obj, pikepdf.Stream) else bytes(lut_obj)
        needed = (hival + 1) * 4
        if len(raw_lut) < needed:
            raise ValueError(f"Indexed CMYK LUT too short: {len(raw_lut)} < {needed}")
        rgb_lut = _cmyk_bytes_to_srgb_bytes(raw_lut[:needed], hival + 1, 1, icc_bytes=icc_b)[: (hival + 1) * 3]
        new_lut_stream = pdf.make_stream(zlib.compress(rgb_lut, level=9), Filter=pikepdf.Name("/FlateDecode"))
        im_stream["/ColorSpace"] = pikepdf.Array([pikepdf.Name("/Indexed"), pikepdf.Name("/DeviceRGB"), hival, new_lut_stream])
        return True

    w = int(im_stream["/Width"])
    h = int(im_stream["/Height"])
    bpc = int(im_stream.get("/BitsPerComponent", 8))
    if bpc != 8:
        raise ValueError(f"Unsupported CMYK image BitsPerComponent={bpc}")
    filt_s = str(im_stream.get("/Filter", ""))
    if "/DCTDecode" in filt_s or "/JPXDecode" in filt_s:
        im_pil = Image.open(io.BytesIO(bytes(im_stream.read_raw_bytes())))
        raw = im_pil.convert("CMYK").tobytes()
    else:
        raw = bytes(im_stream.read_bytes())
    dec = im_stream.get("/Decode")
    if isinstance(dec, pikepdf.Array) and len(dec) == 8 and [float(v) for v in dec] == [1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0]:
        raw = (255 - np.frombuffer(raw[: w * h * 4], dtype=np.uint8)).tobytes()
    rgb_bytes = _cmyk_bytes_to_srgb_bytes(raw[: w * h * 4], w, h, icc_bytes=icc_b)
    im_stream.write(zlib.compress(rgb_bytes, level=9), filter=pikepdf.Name("/FlateDecode"))
    im_stream["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
    for drop_key in ("/DecodeParms", "/Decode"):
        if drop_key in im_stream:
            del im_stream[drop_key]
    return True


def _convert_chromatic_cmyk_to_srgb(
    pdf: pikepdf.Pdf,
    page_idx: int,
    pctx: Dict[str, Any],
    state: Dict[str, Any],
    *,
    clone_cache: Optional[Dict[Tuple[Tuple[int, int], Tuple[Any, ...]], Tuple[pikepdf.Stream, bool, List[Tuple[float, float, float, float]]]]] = None,
    doc_og_counts: Optional[Dict[Tuple[int, int], int]] = None,
) -> Tuple[int, int]:
    """Convert remaining chromatic CMYK vector ops and CMYK `/Image` XObjects to sRGB."""
    page = pdf.pages[page_idx]
    pres_names = pctx["preserve_names"]
    pres_rects = pctx["preserve_rects_pdf"]
    pres_any = pctx["preserved_any_objgens"]
    use_defer = bool(pres_rects)
    vec_converted = 0
    imgs_converted = 0
    converted_img_ogs: Set[Tuple[int, int]] = set()
    if doc_og_counts is None:
        doc_og_counts = _doc_placed_form_counts(pdf)
    if clone_cache is None:
        clone_cache = {}

    def _default_c_frame(ctm: Tuple[float, float, float, float, float, float]) -> Dict[str, Any]:
        return {
            "ctm": ctm, "local_ctm": _MAT_ID,
            "fill_cmyk": False, "fill_icc": None, "stroke_cmyk": False, "stroke_icc": None,
            "fill_was_cmyk": False, "stroke_was_cmyk": False,
            "fill_pending": False, "stroke_pending": False,
            "fill_orig_ops": [], "stroke_orig_ops": [],
            "fill_conv_ops": [], "stroke_conv_ops": [],
            "fill_emitted": None, "stroke_emitted": None,
            "tf_name": None, "tf_size": 10.0, "tl": 0.0, "th": 1.0,
        }

    def _copy_c_frame(fr: Dict[str, Any], ctm: Tuple[float, float, float, float, float, float], lctm: Tuple[float, float, float, float, float, float]) -> Dict[str, Any]:
        out_f = dict(fr)
        out_f["ctm"] = ctm
        out_f["local_ctm"] = lctm
        for k in ("fill_orig_ops", "stroke_orig_ops", "fill_conv_ops", "stroke_conv_ops"):
            out_f[k] = list(fr[k])
        return out_f

    def _c_sig(fr: Dict[str, Any], ctm: Tuple[float, float, float, float, float, float]) -> Tuple[Any, ...]:
        base = (
            bool(fr["fill_cmyk"]), fr["fill_icc"], bool(fr["fill_was_cmyk"]), bool(fr["fill_pending"]), fr["fill_emitted"],
            bool(fr["stroke_cmyk"]), fr["stroke_icc"], bool(fr["stroke_was_cmyk"]), bool(fr["stroke_pending"]), fr["stroke_emitted"],
        )
        return base + (tuple(round(v, 4) for v in ctm),) if use_defer else base

    def process_owner(
        owner: pikepdf.Object,
        is_page: bool,
        base_ctm: Tuple[float, float, float, float, float, float],
        init_frame: Dict[str, Any],
        depth: int,
    ) -> Tuple[bool, List[Tuple[float, float, float, float]]]:
        nonlocal vec_converted, imgs_converted
        if depth > 8:
            return False, []
        og = owner.objgen
        try:
            insts = pikepdf.parse_content_stream(owner)
        except Exception:
            return False, []
        xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
        fdict = _res_subdict(owner, "/Font") or pikepdf.Dictionary()
        fmetas = {str(fn): _parse_font_style_info(fo, ()) for fn, fo in fdict.items() if isinstance(fo, pikepdf.Dictionary)}

        # Pass 1: collect needed CMYK tuples keyed by optional ICC stream bytes
        cmyk_needed: Dict[Optional[bytes], Set[Tuple[float, float, float, float]]] = {}
        st_scan: List[Dict[str, Any]] = [{
            "fill_cmyk": bool(init_frame["fill_cmyk"]),
            "fill_icc": init_frame["fill_icc"],
            "stroke_cmyk": bool(init_frame["stroke_cmyk"]),
            "stroke_icc": init_frame["stroke_icc"],
        }]
        for it in insts:
            if isinstance(it, pikepdf.ContentStreamInlineImage):
                continue
            top = st_scan[-1]
            op = str(it.operator)
            args = it.operands
            if op == "q":
                st_scan.append(dict(top))
            elif op == "Q" and len(st_scan) > 1:
                st_scan.pop()
            elif op in ("cs", "CS") and args:
                role = "fill" if op == "cs" else "stroke"
                is_cm, icc_b, idx_info = _resolve_cmyk_spec(owner, args[0])
                top[f"{role}_cmyk"] = bool(is_cm and idx_info is None)
                top[f"{role}_icc"] = icc_b
            elif op in ("g", "G", "rg", "RG"):
                role = "fill" if op.islower() else "stroke"
                top[f"{role}_cmyk"] = False
                top[f"{role}_icc"] = None
            elif op in ("k", "K") and len(args) == 4:
                role = "fill" if op == "k" else "stroke"
                top[f"{role}_cmyk"] = True
                top[f"{role}_icc"] = None
                cmyk_needed.setdefault(None, set()).add(tuple(float(v) for v in args))  # type: ignore[arg-type]
            elif op in ("sc", "SC", "scn", "SCN"):
                role = "fill" if op.islower() else "stroke"
                if top[f"{role}_cmyk"]:
                    vals = [float(v) for v in args if isinstance(v, (int, float, Decimal))]
                    if len(vals) == 4:
                        cmyk_needed.setdefault(top[f"{role}_icc"], set()).add(tuple(vals))  # type: ignore[arg-type]

        cmyk_luts: Dict[Optional[bytes], Dict[Tuple[float, float, float, float], Tuple[float, float, float]]] = {
            icc_b: _cmyk_floats_to_srgb_batch(sorted(tset), icc_bytes=icc_b) for icc_b, tset in cmyk_needed.items()
        }

        # Pass 2: rewrite non-preserved vectors and convert CMYK images
        stack: List[Dict[str, Any]] = [_copy_c_frame(init_frame, base_ctm, _MAT_ID)]
        out: List[Any] = []
        pending_insts: List[Any] = []
        pending_cmds: List[Tuple[str, List[float]]] = []
        pending_clips: List[Any] = []
        in_bt = False
        bt_tm = _MAT_ID
        bt_tlm = _MAT_ID
        changed = False
        local_boxes: List[Tuple[float, float, float, float]] = []
        form_counter = 1

        def record_cmyk_box(lbox: Optional[Tuple[float, float, float, float]], pbox: Optional[Tuple[float, float, float, float]]) -> None:
            if pbox:
                state["cmyk_region_bboxes"].append(pbox)
            if lbox and not is_page and og != (0, 0):
                local_boxes.append(lbox)

        def flush_role(top: Dict[str, Any], role: str, want_orig: bool) -> bool:
            nonlocal vec_converted, changed
            if not top[f"{role}_pending"]:
                return False
            want = "orig" if want_orig else "conv"
            if top[f"{role}_emitted"] != want:
                out.extend(top[f"{role}_{want}_ops"])
                top[f"{role}_emitted"] = want
                if not want_orig and top[f"{role}_was_cmyk"]:
                    vec_converted += 1
                    changed = True
            return (not want_orig) and bool(top[f"{role}_was_cmyk"])

        for it in insts:
            if isinstance(it, pikepdf.ContentStreamInlineImage):
                if pending_insts or pending_clips:
                    out.extend(pending_insts)
                    out.extend(pending_clips)
                    pending_insts.clear()
                    pending_cmds.clear()
                    pending_clips.clear()
                out.append(it)
                continue
            top = stack[-1]
            op = str(it.operator)
            args = it.operands

            if op == "BT":
                in_bt = True
                bt_tm = bt_tlm = _MAT_ID
                out.append(it)
            elif op == "ET":
                in_bt = False
                out.append(it)
            elif op == "q":
                stack.append(_copy_c_frame(top, top["ctm"], top["local_ctm"]))
                out.append(it)
            elif op == "Q":
                if len(stack) > 1:
                    stack.pop()
                pending_insts.clear()
                pending_cmds.clear()
                pending_clips.clear()
                out.append(it)
            elif op == "cm" and len(args) == 6:
                m_cm = [float(v) for v in args]
                top["ctm"] = _mat_mul(m_cm, top["ctm"])
                top["local_ctm"] = _mat_mul(m_cm, top["local_ctm"])
                out.append(it)
            elif op == "Tf" and len(args) >= 2:
                top["tf_name"] = str(args[0])
                top["tf_size"] = float(args[1])
                out.append(it)
            elif op == "TL" and args:
                top["tl"] = float(args[0])
                out.append(it)
            elif op == "Tz" and args:
                top["th"] = float(args[0]) / 100.0
                out.append(it)
            elif in_bt and op == "Tm" and len(args) == 6:
                bt_tm = bt_tlm = tuple(float(v) for v in args)  # type: ignore[assignment]
                out.append(it)
            elif in_bt and op in ("Td", "TD") and len(args) == 2:
                if op == "TD":
                    top["tl"] = -float(args[1])
                bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, float(args[0]), float(args[1])), bt_tlm)
                out.append(it)
            elif in_bt and op == "T*":
                bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -top["tl"]), bt_tlm)
                out.append(it)
            elif in_bt and op in _TEXT_SHOW_OPS:
                if op in ("'", '"'):
                    bt_tm = bt_tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -top["tl"]), bt_tlm)
                mp_u = _mat_mul(bt_tm, top["ctm"])
                orig_t = _apply_mat(mp_u, 0.0, 0.0)
                is_pres_t = use_defer and _rect_preserved((orig_t[0], orig_t[1], orig_t[0], orig_t[1]), pres_rects)
                rec_box = False
                if use_defer:
                    rf = flush_role(top, "fill", is_pres_t)
                    rs = flush_role(top, "stroke", is_pres_t)
                    rec_box = (not is_pres_t) and (rf or rs or top["fill_was_cmyk"] or top["stroke_was_cmyk"])
                else:
                    rec_box = bool(top["fill_was_cmyk"] or top["stroke_was_cmyk"])
                if rec_box:
                    n_ch = 8
                    if op == "TJ" and args and isinstance(args[0], pikepdf.Array):
                        n_ch = max(2, sum(len(bytes(e)) for e in args[0] if isinstance(e, pikepdf.String)))
                    elif args and isinstance(args[-1], pikepdf.String):
                        n_ch = max(2, len(bytes(args[-1])))
                    fs_u = abs(float(top["tf_size"]))
                    w_est = max(2.0 * fs_u, n_ch * 1.15 * fs_u)
                    corners = [(-0.5 * fs_u, -0.6 * fs_u), (w_est, -0.6 * fs_u), (-0.5 * fs_u, 1.5 * fs_u), (w_est, 1.5 * fs_u)]
                    ml_u = _mat_mul(bt_tm, top["local_ctm"])
                    record_cmyk_box(_bbox_pts([_apply_mat(ml_u, cx, cy) for cx, cy in corners]), _bbox_pts([_apply_mat(mp_u, cx, cy) for cx, cy in corners]))
                out.append(it)
                adv_pt = _compute_show_op_adv_em(op, args, fmetas.get(top["tf_name"] or "")) * abs(float(top["tf_size"])) * float(top["th"])
                if abs(adv_pt) > 1e-6:
                    bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, adv_pt, 0.0), bt_tm)
            elif op in _PATH_BUILD_OPS:
                if use_defer:
                    pending_insts.append(it)
                else:
                    out.append(it)
                pending_cmds.append((op, [float(v) for v in args]))
            elif op in ("W", "W*"):
                if use_defer:
                    pending_clips.append(it)
                else:
                    pending_cmds.clear()
                    out.append(it)
            elif op == "n":
                if use_defer:
                    out.extend(pending_insts)
                    out.extend(pending_clips)
                    out.append(it)
                    pending_insts.clear()
                    pending_clips.clear()
                else:
                    out.append(it)
                pending_cmds.clear()
            elif op in _PAINT_ALL_OPS:
                pbox = _path_cmds_bbox(pending_cmds, top["ctm"])
                lbox = _path_cmds_bbox(pending_cmds, top["local_ctm"])
                is_pres_p = use_defer and _rect_preserved(pbox, pres_rects, min_overlap_ratio=0.5)
                want_f = op in _PAINT_FILL_OPS or op in ("B", "B*", "b", "b*")
                want_s = op in _PAINT_STROKE_OPS
                if use_defer:
                    rf = flush_role(top, "fill", is_pres_p) if want_f else False
                    rs = flush_role(top, "stroke", is_pres_p) if want_s else False
                    used_cmyk = (not is_pres_p) and (rf or rs or (want_s and top["stroke_was_cmyk"]) or (want_f and top["fill_was_cmyk"]))
                    out.extend(pending_insts)
                    out.extend(pending_clips)
                    out.append(it)
                    pending_insts.clear()
                    pending_clips.clear()
                else:
                    used_cmyk = (want_s and top["stroke_was_cmyk"]) or (want_f and top["fill_was_cmyk"])
                    out.append(it)
                if used_cmyk:
                    record_cmyk_box(lbox, pbox)
                pending_cmds.clear()
            elif op in ("cs", "CS") and args:
                role = "fill" if op == "cs" else "stroke"
                is_cm, icc_b, idx_info = _resolve_cmyk_spec(owner, args[0])
                if is_cm and idx_info is None:
                    top[f"{role}_cmyk"] = True
                    top[f"{role}_icc"] = icc_b
                    top[f"{role}_was_cmyk"] = False
                    conv_cs = pikepdf.ContentStreamInstruction([pikepdf.Name("/DeviceRGB")], pikepdf.Operator(op))
                    if use_defer:
                        top[f"{role}_orig_ops"] = [it]
                        top[f"{role}_conv_ops"] = [conv_cs]
                        top[f"{role}_emitted"] = None
                        top[f"{role}_pending"] = True
                    else:
                        out.append(conv_cs)
                        changed = True
                else:
                    top[f"{role}_cmyk"] = False
                    top[f"{role}_icc"] = None
                    top[f"{role}_was_cmyk"] = False
                    top[f"{role}_pending"] = False
                    top[f"{role}_orig_ops"] = []
                    top[f"{role}_conv_ops"] = []
                    top[f"{role}_emitted"] = None
                    out.append(it)
            elif op in ("g", "G", "rg", "RG"):
                role = "fill" if op.islower() else "stroke"
                top[f"{role}_cmyk"] = False
                top[f"{role}_icc"] = None
                top[f"{role}_was_cmyk"] = False
                top[f"{role}_pending"] = False
                top[f"{role}_orig_ops"] = []
                top[f"{role}_conv_ops"] = []
                top[f"{role}_emitted"] = None
                out.append(it)
            elif op in ("k", "K") and len(args) == 4:
                role = "fill" if op == "k" else "stroke"
                c, m, y, kv = (float(v) for v in args)
                if abs(c) < 1e-6 and abs(m) < 1e-6 and abs(y) < 1e-6:
                    gv = round(max(0.0, min(1.0, 1.0 - kv)), 6)
                    conv_op = pikepdf.ContentStreamInstruction([_pdf_num(gv)], pikepdf.Operator("g" if op == "k" else "G"))
                else:
                    r, g, b = cmyk_luts[None][(c, m, y, kv)]
                    conv_op = pikepdf.ContentStreamInstruction([_pdf_num(r, 4), _pdf_num(g, 4), _pdf_num(b, 4)], pikepdf.Operator("rg" if op == "k" else "RG"))
                top[f"{role}_cmyk"] = True
                top[f"{role}_icc"] = None
                top[f"{role}_was_cmyk"] = True
                if use_defer:
                    top[f"{role}_orig_ops"] = [it]
                    top[f"{role}_conv_ops"] = [conv_op]
                    top[f"{role}_emitted"] = None
                    top[f"{role}_pending"] = True
                else:
                    out.append(conv_op)
                    vec_converted += 1
                    changed = True
            elif op in ("sc", "SC", "scn", "SCN"):
                role = "fill" if op.islower() else "stroke"
                vals = [float(v) for v in args if isinstance(v, (int, float, Decimal))]
                if top[f"{role}_cmyk"] and len(vals) == 4:
                    tup = tuple(vals)
                    r, g, b = cmyk_luts[top[f"{role}_icc"]][tup]  # type: ignore[index]
                    conv_sc = pikepdf.ContentStreamInstruction([_pdf_num(r, 4), _pdf_num(g, 4), _pdf_num(b, 4)], pikepdf.Operator("rg" if op.islower() else "RG"))
                    top[f"{role}_was_cmyk"] = True
                    if use_defer:
                        o_pre = [top[f"{role}_orig_ops"][0]] if (top[f"{role}_orig_ops"] and str(top[f"{role}_orig_ops"][0].operator) in ("cs", "CS")) else []
                        top[f"{role}_orig_ops"] = o_pre + [it]
                        top[f"{role}_conv_ops"] = [conv_sc]
                        top[f"{role}_emitted"] = None
                        top[f"{role}_pending"] = True
                    else:
                        out.append(conv_sc)
                        vec_converted += 1
                        changed = True
                else:
                    top[f"{role}_was_cmyk"] = False
                    top[f"{role}_pending"] = False
                    top[f"{role}_orig_ops"] = []
                    top[f"{role}_conv_ops"] = []
                    top[f"{role}_emitted"] = None
                    out.append(it)
            elif op == "Do" and args:
                nm = str(args[0])
                xo = xos.get(args[0])
                if isinstance(xo, pikepdf.Stream):
                    stype = str(xo.get("/Subtype", ""))
                    if stype == "/Image":
                        cbox = _bbox_pts([_apply_mat(top["ctm"], u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                        lbox_im = _bbox_pts([_apply_mat(top["local_ctm"], u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                        is_pres_img = (nm in pres_names) or _rect_preserved(cbox, pres_rects, min_overlap_ratio=0.5)
                        if bool(xo.get("/ImageMask", False)):
                            rf_im = flush_role(top, "fill", is_pres_img) if use_defer else False
                            if (not is_pres_img) and (rf_im or top["fill_was_cmyk"]):
                                record_cmyk_box(lbox_im, cbox)
                        if not is_pres_img:
                            xog = xo.objgen
                            is_cm_img, _, _ = _resolve_cmyk_spec(owner, xo.get("/ColorSpace"))
                            if is_cm_img:
                                if xog == (0, 0) or xog not in converted_img_ogs:
                                    if _convert_cmyk_image_stream(pdf, xo, owner):
                                        imgs_converted += 1
                                        if xog != (0, 0):
                                            converted_img_ogs.add(xog)
                                record_cmyk_box(lbox_im, cbox)
                    elif stype == "/Form":
                        fm = _get_matrix(xo, "/Matrix")
                        fctm = _mat_mul(fm, top["ctm"])
                        fb = _get_box(xo, "/BBox")
                        pbb = _bbox_pts([_apply_mat(fctm, cx, cy) for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))])
                        is_pres_fm = (nm in pres_names) or (xo.objgen in pres_any) or _rect_preserved(pbb, pres_rects, min_overlap_ratio=0.80)
                        if use_defer and is_pres_fm:
                            flush_role(top, "fill", True)
                            flush_role(top, "stroke", True)
                        elif not is_pres_fm:
                            child_init = _copy_c_frame(top, fctm, _MAT_ID)
                            if use_defer and not _rect_preserved(pbb, pres_rects, min_overlap_ratio=0.01):
                                flush_role(top, "fill", False)
                                flush_role(top, "stroke", False)
                                child_init["fill_emitted"] = "conv" if child_init["fill_pending"] else None
                                child_init["stroke_emitted"] = "conv" if child_init["stroke_pending"] else None
                            xog = xo.objgen
                            is_shared = xog != (0, 0) and doc_og_counts.get(xog, 1) > 1
                            ckey = (xog, _c_sig(child_init, fctm))
                            l_up_m = _mat_mul(fm, top["local_ctm"])
                            if xog != (0, 0) and ckey in clone_cache:
                                txo, cl_mod, cl_boxes, cl_vec = clone_cache[ckey]
                                for lb in cl_boxes:
                                    tb = _bbox_pts([_apply_mat(fctm, cx, cy) for cx, cy in ((lb[0], lb[1]), (lb[2], lb[1]), (lb[0], lb[3]), (lb[2], lb[3]))])
                                    if tb:
                                        state["cmyk_region_bboxes"].append(tb)
                                    lbox_up = _bbox_pts([_apply_mat(l_up_m, cx, cy) for cx, cy in ((lb[0], lb[1]), (lb[2], lb[1]), (lb[0], lb[3]), (lb[2], lb[3]))])
                                    if lbox_up and not is_page and og != (0, 0):
                                        local_boxes.append(lbox_up)
                                vec_converted += int(cl_vec)
                                if cl_mod and txo.objgen != xog:
                                    fnm, form_counter = _next_unique_name(xos, "RgbFm", form_counter)
                                    xos[fnm] = txo
                                    out.append(pikepdf.ContentStreamInstruction([fnm], pikepdf.Operator("Do")))
                                    changed = True
                                    continue
                            else:
                                prev_vec = vec_converted
                                txo = _clone_stream_in_pdf(pdf, xo) if is_shared else xo
                                cl_mod, l_boxes = process_owner(txo, False, fctm, child_init, depth + 1)
                                d_vec = vec_converted - prev_vec
                                if not is_page and og != (0, 0):
                                    for lb in l_boxes:
                                        lbox_up = _bbox_pts([_apply_mat(l_up_m, cx, cy) for cx, cy in ((lb[0], lb[1]), (lb[2], lb[1]), (lb[0], lb[3]), (lb[2], lb[3]))])
                                        if lbox_up:
                                            local_boxes.append(lbox_up)
                                if xog != (0, 0):
                                    clone_cache[ckey] = (txo, cl_mod, l_boxes, d_vec)
                                if cl_mod and txo.objgen != xog:
                                    fnm, form_counter = _next_unique_name(xos, "RgbFm", form_counter)
                                    xos[fnm] = txo
                                    out.append(pikepdf.ContentStreamInstruction([fnm], pikepdf.Operator("Do")))
                                    changed = True
                                    continue
                out.append(it)
            else:
                out.append(it)

        if changed:
            bs = pikepdf.unparse_content_stream(out)
            if is_page:
                page.obj["/Contents"] = pdf.make_stream(bs)
            else:
                owner.write(bs)
        return changed, local_boxes

    process_owner(page.obj, True, _MAT_ID, _default_c_frame(_MAT_ID), 0)
    return vec_converted, imgs_converted


def _resolve_local_ttf(family_canon: str, is_bold: bool, is_italic: bool) -> Optional[str]:
    """Resolve matching local TrueType/OpenType font without forbidden DejaVu/Liberation fallback."""
    key = (family_canon, is_bold, is_italic)
    if key in _TTF_CACHE:
        return _TTF_CACHE[key]

    target_fam = "arial" if "arial" in family_canon else ("helvetica" if "helvetica" in family_canon else family_canon)
    want_weight = 700 if is_bold else 400
    allowed_fams = {"arial", "helvetica"} if target_fam in ("arial", "helvetica") else {target_fam}

    def _check_ttf(path: str) -> bool:
        if not path or not os.path.isfile(path) or not path.lower().endswith((".ttf", ".otf")):
            return False
        tt: Optional[TTFont] = None
        try:
            tt = TTFont(path, fontNumber=0)
            fam = (tt["name"].getDebugName(1) or "").strip().lower()
            sub = (tt["name"].getDebugName(2) or "").strip().lower()
            w = int(tt["OS/2"].usWeightClass) if "OS/2" in tt else (700 if "bold" in sub else 400)
            it_flag = ("italic" in sub or "oblique" in sub) or (bool(tt["OS/2"].fsSelection & 1) if "OS/2" in tt else False)
            if not any(af in fam for af in allowed_fams):
                return False
            if (w >= 600) != (want_weight >= 600):
                return False
            if it_flag != is_italic:
                return False
            return True
        except Exception:
            return False
        finally:
            if tt is not None:
                try:
                    tt.close()
                except Exception:
                    pass

    # 1. Fast common OS font filenames
    font_dirs = [
        os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
        "/System/Library/Fonts",
        "/System/Library/Fonts/Supplemental",
        "/Library/Fonts",
        os.path.expanduser("~/Library/Fonts"),
        "/usr/share/fonts",
        "/usr/local/share/fonts",
        os.path.expanduser("~/.local/share/fonts"),
    ]
    if target_fam in ("arial", "helvetica"):
        fname_cands = {
            (False, False): ("arial.ttf", "Arial.ttf"),
            (True, False): ("arialbd.ttf", "Arial Bold.ttf", "Arial-Bold.ttf"),
            (False, True): ("ariali.ttf", "Arial Italic.ttf", "Arial-Italic.ttf"),
            (True, True): ("arialbi.ttf", "Arial Bold Italic.ttf", "Arial-BoldItalic.ttf"),
        }[(is_bold, is_italic)]
        for fdir in font_dirs:
            for fn in fname_cands:
                cand = os.path.join(fdir, fn)
                if _check_ttf(cand):
                    _TTF_CACHE[key] = cand
                    return cand

    # 2. Optional matplotlib font_manager (never fails if matplotlib absent)
    try:
        from matplotlib import font_manager as _mfm  # type: ignore
        for entry in _mfm.fontManager.ttflist:
            nm = str(getattr(entry, "name", "")).lower()
            if any(af in nm for af in allowed_fams) and _check_ttf(entry.fname):
                _TTF_CACHE[key] = entry.fname
                return entry.fname
    except ImportError:
        pass
    except Exception:
        pass

    # 3. Walk cross-platform OS font dirs cleanly
    for fdir in font_dirs:
        if not os.path.isdir(fdir):
            continue
        for root, _, files in os.walk(fdir):
            for fn in files:
                if fn.lower().endswith((".ttf", ".otf")):
                    cand = os.path.join(root, fn)
                    if _check_ttf(cand):
                        _TTF_CACHE[key] = cand
                        return cand

    _TTF_CACHE[key] = None
    return None


def _clean_subset_name_table(tt: TTFont, family: str, style: str, ps_name: str) -> None:
    if "name" not in tt:
        return
    name_tbl = tt["name"]
    full = family if style == "Regular" else f"{family} {style}"
    mapping = {1: family, 2: style, 4: full, 6: ps_name, 16: family, 17: style}
    kept = []
    for rec in name_tbl.names:
        if rec.nameID in mapping and rec.platformID == 3 and rec.platEncID == 1:
            rec.string = mapping[rec.nameID].encode("utf_16_be")
            rec.langID = 0x0409
            kept.append(rec)
        elif rec.nameID in mapping and rec.platformID == 1 and rec.platEncID == 0:
            rec.string = mapping[rec.nameID].encode("mac_roman", errors="replace")
            rec.langID = 0
            kept.append(rec)
        elif rec.nameID not in (1, 2, 4, 6, 16, 17):
            kept.append(rec)
    name_tbl.names = kept


def _build_unified_type0_font(
    pdf: pikepdf.Pdf,
    ttf_path: str,
    unicodes: Set[int],
    family: str,
    is_bold: bool,
    is_italic: bool,
) -> Tuple[pikepdf.Dictionary, Dict[int, int]]:
    """Build clean Type0 /Identity-H font with `/CIDToGIDMap /Identity`, exact `hmtx` `/W`, and valid `/ToUnicode`."""
    style = "Bold Italic" if (is_bold and is_italic) else ("Bold" if is_bold else ("Italic" if is_italic else "Regular"))
    ps_suffix = "BoldItalicMT" if (is_bold and is_italic) else ("BoldMT" if is_bold else ("ItalicMT" if is_italic else "MT"))
    ps_name = f"{family}-{ps_suffix}" if ps_suffix != "MT" else f"{family}MT"

    # `recalcTimestamp=False` pins `head.modified`: with the fontTools default
    # every `tt.save()` stamps the CURRENT second into `head.modified`, so the
    # serialised subset - and therefore the sha1-derived 6-letter tag that feeds
    # `/BaseFont` and `/FontName` - changed once per wall-clock second.  The
    # engine's `r06_layer3.build_font` has pinned it the same way; a tag that
    # depends on the clock is not a canonical prefix.
    tt = TTFont(ttf_path, recalcTimestamp=False)
    opts = FTSubsetOptions()
    opts.layout_features = []
    for tag in ("GPOS", "GSUB", "GDEF", "JSTF", "BASE", "meta"):
        if tag in tt:
            del tt[tag]
    opts.name_IDs = [0, 1, 2, 3, 4, 5, 6]
    opts.name_languages = [0x0409, 0x0000]
    opts.notdef_outline = True
    opts.recalc_bounds = True
    subsetter = FTSubsetter(options=opts)
    subsetter.populate(unicodes=sorted(unicodes))
    subsetter.subset(tt)
    _clean_subset_name_table(tt, family, style, ps_name)
    buf = io.BytesIO()
    tt.save(buf)
    ttf_bytes = buf.getvalue()
    tt.close()

    tt_sub = TTFont(io.BytesIO(ttf_bytes))
    upem = float(tt_sub["head"].unitsPerEm)
    go = tt_sub.getGlyphOrder()
    hmtx = tt_sub["hmtx"].metrics
    cmap = tt_sub.getBestCmap() or {}
    cp_to_gid: Dict[int, int] = {}
    gid_to_cp: Dict[int, int] = {}
    for cp, gname in cmap.items():
        gid = go.index(gname)
        cp_to_gid[cp] = gid
        if gid not in gid_to_cp:
            gid_to_cp[gid] = cp

    w_list = [_pdf_num(hmtx[gn][0] * 1000.0 / upem, 3) for gn in go]
    bbox = [
        int(round(tt_sub["head"].xMin * 1000.0 / upem)),
        int(round(tt_sub["head"].yMin * 1000.0 / upem)),
        int(round(tt_sub["head"].xMax * 1000.0 / upem)),
        int(round(tt_sub["head"].yMax * 1000.0 / upem)),
    ]
    ascent = int(round(tt_sub["hhea"].ascender * 1000.0 / upem)) if "hhea" in tt_sub else 905
    descent = int(round(tt_sub["hhea"].descender * 1000.0 / upem)) if "hhea" in tt_sub else -211
    cap_height = int(round(getattr(tt_sub["OS/2"], "sCapHeight", 716) * 1000.0 / upem)) if "OS/2" in tt_sub else 716
    tt_sub.close()

    h_hex = hashlib.sha1(ttf_bytes).hexdigest()[:6].upper()
    tag = "".join(chr(ord("A") + int(c, 16)) for c in h_hex)
    sub_name = f"/{tag}+{ps_name}"

    bf_lines: List[str] = []
    for gid, cp in sorted(gid_to_cp.items()):
        u_hex = chr(cp).encode("utf-16-be").hex().upper()
        bf_lines.append(f"<{gid:04X}> <{u_hex}>")
    tu_parts = [
        "/CIDInit /ProcSet findresource begin\n"
        "12 dict begin\n"
        "begincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        "/CMapName /Adobe-Identity-UCS def\n"
        "/CMapType 2 def\n"
        "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
    ]
    for start in range(0, len(bf_lines), 100):
        chunk = bf_lines[start : start + 100]
        tu_parts.append(f"{len(chunk)} beginbfchar\n" + "\n".join(chunk) + "\nendbfchar\n")
    tu_parts.append("endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n")
    tu_stream = pdf.make_stream(zlib.compress("".join(tu_parts).encode("latin1"), level=9), Filter=pikepdf.Name("/FlateDecode"))

    font_stream = pdf.make_stream(zlib.compress(ttf_bytes, level=9), Filter=pikepdf.Name("/FlateDecode"), Length1=len(ttf_bytes))
    fd = pdf.make_indirect(pikepdf.Dictionary({
        "/Type": pikepdf.Name("/FontDescriptor"),
        "/FontName": pikepdf.Name(sub_name),
        "/FontFamily": pikepdf.String(family),
        "/FontWeight": 700 if is_bold else 400,
        "/Flags": 4,
        "/FontBBox": pikepdf.Array(bbox),
        "/ItalicAngle": -12 if is_italic else 0,
        "/Ascent": ascent,
        "/Descent": descent,
        "/CapHeight": cap_height,
        "/StemV": 140 if is_bold else 88,
        "/FontFile2": font_stream,
    }))
    cidfont = pdf.make_indirect(pikepdf.Dictionary({
        "/Type": pikepdf.Name("/Font"),
        "/Subtype": pikepdf.Name("/CIDFontType2"),
        "/BaseFont": pikepdf.Name(sub_name),
        "/CIDSystemInfo": pikepdf.Dictionary({
            "/Registry": pikepdf.String("Adobe"),
            "/Ordering": pikepdf.String("Identity"),
            "/Supplement": 0,
        }),
        "/FontDescriptor": fd,
        "/CIDToGIDMap": pikepdf.Name("/Identity"),
        "/DW": 1000,
        "/W": pikepdf.Array([0, pikepdf.Array(w_list)]),
    }))
    type0 = pdf.make_indirect(pikepdf.Dictionary({
        "/Type": pikepdf.Name("/Font"),
        "/Subtype": pikepdf.Name("/Type0"),
        "/BaseFont": pikepdf.Name(sub_name),
        "/Encoding": pikepdf.Name("/Identity-H"),
        "/DescendantFonts": pikepdf.Array([cidfont]),
        "/ToUnicode": tu_stream,
    }))
    return type0, cp_to_gid


def _ensure_type0_cidtogid_identity(
    pdf: pikepdf.Pdf,
    page_idx: int,
    cfg: Dict[str, Any],
    pctx: Dict[str, Any],
    doc_pres_fonts: Optional[Set[Tuple[int, int]]] = None,
) -> int:
    """Safely attach `/CIDToGIDMap /Identity` to verified CID==GID Type0 CIDFontType2 fonts missing it."""
    fcfg = cfg.get("fonts", {})
    page = pdf.pages[page_idx]
    pres_only = pctx["preserved_only_objgens"]
    pres_any = pctx["preserved_any_objgens"]
    pres_fonts = pctx["preserved_font_objgens"] | (doc_pres_fonts or set())
    pres_only_fonts = pctx["preserved_only_font_objgens"]
    pres_rects = pctx["preserve_rects_pdf"]
    placed_ctms = _iter_placed_form_ctms(page) if pres_rects else {}
    shared_cid_clones: Dict[Tuple[int, int], pikepdf.Dictionary] = {}
    fixed = 0
    for label, owner in _iter_reachable_owners(page):
        is_page = label == "Page"
        if not is_page and (owner.objgen in pres_only or owner.objgen in pres_any):
            continue
        fdict = _res_subdict(owner, "/Font")
        if not fdict:
            continue
        base_ctms = [_MAT_ID] if is_page else (placed_ctms.get(owner.objgen) or [_get_matrix(owner, "/Matrix")])
        for fname, fobj in list(fdict.items()):
            if not isinstance(fobj, pikepdf.Dictionary):
                continue
            og = fobj.objgen
            if og in shared_cid_clones:
                _detach_shared_font_on_owner_for_edit(
                    pdf, page, owner, is_page, fname, fobj, base_ctms, pres_rects, shared_cid_clones
                )
                continue
            if og in pres_only_fonts:
                continue
            if str(fobj.get("/Subtype", "")) != "/Type0" or not str(fobj.get("/Encoding", "")).startswith("/Identity"):
                continue
            darr = fobj.get("/DescendantFonts")
            df = darr[0] if isinstance(darr, pikepdf.Array) and darr else None
            if not isinstance(df, pikepdf.Dictionary):
                continue
            if str(df.get("/CIDToGIDMap", "")) == "/Identity":
                continue
            wa = _audit_type0_widths(fobj, df, fcfg)
            if wa and wa.get("all_cid_equal_gid"):
                if og in pres_fonts:
                    rebound, clone_f = _detach_shared_font_on_owner_for_edit(
                        pdf, page, owner, is_page, fname, fobj, base_ctms, pres_rects, shared_cid_clones
                    )
                    if not rebound:
                        continue
                    fobj = clone_f
                    df = fobj["/DescendantFonts"][0]
                df["/CIDToGIDMap"] = pikepdf.Name("/Identity")
                fixed += 1
    return fixed


_TTF_CMAP_CACHE: Dict[str, Set[int]] = {}


def _ttf_supports_codepoints(ttf_path: str, cps: Set[int]) -> bool:
    if ttf_path not in _TTF_CMAP_CACHE:
        tt: Optional[TTFont] = None
        try:
            tt = TTFont(ttf_path, fontNumber=0)
            cm = tt.getBestCmap() or {}
            _TTF_CMAP_CACHE[ttf_path] = set(cm.keys())
        except Exception:
            _TTF_CMAP_CACHE[ttf_path] = set()
        finally:
            if tt is not None:
                try:
                    tt.close()
                except Exception:
                    pass
    sup = _TTF_CMAP_CACHE[ttf_path]
    return bool(sup) and cps.issubset(sup)


def _compute_show_op_adv_em(op: str, args: Sequence[Any], fmeta: Optional[Dict[str, Any]]) -> float:
    """Compute text-space advance (in unscaled font-size em) across a single text-showing instruction."""
    if not fmeta:
        return 0.0
    is_t0 = bool(fmeta.get("is_type0_id"))
    w_map: Dict[int, float] = fmeta.get("w_map") or {}
    dw = float(fmeta.get("dw", 1000.0))
    fc = int(fmeta.get("first_char", 0))
    widths: Sequence[float] = fmeta.get("widths") or ()

    def bytes_adv_1000(b: bytes) -> float:
        if is_t0:
            return sum(float(w_map.get(int.from_bytes(b[k : k + 2], "big"), dw)) for k in range(0, len(b) - 1, 2))
        tot = 0.0
        for bv in b:
            idx = bv - fc
            tot += float(widths[idx]) if 0 <= idx < len(widths) else 550.0
        return tot

    adv_1000 = 0.0
    if op == "TJ" and args and isinstance(args[0], pikepdf.Array):
        for el in args[0]:
            if isinstance(el, pikepdf.String):
                adv_1000 += bytes_adv_1000(bytes(el))
            else:
                try:
                    adv_1000 -= float(el)
                except Exception:
                    pass
    else:
        str_op = args[-1] if (op == '"' and len(args) >= 3) else (args[0] if args else None)
        if isinstance(str_op, pikepdf.String):
            adv_1000 += bytes_adv_1000(bytes(str_op))
    return adv_1000 / 1000.0


def _parse_font_style_info(
    fobj: pikepdf.Dictionary, formula_prefixes: Sequence[str]
) -> Dict[str, Any]:
    sub = str(fobj.get("/Subtype", ""))
    enc = str(fobj.get("/Encoding", ""))
    bf = str(fobj.get("/BaseFont", ""))
    darr = fobj.get("/DescendantFonts")
    df0 = darr[0] if isinstance(darr, pikepdf.Array) and darr else None
    if not bf and isinstance(df0, pikepdf.Dictionary):
        bf = str(df0.get("/BaseFont", ""))
    clean_bf = _strip_subset_tag(bf).replace("#20", " ")
    is_formula = any(clean_bf.startswith(fp) for fp in formula_prefixes)
    low = clean_bf.lower()
    is_bold = "bold" in low
    is_italic = "italic" in low or "oblique" in low
    if "arial" in low or "helvetica" in low:
        fam_key = "arial"
        fam_disp = "Arial"
    else:
        fam_key = re.sub(r"[-_\s]*(bold|italic|oblique|regular|roman|mt|ps).*$", "", low)
        fam_disp = clean_bf.split("-")[0]
    is_type0 = sub == "/Type0"
    is_type0_id = is_type0 and ("Identity" in enc)
    cid_cmap: Dict[int, str] = {}
    w_map: Dict[int, float] = {}
    dw = 1000.0
    if is_type0_id:
        tu = fobj.get("/ToUnicode")
        if isinstance(tu, pikepdf.Stream):
            cid_cmap = _parse_tounicode_cid_map(bytes(tu.read_bytes()))
        if isinstance(df0, pikepdf.Dictionary):
            dw = float(df0.get("/DW", 1000.0))
            w_map = _parse_cid_w_array(df0.get("/W"), 65535)
    first_char = int(fobj.get("/FirstChar", 0)) if not is_type0 else 0
    widths = [float(x) for x in fobj.get("/Widths", ())] if (not is_type0 and isinstance(fobj.get("/Widths"), pikepdf.Array)) else []
    return {
        "is_type0": is_type0,
        "is_type0_id": is_type0_id,
        "is_formula": is_formula,
        "fam_key": fam_key,
        "fam_disp": fam_disp,
        "is_bold": is_bold,
        "is_italic": is_italic,
        "cid_cmap": cid_cmap,
        "w_map": w_map,
        "dw": dw,
        "first_char": first_char,
        "widths": widths,
    }


def _decode_show_op_segments(
    op: str, args: Sequence[Any], fmeta: Dict[str, Any]
) -> Optional[Tuple[str, List[Tuple[str, float]]]]:
    """Decode `Tj`/`TJ`/`'`/`"` into `(full_str, [(chunk_str, kern_after)])` or None if un-decodable."""
    if fmeta["is_type0"] and not fmeta["is_type0_id"]:
        return None
    cmap = fmeta["cid_cmap"]

    def dec_bytes(b: bytes) -> Optional[str]:
        if fmeta["is_type0_id"]:
            if len(b) % 2 != 0 or not cmap:
                return None
            out_c: List[str] = []
            for k in range(0, len(b), 2):
                ch = cmap.get(int.from_bytes(b[k : k + 2], "big"))
                if not ch:
                    return None
                out_c.append(ch)
            return "".join(out_c)
        return b.decode("cp1252", errors="replace")

    chunks: List[Tuple[str, float]] = []
    if op == "TJ" and args and isinstance(args[0], pikepdf.Array):
        for el in args[0]:
            if isinstance(el, pikepdf.String):
                s = dec_bytes(bytes(el))
                if s is None:
                    return None
                chunks.append((s, 0.0))
            else:
                kern = float(el)
                if abs(kern) > 150.0:
                    return None
                if chunks:
                    prev_s, prev_k = chunks[-1]
                    chunks[-1] = (prev_s, prev_k + kern)
    else:
        str_op = args[-1] if (op == '"' and len(args) >= 3) else (args[0] if args else None)
        if not isinstance(str_op, pikepdf.String):
            return None
        s = dec_bytes(bytes(str_op))
        if s is None:
            return None
        chunks.append((s, 0.0))
    return "".join(c[0] for c in chunks), chunks


def _consolidate_midline_type0_in_owner(
    pdf: pikepdf.Pdf,
    owner: pikepdf.Object,
    is_page: bool,
    cfg: Dict[str, Any],
    preserve_rects_pdf: Sequence[Tuple[float, float, float, float]],
    state: Dict[str, Any],
    *,
    base_ctm: Tuple[float, float, float, float, float, float] = _MAT_ID,
) -> int:
    """Consolidate same-family/style `WinAnsi<->Type0` mid-line switches into one Type0 /Identity-H font."""
    tcfg = cfg.get("typography", {})
    if not bool(tcfg.get("text_fragmentation", {}).get("consolidate_midline_type0_switches", True)):
        return 0
    fcfg = cfg.get("fonts", {})
    formula_prefixes = tuple(fcfg.get("allowed_formula_prefixes", ()))
    fdict = _res_subdict(owner, "/Font")
    if not fdict:
        return 0
    fmetas = {str(fn): _parse_font_style_info(fo, formula_prefixes) for fn, fo in fdict.items() if isinstance(fo, pikepdf.Dictionary)}

    try:
        insts = pikepdf.parse_content_stream(owner)
    except Exception:
        return 0

    # Parse BT..ET blocks and collect candidate lines with mid-line WinAnsi<->Type0 switches
    ctm_stack = [base_ctm]
    local_ctm_stack = [_MAT_ID]
    tf_name: Optional[str] = None
    tf_size: Optional[float] = None
    tl = 0.0
    needed_chars: Dict[Tuple[str, str, bool, bool], Set[int]] = {}
    bt_rewrites: Dict[int, List[Any]] = {}  # bt_start_idx -> parsed line plan
    bt_blocks: List[Tuple[int, int, Tuple[float, float, float, float, float, float], Tuple[float, float, float, float, float, float], List[Any]]] = []

    i = 0
    while i < len(insts):
        it = insts[i]
        if isinstance(it, pikepdf.ContentStreamInlineImage):
            i += 1
            continue
        op = str(it.operator)
        if op == "q":
            ctm_stack.append(ctm_stack[-1])
            local_ctm_stack.append(local_ctm_stack[-1])
        elif op == "Q" and len(ctm_stack) > 1:
            ctm_stack.pop()
            local_ctm_stack.pop()
        elif op == "cm" and len(it.operands) == 6:
            cm_v = [float(v) for v in it.operands]
            ctm_stack[-1] = _mat_mul(cm_v, ctm_stack[-1])
            local_ctm_stack[-1] = _mat_mul(cm_v, local_ctm_stack[-1])
        elif op == "Tf" and len(it.operands) >= 2:
            tf_name = str(it.operands[0])
            tf_size = float(it.operands[1])
        elif op == "TL" and it.operands:
            tl = float(it.operands[0])
        elif op == "BT":
            j = i + 1
            while j < len(insts) and (isinstance(insts[j], pikepdf.ContentStreamInlineImage) or str(insts[j].operator) != "ET"):
                j += 1
            bt_blocks.append((i, j, ctm_stack[-1], local_ctm_stack[-1], insts[i + 1 : j]))
            i = j + 1
            continue
        i += 1

    if not bt_blocks:
        return 0

    for bt_idx, (bt_s, bt_e, bt_ctm, bt_lctm, body) in enumerate(bt_blocks):
        tlm = _MAT_ID
        tm = _MAT_ID
        cur_fn = tf_name
        cur_fs = tf_size
        cur_tl = tl
        # Split body into baseline segments
        lines: List[Dict[str, Any]] = []
        cur_line: Optional[Dict[str, Any]] = None
        pending_pre_ops: List[Any] = []
        last_tm_line: Optional[Tuple[float, float, float, float, float, float]] = None
        last_eff_fs: Optional[float] = None
        last_style_key: Optional[Tuple[str, bool, bool]] = None
        last_seg_adv_pt = 0.0

        for bo in body:
            if isinstance(bo, pikepdf.ContentStreamInlineImage):
                pending_pre_ops.append(bo)
                continue
            bop = str(bo.operator)
            bargs = bo.operands
            if bop == "Tf" and len(bargs) >= 2:
                cur_fn = str(bargs[0])
                cur_fs = float(bargs[1])
                pending_pre_ops.append(bo)
            elif bop == "TL" and bargs:
                cur_tl = float(bargs[0])
                pending_pre_ops.append(bo)
            elif bop == "Tm" and len(bargs) == 6:
                tlm = tm = tuple(float(v) for v in bargs)  # type: ignore[assignment]
                pending_pre_ops.append(bo)
            elif bop in ("Td", "TD") and len(bargs) == 2:
                tx, ty = float(bargs[0]), float(bargs[1])
                if bop == "TD":
                    cur_tl = -ty
                tlm = tm = _mat_mul((1.0, 0.0, 0.0, 1.0, tx, ty), tlm)
                pending_pre_ops.append(bo)
            elif bop == "T*":
                tlm = tm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -cur_tl), tlm)
                pending_pre_ops.append(bo)
            elif bop in _TEXT_SHOW_OPS:
                if bop in ("'", '"'):
                    tlm = tm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -cur_tl), tlm)
                fm = fmetas.get(cur_fn or "")
                tscale = math.hypot(tm[0], tm[1])
                ty_scale = math.hypot(tm[2], tm[3])
                eff_fs = abs(float(cur_fs or 0.0)) * tscale
                style_k = (fm["fam_key"], fm["is_bold"], fm["is_italic"]) if fm else None
                same_line = False
                gap_pt = 0.0
                seg_pre = list(pending_pre_ops)
                pending_pre_ops.clear()
                if cur_line is not None and last_tm_line is not None and last_eff_fs is not None and style_k == last_style_key:
                    has_nonpos_pre = any(
                        not isinstance(pop, pikepdf.ContentStreamInlineImage) and str(pop.operator) not in ("Tf", "Td", "TD", "T*", "Tm")
                        for pop in seg_pre
                    )
                    same_lin = all(abs(tm[k] - last_tm_line[k]) <= 1e-4 * max(1.0, abs(last_tm_line[k])) for k in range(4))
                    same_sz = abs(eff_fs - last_eff_fs) <= 1e-3 * max(1.0, last_eff_fs)
                    if not has_nonpos_pre and same_lin and same_sz and tscale > 1e-6 and ty_scale > 1e-6:
                        de, df = tm[4] - last_tm_line[4], tm[5] - last_tm_line[5]
                        dy_pt = de * (tm[2] / ty_scale) + df * (tm[3] / ty_scale)
                        dx_pt = de * (tm[0] / tscale) + df * (tm[1] / tscale)
                        gap_pt = dx_pt - last_seg_adv_pt
                        if abs(dy_pt) <= 0.2 * max(eff_fs, 1e-6) and -0.35 * max(eff_fs, 1e-6) <= gap_pt <= 0.60 * max(eff_fs, 1e-6):
                            same_line = True
                if not same_line:
                    cur_line = {
                        "start_tlm": tm,
                        "end_tlm": tlm,
                        "bt_ctm": bt_ctm,
                        "bt_lctm": bt_lctm,
                        "pre_ops": seg_pre,
                        "fs": cur_fs,
                        "eff_fs": eff_fs,
                        "style_k": style_k,
                        "end_fn": cur_fn,
                        "end_fs": cur_fs,
                        "end_tl": cur_tl,
                        "segs": [],
                    }
                    lines.append(cur_line)
                    first_seg_pre: List[Any] = []
                else:
                    first_seg_pre = seg_pre
                assert cur_line is not None
                cur_line["end_tlm"] = tlm
                cur_line["end_fn"] = cur_fn
                cur_line["end_fs"] = cur_fs
                cur_line["end_tl"] = cur_tl
                cur_line["segs"].append((cur_fn, bop, bargs, fm, bo, first_seg_pre, gap_pt if same_line else 0.0))
                last_tm_line = tm
                last_eff_fs = eff_fs
                last_style_key = style_k
                raw_adv_pt = _compute_show_op_adv_em(bop, bargs, fm) * abs(float(cur_fs or 0.0))
                last_seg_adv_pt = raw_adv_pt * tscale
                if abs(raw_adv_pt) > 1e-6:
                    tm = _mat_mul((1.0, 0.0, 0.0, 1.0, raw_adv_pt, 0.0), tm)
            else:
                pending_pre_ops.append(bo)

        # Check if any line in this BT qualifies for single-Type0 consolidation
        any_consolidate = False
        for ln in lines:
            segs = ln["segs"]
            if len(segs) < 2:
                continue
            fonts_used = {s[0] for s in segs}
            if len(fonts_used) < 2:
                continue
            fms = [s[3] for s in segs]
            if any(fm is None or fm["is_formula"] for fm in fms):
                continue
            if not any(fm["is_type0_id"] for fm in fms):  # type: ignore[index]
                continue
            origin_page = _apply_mat(_mat_mul(ln["start_tlm"], bt_ctm), 0.0, 0.0)
            if _rect_preserved((origin_page[0], origin_page[1], origin_page[0], origin_page[1]), preserve_rects_pdf):
                continue
            decoded_parts: List[str] = []
            ok = True
            for s_idx, (_, sop, sargs, sfm, _, _, sgap) in enumerate(segs):
                dec = _decode_show_op_segments(sop, sargs, sfm)  # type: ignore[arg-type]
                if dec is None:
                    ok = False
                    break
                if s_idx > 0 and sgap >= 0.18 * max(float(ln["eff_fs"]), 1e-6):
                    if decoded_parts and not decoded_parts[-1].endswith((" ", "\t")) and not dec[0].startswith((" ", "\t")):
                        decoded_parts.append(" ")
                decoded_parts.append(dec[0])
            if not ok:
                continue
            full_line_txt = "".join(decoded_parts)
            fm0 = fms[0]
            assert fm0 is not None
            ttf_p = _resolve_local_ttf(fm0["fam_key"], fm0["is_bold"], fm0["is_italic"])
            if not ttf_p:
                state["warnings"].append(
                    f"Mid-line Type0 consolidation skipped for family `{fm0['fam_disp']}` (local TTF not found)."
                )
                continue
            req_cps = {ord(c) for c in full_line_txt}
            if not _ttf_supports_codepoints(ttf_p, req_cps | {0x20}):
                state["warnings"].append(
                    f"Mid-line Type0 consolidation skipped for family `{fm0['fam_disp']}` (local TTF lacks required codepoints)."
                )
                continue
            ln["consolidate_text"] = full_line_txt
            ln["ttf_path"] = ttf_p
            ln["fam_disp"] = fm0["fam_disp"]
            fkey = (ttf_p, fm0["fam_disp"], fm0["is_bold"], fm0["is_italic"])
            needed_chars.setdefault(fkey, set()).update(req_cps)
            any_consolidate = True

        if any_consolidate:
            bt_rewrites[bt_s] = (bt_e, bt_ctm, lines, pending_pre_ops, bt_idx < len(bt_blocks) - 1)  # type: ignore[assignment]

    if not bt_rewrites:
        return 0

    # Build one unified Type0 font per (ttf_path, fam_disp, bold, italic)
    fdict = _clone_owner_font_dict_unshared(owner) or fdict
    built_fonts: Dict[Tuple[str, str, bool, bool], Tuple[pikepdf.Name, Dict[int, int]]] = {}
    font_counter = 1
    for fkey, cps in needed_chars.items():
        ttf_p, fam_disp, is_b, is_i = fkey
        t0_dict, cp2gid = _build_unified_type0_font(pdf, ttf_p, cps | {0x20}, fam_disp, is_b, is_i)
        fnm, font_counter = _next_unique_name(fdict, "UniT0", font_counter)
        fdict[fnm] = t0_dict
        built_fonts[fkey] = (fnm, cp2gid)

    # Rewrite consolidated BT blocks cleanly
    consolidated_lines = 0
    new_insts: List[Any] = []
    idx = 0
    while idx < len(insts):
        if idx in bt_rewrites:
            bt_e, bt_ctm, lines, tail_ops, has_next_bt = bt_rewrites[idx]  # type: ignore[misc]
            new_insts.append(insts[idx])  # BT
            for li, ln in enumerate(lines):
                if "consolidate_text" in ln:
                    has_td_lead = any(not isinstance(pop, pikepdf.ContentStreamInlineImage) and str(pop.operator) == "TD" for pop in ln["pre_ops"]) or any(
                        not isinstance(pop, pikepdf.ContentStreamInlineImage) and str(pop.operator) == "TD"
                        for s in ln["segs"] for pop in s[5]
                    )
                    for pop in ln["pre_ops"]:
                        if isinstance(pop, pikepdf.ContentStreamInlineImage) or str(pop.operator) not in ("Tf", "Tm", "Td", "TD", "T*"):
                            new_insts.append(pop)
                    if has_td_lead:
                        new_insts.append(pikepdf.ContentStreamInstruction([_pdf_num(float(ln["end_tl"]), 4)], pikepdf.Operator("TL")))
                    fkey = (ln["ttf_path"], ln["fam_disp"], ln["style_k"][1], ln["style_k"][2])
                    fnm, cp2gid = built_fonts[fkey]
                    new_insts.append(pikepdf.ContentStreamInstruction([_pdf_num(v, 6) for v in ln["start_tlm"]], pikepdf.Operator("Tm")))
                    new_insts.append(pikepdf.ContentStreamInstruction([fnm, _pdf_num(float(ln["fs"] or 1.0), 4)], pikepdf.Operator("Tf")))
                    txt = ln["consolidate_text"]
                    raw = b"".join(cp2gid[ord(ch)].to_bytes(2, "big") for ch in txt)
                    new_insts.append(pikepdf.ContentStreamInstruction([pikepdf.String(raw)], pikepdf.Operator("Tj")))
                    next_uncons = li + 1 < len(lines) and "consolidate_text" not in lines[li + 1]
                    if next_uncons and ln.get("end_tlm") and ln["end_tlm"] != ln["start_tlm"]:
                        new_insts.append(pikepdf.ContentStreamInstruction([_pdf_num(v, 6) for v in ln["end_tlm"]], pikepdf.Operator("Tm")))
                    if (next_uncons or (li + 1 == len(lines) and has_next_bt)) and ln.get("end_fn"):
                        new_insts.append(pikepdf.ContentStreamInstruction([pikepdf.Name(ln["end_fn"]), _pdf_num(float(ln["end_fs"] or 1.0), 4)], pikepdf.Operator("Tf")))
                    consolidated_lines += 1
                    state["consolidated_text_ops_delta"] += (1 - len(ln["segs"]))
                    eff_fs = max(4.0, ln["eff_fs"])
                    tscale_l = max(math.hypot(float(ln["start_tlm"][0]), float(ln["start_tlm"][1])), 1e-6)
                    fs_txt = max(abs(float(ln["fs"] or 1.0)), eff_fs / tscale_l)
                    est_w = max(fs_txt, len(txt) * 0.65 * fs_txt)
                    corners = [(-fs_txt, -fs_txt), (est_w + fs_txt, -fs_txt), (-fs_txt, 1.5 * fs_txt), (est_w + fs_txt, 1.5 * fs_txt)]
                    m_loc = _mat_mul(ln["start_tlm"], ln["bt_lctm"])
                    tb_loc = _bbox_pts([_apply_mat(m_loc, cx, cy) for cx, cy in corners])
                    if tb_loc:
                        state["text_edit_bboxes"].append(tb_loc)
                else:
                    new_insts.extend(ln["pre_ops"])
                    for seg in ln["segs"]:
                        new_insts.extend(seg[5])
                        new_insts.append(seg[4])
            new_insts.extend(tail_ops)
            if bt_e < len(insts):
                new_insts.append(insts[bt_e])
            idx = bt_e + 1
            continue
        new_insts.append(insts[idx])
        idx += 1

    bs = pikepdf.unparse_content_stream(new_insts)
    if is_page:
        owner["/Contents"] = pdf.make_stream(bs)
    else:
        owner.write(bs)
    return consolidated_lines


def _load_type0_glyph_metrics(fobj: pikepdf.Dictionary) -> Dict[str, Any]:
    """Load PDF `/W` advances and embedded TTF/CFF horizontal bounding centers in 1/1000 em units."""
    metrics: Dict[str, Any] = {"w_map": {}, "dw": 1000.0, "cid2gid": None, "centers_1000": {}, "fallback_centers_1000": {}}
    darr = fobj.get("/DescendantFonts")
    df = darr[0] if isinstance(darr, pikepdf.Array) and darr else None
    if not isinstance(df, pikepdf.Dictionary):
        return metrics
    dw = float(df.get("/DW", 1000.0))
    metrics["dw"] = dw

    cid2gid_obj = df.get("/CIDToGIDMap")
    cid2gid: Optional[Tuple[int, ...]] = None
    if isinstance(cid2gid_obj, pikepdf.Stream):
        raw_map = bytes(cid2gid_obj.read_bytes())
        n = len(raw_map) // 2
        cid2gid = struct.unpack(f">{n}H", raw_map[: n * 2])
    metrics["cid2gid"] = cid2gid

    fd = df.get("/FontDescriptor")
    ff2 = fd.get("/FontFile2") if isinstance(fd, pikepdf.Dictionary) else None
    ff3 = fd.get("/FontFile3") if isinstance(fd, pikepdf.Dictionary) else None
    tt: Optional[TTFont] = None
    try:
        if isinstance(ff2, pikepdf.Stream):
            tt = TTFont(io.BytesIO(bytes(ff2.read_bytes())))
        elif isinstance(ff3, pikepdf.Stream) and str(ff3.get("/Subtype", "")) == "/OpenType":
            tt = TTFont(io.BytesIO(bytes(ff3.read_bytes())))
        if tt is not None and "head" in tt:
            upem = float(tt["head"].unitsPerEm)
            go = tt.getGlyphOrder()
            max_cid = (len(cid2gid) - 1) if cid2gid is not None else (len(go) - 1)
            w_map = _parse_cid_w_array(df.get("/W"), max(max_cid, 65535))
            metrics["w_map"] = w_map
            gs = tt.getGlyphSet()
            hmtx = tt["hmtx"].metrics if "hmtx" in tt else {}
            centers: Dict[int, float] = {}
            fb_centers: Dict[int, float] = {}
            for cid in range(max_cid + 1):
                gid = cid2gid[cid] if (cid2gid is not None and cid < len(cid2gid)) else cid
                if gid < 0 or gid >= len(go):
                    continue
                gname = go[gid]
                w_adv = w_map.get(cid, (float(hmtx[gname][0]) * 1000.0 / upem) if gname in hmtx else dw)
                fb_centers[cid] = 0.5 * w_adv
                try:
                    pen = BoundsPen(gs)
                    gs[gname].draw(pen)
                    if pen.bounds is not None:
                        x_min, _, x_max, _ = pen.bounds
                        centers[cid] = 0.5 * (float(x_min) + float(x_max)) * 1000.0 / upem
                except Exception:
                    pass
            metrics["centers_1000"] = centers
            metrics["fallback_centers_1000"] = fb_centers
        else:
            metrics["w_map"] = _parse_cid_w_array(df.get("/W"), 65535)
    except Exception:
        metrics["w_map"] = _parse_cid_w_array(df.get("/W"), 65535)
    finally:
        if tt is not None:
            try:
                tt.close()
            except Exception:
                pass
    return metrics


def _extract_mn_in_owner(
    pdf: pikepdf.Pdf,
    owner: pikepdf.Object,
    is_page: bool,
    cfg: Dict[str, Any],
    preserve_rects_pdf: Sequence[Tuple[float, float, float, float]],
    state: Dict[str, Any],
    *,
    base_ctm: Tuple[float, float, float, float, float, float] = _MAT_ID,
) -> int:
    """Isolate Unicode `Mn` combining marks from multi-char `Tj`/`TJ` runs into centered overlay `BT..ET`."""
    tcfg = cfg.get("typography", {})
    if not bool(tcfg.get("text_fragmentation", {}).get("forbid_combining_mn_in_text_runs", True)):
        return 0
    fcfg = cfg.get("fonts", {})
    formula_prefixes = tuple(fcfg.get("allowed_formula_prefixes", ()))
    fdict = _res_subdict(owner, "/Font")
    if not fdict:
        return 0

    fmetas = {str(fn): _parse_font_style_info(fo, formula_prefixes) for fn, fo in fdict.items() if isinstance(fo, pikepdf.Dictionary)}
    gmetrics_cache: Dict[str, Dict[str, Any]] = {}

    def get_gm(fn: str) -> Dict[str, Any]:
        if fn not in gmetrics_cache:
            fo = fdict.get(pikepdf.Name(fn if fn.startswith("/") else f"/{fn}"))
            gmetrics_cache[fn] = _load_type0_glyph_metrics(fo) if isinstance(fo, pikepdf.Dictionary) else {}
        return gmetrics_cache[fn]

    try:
        insts = pikepdf.parse_content_stream(owner)
    except Exception:
        return 0

    gstack: List[Dict[str, Any]] = [{"ctm": base_ctm, "local_ctm": _MAT_ID, "tf_name": None, "tf_size": None, "tl": 0.0, "tc": 0.0, "tw": 0.0, "th": 1.0, "trise": 0.0}]
    out: List[Any] = []
    mn_extracted = 0
    i = 0

    while i < len(insts):
        it = insts[i]
        if isinstance(it, pikepdf.ContentStreamInlineImage):
            out.append(it)
            i += 1
            continue
        top = gstack[-1]
        op = str(it.operator)
        args = it.operands

        if op == "q":
            gstack.append(dict(top))
            out.append(it)
            i += 1
            continue
        if op == "Q":
            if len(gstack) > 1:
                gstack.pop()
            out.append(it)
            i += 1
            continue
        if op == "cm" and len(args) == 6:
            cm_v = [float(v) for v in args]
            top["ctm"] = _mat_mul(cm_v, top["ctm"])
            top["local_ctm"] = _mat_mul(cm_v, top["local_ctm"])
            out.append(it)
            i += 1
            continue
        if op == "Tf" and len(args) >= 2:
            top["tf_name"] = str(args[0])
            top["tf_size"] = float(args[1])
            out.append(it)
            i += 1
            continue
        if op == "TL" and args:
            top["tl"] = float(args[0])
            out.append(it)
            i += 1
            continue
        if op == "Tc" and args:
            top["tc"] = float(args[0])
            out.append(it)
            i += 1
            continue
        if op == "Tw" and args:
            top["tw"] = float(args[0])
            out.append(it)
            i += 1
            continue
        if op == "Tz" and args:
            top["th"] = float(args[0]) / 100.0
            out.append(it)
            i += 1
            continue
        if op == "Ts" and args:
            top["trise"] = float(args[0])
            out.append(it)
            i += 1
            continue

        if op != "BT":
            out.append(it)
            i += 1
            continue

        j = i + 1
        while j < len(insts) and (isinstance(insts[j], pikepdf.ContentStreamInlineImage) or str(insts[j].operator) != "ET"):
            j += 1
        body = insts[i + 1 : j]
        bt_ctm = top["ctm"]
        bt_lctm = top["local_ctm"]
        tlm = _MAT_ID
        tm = _MAT_ID
        cur_fn = top["tf_name"]
        cur_fs = float(top["tf_size"]) if top["tf_size"] is not None else 0.0
        cur_tl = top["tl"]
        cur_tc = top["tc"]
        cur_tw = top["tw"]
        cur_th = top["th"]
        cur_trise = top["trise"]
        bt_color_ops: List[Any] = []
        new_bt_body: List[Any] = []
        overlay_bts: List[List[Any]] = []

        for bo in body:
            if isinstance(bo, pikepdf.ContentStreamInlineImage):
                new_bt_body.append(bo)
                continue
            bop = str(bo.operator)
            bargs = bo.operands
            if bop == "Tf" and len(bargs) >= 2:
                cur_fn = str(bargs[0])
                cur_fs = float(bargs[1])
                new_bt_body.append(bo)
            elif bop == "TL" and bargs:
                cur_tl = float(bargs[0])
                new_bt_body.append(bo)
            elif bop == "Tc" and bargs:
                cur_tc = float(bargs[0])
                new_bt_body.append(bo)
            elif bop == "Tw" and bargs:
                cur_tw = float(bargs[0])
                new_bt_body.append(bo)
            elif bop == "Tz" and bargs:
                cur_th = float(bargs[0]) / 100.0
                new_bt_body.append(bo)
            elif bop == "Ts" and bargs:
                cur_trise = float(bargs[0])
                new_bt_body.append(bo)
            elif bop in ("g", "G", "rg", "RG", "k", "K", "cs", "CS", "sc", "SC", "scn", "SCN", "gs"):
                bt_color_ops.append(bo)
                new_bt_body.append(bo)
            elif bop == "Tm" and len(bargs) == 6:
                tlm = tm = tuple(float(v) for v in bargs)  # type: ignore[assignment]
                new_bt_body.append(bo)
            elif bop in ("Td", "TD") and len(bargs) == 2:
                tx, ty = float(bargs[0]), float(bargs[1])
                if bop == "TD":
                    cur_tl = -ty
                tlm = tm = _mat_mul((1.0, 0.0, 0.0, 1.0, tx, ty), tlm)
                new_bt_body.append(bo)
            elif bop == "T*":
                tlm = tm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -cur_tl), tlm)
                new_bt_body.append(bo)
            elif bop in _TEXT_SHOW_OPS:
                if bop == "'":
                    tlm = tm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -cur_tl), tlm)
                elif bop == '"' and len(bargs) >= 3:
                    cur_tw, cur_tc = float(bargs[0]), float(bargs[1])
                    tlm = tm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -cur_tl), tlm)

                fm = fmetas.get(cur_fn or "")
                origin_page = _apply_mat(_mat_mul(tm, bt_ctm), 0.0, 0.0)
                if (
                    fm is None
                    or fm["is_formula"]
                    or not fm["is_type0_id"]
                    or not fm["cid_cmap"]
                    or _rect_preserved((origin_page[0], origin_page[1], origin_page[0], origin_page[1]), preserve_rects_pdf)
                ):
                    new_bt_body.append(bo)
                    adv_skip = _compute_show_op_adv_em(bop, bargs, fm) * cur_fs * cur_th
                    if abs(adv_skip) > 1e-6:
                        tm = _mat_mul((1.0, 0.0, 0.0, 1.0, adv_skip, 0.0), tm)
                    continue

                # Parse TJ or Tj elements into CID sequences
                elems: List[Tuple[str, Any]] = []
                total_cids = 0
                if bop == "TJ" and bargs and isinstance(bargs[0], pikepdf.Array):
                    for el in bargs[0]:
                        if isinstance(el, pikepdf.String):
                            rb = bytes(el)
                            cids = [int.from_bytes(rb[k : k + 2], "big") for k in range(0, len(rb) - 1, 2)]
                            elems.append(("STR", cids))
                            total_cids += len(cids)
                        else:
                            elems.append(("NUM", float(el)))
                else:
                    str_op = bargs[-1] if (bop == '"' and len(bargs) >= 3) else (bargs[0] if bargs else None)
                    if isinstance(str_op, pikepdf.String):
                        rb = bytes(str_op)
                        cids = [int.from_bytes(rb[k : k + 2], "big") for k in range(0, len(rb) - 1, 2)]
                        elems.append(("STR", cids))
                        total_cids += len(cids)

                cmap = fm["cid_cmap"]
                has_mn = any(
                    unicodedata.category(ch) == "Mn"
                    for kind, val in elems if kind == "STR"
                    for cid in val
                    for ch in (cmap.get(cid, ""),)
                    if ch
                )
                if not has_mn or total_cids <= 1:
                    new_bt_body.append(bo)
                    adv_skip = _compute_show_op_adv_em(bop, bargs, fm) * cur_fs * cur_th
                    if abs(adv_skip) > 1e-6:
                        tm = _mat_mul((1.0, 0.0, 0.0, 1.0, adv_skip, 0.0), tm)
                    continue

                gm = get_gm(cur_fn or "")
                w_map = gm.get("w_map", {})
                dw = float(gm.get("dw", 1000.0))
                centers = gm.get("centers_1000", {})
                fb_centers = gm.get("fallback_centers_1000", {})

                t_start = tm
                x_cursor = 0.0
                last_base_x = 0.0
                last_base_center = 0.0
                new_elems: List[Tuple[str, Any]] = []

                for kind, val in elems:
                    if kind == "NUM":
                        x_cursor -= (float(val) / 1000.0) * cur_fs * cur_th
                        new_elems.append((kind, val))
                        continue
                    kept_cids: List[int] = []
                    for cid in val:
                        ch = cmap.get(cid, "")
                        w_1000 = float(w_map.get(cid, dw))
                        c_1000 = float(centers.get(cid, fb_centers.get(cid, 0.5 * w_1000)))
                        if ch and unicodedata.category(ch) == "Mn":
                            x_mn_local = x_cursor if not kept_cids and last_base_x == 0.0 and last_base_center == 0.0 else (
                                last_base_x + ((last_base_center - c_1000) / 1000.0) * cur_fs * cur_th
                            )
                            t_ov = _mat_mul((1.0, 0.0, 0.0, 1.0, x_mn_local, cur_trise), t_start)
                            ov_ops = list(bt_color_ops) + [
                                pikepdf.ContentStreamInstruction([pikepdf.Name(cur_fn), _pdf_num(cur_fs, 4)], pikepdf.Operator("Tf")),
                            ]
                            if abs(cur_tc) > 1e-6:
                                ov_ops.append(pikepdf.ContentStreamInstruction([_pdf_num(cur_tc, 4)], pikepdf.Operator("Tc")))
                            if abs(cur_tw) > 1e-6:
                                ov_ops.append(pikepdf.ContentStreamInstruction([_pdf_num(cur_tw, 4)], pikepdf.Operator("Tw")))
                            if abs(cur_th - 1.0) > 1e-6:
                                ov_ops.append(pikepdf.ContentStreamInstruction([_pdf_num(cur_th * 100.0, 4)], pikepdf.Operator("Tz")))
                            ov_ops.extend([
                                pikepdf.ContentStreamInstruction([_pdf_num(v, 6) for v in t_ov], pikepdf.Operator("Tm")),
                                pikepdf.ContentStreamInstruction([pikepdf.String(cid.to_bytes(2, "big"))], pikepdf.Operator("Tj")),
                            ])
                            overlay_bts.append(ov_ops)
                            mn_extracted += 1
                            state["mn_overlay_bts_added"] += 1

                            m_full = _mat_mul(t_start, bt_lctm)
                            base_pt = _apply_mat(m_full, last_base_x, cur_trise)
                            mn_pt = _apply_mat(m_full, x_mn_local, cur_trise)
                            eff_fs_loc = max(4.0, abs(cur_fs) * _mat_scale(m_full))
                            b_lo_x = min(base_pt[0], mn_pt[0]) - 0.6 * eff_fs_loc
                            b_hi_x = max(base_pt[0], mn_pt[0]) + 1.2 * eff_fs_loc
                            b_lo_y = min(base_pt[1], mn_pt[1]) - 0.6 * eff_fs_loc
                            b_hi_y = max(base_pt[1], mn_pt[1]) + 1.4 * eff_fs_loc
                            state["mn_edit_boxes"].append(((b_lo_x, b_lo_y, b_hi_x, b_hi_y), eff_fs_loc))

                            if abs(w_1000) > 1e-4:
                                x_cursor += ((w_1000 / 1000.0) * cur_fs + cur_tc) * cur_th
                        else:
                            last_base_x = x_cursor
                            last_base_center = c_1000
                            kept_cids.append(cid)
                            adv = ((w_1000 / 1000.0) * cur_fs + cur_tc + (cur_tw if ch == " " else 0.0)) * cur_th
                            x_cursor += adv
                    if kept_cids:
                        new_elems.append(("STR", kept_cids))

                tm = _mat_mul((1.0, 0.0, 0.0, 1.0, x_cursor, 0.0), t_start)
                kept_strs = [b"".join(c.to_bytes(2, "big") for c in val) for k, val in new_elems if k == "STR"]
                if bop == "TJ" and len(new_elems) > 1:
                    arr_items = [
                        pikepdf.String(b"".join(c.to_bytes(2, "big") for c in val)) if k == "STR" else _pdf_num(val, 4)
                        for k, val in new_elems
                    ]
                    new_bt_body.append(pikepdf.ContentStreamInstruction([pikepdf.Array(arr_items)], pikepdf.Operator("TJ")))
                else:
                    joined = b"".join(kept_strs)
                    if bop == "'":
                        new_bt_body.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("T*")))
                    elif bop == '"' and len(bargs) >= 3:
                        new_bt_body.append(pikepdf.ContentStreamInstruction([bargs[0]], pikepdf.Operator("Tw")))
                        new_bt_body.append(pikepdf.ContentStreamInstruction([bargs[1]], pikepdf.Operator("Tc")))
                        new_bt_body.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("T*")))
                    new_bt_body.append(pikepdf.ContentStreamInstruction([pikepdf.String(joined)], pikepdf.Operator("Tj")))
            else:
                new_bt_body.append(bo)

        out.append(insts[i])
        out.extend(new_bt_body)
        out.append(insts[j] if j < len(insts) else pikepdf.ContentStreamInstruction([], pikepdf.Operator("ET")))
        for ov in overlay_bts:
            out.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("q")))
            out.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("BT")))
            out.extend(ov)
            out.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("ET")))
            out.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("Q")))
        i = j + 1

    if mn_extracted:
        bs = pikepdf.unparse_content_stream(out)
        if is_page:
            owner["/Contents"] = pdf.make_stream(bs)
        else:
            owner.write(bs)
    return mn_extracted


def _repair_text_runs_stage2(
    pdf: pikepdf.Pdf,
    page_idx: int,
    cfg: Dict[str, Any],
    pctx: Dict[str, Any],
    state: Dict[str, Any],
    *,
    doc_pres_fonts: Optional[Set[Tuple[int, int]]] = None,
    clone_cache: Optional[Dict[Tuple[Tuple[int, int], Tuple[float, ...]], Tuple[pikepdf.Stream, bool, int, int, List[Tuple[float, float, float, float]], List[Tuple[Tuple[float, float, float, float], float]], List[str]]]] = None,
    doc_og_counts: Optional[Dict[Tuple[int, int], int]] = None,
) -> Tuple[int, int, int]:
    """Repair CIDToGIDMap, consolidate mid-line WinAnsi<->Type0 switches, and extract centered Mn overlays."""
    page = pdf.pages[page_idx]
    pres_names = pctx["preserve_names"]
    pres_any = pctx["preserved_any_objgens"]
    pres_rects = pctx["preserve_rects_pdf"]
    cid_fixed = _ensure_type0_cidtogid_identity(pdf, page_idx, cfg, pctx, doc_pres_fonts=doc_pres_fonts)
    if doc_og_counts is None:
        doc_og_counts = _doc_placed_form_counts(pdf)
    if clone_cache is None:
        clone_cache = {}
    consolidated = 0
    mn_extracted = 0

    def _proj_bbox(bb: Tuple[float, float, float, float], m: Tuple[float, float, float, float, float, float]) -> Optional[Tuple[float, float, float, float]]:
        return _bbox_pts([_apply_mat(m, cx, cy) for cx, cy in ((bb[0], bb[1]), (bb[2], bb[1]), (bb[0], bb[3]), (bb[2], bb[3]))])

    def walk_text(
        owner: pikepdf.Object,
        is_page: bool,
        base_ctm: Tuple[float, float, float, float, float, float],
        depth: int,
    ) -> Tuple[bool, int, int, List[Tuple[float, float, float, float]], List[Tuple[Tuple[float, float, float, float], float]], List[str]]:
        nonlocal consolidated, mn_extracted
        if depth > 8:
            return False, 0, 0, [], [], []
        own_st: Dict[str, Any] = {
            "consolidated_text_ops_delta": 0,
            "mn_overlay_bts_added": 0,
            "text_edit_bboxes": [],
            "mn_edit_boxes": [],
            "warnings": [],
        }
        c1 = _consolidate_midline_type0_in_owner(
            pdf, owner, is_page, cfg, pres_rects, own_st, base_ctm=base_ctm
        )
        c2 = _extract_mn_in_owner(
            pdf, owner, is_page, cfg, pres_rects, own_st, base_ctm=base_ctm
        )
        consolidated += c1
        mn_extracted += c2
        own_cd = int(own_st["consolidated_text_ops_delta"])
        own_ma = int(own_st["mn_overlay_bts_added"])
        own_tb: List[Tuple[float, float, float, float]] = list(own_st["text_edit_bboxes"])
        own_mb: List[Tuple[Tuple[float, float, float, float], float]] = list(own_st["mn_edit_boxes"])
        own_warns: List[str] = list(own_st["warnings"])
        changed = False
        try:
            insts = pikepdf.parse_content_stream(owner)
        except Exception:
            if is_page:
                state["consolidated_text_ops_delta"] += own_cd
                state["mn_overlay_bts_added"] += own_ma
                state["text_edit_bboxes"].extend(own_tb)
                state["mn_edit_boxes"].extend(own_mb)
                state["warnings"].extend(own_warns)
            return bool(c1 or c2), own_cd, own_ma, own_tb, own_mb, own_warns

        xos = _res_subdict(owner, "/XObject")
        if xos:
            ctm_stack = [base_ctm]
            lctm_stack = [_MAT_ID]
            out: List[Any] = []
            fcounter = 1
            for it in insts:
                if isinstance(it, pikepdf.ContentStreamInlineImage):
                    out.append(it)
                    continue
                op = str(it.operator)
                args = it.operands
                if op == "q":
                    ctm_stack.append(ctm_stack[-1])
                    lctm_stack.append(lctm_stack[-1])
                elif op == "Q" and len(ctm_stack) > 1:
                    ctm_stack.pop()
                    lctm_stack.pop()
                elif op == "cm" and len(args) == 6:
                    cm_v = [float(v) for v in args]
                    ctm_stack[-1] = _mat_mul(cm_v, ctm_stack[-1])
                    lctm_stack[-1] = _mat_mul(cm_v, lctm_stack[-1])
                elif op == "Do" and args:
                    nm = str(args[0])
                    xo = xos.get(args[0])
                    if isinstance(xo, pikepdf.Stream) and str(xo.get("/Subtype", "")) == "/Form":
                        fm = _get_matrix(xo, "/Matrix")
                        fctm = _mat_mul(fm, ctm_stack[-1])
                        fb = _get_box(xo, "/BBox")
                        pbb = _bbox_pts([_apply_mat(fctm, cx, cy) for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))])
                        if nm not in pres_names and xo.objgen not in pres_any and not _rect_preserved(pbb, pres_rects, min_overlap_ratio=0.80):
                            og = xo.objgen
                            is_shared = og != (0, 0) and doc_og_counts.get(og, 1) > 1
                            ctm_k = tuple(round(v, 4) for v in fctm) if pres_rects else ()
                            ckey = (og, ctm_k)
                            if og != (0, 0) and ckey in clone_cache:
                                txo, c_mod, c_cd, c_ma, c_tb, c_mb, c_warns = clone_cache[ckey]
                                hit_swap = bool(c_mod and txo.objgen != og)
                            else:
                                txo = _clone_stream_in_pdf(pdf, xo) if is_shared else xo
                                c_mod, c_cd, c_ma, c_tb, c_mb, c_warns = walk_text(txo, False, fctm, depth + 1)
                                if og != (0, 0):
                                    clone_cache[ckey] = (txo, c_mod, c_cd, c_ma, c_tb, c_mb, c_warns)
                                hit_swap = bool(c_mod and txo.objgen != og)
                            m_up = _mat_mul(fm, lctm_stack[-1])
                            s_up = _mat_scale(m_up)
                            own_cd += c_cd
                            own_ma += c_ma
                            own_warns.extend(c_warns)
                            for tb in c_tb:
                                ptb = _proj_bbox(tb, m_up)
                                if ptb:
                                    own_tb.append(ptb)
                            for mb, mfs in c_mb:
                                pmb = _proj_bbox(mb, m_up)
                                if pmb:
                                    own_mb.append((pmb, mfs * s_up))
                            if hit_swap:
                                fnm, fcounter = _next_unique_name(xos, "TxtFm", fcounter)
                                xos[fnm] = txo
                                out.append(pikepdf.ContentStreamInstruction([fnm], pikepdf.Operator("Do")))
                                changed = True
                                continue
                out.append(it)
            if changed:
                bs = pikepdf.unparse_content_stream(out)
                if is_page:
                    page.obj["/Contents"] = pdf.make_stream(bs)
                else:
                    owner.write(bs)

        if is_page:
            state["consolidated_text_ops_delta"] += own_cd
            state["mn_overlay_bts_added"] += own_ma
            state["text_edit_bboxes"].extend(own_tb)
            state["mn_edit_boxes"].extend(own_mb)
            state["warnings"].extend(own_warns)
        return bool(c1 or c2 or changed), own_cd, own_ma, own_tb, own_mb, own_warns

    walk_text(page.obj, True, _MAT_ID, 0)
    return cid_fixed, consolidated, mn_extracted


def _quantize_target_stroke(
    w_eff: float,
    allowed_lws: Sequence[float],
    lw_tol: float,
    breakpoints_pt: Sequence[Sequence[float]],
    exempt_above_pt: float,
    map_rules: Sequence[Tuple[float, float]],
) -> Tuple[bool, float]:
    """Return `(should_rewrite, target_pt)` for effective stroke width `w_eff`."""
    if w_eff > exempt_above_pt + 1e-6:
        return False, w_eff
    best_map: Optional[Tuple[float, float]] = None
    for src_w, dst_w in map_rules:
        diff = abs(w_eff - src_w)
        if diff <= max(lw_tol, 0.02) + 1e-6:
            if best_map is None or diff < best_map[0]:
                best_map = (diff, dst_w)
    if best_map is not None:
        return abs(w_eff - best_map[1]) > 1e-4, best_map[1]
    if allowed_lws and any(abs(w_eff - t) <= 1e-4 for t in allowed_lws):
        return False, w_eff
    for thr, tier in breakpoints_pt:
        if w_eff <= float(thr) + 1e-6:
            return True, float(tier)
    if breakpoints_pt:
        return True, float(breakpoints_pt[-1][1])
    return False, w_eff


def _quantize_strokes_stage2(
    pdf: pikepdf.Pdf,
    page_idx: int,
    cfg: Dict[str, Any],
    pctx: Dict[str, Any],
    map_rules: Sequence[Tuple[float, float]],
    state: Dict[str, Any],
    *,
    clone_cache: Optional[Dict[Tuple[Any, ...], Tuple[pikepdf.Stream, bool, List[Tuple[Any, Tuple[float, ...], float]], int, List[float]]]] = None,
    doc_og_counts: Optional[Dict[Tuple[int, int], int]] = None,
) -> int:
    """Quantize non-preserved `[0, 2.50] pt` stroked paths to `[0.25, 0.5, 0.75, 1.0] pt` cleanly."""
    gcfg = cfg.get("geometry_and_color", {})
    sq_cfg = gcfg.get("stroke_auto_quantize", {})
    if not bool(sq_cfg.get("enabled", True)) and not map_rules:
        return 0
    allowed_lws = [float(v) for v in gcfg.get("allowed_fixed_line_widths_pt", [0.25, 0.5, 0.75, 1.0])]
    lw_tol = float(gcfg.get("line_width_tolerance_pt", 0.02))
    breakpoints_pt = sq_cfg.get("breakpoints_pt", [[0.375, 0.25], [0.625, 0.5], [0.875, 0.75], [2.50, 1.0]])
    exempt_above_pt = float(sq_cfg.get("exempt_above_pt", 2.50))
    aniso_max = float(sq_cfg.get("anisotropy_max_ratio", 0.02))

    page = pdf.pages[page_idx]
    pres_names = pctx["preserve_names"]
    pres_rects = pctx["preserve_rects_pdf"]
    pres_any = pctx["preserved_any_objgens"]
    if doc_og_counts is None:
        doc_og_counts = _doc_placed_form_counts(pdf)
    if clone_cache is None:
        clone_cache = {}
    quantized_count = 0

    def process_owner(
        owner: pikepdf.Object,
        is_page: bool,
        base_ctm: Tuple[float, float, float, float, float, float],
        init_lw: float,
        depth: int,
    ) -> Tuple[bool, List[Tuple[Any, Tuple[float, ...], float]], int, List[float]]:
        nonlocal quantized_count
        if depth > 8:
            return False, [], 0, []
        try:
            insts = pikepdf.parse_content_stream(owner)
        except Exception:
            return False, [], 0, []
        xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
        gss = _res_subdict(owner, "/ExtGState") or pikepdf.Dictionary()
        stack: List[Dict[str, Any]] = [{
            "ctm": base_ctm,
            "local_ctm": _MAT_ID,
            "orig_lw": init_lw,
            "emitted_lw": init_lw,
            "CA": 1.0,
        }]
        pending_insts: List[Any] = []
        pending_cmds: List[Tuple[str, List[float]]] = []
        pending_clip: Optional[Any] = None
        out: List[Any] = []
        changed = False
        form_counter = 1
        local_srecs: List[Tuple[Any, Tuple[float, ...], float]] = []
        local_qcnt = 0
        local_targets: List[float] = []

        def restore_lw_if_dirty() -> None:
            top = stack[-1]
            if abs(top["emitted_lw"] - top["orig_lw"]) > 1e-6:
                out.append(pikepdf.ContentStreamInstruction([_pdf_num(top["orig_lw"])], pikepdf.Operator("w")))
                top["emitted_lw"] = top["orig_lw"]

        for it in insts:
            if isinstance(it, pikepdf.ContentStreamInlineImage):
                pending_insts.clear()
                pending_cmds.clear()
                pending_clip = None
                out.append(it)
                continue
            top = stack[-1]
            op = str(it.operator)
            args = it.operands

            if op == "q":
                stack.append(dict(top))
                out.append(it)
            elif op == "Q":
                if len(stack) > 1:
                    stack.pop()
                pending_insts.clear()
                pending_cmds.clear()
                pending_clip = None
                out.append(it)
            elif op == "cm" and len(args) == 6:
                cm_v = [float(v) for v in args]
                top["ctm"] = _mat_mul(cm_v, top["ctm"])
                top["local_ctm"] = _mat_mul(cm_v, top["local_ctm"])
                out.append(it)
            elif op == "w" and args:
                val = float(args[0])
                top["orig_lw"] = val
                top["emitted_lw"] = val
                out.append(it)
            elif op == "gs" and args:
                gso = gss.get(args[0])
                if isinstance(gso, pikepdf.Dictionary):
                    if "/CA" in gso:
                        top["CA"] = float(gso["/CA"])
                    if "/LW" in gso:
                        val = float(gso["/LW"])
                        top["orig_lw"] = val
                        top["emitted_lw"] = val
                out.append(it)
            elif op in _PATH_BUILD_OPS:
                pending_insts.append(it)
                pending_cmds.append((op, [float(v) for v in args]))
            elif op in ("W", "W*"):
                pending_clip = it
            elif op == "n" or op in _PAINT_FILL_OPS:
                out.extend(pending_insts)
                if pending_clip is not None:
                    out.append(pending_clip)
                out.append(it)
                pending_insts.clear()
                pending_cmds.clear()
                pending_clip = None
            elif op in _PAINT_STROKE_OPS:
                pbox = _path_cmds_bbox(pending_cmds, top["ctm"])
                in_pres = _rect_preserved(pbox, pres_rects, min_overlap_ratio=0.5)
                if top["CA"] > 0.0 and not in_pres:
                    _, _, s_mean, aniso_ratio = _mat_svd_scales(top["ctm"])
                    w_eff = top["orig_lw"] * s_mean
                    if aniso_ratio > aniso_max:
                        restore_lw_if_dirty()
                        state["warnings"].append(
                            f"Skipped stroke quantization under anisotropic CTM (aniso={aniso_ratio:.3f} > {aniso_max})."
                        )
                    else:
                        do_rw, target_pt = _quantize_target_stroke(
                            w_eff, allowed_lws, lw_tol, breakpoints_pt, exempt_above_pt, map_rules
                        )
                        if do_rw:
                            new_lw = target_pt / max(s_mean, 1e-9)
                            if abs(top["emitted_lw"] - new_lw) > 1e-6:
                                out.append(pikepdf.ContentStreamInstruction([_pdf_num(new_lw)], pikepdf.Operator("w")))
                                top["emitted_lw"] = new_lw
                                changed = True
                            local_qcnt += 1
                            local_targets.append(target_pt)
                            if pending_cmds:
                                local_srecs.append((list(pending_cmds), top["local_ctm"], max(w_eff, target_pt)))
                        else:
                            restore_lw_if_dirty()
                else:
                    restore_lw_if_dirty()
                out.extend(pending_insts)
                if pending_clip is not None:
                    out.append(pending_clip)
                out.append(it)
                pending_insts.clear()
                pending_cmds.clear()
                pending_clip = None
            elif op == "Do" and args:
                restore_lw_if_dirty()
                nm = str(args[0])
                xo = xos.get(args[0])
                if isinstance(xo, pikepdf.Stream) and str(xo.get("/Subtype")) == "/Form":
                    if nm not in pres_names and xo.objgen not in pres_any:
                        fm = _get_matrix(xo, "/Matrix")
                        fctm = _mat_mul(fm, top["ctm"])
                        fb = _get_box(xo, "/BBox")
                        pbb = _bbox_pts([_apply_mat(fctm, cx, cy) for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))])
                        if not _rect_preserved(pbb, pres_rects, min_overlap_ratio=0.80):
                            _, _, s_m, _ = _mat_svd_scales(fctm)
                            og = xo.objgen
                            is_shared = og != (0, 0) and doc_og_counts.get(og, 1) > 1
                            ctm_k = tuple(round(v, 4) for v in fctm) if pres_rects else tuple(round(v, 4) for v in fctm[:4])
                            ckey = (og, round(s_m, 4), round(top["orig_lw"], 4), ctm_k)
                            if og != (0, 0) and ckey in clone_cache:
                                target_xo, c_ch, c_srecs, c_qcnt, c_targs = clone_cache[ckey]
                                hit_swap = bool(c_ch and target_xo.objgen != og)
                            else:
                                target_xo = _clone_stream_in_pdf(pdf, xo) if is_shared else xo
                                c_ch, c_srecs, c_qcnt, c_targs = process_owner(target_xo, False, fctm, top["orig_lw"], depth + 1)
                                if og != (0, 0):
                                    clone_cache[ckey] = (target_xo, c_ch, c_srecs, c_qcnt, c_targs)
                                hit_swap = bool(c_ch and target_xo.objgen != og)
                            local_qcnt += c_qcnt
                            local_targets.extend(c_targs)
                            m_up = _mat_mul(fm, top["local_ctm"])
                            for s_cmds, s_lctm, s_rw in c_srecs:
                                local_srecs.append((s_cmds, _mat_mul(s_lctm, m_up), s_rw))
                            if hit_swap:
                                fnm, form_counter = _next_unique_name(xos, "QuantFm", form_counter)
                                xos[fnm] = target_xo
                                out.append(pikepdf.ContentStreamInstruction([fnm], pikepdf.Operator("Do")))
                                changed = True
                                continue
                out.append(it)
            else:
                out.append(it)

        if changed:
            bs = pikepdf.unparse_content_stream(out)
            if is_page:
                page.obj["/Contents"] = pdf.make_stream(bs)
            else:
                owner.write(bs)
        if is_page:
            quantized_count += local_qcnt
            state["strokes_quantized_post_targets"].extend(local_targets)
            state["changed_stroke_records"].extend(local_srecs)
        return changed, local_srecs, local_qcnt, local_targets

    process_owner(page.obj, True, _MAT_ID, 1.0, 0)
    return quantized_count


def _count_executed_ast_ops(pdf: pikepdf.Pdf) -> Dict[str, int]:
    """Count AST ops across Page execution trees (invariant to cloning shared Forms)."""
    counts = {"paint_ops": 0, "stroke_ops": 0, "fill_ops": 0, "path_build_ops": 0, "text_show_ops": 0, "clip_ops": 0, "inline_images": 0}
    vis_stack: Set[Tuple[int, int]] = set()

    def walk(owner: pikepdf.Object, depth: int) -> None:
        if depth > 8:
            return
        try:
            insts = pikepdf.parse_content_stream(owner)
        except Exception:
            return
        xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
        for it in insts:
            if isinstance(it, pikepdf.ContentStreamInlineImage):
                counts["inline_images"] += 1
                continue
            op = str(it.operator)
            if op in _PAINT_STROKE_OPS:
                counts["paint_ops"] += 1
                counts["stroke_ops"] += 1
            elif op in _PAINT_FILL_OPS:
                counts["paint_ops"] += 1
                counts["fill_ops"] += 1
            elif op in _PATH_BUILD_OPS:
                counts["path_build_ops"] += 1
            elif op in _TEXT_SHOW_OPS:
                counts["text_show_ops"] += 1
            elif op in ("W", "W*"):
                counts["clip_ops"] += 1
            elif op == "Do" and it.operands:
                xo = xos.get(it.operands[0])
                if isinstance(xo, pikepdf.Stream) and str(xo.get("/Subtype")) == "/Form":
                    og = xo.objgen
                    if og != (0, 0) and og in vis_stack:
                        continue
                    if og != (0, 0):
                        vis_stack.add(og)
                    walk(xo, depth + 1)
                    if og != (0, 0):
                        vis_stack.discard(og)

    for page in pdf.pages:
        walk(page.obj, 0)
    return counts


def _nfc_base_and_mn(txt: str) -> Tuple[str, int]:
    """Decompose via NFD before separating combining Mn marks so PyMuPDF span adjacency cannot NFC-fuse marks into bases."""
    nfd = unicodedata.normalize("NFD", txt)
    mn = sum(1 for c in nfd if unicodedata.category(c) == "Mn")
    base = "".join(c for c in nfd if not c.isspace() and unicodedata.category(c) != "Mn")
    return unicodedata.normalize("NFC", base), mn


def _dilate_mask_r(mask: np.ndarray, r: int) -> np.ndarray:
    """Fast O(HW) square dilation of boolean mask by radius `r` pixels via 2D integral image."""
    if r <= 0 or not np.any(mask):
        return mask.copy()
    h, w = mask.shape
    p = np.pad(mask.astype(np.int32), ((r, r), (r, r)), mode="constant", constant_values=0)
    cs = np.pad(p.cumsum(axis=0).cumsum(axis=1), ((1, 0), (1, 0)), mode="constant", constant_values=0)
    k = 2 * r + 1
    return (cs[k : k + h, k : k + w] - cs[:h, k : k + w] - cs[k : k + h, :w] + cs[:h, :w]) > 0


def _rle_connected_components(ink_mask: np.ndarray) -> List[List[Tuple[int, int, int]]]:
    """Compute 8-connected components via fast RLE union-find (`[(y, x0, x1), ...]`)."""
    h, _ = ink_mask.shape
    parent: List[int] = []

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    padded = np.pad(ink_mask.astype(np.int8), ((0, 0), (1, 1)), constant_values=0)
    diffs = np.diff(padded, axis=1)
    sy, sx = np.where(diffs == 1)
    _, ex = np.where(diffs == -1)
    row_counts = np.bincount(sy, minlength=h)

    prev_runs: List[Tuple[int, int, int]] = []
    all_runs: List[Tuple[int, int, int, int]] = []
    idx = 0
    for y in range(h):
        cnt = int(row_counts[y])
        cur_runs: List[Tuple[int, int, int]] = []
        if cnt:
            xs0 = sx[idx : idx + cnt].tolist()
            xs1 = ex[idx : idx + cnt].tolist()
            idx += cnt
            p_idx = 0
            np_len = len(prev_runs)
            for a, b in zip(xs0, xs1):
                lbl = len(parent)
                parent.append(lbl)
                while p_idx < np_len and prev_runs[p_idx][1] <= a - 1:
                    p_idx += 1
                k = p_idx
                while k < np_len and prev_runs[k][0] < b + 1:
                    union(lbl, prev_runs[k][2])
                    k += 1
                cur_runs.append((a, b, lbl))
                all_runs.append((y, a, b, lbl))
        prev_runs = cur_runs

    groups: Dict[int, List[Tuple[int, int, int]]] = {}
    for y, a, b, lbl in all_runs:
        groups.setdefault(find(lbl), []).append((y, a, b))
    return list(groups.values())


def _pdf_bbox_to_px(
    bbox_pdf: Tuple[float, float, float, float],
    page_tm: pymupdf.Matrix,
    dpi: float,
    h: int,
    w: int,
    pad_px: int = 0,
) -> Tuple[int, int, int, int]:
    zoom = dpi / 72.0
    pts = [
        pymupdf.Point(cx, cy) * page_tm
        for cx, cy in (
            (bbox_pdf[0], bbox_pdf[1]),
            (bbox_pdf[2], bbox_pdf[1]),
            (bbox_pdf[0], bbox_pdf[3]),
            (bbox_pdf[2], bbox_pdf[3]),
        )
    ]
    x0 = max(0, int(math.floor(min(p.x for p in pts) * zoom)) - pad_px)
    y0 = max(0, int(math.floor(min(p.y for p in pts) * zoom)) - pad_px)
    x1 = min(w, int(math.ceil(max(p.x for p in pts) * zoom)) + pad_px)
    y1 = min(h, int(math.ceil(max(p.y for p in pts) * zoom)) + pad_px)
    return x0, y0, x1, y1


def _render_changed_stroke_mask(
    page_obj: pikepdf.Object,
    stroke_records: Sequence[Tuple[List[Tuple[str, List[float]]], Tuple[float, float, float, float, float, float], float]],
    dpi: float,
    h: int,
    w: int,
) -> np.ndarray:
    """Render exact changed stroke paths onto a blank page at `dpi` to localize stroke pixel deltas tightly."""
    mask = np.zeros((h, w), dtype=bool)
    if not stroke_records:
        return mask
    with pikepdf.new() as epdf:
        mb = _get_box(page_obj, "/MediaBox")
        epg = epdf.add_blank_page(page_size=(mb[2] - mb[0], mb[3] - mb[1]))
        epg.obj["/MediaBox"] = pikepdf.Array(list(mb))
        if "/CropBox" in page_obj:
            epg.obj["/CropBox"] = pikepdf.Array(list(_get_box(page_obj, "/CropBox")))
        if "/Rotate" in page_obj:
            epg.obj["/Rotate"] = page_obj["/Rotate"]
        ops: List[Any] = [pikepdf.ContentStreamInstruction([0], pikepdf.Operator("G"))]
        for cmds, ctm, max_w_pt in stroke_records:
            t_insts, _, _ = _transform_path_cmds(cmds, ctm)
            if not t_insts:
                continue
            ops.append(pikepdf.ContentStreamInstruction([_pdf_num(max(0.5, max_w_pt))], pikepdf.Operator("w")))
            ops.extend(t_insts)
            ops.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("S")))
        epg.obj["/Contents"] = epdf.make_stream(pikepdf.unparse_content_stream(ops))
        bio = io.BytesIO()
        epdf.save(bio)
    doc = pymupdf.open("pdf", bio.getvalue())
    pm = doc[0].get_pixmap(dpi=int(round(dpi)), alpha=False)
    arr = np.frombuffer(pm.samples, dtype=np.uint8).reshape(pm.height, pm.width, 3)
    hh, ww = min(h, pm.height), min(w, pm.width)
    mask[:hh, :ww] = np.min(arr[:hh, :ww], axis=2) < 252
    doc.close()
    return mask


def _verify_stage2_4fold_guard(
    pdf_before_bytes: bytes,
    pdf_after_bytes: bytes,
    rgb_before_list: Sequence[np.ndarray],
    per_page_states: Sequence[Dict[str, Any]],
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    """Enforce 4-fold Stage 2 safety guard: AST parity, NFC/Mn parity, 300 dpi delta confinement, CC survival."""
    with pikepdf.open(io.BytesIO(pdf_before_bytes)) as p_pre, pikepdf.open(io.BytesIO(pdf_after_bytes)) as p_post:
        ast_pre = _count_executed_ast_ops(p_pre)
        ast_post = _count_executed_ast_ops(p_post)

    tot_re_exp = sum(int(st["re_to_4edge_expansions"]) for st in per_page_states)
    tot_mn_add = sum(int(st["mn_overlay_bts_added"]) for st in per_page_states)
    tot_cons_delta = sum(int(st["consolidated_text_ops_delta"]) for st in per_page_states)

    # (a) AST operator parity
    if (
        ast_post["paint_ops"] != ast_pre["paint_ops"]
        or ast_post["stroke_ops"] != ast_pre["stroke_ops"]
        or ast_post["fill_ops"] != ast_pre["fill_ops"]
        or ast_post["clip_ops"] != ast_pre["clip_ops"]
        or ast_post["inline_images"] != ast_pre["inline_images"]
        or ast_post["path_build_ops"] != ast_pre["path_build_ops"] + 4 * tot_re_exp
        or ast_post["text_show_ops"] != ast_pre["text_show_ops"] + tot_mn_add + tot_cons_delta
    ):
        raise RuntimeError(
            f"Stage 2 Guard (a) AST mismatch: before={ast_pre}, after={ast_post}, "
            f"re_exp={tot_re_exp}, mn_add={tot_mn_add}, cons_delta={tot_cons_delta}."
        )

    # (d-extra) AST post-check confirming all modified non-preserved strokes have target w_eff >= 0.25 pt
    min_err_w = float(cfg.get("geometry_and_color", {}).get("min_line_width_error_pt", 0.25))
    for st in per_page_states:
        for tw in st["strokes_quantized_post_targets"]:
            if tw < min_err_w - 1e-6:
                raise RuntimeError(f"Stage 2 Guard (d) post-check: modified stroke {tw}pt < {min_err_w}pt floor.")

    d_pre = pymupdf.open("pdf", pdf_before_bytes)
    d_post = pymupdf.open("pdf", pdf_after_bytes)
    p_post_pdf = pikepdf.open(io.BytesIO(pdf_after_bytes))
    total_changed_px = 0
    total_stroke_px = 0
    total_mn_px = 0
    total_cmyk_px = 0
    total_text_px = 0
    untouched_max_diff = 0
    total_ccs_checked = 0

    try:
        for p_idx in range(len(d_pre)):
            st = per_page_states[p_idx]
            txt0 = d_pre[p_idx].get_text("text")
            txt1 = d_post[p_idx].get_text("text")
            base0, mn0 = _nfc_base_and_mn(txt0)
            base1, mn1 = _nfc_base_and_mn(txt1)
            # (b) NFC non-whitespace non-Mn sequence & total Mn count
            if base0 != base1 or mn0 != mn1:
                raise RuntimeError(
                    f"Stage 2 Guard (b) text/Mn mismatch on page {p_idx + 1}: "
                    f"len_base=({len(base0)}, {len(base1)}), mn=({mn0}, {mn1})."
                )

            arr0 = rgb_before_list[p_idx]
            pm1 = d_post[p_idx].get_pixmap(dpi=300, alpha=False)
            arr1 = np.frombuffer(pm1.samples, dtype=np.uint8).reshape(pm1.height, pm1.width, 3).copy()
            if arr1.shape != arr0.shape:
                raise RuntimeError(f"Stage 2 Guard (c) shape mismatch on page {p_idx + 1}: {arr0.shape} vs {arr1.shape}.")

            h, w = arr0.shape[:2]
            abs_diff = np.max(np.abs(arr1.astype(np.int16) - arr0.astype(np.int16)), axis=2)
            changed = abs_diff > 0
            page_tm = d_post[p_idx].transformation_matrix

            stroke_recs = st["changed_stroke_records"]
            max_w_pt = max((rec[2] for rec in stroke_recs), default=0.0)
            r_stroke = int(math.ceil(max_w_pt * (300.0 / 72.0))) + 5
            stroke_raw_mask = _render_changed_stroke_mask(p_post_pdf.pages[p_idx].obj, stroke_recs, 300.0, h, w)
            stroke_mask = _dilate_mask_r(stroke_raw_mask, r_stroke) if np.any(stroke_raw_mask) else stroke_raw_mask

            mn_mask = np.zeros((h, w), dtype=bool)
            mn_rois_px: List[Tuple[int, int, int, int, float]] = []
            for mbox, fs_pt in st["mn_edit_boxes"]:
                fs_px = fs_pt * (300.0 / 72.0)
                pad = int(math.ceil(1.2 * fs_px)) + 4
                x0, y0, x1, y1 = _pdf_bbox_to_px(mbox, page_tm, 300.0, h, w, pad_px=pad)
                if x1 > x0 and y1 > y0:
                    mn_mask[y0:y1, x0:x1] = True
                    mn_rois_px.append((x0, y0, x1, y1, fs_px))

            cmyk_mask = np.zeros((h, w), dtype=bool)
            for cbox in st["cmyk_region_bboxes"]:
                x0, y0, x1, y1 = _pdf_bbox_to_px(cbox, page_tm, 300.0, h, w, pad_px=5)
                if x1 > x0 and y1 > y0:
                    cmyk_mask[y0:y1, x0:x1] = True

            text_mask = np.zeros((h, w), dtype=bool)
            for tbox in st["text_edit_bboxes"]:
                x0, y0, x1, y1 = _pdf_bbox_to_px(tbox, page_tm, 300.0, h, w, pad_px=4)
                if x1 > x0 and y1 > y0:
                    text_mask[y0:y1, x0:x1] = True

            allowed = stroke_mask | mn_mask | cmyk_mask | text_mask
            outside = changed & (~allowed)
            if np.any(outside):
                out_cnt = int(np.sum(outside))
                ys, xs = np.where(outside)
                raise RuntimeError(
                    f"Stage 2 Guard (c) pixel delta outside allowed masks on page {p_idx + 1}: "
                    f"count={out_cnt}, max_diff={int(np.max(abs_diff[outside]))}, first_px=({int(xs[0])},{int(ys[0])})."
                )
            if np.any(~allowed):
                untouched_max_diff = max(untouched_max_diff, int(np.max(abs_diff[~allowed])))

            total_changed_px += int(np.sum(changed))
            total_stroke_px += int(np.sum(changed & stroke_mask))
            total_mn_px += int(np.sum(changed & mn_mask))
            total_cmyk_px += int(np.sum(changed & cmyk_mask))
            total_text_px += int(np.sum(changed & text_mask))

            # (d) RLE 8-connected component ink survival
            m0_ink = np.min(arr0, axis=2) < 248
            m1_ink = np.min(arr1, axis=2) < 248
            dashed_recs = st.get("baked_aniso_dashed_records", [])
            aniso_dash_pt = max(
                (sum(abs(float(x)) for x in rec[3]) if isinstance(rec[3], (tuple, list)) else float(rec[3]) for rec in dashed_recs),
                default=0.0,
            )
            dash_rad_px = min(40, int(math.ceil(aniso_dash_pt * (300.0 / 72.0))) + 4) if aniso_dash_pt > 0.0 else 0
            dashed_stroke_mask = np.zeros((h, w), dtype=bool)
            if dashed_recs and dash_rad_px > 0:
                dashed_raw = _render_changed_stroke_mask(
                    p_post_pdf.pages[p_idx].obj, [(r[0], r[1], r[2]) for r in dashed_recs], 300.0, h, w
                )
                dashed_stroke_mask = _dilate_mask_r(dashed_raw, max(r_stroke, 4)) if np.any(dashed_raw) else dashed_raw
            has_dashed_scope = dash_rad_px > 0 and bool(np.any(dashed_stroke_mask))
            ccs = _rle_connected_components(m0_ink)
            total_ccs_checked += len(ccs)
            for cc in ccs:
                in_mn = False
                in_dashed = False
                direct_hit = False
                for y, a, b in cc:
                    if np.any(mn_mask[y, a:b]):
                        in_mn = True
                    if has_dashed_scope and np.any(dashed_stroke_mask[y, a:b]):
                        in_dashed = True
                    if np.any(m1_ink[y, a:b]):
                        direct_hit = True
                        break
                if not in_mn and not direct_hit:
                    if in_dashed and has_dashed_scope:
                        cy_v = [y for y, _, _ in cc]
                        ca_v = [a for _, a, _ in cc]
                        cb_v = [b for _, _, b in cc]
                        sx0, sy0 = max(0, min(ca_v) - dash_rad_px), max(0, min(cy_v) - dash_rad_px)
                        sx1, sy1 = min(w, max(cb_v) + dash_rad_px), min(h, max(cy_v) + 1 + dash_rad_px)
                        if not np.any(m1_ink[sy0:sy1, sx0:sx1] & dashed_stroke_mask[sy0:sy1, sx0:sx1]):
                            y0_c, a0_c, b0_c = cc[0]
                            raise RuntimeError(
                                f"Stage 2 Guard (d) CC vanished on page {p_idx + 1} at px ({a0_c}..{b0_c}, {y0_c})."
                            )
                    else:
                        y0_c, a0_c, b0_c = cc[0]
                        raise RuntimeError(
                            f"Stage 2 Guard (d) CC vanished on page {p_idx + 1} at px ({a0_c}..{b0_c}, {y0_c})."
                        )
                elif in_mn and not direct_hit:
                    # Check dilated m1_ink within Mn ROI radius = ceil(1.2 * fs_px)
                    y_vals = [y for y, _, _ in cc]
                    a_vals = [a for _, a, _ in cc]
                    b_vals = [b for _, _, b in cc]
                    cx0, cy0, cx1, cy1 = min(a_vals), min(y_vals), max(b_vals), max(y_vals) + 1
                    fs_px_local = max((r_fs for rx0, ry0, rx1, ry1, r_fs in mn_rois_px if not (rx1 <= cx0 or rx0 >= cx1 or ry1 <= cy0 or ry0 >= cy1)), default=24.0)
                    rad = int(math.ceil(1.2 * fs_px_local))
                    rx0, ry0 = max(0, cx0 - rad), max(0, cy0 - rad)
                    rx1, ry1 = min(w, cx1 + rad), min(h, cy1 + rad)
                    if not np.any(m1_ink[ry0:ry1, rx0:rx1]):
                        raise RuntimeError(
                            f"Stage 2 Guard (d) Mn CC vanished beyond {rad}px dilation on page {p_idx + 1} at ({cx0},{cy0})."
                        )
            if has_dashed_scope:
                sm0 = int(np.sum(m0_ink & dashed_stroke_mask))
                sm1 = int(np.sum(m1_ink & dashed_stroke_mask))
                if sm0 > 0 and sm1 < int(math.floor(0.70 * sm0)):
                    raise RuntimeError(
                        f"Stage 2 Guard (d) stroke ink mass drop on page {p_idx + 1}: before={sm0}, after={sm1}."
                    )
            for x0, y0, x1, y1, _ in mn_rois_px:
                m0_mass = int(np.sum(m0_ink[y0:y1, x0:x1]))
                m1_mass = int(np.sum(m1_ink[y0:y1, x0:x1]))
                if m0_mass > 0 and m1_mass < int(math.floor(0.75 * m0_mass)):
                    raise RuntimeError(
                        f"Stage 2 Guard (d) Mn ink mass drop on page {p_idx + 1}: before={m0_mass}, after={m1_mass}."
                    )
    finally:
        d_pre.close()
        d_post.close()
        p_post_pdf.close()

    return {
        "guard_passed": True,
        "ast_before": ast_pre,
        "ast_after": ast_post,
        "changed_pixels_total": total_changed_px,
        "changed_pixels_in_stroke_mask": total_stroke_px,
        "changed_pixels_in_mn_mask": total_mn_px,
        "changed_pixels_in_cmyk_mask": total_cmyk_px,
        "changed_pixels_in_text_mask": total_text_px,
        "outside_allowed_pixels": 0,
        "untouched_region_max_diff": untouched_max_diff,
        "connected_components_verified": total_ccs_checked,
    }


def _run_stage2_repairs(
    pdf: pikepdf.Pdf,
    cfg: Dict[str, Any],
    rgb_stage1_refs: Sequence[np.ndarray],
    *,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
    map_strokes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Execute Stage 2 conditional auto-repairs with 4-fold guard."""
    map_rules = _parse_map_stroke_specs(map_strokes)
    bio_pre = io.BytesIO()
    pdf.save(bio_pre, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
    pdf_before_bytes = bio_pre.getvalue()

    page_count = len(pdf.pages)
    tot_baked = 0
    tot_cmyk_vec = 0
    tot_cmyk_img = 0
    tot_cid_fixed = 0
    tot_consolidated = 0
    tot_mn = 0
    tot_strokes = 0
    all_warnings: List[str] = []
    per_page_states: List[Dict[str, Any]] = []
    stroke_clone_cache: Dict[Tuple[Any, ...], Any] = {}
    text_clone_cache: Dict[Tuple[Tuple[int, int], Tuple[float, ...]], Any] = {}
    cmyk_clone_cache: Dict[Tuple[Tuple[int, int], Tuple[Any, ...]], Any] = {}
    doc_og_counts = _doc_placed_form_counts(pdf)
    doc_pres_fonts: Set[Tuple[int, int]] = set()
    doc_pres_any: Set[Tuple[int, int]] = set()
    if preserve_xobjects or preserve_regions_td:
        for _pg in pdf.pages:
            _pctx_pg = _collect_preserved_context(_pg, preserve_xobjects, preserve_regions_td)
            doc_pres_fonts.update(_pctx_pg["preserved_font_objgens"])
            doc_pres_any.update(_pctx_pg["preserved_any_objgens"])

    for p_idx in range(page_count):
        pctx = _collect_preserved_context(pdf.pages[p_idx], preserve_xobjects, preserve_regions_td)
        _detach_shared_preserved_forms(pdf, p_idx, pctx, extra_shared=doc_pres_any)
        pctx = _collect_preserved_context(pdf.pages[p_idx], preserve_xobjects, preserve_regions_td)

        st: Dict[str, Any] = {
            "re_to_4edge_expansions": 0,
            "baked_aniso_dashed_records": [],
            "mn_overlay_bts_added": 0,
            "consolidated_text_ops_delta": 0,
            "changed_stroke_records": [],
            "strokes_quantized_post_targets": [],
            "mn_edit_boxes": [],
            "cmyk_region_bboxes": [],
            "text_edit_bboxes": [],
            "warnings": [],
        }

        tot_baked += _bake_anisotropic_pure_vector_forms(pdf, p_idx, cfg, pctx, st)
        doc_og_counts = _doc_placed_form_counts(pdf)
        cv, ci = _convert_chromatic_cmyk_to_srgb(
            pdf, p_idx, pctx, st, clone_cache=cmyk_clone_cache, doc_og_counts=doc_og_counts
        )
        tot_cmyk_vec += cv
        tot_cmyk_img += ci
        cf, cons, mne = _repair_text_runs_stage2(
            pdf, p_idx, cfg, pctx, st, doc_pres_fonts=doc_pres_fonts, clone_cache=text_clone_cache, doc_og_counts=doc_og_counts
        )
        tot_cid_fixed += cf
        tot_consolidated += cons
        tot_mn += mne
        tot_strokes += _quantize_strokes_stage2(
            pdf, p_idx, cfg, pctx, map_rules, st, clone_cache=stroke_clone_cache, doc_og_counts=doc_og_counts
        )

        all_warnings.extend(st["warnings"])
        per_page_states.append(st)

    try:
        pdf.remove_unreferenced_resources()
    except Exception:
        pass

    modified = any([tot_baked, tot_cmyk_vec, tot_cmyk_img, tot_cid_fixed, tot_consolidated, tot_mn, tot_strokes])
    guard_summary: Optional[Dict[str, Any]] = None
    if modified:
        bio_post = io.BytesIO()
        pdf.save(bio_post, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
        guard_summary = _verify_stage2_4fold_guard(
            pdf_before_bytes, bio_post.getvalue(), rgb_stage1_refs, per_page_states, cfg
        )

    return {
        "stage2_modified": modified,
        "anisotropic_forms_baked": tot_baked,
        "cmyk_chromatic_vectors_converted": tot_cmyk_vec,
        "cmyk_images_converted": tot_cmyk_img,
        "type0_cidtogid_added": tot_cid_fixed,
        "midline_type0_lines_consolidated": tot_consolidated,
        "mn_marks_isolated": tot_mn,
        "strokes_quantized": tot_strokes,
        "stage2_warnings": list(dict.fromkeys(all_warnings)),
        "stage2_guard_summary": guard_summary,
    }


def run_sanitize(
    src_path: str,
    out_path: str,
    cfg: Dict[str, Any],
    *,
    fix_arial_psnames: bool = True,
    fix_tounicode: bool = True,
    strip_meta: bool = True,
    strip_white_bg: bool = True,
    tighten_bboxes: bool = True,
    convert_pure_k_cmyk: Optional[bool] = None,
    clean_tick_bars: Optional[bool] = None,
    in_place: bool = False,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
    map_strokes: Optional[Sequence[str]] = None,
    enable_stage2: bool = True,
) -> Dict[str, Any]:
    _guard_no_silent_inplace(src_path, out_path, in_place=in_place)
    ensure_writable_target(out_path)
    gcfg = cfg.get("geometry_and_color", {})
    do_pure_k = bool(gcfg.get("convert_pure_k_cmyk_to_gray", True)) if convert_pure_k_cmyk is None else bool(convert_pure_k_cmyk)
    do_tick_clean = bool(gcfg.get("clean_degenerate_tick_bars", True)) if clean_tick_bars is None else bool(clean_tick_bars)

    ref_doc = pymupdf.open(src_path)
    page_count = len(ref_doc)
    rgb_orig_refs = []
    for p_idx in range(page_count):
        pm_ref = ref_doc[p_idx].get_pixmap(dpi=300, alpha=False)
        rgb_orig_refs.append(np.frombuffer(pm_ref.samples, dtype=np.uint8).reshape(pm_ref.height, pm_ref.width, 3).copy())
    ref_doc.close()

    pdf = pikepdf.open(src_path)
    # Zero-origin page boxes.  Done FIRST so every later stage, and the 300 dpi
    # parity gate below, works in the normalised frame; the reference pixmaps
    # above were rendered from `src_path` BEFORE this edit, and the translation
    # is device-neutral (proved on fixtures: 300 dpi max_diff == 0, including
    # under /Rotate and /UserUnit), so the parity gate still compares like with
    # like.  A page that is already zero-origin is left byte-identical.
    box_norm_count = 0
    box_warnings: List[str] = []
    # Annotation / destination pre-pass.  Runs over EVERY page - including the
    # pages that early-return inside `_normalize_page_boxes_to_zero_origin` -
    # BEFORE any mutation, so a shared annotation or a cross-page destination
    # is detected while the file is still untouched.  The seen-set is created
    # here and threaded in, never module-level: an objgen is (objnum, gennum)
    # and collides between PDFs.
    seen_annots: Dict[Tuple[int, int], int] = {}
    annots_translated = 0
    annots_refused: List[str] = []
    # The objgen -> page-index map and the per-page delta the box
    # normalisation is about to apply.  A DOCUMENT-level destination (an
    # outline item, /OpenAction) belongs to the page it TARGETS, so it is
    # resolved against this map and walked ONCE per pass - never once per page.
    _page_objgens: Dict[Tuple[int, int], int] = {}
    _page_deltas: Dict[int, Tuple[float, float]] = {}
    for p_idx in range(page_count):
        _pobj = pdf.pages[p_idx].obj
        _mb = [float(v) for v in _pobj.get("/MediaBox", [0, 0, 595.276, 841.89])]
        _dx = -min(_mb[0], _mb[2])
        _dy = -min(_mb[1], _mb[3])
        if abs(_dx) <= PAGE_BOX_ORIGIN_TOL:
            _dx = 0.0
        if abs(_dy) <= PAGE_BOX_ORIGIN_TOL:
            _dy = 0.0
        _page_objgens[tuple(_pobj.objgen)] = p_idx
        _page_deltas[p_idx] = (_dx, _dy)
        ainfo = _translate_page_annotations(pdf, p_idx, 0.0, 0.0, seen_annots,
                                            include_document_level=False)
        annots_refused.extend(ainfo["annots_refused"])
    annots_refused.extend(_translate_document_destinations(
        pdf, _page_objgens, {i: (0.0, 0.0) for i in _page_deltas},
        [0], False))
    if annots_refused:
        pdf.close()
        raise RuntimeError(
            f"Sanitize aborted before saving `{out_path}`: the zero-origin "
            f"normalisation cannot translate the page annotations consistently. "
            f"{annots_refused[:5]}"
        )
    for p_idx in range(page_count):
        _dx, _dy = _page_deltas[p_idx]
        ainfo = _translate_page_annotations(pdf, p_idx, _dx, _dy, seen_annots,
                                            include_document_level=False)
        annots_translated += ainfo["annots_translated"]
        annots_refused.extend(ainfo["annots_refused"])
    _doc_translated = [0]
    annots_refused.extend(_translate_document_destinations(
        pdf, _page_objgens, _page_deltas, _doc_translated, True))
    annots_translated += _doc_translated[0]
    if annots_refused:
        pdf.close()
        raise RuntimeError(
            f"Sanitize aborted before saving `{out_path}`: the zero-origin "
            f"normalisation cannot translate the page annotations consistently. "
            f"{annots_refused[:5]}"
        )
    for p_idx in range(page_count):
        binfo = _normalize_page_boxes_to_zero_origin(pdf, p_idx)
        if binfo["normalized"]:
            box_norm_count += 1
            if binfo["cropbox_was_distinct"]:
                box_warnings.append(
                    f"Page {p_idx + 1}: the /CropBox was a strict sub-rect of the "
                    f"/MediaBox; the zero-origin reset sets both boxes to "
                    f"{binfo['mediabox_after']}, which widens the visible area."
                )
    pres_kw: Dict[str, Any] = (
        {"preserve_xobjects": preserve_xobjects, "preserve_regions_td": preserve_regions_td}
        if (preserve_xobjects or preserve_regions_td)
        else {}
    )
    if pres_kw:
        doc_pres_any_s1: Set[Tuple[int, int]] = set()
        for _pg in pdf.pages:
            doc_pres_any_s1.update(
                _collect_preserved_context(_pg, preserve_xobjects, preserve_regions_td)["preserved_any_objgens"]
            )
        for p_idx in range(page_count):
            pctx_init = _collect_preserved_context(pdf.pages[p_idx], preserve_xobjects, preserve_regions_td)
            _detach_shared_preserved_forms(pdf, p_idx, pctx_init, extra_shared=doc_pres_any_s1)

    meta_removed = _strip_metadata(pdf) if strip_meta else 0

    cmyk_pure_k_converted = 0
    color_norm_diff = 0
    rgb_struct_refs = list(rgb_orig_refs)
    if do_pure_k:
        ast_pre_cmyk = _count_executed_ast_ops(pdf)
        cmyk_visited: Set[Tuple[int, int]] = set()
        pure_k_kw: Dict[str, Any] = (
            {"clone_cache": {}, "doc_og_counts": _doc_placed_form_counts(pdf)}
            if page_count > 1
            else {}
        )
        for p_idx in range(page_count):
            cmyk_pure_k_converted += _convert_pure_k_cmyk_to_gray(
                pdf,
                page_idx=p_idx,
                visited_owners=cmyk_visited,
                **pure_k_kw,
                **pres_kw,
            )
        if cmyk_pure_k_converted > 0:
            ast_post_cmyk = _count_executed_ast_ops(pdf)
            if ast_post_cmyk != ast_pre_cmyk:
                pdf.close()
                raise RuntimeError(
                    f"Pure-K CMYK normalization aborted: AST op mismatch before={ast_pre_cmyk}, after={ast_post_cmyk}."
                )
            # Refresh structural baseline with calibrated triple guard (AST + dilated ink support + chroma invariance)
            bio_col = io.BytesIO()
            pdf.save(bio_col)
            col_doc = pymupdf.open("pdf", bio_col.getvalue())
            rgb_struct_refs = []
            for p_idx in range(page_count):
                pm_c = col_doc[p_idx].get_pixmap(dpi=300, alpha=False)
                arr_c = np.frombuffer(pm_c.samples, dtype=np.uint8).reshape(pm_c.height, pm_c.width, 3).copy()
                ref0 = rgb_orig_refs[p_idx]
                if arr_c.shape != ref0.shape:
                    col_doc.close()
                    pdf.close()
                    raise RuntimeError(f"Pure-K CMYK normalization aborted: page {p_idx + 1} shape changed.")
                changed_px = np.any(arr_c != ref0, axis=2)
                if np.any(changed_px):
                    diff_arr = arr_c.astype(np.int16) - ref0.astype(np.int16)
                    significant_diff = np.max(np.abs(diff_arr), axis=2) > 2
                    m0 = np.min(ref0, axis=2) < 245
                    m1 = np.min(arr_c, axis=2) < 245
                    m0_soft = np.min(ref0, axis=2) < 252
                    m1_soft = np.min(arr_c, axis=2) < 252
                    ink_union = max(1, int(np.sum(m0 | m1)))
                    sym_ratio = float(np.sum((m0 ^ m1) & significant_diff)) / ink_union
                    excess_ink = int(np.sum((m1 & ~_dilate8(m0_soft)) & significant_diff))
                    missing_ink = int(np.sum((m0 & ~_dilate8(m1_soft)) & significant_diff))
                    d_ch = diff_arr[changed_px]
                    delta_chroma = int(np.max(np.max(d_ch, axis=1) - np.min(d_ch, axis=1)))
                    sat0 = np.max(ref0, axis=2).astype(np.int16) - np.min(ref0, axis=2).astype(np.int16)
                    sat1 = np.max(arr_c, axis=2).astype(np.int16) - np.min(arr_c, axis=2).astype(np.int16)
                    delta_sat = int(np.max(np.abs(sat1[changed_px] - sat0[changed_px])))
                    px_diff = int(np.max(np.abs(d_ch)))
                    if (
                        excess_ink > 0
                        or missing_ink > 0
                        or sym_ratio > 0.0005
                        or delta_chroma > 10
                        or delta_sat > 10
                        or px_diff > 50
                    ):
                        col_doc.close()
                        pdf.close()
                        raise RuntimeError(
                            f"Pure-K CMYK guard failed on page {p_idx + 1}: excess_ink={excess_ink}, "
                            f"missing_ink={missing_ink}, sym_ratio={sym_ratio:.6f}, delta_chroma={delta_chroma}, "
                            f"delta_sat={delta_sat}, max_diff={px_diff}."
                        )
                    color_norm_diff = max(color_norm_diff, px_diff)
                rgb_struct_refs.append(arr_c)
            col_doc.close()

    white_removed = 0
    if strip_white_bg:
        wb_seen: Set[Tuple[int, int]] = set()
        for p_idx in range(page_count):
            white_removed += _remove_bottom_white_backdrops_in_pdf(
                pdf, p_idx, cfg, rgb_struct_refs[p_idx], processed_owners=wb_seen, **pres_kw,
            )

    font_res = inspect_and_fix_fonts(
        pdf, cfg, apply_fix_ps=fix_arial_psnames, apply_fix_tu=fix_tounicode, **pres_kw,
    )

    fz_unwrapped = 0
    ticks_fixed = 0
    bars_removed = 0
    series_bundled = 0
    bbox_tightened = 0
    if tighten_bboxes:
        # Step 1: unwrap /fzFrm wrappers before tick cleanup & bundling
        for p_idx in range(page_count):
            fz_unwrapped += _unwrap_fzfrm_wrappers(
                pdf, page_idx=p_idx, **pres_kw,
            )
        if fz_unwrapped:
            try:
                pdf.remove_unreferenced_resources()
            except Exception:
                pass
    if do_tick_clean:
        ticks_fixed, bars_removed = _clean_degenerate_tick_bars(
            pdf, rgb_refs=rgb_struct_refs, **pres_kw,
        )
    if tighten_bboxes:
        series_bundled = bundle_leaf_forms_by_series(pdf, **pres_kw)
        if series_bundled:
            try:
                pdf.remove_unreferenced_resources()
            except Exception:
                pass
        bbox_tightened = _tighten_oversized_form_bboxes(pdf, **pres_kw)

    try:
        pdf.remove_unreferenced_resources()
    except Exception:
        pass

    # Stage 1 strict 300 dpi pixel parity check across ALL pages before Stage 2
    bio = io.BytesIO()
    pdf.save(bio, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
    chk_doc = pymupdf.open("pdf", bio.getvalue())
    diff_300 = 0
    for p_idx in range(page_count):
        pm_cur = chk_doc[p_idx].get_pixmap(dpi=300, alpha=False)
        rgb_cur = np.frombuffer(pm_cur.samples, dtype=np.uint8).reshape(pm_cur.height, pm_cur.width, 3)
        ref_arr = rgb_struct_refs[p_idx]
        p_diff = int(np.max(np.abs(rgb_cur.astype(np.int16) - ref_arr.astype(np.int16)))) if rgb_cur.shape == ref_arr.shape else 255
        diff_300 = max(diff_300, p_diff)
    chk_doc.close()

    if diff_300 > 0:
        pdf.close()
        raise RuntimeError(
            f"Sanitize aborted before saving `{out_path}`: structural normalization changed 300 dpi pixels (max_diff={diff_300} > 0)."
        )

    stage2_res: Dict[str, Any] = {
        "stage2_modified": False,
        "anisotropic_forms_baked": 0,
        "cmyk_chromatic_vectors_converted": 0,
        "cmyk_images_converted": 0,
        "type0_cidtogid_added": 0,
        "midline_type0_lines_consolidated": 0,
        "mn_marks_isolated": 0,
        "strokes_quantized": 0,
        "stage2_warnings": [],
        "stage2_guard_summary": None,
    }
    if enable_stage2:
        try:
            stage2_res = _run_stage2_repairs(
                pdf,
                cfg,
                rgb_struct_refs,
                preserve_xobjects=preserve_xobjects,
                preserve_regions_td=preserve_regions_td,
                map_strokes=map_strokes,
            )
        except Exception:
            pdf.close()
            raise

    atomic_save_pdf(pdf, out_path)
    pdf.close()

    return {
        "input": os.path.abspath(src_path),
        "output": os.path.abspath(out_path),
        "pages_processed": page_count,
        "size_before_bytes": os.path.getsize(src_path),
        "size_after_bytes": os.path.getsize(out_path),
        "metadata_keys_removed": meta_removed,
        "cmyk_pure_k_converted": cmyk_pure_k_converted,
        "color_norm_pixel_max_diff_300dpi": color_norm_diff,
        "white_backdrops_removed": white_removed,
        "ps_fonts_normalized": font_res["ps_fixed"],
        "tounicode_entries_fixed": font_res["tounicode_fixed"],
        "form_bboxes_tightened": bbox_tightened,
        "leaf_forms_series_bundled": series_bundled,
        "fzfrm_wrappers_unwrapped": fz_unwrapped,
        "degenerate_ticks_fixed": ticks_fixed,
        "degenerate_bars_removed": bars_removed,
        "pixel_max_diff_300dpi": diff_300,
        "page_boxes_zero_origin_normalized": box_norm_count,
        "page_box_warnings": box_warnings,
        "annots_translated": annots_translated,
        "annots_refused": annots_refused,
        **stage2_res,
    }


# ---------------------------------------------------------------------------
# Subcommand 3: verify (Errors block, Warnings inform)
# ---------------------------------------------------------------------------
_CHECKLIST_DOMAINS: Tuple[Tuple[int, str], ...] = (
    (1, "Canvas & Paired PNG"),
    (2, "Fonts & Encoding"),
    (3, "AI Text-Box Integrity"),
    (4, "Fixed Typography"),
    (5, "Strokes & Geometry"),
    (6, "Color & Transparency"),
    (7, "Density & Raster Quality"),
    (8, "AI Structure Cleanliness"),
)
_LAYOUT_DOMAIN: Tuple[int, str] = (9, "Layout & Row Fill")


def _resolve_layout_manifest(
    candidate_pdf_paths: Sequence[Optional[str]],
    layout_manifest: Optional[Any],
    *,
    single_panel: bool = False,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Load explicit `layout_manifest` or auto-discover sibling `<stem>.layout.json` when not `--single-panel`."""
    if single_panel:
        return None, None
    if layout_manifest is not None:
        if isinstance(layout_manifest, dict):
            return deepcopy(layout_manifest), None
        m_abs = os.path.abspath(str(layout_manifest))
        with open(m_abs, "r", encoding="utf-8") as fh:
            return json.load(fh), m_abs
    for cand_pdf in candidate_pdf_paths:
        if not cand_pdf:
            continue
        cand_json = os.path.splitext(os.path.abspath(str(cand_pdf)))[0] + ".layout.json"
        if os.path.isfile(cand_json):
            with open(cand_json, "r", encoding="utf-8") as fh:
                return json.load(fh), cand_json
    return None, None


def _group_panels_into_rows(panels: Sequence[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Group panels into visual rows using explicit `row` indices or vertical overlap clustering."""
    if not panels:
        return []
    if all(p.get("row") is not None for p in panels):
        buckets: Dict[int, List[Dict[str, Any]]] = {}
        for p in panels:
            buckets.setdefault(int(p["row"]), []).append(dict(p))
        rows = [sorted(buckets[rk], key=lambda item: float(item["x_pt"])) for rk in sorted(buckets.keys())]
        return rows
    ordered = sorted((dict(p) for p in panels), key=lambda item: (float(item["y_pt"]), float(item["x_pt"])))
    rows_out: List[List[Dict[str, Any]]] = []
    for p in ordered:
        py0 = float(p["y_pt"])
        ph = float(p.get("h_pt") or (float(p["rect_td"][3]) - float(p["rect_td"][1])))
        py1 = py0 + ph
        placed = False
        for row in rows_out:
            ry0 = min(float(rp["y_pt"]) for rp in row)
            ry1 = max(float(rp["y_pt"]) + float(rp.get("h_pt") or (float(rp["rect_td"][3]) - float(rp["rect_td"][1]))) for rp in row)
            ov = min(py1, ry1) - max(py0, ry0)
            min_h = max(1e-6, min(ph, ry1 - ry0))
            if ov >= 0.35 * min_h:
                row.append(p)
                placed = True
                break
        if not placed:
            rows_out.append([p])
    for row in rows_out:
        row.sort(key=lambda item: float(item["x_pt"]))
    return rows_out


def _native_cells(pdf_path, page_idx, width, height, spans):
    """Reconstruct geometry from a complete series of physical Form placements only.
    External overlays, rotation, crop, overlap or ambiguous ownership use the ordinary fallback.
    Never guess a diagram exemption or read a placement from a label in the PDF.
    """
    with pikepdf.open(pdf_path) as doc:
        pg = doc.pages[page_idx]
        if (list(pg.mediabox) != list(pg.cropbox) or list(pg.mediabox)[:2] != [0,0]
                or int(pg.obj.get("/Rotate",0)) or float(pg.obj.get("/UserUnit",1)) != 1
                or "/OCProperties" in doc.Root or pg.obj.get("/Annots")):
            return None
        forms = pg.resources.get("/XObject",{})
        if len(forms)<2 or not all(re.fullmatch(r"/CompPanel_\d+",str(k)) for k in forms.keys()):
            return None
        ops = list(pikepdf.parse_content_stream(pg))
        if any(isinstance(o,pikepdf.ContentStreamInlineImage) for o in ops):
            return None
        cells=[]
        seen=set()
        i=0
        while i+3<len(ops) and [str(t.operator) for t in ops[i:i+4]] == ["q","cm","Do","Q"]:
            name=str(ops[i+2].operands[0])
            if name in seen or name not in forms:
                return None
            seen.add(name)
            xo=forms[name]
            if (str(xo.get("/Subtype",""))!="/Form" or "/OC" in xo or "/Resources" not in xo
                    or list(xo.get("/Matrix",[1,0,0,1,0,0])) != [1,0,0,1,0,0]):
                return None
            a,b,c,d,x,ty=map(float,ops[i+1].operands)
            l,bot,r,t=map(float,xo.BBox)
            if a<=0 or a!=d or b or c or l or bot or min(r,t)<=0:
                return None
            w,h=a*r,a*t
            y=height-ty-h
            if min(x,y,width-x-w,height-y-h)<-.01:
                return None
            rect=(x,y,x+w,y+h)
            for other in cells:
                over=_rect_intersect(other["rect_td"],rect)
                if over and _rect_area(over)>.001:
                    return None
            cells.append(dict(index=len(cells),x_pt=x,y_pt=y,w_pt=w,h_pt=h,
                              rect_td=rect,panel_type="plot"))
            i+=4
        if len(cells)!=len(forms):
            return None
        # A single heading may be outside the cells. Other overlays need an explicit layout.
        tail=[str(t.operator) for t in ops[i:]]
        if any(op not in {"cm","q","Q","rg","g","gs","BT","Tf","Td","Tm","Tj","TJ","ET"}
               for op in tail):
            return None
        heads=[s for s in spans if s.get("is_figure_header")]
        if tail and (sum(op in _TEXT_SHOW_OPS for op in tail)!=1 or len(heads)!=1
                     or heads[0]["bbox"][3]>min(r["y_pt"] for r in cells)):
            return None
        # Require live evidence of exactly one actual panel letter per Form.
        letters=[s for s in spans if s.get("is_panel_label") and not s.get("is_invisible")
                 and not s.get("is_white") and not s.get("is_figure_header")]
        if len(letters)!=len(cells) or len({s["txt"] for s in letters})!=len(cells):
            return None
        for row in cells:
            def owns(sp):
                x0,y0,x1,y1=sp["bbox"]
                return _point_in_rect(((x0+x1)/2,(y0+y1)/2),row["rect_td"],tol=.02)
            if sum(map(owns,letters))!=1:
                return None
        return cells



def _verify_domain9_page(
    pdf_path: str,
    cfg: Dict[str, Any],
    *,
    layout_mode: Optional[str] = None,
    manifest: Optional[Dict[str, Any]] = None,
    page_idx: int = 0,
    prefix: str = "",
) -> Dict[str, Any]:
    """Audit Domain 9 (Layout & Row Fill) using manifest metadata + LIVE PDF geometry/spans or geometric fallback."""
    lcfg = _get_layout_cfg(cfg)
    eff_mode = str(layout_mode or (manifest.get("layout_mode") if manifest else None) or "main").lower()
    if eff_mode not in ("main", "supp"):
        raise ValueError(f"Invalid `layout_mode` `{eff_mode}`; expected `main` or `supp`.")
    policy = (lcfg.get("policy") or {}).get(eff_mode, {})

    d9_errors: List[str] = []
    d9_warnings: List[str] = []

    def emit(policy_key: str, msg: str) -> None:
        lvl = str(policy.get(policy_key, "error")).lower()
        if lvl == "error":
            d9_errors.append(msg)
        elif lvl == "warning":
            d9_warnings.append(msg)

    page_w, page_h, text_spans = _extract_text_spans_td(pdf_path, cfg, page_idx=page_idx)
    prims = _extract_panel_layout_primitives(pdf_path, page_idx=page_idx, cfg=cfg, text_spans=text_spans)

    default_margin_pt = float(lcfg.get("page_margin_mm", 15.0)) * MM_TO_PT
    eff_margin = float(manifest["margin_pt"]) if (manifest and manifest.get("margin_pt") is not None) else default_margin_pt
    hdr_margin = float((cfg.get("layout_and_drift") or {}).get("margin_min_pt", 2.0))
    min_row_fill = float(lcfg.get("min_row_fill_ratio", 0.88))
    min_solo_aspect = float(lcfg.get("min_solo_panel_aspect", 2.0))
    min_solo_plot_fill = float(lcfg.get("min_solo_plot_fill_ratio", 0.72))
    side_leg_max = float(lcfg.get("side_legend_max_plot_fraction", 0.65))
    max_font_ratio = float(lcfg.get("max_cross_panel_font_ratio", 1.25))
    max_edge_err = float(lcfg.get("max_edge_align_err_pt", 2.0))
    max_row_height_delta = float(lcfg.get("max_intra_row_height_delta_pt", 2.0))

    w_print = page_w - 2.0 * eff_margin
    if w_print <= 1e-6:
        emit(
            "row_overflow_or_margin_violation",
            f"{prefix}Page width {page_w:.1f}pt <= 2 * margin ({2.0 * eff_margin:.1f}pt); printable width W_print={w_print:.1f}pt <= 0.",
        )
        return {
            "errors": d9_errors,
            "warnings": d9_warnings,
            "layout_mode": eff_mode,
            "row_count": 0,
            "min_row_fill_ratio": None,
            "font_ratio": None,
            "used_manifest": manifest is not None,
        }

    min_obs_row_fill: Optional[float] = None
    obs_font_ratio: Optional[float] = None
    row_count = 0

    layout_basis = "manifest" if manifest is not None else "geom-fallback"
    if manifest is None:
        try:
            cells = _native_cells(pdf_path,page_idx,page_w,page_h,text_spans)
        except (pikepdf.PdfError,ValueError,TypeError,IndexError,AttributeError,KeyError):
            cells = None
        if cells:
            manifest = {"panels":cells}
            layout_basis = "native-cells"

    if manifest is not None:
        if manifest.get("page_size_pt"):
            mpw, mph = float(manifest["page_size_pt"][0]), float(manifest["page_size_pt"][1])
            if abs(page_w - mpw) > 1.0 or abs(page_h - mph) > 1.0:
                emit(
                    "row_overflow_or_margin_violation",
                    f"{prefix}Live page size {page_w:.1f}x{page_h:.1f}pt drifted from layout manifest {mpw:.1f}x{mph:.1f}pt.",
                )
        m_panels = list(manifest.get("panels") or [])
        if not m_panels:
            emit("row_overflow_or_margin_violation", f"{prefix}Layout manifest contains 0 panels.")
            return {
                "errors": d9_errors,
                "warnings": d9_warnings,
                "layout_mode": eff_mode,
                "row_count": 0,
                "min_row_fill_ratio": None,
                "font_ratio": None,
                "used_manifest": True,
            }

        rows = _group_panels_into_rows(m_panels)
        row_count = len(rows)
        panel_reg_meds: List[float] = []
        row_spans_lr: List[Tuple[float, float, bool]] = []  # (x0, x1, is_centered_supp_last)

        for r_idx, row in enumerate(rows):
            row_eff_rects: List[Tuple[float, float, float, float]] = []
            row_cell_heights: List[float] = []
            row_plot_audits: List[Tuple[str, Dict[str, Any]]] = []
            for p_pos, p in enumerate(row):
                p_lbl = f"row {r_idx + 1} panel {p.get('index', p_pos) + 1}" if isinstance(p.get("index"), int) else f"row {r_idx + 1} col {p_pos + 1}"
                if p.get("rect_td"):
                    rx0, ry0, rx1, ry1 = (float(v) for v in p["rect_td"][:4])
                else:
                    rx0 = float(p["x_pt"])
                    ry0 = float(p["y_pt"])
                    rx1 = rx0 + float(p["w_pt"])
                    ry1 = ry0 + float(p["h_pt"])
                rect_td = (rx0, ry0, rx1, ry1)
                ptype = str(p.get("panel_type", "plot")).lower()

                if p.get("preassembly_side_legend_error"):
                    emit("side_legend_disguised_fill", f"{prefix}{p['preassembly_side_legend_error']}")

                if (
                    rx0 < eff_margin - 0.5
                    or rx1 > page_w - eff_margin + 0.5
                    or ry0 < eff_margin - 0.5
                    or ry1 > page_h - eff_margin + 0.5
                ):
                    emit(
                        "row_overflow_or_margin_violation",
                        f"{prefix}Panel ({p_lbl}) rect {[round(v, 1) for v in rect_td]} violates page margin {eff_margin:.1f}pt.",
                    )

                p_ink = [
                    it for it in prims["ink_items"]
                    if _point_in_rect(
                        (0.5 * (it["bbox"][0] + it["bbox"][2]), 0.5 * (it["bbox"][1] + it["bbox"][3])),
                        rect_td,
                        tol=1.0,
                    )
                ]
                p_axes = [
                    ab for ab in prims["axis_boxes"]
                    if _point_in_rect((0.5 * (ab[0] + ab[2]), 0.5 * (ab[1] + ab[3])), rect_td, tol=1.0)
                ]
                p_spans: List[Dict[str, Any]] = []
                for sp in text_spans:
                    sbb = sp["bbox"]
                    sc = (0.5 * (sbb[0] + sbb[2]), 0.5 * (sbb[1] + sbb[3]))
                    inter_sp = _rect_intersect(sbb, rect_td)
                    ov_ok = inter_sp is not None and (_rect_area(inter_sp) / max(1e-6, _rect_area(sbb))) >= 0.5
                    if _point_in_rect(sc, rect_td, tol=1.0) or ov_ok:
                        p_spans.append(sp)

                live_ink_box: Optional[Tuple[float, float, float, float]] = None
                for it in p_ink:
                    live_ink_box = _rect_union(live_ink_box, it["bbox"])
                for sp in p_spans:
                    if (
                        sp.get("is_panel_label")
                        or sp.get("is_figure_header")
                        or sp.get("is_invisible")
                        or sp.get("is_white")
                        or (sp.get("is_bold_10plus") and not _rects_touch(sp["bbox"], rect_td, tol=-0.5))
                    ):
                        continue
                    live_ink_box = _rect_union(live_ink_box, sp["bbox"])

                eff_rect = rect_td
                if p.get("ink_bbox_td"):
                    exp_ib = [float(v) for v in p["ink_bbox_td"]]
                    if live_ink_box is None:
                        emit(
                            "row_overflow_or_margin_violation",
                            f"{prefix}Post-compose layout drift on {p_lbl}: expected ink missing inside manifest rect {[round(v, 1) for v in rect_td]}.",
                        )
                    else:
                        drift = max(abs(live_ink_box[k] - exp_ib[k]) for k in range(4))
                        if drift > max_edge_err + 1e-4:
                            emit(
                                "row_overflow_or_margin_violation",
                                f"{prefix}Post-compose layout drift on {p_lbl}: live ink {[round(v, 1) for v in live_ink_box]} "
                                f"drifted {drift:.1f}pt (> {max_edge_err:.1f}pt) from manifest {[round(v, 1) for v in exp_ib]}.",
                            )
                        eff_rect = (
                            rx0 + (live_ink_box[0] - exp_ib[0]),
                            ry0 + (live_ink_box[1] - exp_ib[1]),
                            rx1 + (live_ink_box[2] - exp_ib[2]),
                            ry1 + (live_ink_box[3] - exp_ib[3]),
                        )
                row_eff_rects.append(eff_rect)
                # The manifest CELL height, collected in parallel with the live
                # `eff_rect` accumulation: the cell is what the planner
                # promised, so it is what the intra-row equal-height gate
                # measures.
                row_cell_heights.append(ry1 - ry0)

                reg_sizes = [
                    sp["sz"]
                    for sp in p_spans
                    if sp["style"] == "regular" and not sp.get("is_invisible") and not sp.get("is_white")
                ]
                if reg_sizes:
                    panel_reg_meds.append(float(statistics.median(reg_sizes)))

                pa = _audit_panel_plot_layout(
                    p_axes, p_ink, p_spans, panel_type=ptype, side_legend_max_plot_fraction=side_leg_max
                )
                row_plot_audits.append((ptype, pa))
                if pa["side_legend"] and not p.get("preassembly_side_legend_error"):
                    emit(
                        "side_legend_disguised_fill",
                        f"{prefix}Panel ({p_lbl}) exhibits side-legend disguised fill "
                        f"(axis/content={pa['plot_fill_ratio']:.3f} < {side_leg_max:.2f}; {pa['side_legend_detail']}).",
                    )

            row_x0 = min(r[0] for r in row_eff_rects)
            row_x1 = max(r[2] for r in row_eff_rects)
            row_span_w = max(0.0, row_x1 - row_x0)
            row_fill = row_span_w / w_print
            min_obs_row_fill = row_fill if min_obs_row_fill is None else min(min_obs_row_fill, row_fill)

            if row_span_w > w_print + 1.0:
                emit(
                    "row_overflow_or_margin_violation",
                    f"{prefix}Row {r_idx + 1} width {row_span_w:.1f}pt exceeds printable width {w_print:.1f}pt.",
                )
            if row_fill < min_row_fill - 1e-4:
                emit(
                    "row_fill_below_min",
                    f"{prefix}Row {r_idx + 1} fill ratio {row_fill:.3f} < {min_row_fill:.2f} ({row_span_w:.1f}/{w_print:.1f}pt).",
                )

            # Adjacent panel overlap check in row
            sorted_er = sorted(row_eff_rects, key=lambda r: r[0])
            for j in range(len(sorted_er) - 1):
                if sorted_er[j][2] > sorted_er[j + 1][0] + 0.5:
                    emit(
                        "row_overflow_or_margin_violation",
                        f"{prefix}Row {r_idx + 1} panels horizontally overlap ({sorted_er[j][2]:.1f} > {sorted_er[j + 1][0]:.1f}).",
                    )

            # Intra-row top edge alignment check
            if len(row_eff_rects) >= 2:
                y0_err = max(r[1] for r in row_eff_rects) - min(r[1] for r in row_eff_rects)
                if y0_err > max_edge_err + 1e-4:
                    emit(
                        "edge_alignment_drift",
                        f"{prefix}Row {r_idx + 1} panel top-edge alignment drift {y0_err:.2f}pt > {max_edge_err:.1f}pt.",
                    )

            # Intra-row equal-height check on the manifest CELL heights.
            # The `eff_rect` (live ink) top edge is measured above; the HEIGHT
            # is measured on the cell, because the cell is the geometry the
            # planner promised and the one the composition is held to.
            if len(row_cell_heights) >= 2:
                h_min = min(row_cell_heights)
                h_max = max(row_cell_heights)
                h_delta = h_max - h_min
                if h_delta > max_row_height_delta + 1e-4:
                    emit(
                        "intra_row_height_mismatch",
                        f"{prefix}Row {r_idx + 1} panel cell heights differ by {h_delta:.2f}pt "
                        f"({h_min:.2f}pt vs {h_max:.2f}pt) > {max_row_height_delta:.1f}pt.",
                    )

            # Solo row checks
            is_centered_supp_last = False
            if len(row_eff_rects) == 1:
                sr = row_eff_rects[0]
                sw = max(1e-6, sr[2] - sr[0])
                sh = max(1e-6, sr[3] - sr[1])
                aspect = sw / sh
                if aspect < min_solo_aspect - 1e-4:
                    emit(
                        "solo_conventional_row",
                        f"{prefix}Row {r_idx + 1} is a solo conventional panel (aspect={aspect:.2f} < {min_solo_aspect:.1f}).",
                    )
                ptype0, pa0 = row_plot_audits[0]
                if ptype0 == "plot" and pa0["plot_fill_ratio"] is not None and pa0["plot_fill_ratio"] < min_solo_plot_fill - 1e-4:
                    emit(
                        "solo_plot_fill_below_min",
                        f"{prefix}Solo plot row {r_idx + 1} axis/content width ratio {pa0['plot_fill_ratio']:.3f} < {min_solo_plot_fill:.2f}.",
                    )
                if eff_mode == "supp" and r_idx == len(rows) - 1 and row_fill < min_row_fill - 1e-4:
                    is_centered_supp_last = True
            row_spans_lr.append((row_x0, row_x1, is_centered_supp_last))

        if len(panel_reg_meds) >= 2:
            obs_font_ratio = max(panel_reg_meds) / max(1e-6, min(panel_reg_meds))
            if obs_font_ratio > max_font_ratio + 1e-6:
                emit(
                    "cross_panel_font_ratio_exceeded",
                    f"{prefix}Cross-panel median regular font ratio {obs_font_ratio:.2f}x > {max_font_ratio:.2f}x "
                    f"(min={min(panel_reg_meds):.2f}pt, max={max(panel_reg_meds):.2f}pt).",
                )

        align_rows = [(lx, rx) for lx, rx, is_c in row_spans_lr if not is_c]
        if len(align_rows) >= 2:
            l_err = max(lr[0] for lr in align_rows) - min(lr[0] for lr in align_rows)
            r_err = max(lr[1] for lr in align_rows) - min(lr[1] for lr in align_rows)
            if max(l_err, r_err) > max_edge_err + 1e-4:
                emit(
                    "edge_alignment_drift",
                    f"{prefix}Cross-row edge alignment drift (left={l_err:.2f}pt, right={r_err:.2f}pt > {max_edge_err:.1f}pt).",
                )

        # Full-page margin scan in manifest mode (catches stray post-compose ink/text outside rect_td & eff_margin)
        declared_lbls = list(manifest.get("labels") or [])
        declared_norm = []
        for lb in declared_lbls:
            lb_t = str(lb.get("text", "")).replace("\xa0", " ").strip()
            lb_c = unicodedata.normalize("NFC", "".join(ch for ch in lb_t if unicodedata.category(ch) != "Mn"))
            if lb_c:
                declared_norm.append((
                    lb_c,
                    float(lb.get("x_pt", -1e9)),
                    float(lb.get("y_pt", -1e9)),
                    float(lb.get("size_pt", 12.0)),
                ))

        def _is_declared_lbl_span(sp: Dict[str, Any]) -> bool:
            if not declared_norm:
                return False
            sp_c = unicodedata.normalize("NFC", "".join(ch for ch in sp["txt"] if unicodedata.category(ch) != "Mn"))
            sbb = sp["bbox"]
            for lb_c, lx, ly, lsz in declared_norm:
                if (
                    sp_c == lb_c
                    and abs(sp["sz"] - lsz) <= 1.0
                    and abs(sbb[0] - lx) <= max(4.0, 0.5 * lsz)
                    and (sbb[1] - 4.0) <= ly <= (sbb[3] + 4.0)
                ):
                    return True
            return False

        page_non_lbl_union: Optional[Tuple[float, float, float, float]] = None
        for it in prims["ink_items"]:
            page_non_lbl_union = _rect_union(page_non_lbl_union, it["bbox"])
        for sp in text_spans:
            if sp.get("is_invisible") or sp.get("is_white"):
                continue
            sbb = sp["bbox"]
            if sp.get("is_panel_label") or sp.get("is_figure_header") or _is_declared_lbl_span(sp):
                if (
                    sbb[0] < hdr_margin - 0.5
                    or sbb[2] > page_w - hdr_margin + 0.5
                    or sbb[1] < hdr_margin - 0.5
                    or sbb[3] > page_h - hdr_margin + 0.5
                ):
                    emit(
                        "row_overflow_or_margin_violation",
                        f"{prefix}Label/header `{sp['txt']}` bbox {[round(v, 1) for v in sbb]} violates page boundary margin {hdr_margin:.1f}pt.",
                    )
                continue
            page_non_lbl_union = _rect_union(page_non_lbl_union, sbb)
        if page_non_lbl_union is not None:
            if (
                page_non_lbl_union[0] < eff_margin - 0.5
                or page_non_lbl_union[2] > page_w - eff_margin + 0.5
                or page_non_lbl_union[1] < eff_margin - 0.5
                or page_non_lbl_union[3] > page_h - eff_margin + 0.5
            ):
                emit(
                    "row_overflow_or_margin_violation",
                    f"{prefix}Page content bbox {[round(v, 1) for v in page_non_lbl_union]} violates margin {eff_margin:.1f}pt.",
                )
    else:
        # Geometric projection fallback (no manifest): cluster 12pt Bold + axis boxes, expand to full row ink span
        panel_labels = [
            sp
            for sp in text_spans
            if sp.get("is_panel_label")
            and not sp.get("is_figure_header")
            and not sp.get("is_invisible")
            and not sp.get("is_white")
        ]
        axis_boxes = list(prims["axis_boxes"])

        # Margin violation check across all non-outer-panel-label ink + boundary check on labels/headers
        non_lbl_ink_union: Optional[Tuple[float, float, float, float]] = None
        for it in prims["ink_items"]:
            non_lbl_ink_union = _rect_union(non_lbl_ink_union, it["bbox"])
        for sp in text_spans:
            if sp.get("is_invisible") or sp.get("is_white"):
                continue
            sbb = sp["bbox"]
            if sp.get("is_panel_label") or sp.get("is_figure_header"):
                if (
                    sbb[0] < hdr_margin - 0.5
                    or sbb[2] > page_w - hdr_margin + 0.5
                    or sbb[1] < hdr_margin - 0.5
                    or sbb[3] > page_h - hdr_margin + 0.5
                ):
                    emit(
                        "row_overflow_or_margin_violation",
                        f"{prefix}Label/header `{sp['txt']}` bbox {[round(v, 1) for v in sbb]} violates page boundary margin {hdr_margin:.1f}pt.",
                    )
                continue
            non_lbl_ink_union = _rect_union(non_lbl_ink_union, sbb)
        if non_lbl_ink_union is not None:
            if (
                non_lbl_ink_union[0] < eff_margin - 0.5
                or non_lbl_ink_union[2] > page_w - eff_margin + 0.5
                or non_lbl_ink_union[1] < eff_margin - 0.5
                or non_lbl_ink_union[3] > page_h - eff_margin + 0.5
            ):
                emit(
                    "row_overflow_or_margin_violation",
                    f"{prefix}Page content bbox {[round(v, 1) for v in non_lbl_ink_union]} violates margin {eff_margin:.1f}pt.",
                )

        # Build panel anchors by pairing 12pt Bold labels with nearest axis box
        anchors: List[Dict[str, Any]] = [{"axis_boxes": [ab], "labels": [], "bbox": ab} for ab in axis_boxes]
        for lbl in panel_labels:
            lbb = lbl["bbox"]
            best_i: Optional[int] = None
            best_d = 9999.0
            for ai, anc in enumerate(anchors):
                abb = anc["bbox"]
                if abb[0] >= lbb[0] - 30.0 and abb[1] >= lbb[1] - 30.0:
                    d = math.hypot(max(0.0, abb[0] - lbb[2]), max(0.0, abb[1] - lbb[3]))
                    if d < best_d and d <= 72.0:
                        best_d = d
                        best_i = ai
            if best_i is not None:
                anchors[best_i]["labels"].append(lbl)
                anchors[best_i]["bbox"] = _rect_union(anchors[best_i]["bbox"], lbb) or anchors[best_i]["bbox"]
            else:
                anchors.append({"axis_boxes": [], "labels": [lbl], "bbox": lbb})

        if not anchors and non_lbl_ink_union is not None:
            anchors.append({"axis_boxes": [], "labels": [], "bbox": non_lbl_ink_union})

        if anchors:
            anchors.sort(key=lambda a: (a["bbox"][1], a["bbox"][0]))
            anchor_rows: List[List[Dict[str, Any]]] = []
            for anc in anchors:
                ay0, ay1 = anc["bbox"][1], anc["bbox"][3]
                placed = False
                for arow in anchor_rows:
                    ry0 = min(a["bbox"][1] for a in arow)
                    ry1 = max(a["bbox"][3] for a in arow)
                    if min(ay1, ry1) - max(ay0, ry0) > -14.0:
                        arow.append(anc)
                        placed = True
                        break
                if not placed:
                    anchor_rows.append([anc])

            row_count = len(anchor_rows)
            panel_reg_meds_fb: List[float] = []
            row_spans_fb: List[Tuple[float, float, bool]] = []

            for r_idx, arow in enumerate(anchor_rows):
                arow.sort(key=lambda a: a["bbox"][0])
                raw_ry0 = min(a["bbox"][1] for a in arow)
                raw_ry1 = max(a["bbox"][3] for a in arow)
                prev_ry1 = max(a["bbox"][3] for a in anchor_rows[r_idx - 1]) if r_idx > 0 else 0.0
                next_ry0 = min(a["bbox"][1] for a in anchor_rows[r_idx + 1]) if r_idx + 1 < len(anchor_rows) else page_h
                band_y0 = max(0.0, 0.5 * (prev_ry1 + raw_ry0)) if r_idx > 0 else 0.0
                band_y1 = min(page_h, 0.5 * (raw_ry1 + next_ry0)) if r_idx + 1 < len(anchor_rows) else page_h

                row_ink = [
                    it for it in prims["ink_items"]
                    if band_y0 <= 0.5 * (it["bbox"][1] + it["bbox"][3]) <= band_y1
                ]
                row_spans_all = [
                    sp for sp in text_spans
                    if not sp.get("is_figure_header")
                    and not sp.get("is_invisible")
                    and not sp.get("is_white")
                    and band_y0 <= 0.5 * (sp["bbox"][1] + sp["bbox"][3]) <= band_y1
                ]

                # Project non-panel-label elements onto X to cluster into panels including left y-axis margins
                x_intervals: List[Tuple[float, float]] = []
                for it in row_ink:
                    x_intervals.append((it["bbox"][0], it["bbox"][2]))
                for sp in row_spans_all:
                    if not sp.get("is_panel_label") and not sp.get("is_figure_header"):
                        x_intervals.append((sp["bbox"][0], sp["bbox"][2]))
                x_intervals.sort()
                merged_x: List[List[float]] = []
                for x0_i, x1_i in x_intervals:
                    if not merged_x or x0_i > merged_x[-1][1] + 5.0:
                        merged_x.append([x0_i, x1_i])
                    else:
                        merged_x[-1][1] = max(merged_x[-1][1], x1_i)

                # Assign each anchor its expanded horizontal interval using widest whitespace valleys
                k_anc = len(arow)
                panel_x_ranges: List[Tuple[float, float]] = [(a["bbox"][0], a["bbox"][2]) for a in arow]
                bounds: List[float] = [0.0, page_w]
                if k_anc == 1 and merged_x:
                    panel_x_ranges = [(merged_x[0][0], merged_x[-1][1])]
                elif k_anc >= 2 and merged_x:
                    split_bounds: List[float] = []
                    for j in range(k_anc - 1):
                        anc_j = arow[j]
                        anc_next = arow[j + 1]
                        j_right = (
                            max(ab[2] for ab in anc_j["axis_boxes"])
                            if anc_j["axis_boxes"]
                            else anc_j["bbox"][2]
                        )
                        if anc_next["axis_boxes"]:
                            ax_x0 = min(ab[0] for ab in anc_next["axis_boxes"])
                            core_x0 = min(
                                (mx0 for mx0, mx1 in merged_x if mx0 - 0.5 <= ax_x0 <= mx1 + 0.5),
                                default=ax_x0,
                            )
                            if anc_next["labels"]:
                                lbl_x0 = min(lb["bbox"][0] for lb in anc_next["labels"])
                                next_core_left = lbl_x0 if lbl_x0 < core_x0 else core_x0
                            else:
                                next_core_left = core_x0
                        else:
                            next_core_left = anc_next["bbox"][0]

                        best_gap: Optional[Tuple[float, float, float]] = None
                        if next_core_left > j_right + 1e-3:
                            for m in range(len(merged_x) - 1):
                                g0 = merged_x[m][1]
                                g1 = merged_x[m + 1][0]
                                ov = min(g1, next_core_left) - max(g0, j_right)
                                if ov > 1e-4:
                                    cand_score = (ov, g1 - g0)
                                    if best_gap is None or cand_score > (best_gap[0], best_gap[1]):
                                        best_gap = (cand_score[0], cand_score[1], 0.5 * (g0 + g1))
                        if best_gap is not None:
                            split_bounds.append(best_gap[2])
                        else:
                            split_bounds.append(0.5 * (anc_j["bbox"][2] + anc_next["bbox"][0]))

                    bounds = [0.0] + split_bounds + [page_w]
                    panel_x_ranges = []
                    for j, anc in enumerate(arow):
                        lb_j, rb_j = bounds[j], bounds[j + 1]
                        px0_j, px1_j = anc["bbox"][0], anc["bbox"][2]
                        for mx0, mx1 in merged_x:
                            mcx = 0.5 * (mx0 + mx1)
                            if lb_j <= mcx <= rb_j:
                                px0_j = min(px0_j, max(lb_j, mx0))
                                px1_j = max(px1_j, min(rb_j, mx1))
                        panel_x_ranges.append((px0_j, px1_j))

                row_full_box: Optional[Tuple[float, float, float, float]] = None
                row_plot_audits_fb: List[Tuple[List[Tuple[float, float, float, float]], Dict[str, Any], Tuple[float, float, float, float]]] = []
                for j, (px0_j, px1_j) in enumerate(panel_x_ranges):
                    lb_j = max(bounds[j], px0_j - 1.0) if k_anc >= 2 and merged_x else (px0_j - 1.0)
                    rb_j = min(bounds[j + 1], px1_j + 1.0) if k_anc >= 2 and merged_x else (px1_j + 1.0)
                    p_ink_j = [
                        it for it in row_ink
                        if lb_j <= 0.5 * (it["bbox"][0] + it["bbox"][2]) <= rb_j
                    ]
                    p_spans_j = [
                        sp for sp in row_spans_all
                        if lb_j <= 0.5 * (sp["bbox"][0] + sp["bbox"][2]) <= rb_j
                    ]
                    p_axes_j = arow[j]["axis_boxes"]
                    p_tight: Optional[Tuple[float, float, float, float]] = None
                    for ab in p_axes_j:
                        p_tight = _rect_union(p_tight, ab)
                    for it in p_ink_j:
                        p_tight = _rect_union(p_tight, it["bbox"])
                    for sp in p_spans_j:
                        if not sp.get("is_panel_label") and not sp.get("is_figure_header"):
                            p_tight = _rect_union(p_tight, sp["bbox"])
                    if p_tight is None:
                        p_tight = arow[j]["bbox"]
                    row_full_box = _rect_union(row_full_box, p_tight)

                    reg_sizes_j = [
                        sp["sz"]
                        for sp in p_spans_j
                        if sp["style"] == "regular" and not sp.get("is_invisible") and not sp.get("is_white")
                    ]
                    if reg_sizes_j:
                        panel_reg_meds_fb.append(float(statistics.median(reg_sizes_j)))

                    pa_j = _audit_panel_plot_layout(
                        p_axes_j,
                        p_ink_j,
                        p_spans_j,
                        panel_type=("plot" if p_axes_j else "diagram"),
                        side_legend_max_plot_fraction=side_leg_max,
                    )
                    row_plot_audits_fb.append((p_axes_j, pa_j, p_tight))
                    if pa_j["side_legend"]:
                        emit(
                            "side_legend_disguised_fill",
                            f"{prefix}Row {r_idx + 1} panel {j + 1} exhibits side-legend disguised fill "
                            f"(axis/content={pa_j['plot_fill_ratio']:.3f} < {side_leg_max:.2f}; {pa_j['side_legend_detail']}).",
                        )

                if row_full_box is not None:
                    rx0, ry0, rx1, ry1 = row_full_box
                    row_span_w = max(0.0, rx1 - rx0)
                    row_fill = row_span_w / w_print
                    min_obs_row_fill = row_fill if min_obs_row_fill is None else min(min_obs_row_fill, row_fill)
                    if row_span_w > w_print + 1.0:
                        emit(
                            "row_overflow_or_margin_violation",
                            f"{prefix}Row {r_idx + 1} ink span {row_span_w:.1f}pt exceeds printable width {w_print:.1f}pt.",
                        )
                    if row_fill < min_row_fill - 1e-4:
                        emit(
                            "row_fill_below_min",
                            f"{prefix}Row {r_idx + 1} ink fill ratio {row_fill:.3f} < {min_row_fill:.2f} ({row_span_w:.1f}/{w_print:.1f}pt).",
                        )
                    is_c_last = False
                    if len(arow) == 1:
                        p_axes0, pa0, ptight0 = row_plot_audits_fb[0]
                        sw = max(1e-6, ptight0[2] - ptight0[0])
                        sh = max(1e-6, ptight0[3] - ptight0[1])
                        aspect = sw / sh
                        if aspect < min_solo_aspect - 1e-4:
                            emit(
                                "solo_conventional_row",
                                f"{prefix}Row {r_idx + 1} is a solo conventional panel (aspect={aspect:.2f} < {min_solo_aspect:.1f}).",
                            )
                        if p_axes0 and pa0["plot_fill_ratio"] is not None and pa0["plot_fill_ratio"] < min_solo_plot_fill - 1e-4:
                            emit(
                                "solo_plot_fill_below_min",
                                f"{prefix}Solo plot row {r_idx + 1} axis/content width ratio {pa0['plot_fill_ratio']:.3f} < {min_solo_plot_fill:.2f}.",
                            )
                        if eff_mode == "supp" and r_idx == len(anchor_rows) - 1 and row_fill < min_row_fill - 1e-4:
                            is_c_last = True
                    row_spans_fb.append((rx0, rx1, is_c_last))

            if len(panel_reg_meds_fb) >= 2:
                obs_font_ratio = max(panel_reg_meds_fb) / max(1e-6, min(panel_reg_meds_fb))
                if obs_font_ratio > max_font_ratio + 1e-6:
                    emit(
                        "cross_panel_font_ratio_exceeded",
                        f"{prefix}Cross-panel median regular font ratio {obs_font_ratio:.2f}x > {max_font_ratio:.2f}x "
                        f"(min={min(panel_reg_meds_fb):.2f}pt, max={max(panel_reg_meds_fb):.2f}pt).",
                    )
            align_fb = [(lx, rx) for lx, rx, is_c in row_spans_fb if not is_c]
            if len(align_fb) >= 2:
                l_err = max(lr[0] for lr in align_fb) - min(lr[0] for lr in align_fb)
                r_err = max(lr[1] for lr in align_fb) - min(lr[1] for lr in align_fb)
                if max(l_err, r_err) > max_edge_err + 1e-4:
                    emit(
                        "edge_alignment_drift",
                        f"{prefix}Cross-row edge alignment drift (left={l_err:.2f}pt, right={r_err:.2f}pt > {max_edge_err:.1f}pt).",
                    )

    return {
        "errors": d9_errors,
        "warnings": d9_warnings,
        "layout_mode": eff_mode,
        "row_count": row_count,
        "min_row_fill_ratio": round(min_obs_row_fill, 4) if min_obs_row_fill is not None else None,
        "font_ratio": round(obs_font_ratio, 4) if obs_font_ratio is not None else None,
        "used_manifest": layout_basis=="manifest",
        "layout_basis": layout_basis,
    }


def _verify_page_entry(
    pg_rep: Dict[str, Any],
    cfg: Dict[str, Any],
    *,
    allow_legacy_clips: bool,
    is_strict: bool,
    from_gate: bool = False,
    single_panel: bool = False,
    waive_min_font: Optional[str] = None,
    waived_out: Optional[List[Dict[str, Any]]] = None,
    prefix: str,
    domain_buckets: Optional[Dict[int, Dict[str, List[str]]]] = None,
) -> Tuple[List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []

    def add_err(domain_id: int, msg: str) -> None:
        errors.append(msg)
        if domain_buckets is not None:
            domain_buckets[domain_id]["errors"].append(msg)

    def add_warn(domain_id: int, msg: str) -> None:
        warnings.append(msg)
        if domain_buckets is not None:
            domain_buckets[domain_id]["warnings"].append(msg)

    gcfg = cfg["geometry_and_color"]
    rcfg = cfg["raster"]
    ccfg = cfg["clip_release"]
    lcfg = cfg["layout_and_drift"]
    tcfg = cfg["typography"]
    fcfg = cfg["fonts"]
    wcfg = cfg["white_background"]
    frag_cfg = tcfg.get("text_fragmentation", {})
    wa_cfg = fcfg.get("type0_width_audit", {})
    width_tol = float(wa_cfg.get("width_tolerance_thousandths", 0.25))

    for row in pg_rep["typography_and_layout"].get("tight_sample_rows",[]):
        add_warn(4, f"{prefix}Check adjacent sample labels {row['labels'][:8]} at "
                    f"y={row['baseline_pt']:.2f}pt, minimum glyph gap {row['min_gap_pt']:.3f}pt (<1.5pt).")

    # 2. Font whitelist, PostScript names, ToUnicode & Type0 /W fidelity
    for f in pg_rep["fonts"]:
        if f["category"] == "forbidden_fallback":
            add_err(2, f"{prefix}Forbidden fallback font detected: {f['basefont']} ({f['owner']}).")
        elif f["category"] == "unrecognized":
            add_warn(2, f"{prefix}Non-whitelisted font detected: {f['basefont']} ({f['owner']}).")
        if f["needs_ps_normalization"]:
            add_err(2, f"{prefix}Font PostScript naming incompatible with Illustrator: {f['basefont']} (missing ArialMT/Arial-BoldMT).")
        if f["tounicode_bad_mappings"]:
            add_err(2, f"{prefix}Corrupted ToUnicode destination codepoints in {f['basefont']}: {f['tounicode_bad_mappings'][:4]}.")
        wa = f.get("type0_width_audit")
        if isinstance(wa, dict):
            if wa.get("width_mismatch_error"):
                add_err(
                    3,
                    f"{prefix}Type0 /W width mismatch/truncation in {f['basefont']} ({f['owner']}): "
                    f"{wa['mismatched_glyphs']}/{wa['checked_glyphs']} glyphs differ >{width_tol} from embedded hmtx (ratio={wa['mismatch_ratio']:.2f}).",
                )
            elif wa.get("small_subset_mismatch_warning"):
                add_warn(
                    3,
                    f"{prefix}Small Type0 subset {f['basefont']} ({f['owner']}) has {wa['mismatched_glyphs']}/{wa['checked_glyphs']} /W width mismatches.",
                )
            if wa.get("missing_cidtogid_error"):
                add_err(
                    3,
                    f"{prefix}Type0 font {f['basefont']} ({f['owner']}) lacks /CIDToGIDMap across {wa['checked_glyphs']} glyphs "
                    f"(mismatches={wa['mismatched_glyphs']}; exceeds missing-CIDToGIDMap threshold).",
                )
            elif wa.get("missing_cidtogid_warning"):
                add_warn(
                    3,
                    f"{prefix}Type0 font {f['basefont']} ({f['owner']}) lacks /CIDToGIDMap across {wa['checked_glyphs']} glyphs (0 hmtx mismatches; advisory).",
                )

    # 3. Typography & extracted bad chars
    t = pg_rep["typography_and_layout"]

    # 1. Zero-origin page boxes.  Every output PDF must carry a /MediaBox AND a
    # /CropBox whose lower-left origin is (0, 0): PyMuPDF and ordinary readers
    # shift the viewport by (llx, lly), so a non-zero origin silently moves the
    # artwork onto the pasteboard and every other automated check still passes.
    # `page_size_pt` is the NORMALISED size and cannot see this at all, which is
    # why the raw boxes are read here.
    for _box_name, _box_vals in (("/MediaBox", t.get("mediabox_pt")),
                                 ("/CropBox", t.get("cropbox_pt"))):
        if _box_vals is None:
            continue
        if (abs(float(_box_vals[0])) > PAGE_BOX_ORIGIN_TOL
                or abs(float(_box_vals[1])) > PAGE_BOX_ORIGIN_TOL):
            add_err(
                1,
                f"{prefix}{_box_name} lower-left origin is "
                f"({_box_vals[0]}, {_box_vals[1]}), not (0, 0) (tolerance "
                f"{PAGE_BOX_ORIGIN_TOL} pt); readers shift the viewport by that "
                f"offset, so the artwork lands off the page. Normalise the page "
                f"box before delivery.",
            )

    if t["bad_text_chars"]:
        add_err(2, f"{prefix}Corrupted characters extracted from page text: {t['bad_text_chars']}.")
    if not bool(fcfg.get("allow_native_unicode_minus", True)) and t.get("unicode_minus_count", 0) > 0:
        add_warn(2, f"{prefix}Unicode minus (U+2212) present ({t['unicode_minus_count']}x) with allow_native_unicode_minus=false.")
    if t["forbidden_text_hits"]:
        add_err(2, f"{prefix}Forbidden/unredacted tokens present: {t['forbidden_text_hits']}.")
    hard_min = float(tcfg.get("hard_min_pt", 6.0))
    if t["spans_under_hard_min"]:
        if waive_min_font and str(waive_min_font).strip():
            reason_s = str(waive_min_font).strip()
            msg = f"{prefix}[WAIVED] {len(t['spans_under_hard_min'])} non-formula text spans below {hard_min}pt floor (reason: {reason_s}; first: {t['spans_under_hard_min'][0]})."
            add_warn(4, msg)
            if waived_out is not None:
                waived_out.append({
                    "scope": "min_font",
                    "reason": reason_s,
                    "detail": f"{len(t['spans_under_hard_min'])} spans < {hard_min}pt",
                })
        else:
            add_err(4, f"{prefix}{len(t['spans_under_hard_min'])} non-formula text spans below {hard_min}pt floor (first: {t['spans_under_hard_min'][0]}).")
    if bool(tcfg.get("require_bold_panel_labels", True)) and t.get("non_bold_panel_labels"):
        add_warn(4, f"{prefix}{len(t['non_bold_panel_labels'])} panel label(s) not Bold: {t['non_bold_panel_labels'][:4]}.")
    off_grid = t.get("spans_off_fixed_grid", t.get("spans_outside_recommended_band", []))
    if off_grid:
        if "allowed_fixed_sizes_by_style" in tcfg and not (
            ("recommended_min_pt" in tcfg or "recommended_max_pt" in tcfg) and "allowed_fixed_sizes_by_style" not in tcfg
        ):
            msg = f"{prefix}{len(off_grid)} spans deviate from fixed typography grid {tcfg['allowed_fixed_sizes_by_style']} (first: {off_grid[0]})."
        else:
            msg = f"{prefix}{len(off_grid)} regular text spans outside [{tcfg.get('recommended_min_pt', 6.0)}, {tcfg.get('recommended_max_pt', 8.0)}]pt band."
        (add_err if is_strict else add_warn)(4, msg)
    if t["out_of_bounds_spans"]:
        add_warn(1, f"{prefix}{len(t['out_of_bounds_spans'])} text spans touch/exceed page margin.")
    if t["text_collisions"]:
        add_warn(4, f"{prefix}{len(t['text_collisions'])} text-vs-text bounding overlaps detected.")
    if t["text_artwork_overlaps"]:
        add_warn(4, f"{prefix}{len(t['text_artwork_overlaps'])} text spans overlap dark vector/raster artwork (>{lcfg['text_artwork_overlap_warn_px']}px at 200dpi).")
    if single_panel:
        sp_warn = _check_single_panel_dimensions(t["page_size_pt"], cfg)
        if sp_warn:
            add_warn(1, f"{prefix}{sp_warn['message']}")

    # 4. Color spaces, strokes, blend modes, text fragmentation & scatter density
    ast = pg_rep["ast"]
    if ast.get("tj_micro_kern_count", 0) > 0:
        add_err(
            3,
            f"{prefix}{ast['tj_micro_kern_count']} text run(s) use micro-kerned TJ glyph arrays (splits into per-character boxes in Illustrator; export via Cairo without mathtext).",
        )
    if ast.get("td_char_stepping_count", 0) > 0:
        add_err(
            3,
            f"{prefix}{ast['td_char_stepping_count']} text run(s) use horizontal Td/Tm single-glyph stepping (splits into per-character boxes in Illustrator; avoid $...$ mathtext).",
        )
    if t.get("cross_bt_char_run_count", 0) > 0:
        xbt_gap = float(frag_cfg.get("cross_bt_max_gap_em", 0.55))
        add_err(
            3,
            f"{prefix}{t['cross_bt_char_run_count']} text run(s) split into consecutive single-character spans across BT/ET blocks (<= {xbt_gap}em gap; splits into per-character boxes in Illustrator).",
        )
    if bool(frag_cfg.get("forbid_combining_mn_in_text_runs", True)) and ast.get("mn_in_multichar_runs", 0) > 0:
        mn_samples = ast.get("mn_multichar_samples") or []
        add_err(
            3,
            f"{prefix}{ast['mn_in_multichar_runs']} multi-character text run(s) embed combining Mn marks inside base words "
            f"(samples={mn_samples[:4]}; split combining mark into centered overlay BT).",
        )
    if bool(frag_cfg.get("forbid_type0_ascii_words", False)) and ast.get("type0_ascii_word_runs", 0) > 0:
        samples = ast.get("type0_ascii_word_samples") or []
        add_err(
            3,
            f"{prefix}{ast['type0_ascii_word_runs']} non-formula Type0 /Identity-H run(s) encode ASCII/WinAnsi words "
            f"without Illustrator AIPrivateData (splits per character in AI; samples={samples[:4]}; re-export ASCII text via TrueType WinAnsiEncoding).",
        )
    mid_cnt = int(ast.get("type0_midline_switch_count", 0))
    if mid_cnt > 0:
        forbid_mid = bool(frag_cfg.get("forbid_midline_type0_switches", True))
        has_ai = bool(ast.get("has_illustrator_pieceinfo", False))
        mid_msg = f"{prefix}{mid_cnt} mid-line WinAnsi<->Type0 /Identity-H font switch(es) detected (non-WinAnsi symbols split text runs at symbol boundaries)."
        if forbid_mid and (from_gate or not has_ai):
            add_err(3, mid_msg)
        elif bool(frag_cfg.get("warn_type0_midline_switches", True)):
            add_warn(3, mid_msg)
    cops = ast["color_op_counts"]
    if gcfg.get("forbid_cmyk_rgb_mix", True) and cops.get("RGB", 0) > 0 and cops.get("CMYK", 0) > 0:
        add_err(6, f"{prefix}Mixed DeviceRGB ({cops['RGB']}) and DeviceCMYK ({cops['CMYK']}) color operators in same PDF.")
    if gcfg.get("forbid_non_normal_blend", True) and ast["non_normal_blend_modes"]:
        add_err(6, f"{prefix}Forbidden non-/Normal blend mode(s): {ast['non_normal_blend_modes'][:5]}.")
    if gcfg.get("warn_knockout_groups", True) and ast["knockout_groups_count"] > 0:
        add_warn(6, f"{prefix}{ast['knockout_groups_count']} knockout transparency groups (/Group /K true) detected.")
    err_w = float(ast.get("min_line_width_error_pt", gcfg["min_line_width_error_pt"]))
    warn_w = ast.get("min_line_width_warn_pt", gcfg.get("min_line_width_warn_pt"))
    max_w = float(ast.get("max_line_width_pt", gcfg.get("max_line_width_pt", 1.0)))
    exempt_w = float(ast.get("exempt_above_pt", gcfg.get("stroke_auto_quantize", {}).get("exempt_above_pt", 2.50)))
    if ast["stroke_widths_under_error_count"] > 0:
        add_err(5, f"{prefix}{ast['stroke_widths_under_error_count']} stroked paths < {err_w}pt hairline floor (min={ast['min_stroked_width_pt']}pt).")
    if warn_w is not None and ast["stroke_widths_under_warn_count"] > 0:
        add_warn(5, f"{prefix}{ast['stroke_widths_under_warn_count']} stroked paths in [{err_w}, {float(warn_w)})pt print-advisory range.")
    if ast.get("stroke_widths_exempt_over_cap_count", 0) > 0:
        obs_ex = ast.get("observed_exempt_line_widths_pt", [])[:6]
        add_warn(5, f"{prefix}{ast['stroke_widths_exempt_over_cap_count']} stroked paths > {exempt_w}pt exempt cap left untouched (observed={obs_ex}).")
    if ast.get("anisotropic_off_grid_line_widths_count", 0) > 0:
        obs_an = ast.get("observed_anisotropic_line_widths_pt", [])[:6]
        add_warn(5, f"{prefix}{ast['anisotropic_off_grid_line_widths_count']} stroked paths under anisotropic CTM (>2%) skipped stroke quantization (observed={obs_an}).")
    if ast.get("stroke_widths_over_max_count", 0) > 0:
        msg = f"{prefix}{ast['stroke_widths_over_max_count']} stroked paths exceed {max_w}pt maximum cap within <= {exempt_w}pt range (max={ast.get('max_stroked_width_pt')}pt)."
        add_err(5, msg)
    if ast.get("line_widths_off_fixed_grid_count", 0) > 0:
        tiers = ast.get("allowed_fixed_line_widths_pt", gcfg.get("allowed_fixed_line_widths_pt", [0.25, 0.5, 0.75, 1.0]))
        obs = ast.get("observed_off_grid_line_widths_pt", [])[:6]
        msg = f"{prefix}{ast['line_widths_off_fixed_grid_count']} stroked paths deviate from fixed line-width tiers {tiers}pt (observed={obs})."
        add_err(5, msg)
    if ast.get("stroked_bar_rects_count", 0) > 0:
        # Stroked closed-rect check stays Warning-only (never Error) to avoid blocking boxplots/legends/exons.
        add_warn(5, f"{prefix}{ast['stroked_bar_rects_count']} closed rectangle(s) painted with fill+stroke (B/b); bar charts should use 0pt stroke (edgecolor='none').")
    if ast.get("small_square_bar_rects_count", 0) > 0:
        # T26 guard: a small square that is NOT part of a scatter-marker family is
        # a genuine small stroked bar.  It is already counted in
        # `stroked_bar_rects_count`; this warning names it explicitly so the
        # "zero hidden small bars" constraint stays enforceable and the marker
        # exemption can never hide one.
        add_warn(5, f"{prefix}{ast['small_square_bar_rects_count']} small square stroked rect(s) (<= 8.0pt, near-square) that are NOT a scatter-marker family (singleton or baseline-aligned row) are counted as bars; a marker exemption never applies to them.")
    if ast.get("degenerate_fill_stroke_lines", 0) > 0:
        add_warn(5, f"{prefix}{ast['degenerate_fill_stroke_lines']} collinear zero-area fill+stroke (B/b) tick path(s) detected (triggers hidden zero-area bars in Illustrator; run `sanitize`).")
    if ast.get("degenerate_zero_area_fills", 0) > 0:
        add_warn(5, f"{prefix}{ast['degenerate_zero_area_fills']} degenerate zero-area fill-only (f/F) path(s) detected (hidden bars beneath ticks; run `sanitize`).")

    tot_vec = ast["total_paint_ops"]
    if tot_vec > int(gcfg["scatter_vector_strong_warn"]):
        add_warn(7, f"{prefix}Very dense vector graphics ({tot_vec:,} paint ops); strongly recommend rasterized=True dots layer (>=300 dpi lossless).")
    elif tot_vec > int(gcfg["scatter_vector_warn"]):
        add_warn(7, f"{prefix}High vector density ({tot_vec:,} paint ops); consider rasterized=True for point clouds.")
    if ast["suspected_outlined_glyph_paths"] >= int(gcfg["suspected_outlined_text_min_glyph_paths"]):
        add_warn(3, f"{prefix}Detected {ast['suspected_outlined_glyph_paths']} small multi-segment glyph-like paths (possible outlined text).")

    # 5. Raster images: lossless & >= 300 dpi effective placement DPI
    min_dpi = float(rcfg["min_effective_dpi"])
    bad_codecs = set(rcfg["forbid_lossy_codecs"])
    for img in ast["image_placements"]:
        if any(bc in img["filter"] for bc in bad_codecs):
            add_err(7, f"{prefix}Lossy JPEG/JPX compression on scientific image {img['name']} ({img['filter']}).")
        eff_min = min(img["eff_dpi_x"], img["eff_dpi_y"])
        if eff_min < min_dpi:
            add_err(7, f"{prefix}Raster image {img['name']} effective resolution {eff_min} dpi < {min_dpi} dpi ({img['width_px']}x{img['height_px']}px).")

    # 6. Oversized empty/backdrop & clip release checks
    if ast["oversized_forms"]:
        add_warn(8, f"{prefix}{len(ast['oversized_forms'])} oversized Form XObject /BBox (>80% page area) found: {[f['name'] for f in ast['oversized_forms'][:4]]}.")
    if ast["empty_n_paths"] > 0:
        add_warn(5, f"{prefix}{ast['empty_n_paths']} empty no-fill/no-stroke paths (`n` without `W`) detected.")
    min_cov = float(wcfg.get("auto_strip_min_coverage_ratio", 0.90))
    for wr in ast["white_rects"]:
        if wr["bottommost"] and (wr["area_ratio_page"] >= min_cov or wr.get("area_ratio_art", 0.0) >= min_cov):
            add_warn(8, f"{prefix}Full-canvas bottom pure-white backdrop rectangle still present: {wr['bbox']}.")

    cr = pg_rep["clip_release"]
    if cr["leaked_forbidden_tokens"]:
        add_err(8, f"{prefix}Forbidden text leaked behind clipping masks: {cr['leaked_forbidden_tokens']}.")
    if cr["hidden_chars_revealed"] > 0:
        add_err(8, f"{prefix}Clip release revealed {cr['hidden_chars_revealed']} hidden text characters behind clip masks/Form BBoxes.")
    if cr["outer_clip_release_max_diff"] > int(ccfg["outer_clip_release_max_diff"]):
        add_err(8, f"{prefix}Outer placement clip release changed rendered pixels (max_diff={cr['outer_clip_release_max_diff']}).")
    if cr["outside_mediabox_changed_px"] > 0:
        add_err(8, f"{prefix}Clip release exposed {cr['outside_mediabox_changed_px']} pixels outside MediaBox boundaries.")
    exp_lvl = str(ccfg.get("internal_axes_expand_level", "warning")).lower()
    if cr["inside_mediabox_changed_px"] > 0 and not allow_legacy_clips and exp_lvl in ("error", "warning"):
        msg = f"{prefix}Internal axes clip release shifted {cr['inside_mediabox_changed_px']} pixels inside MediaBox."
        (add_err if exp_lvl == "error" else add_warn)(8, msg)
    if cr["ast_paint_ops_before_after"][0] != cr["ast_paint_ops_before_after"][1]:
        add_warn(8, f"{prefix}AST paint ops changed during clip-release check: {cr['ast_paint_ops_before_after']}.")
    op_p = cr.get("ast_outer_paint_ops_before_after")
    if op_p and op_p[0] != op_p[1]:
        add_err(8, f"{prefix}Outer clip-release AST paint ops mismatch before vs after: {op_p}.")
    op_t = cr.get("ast_outer_text_ops_before_after")
    if op_t and op_t[0] != op_t[1]:
        add_err(8, f"{prefix}Outer clip-release AST text ops mismatch before vs after: {op_t}.")

    return errors, warnings


def _collect_inherited_font_names(
    fm_obj: pikepdf.Stream,
    seen_fm: Optional[Set[Tuple[int, int]]] = None,
) -> Set[str]:
    """Return font resource names referenced by Form (or descendants) not defined locally."""
    seen = set(seen_fm or ())
    fog = fm_obj.objgen
    if fog != (0, 0):
        if fog in seen:
            return set()
        seen.add(fog)
    own_fdict = _res_subdict(fm_obj, "/Font")
    own_fonts = {str(k) for k in own_fdict.keys()} if own_fdict else set()
    own_xos = _res_subdict(fm_obj, "/XObject") or pikepdf.Dictionary()
    inherited: Set[str] = set()
    try:
        f_insts = pikepdf.parse_content_stream(fm_obj)
    except Exception:
        return set()
    for fit in f_insts:
        if isinstance(fit, pikepdf.ContentStreamInlineImage):
            continue
        fop = str(fit.operator)
        fargs = fit.operands
        if fop == "Tf" and len(fargs) >= 1:
            fnm = str(fargs[0])
            if fnm not in own_fonts:
                inherited.add(fnm)
        elif fop == "Do" and len(fargs) >= 1:
            sub_xo = own_xos.get(fargs[0])
            if isinstance(sub_xo, pikepdf.Stream) and str(sub_xo.get("/Subtype", "")) == "/Form":
                inherited.update(_collect_inherited_font_names(sub_xo, seen) - own_fonts)
    return inherited


def _strip_preserved_ops_for_audit(
    pdf: pikepdf.Pdf,
    owner: pikepdf.Object,
    p_names: Set[str],
    p_rects: Sequence[Tuple[float, float, float, float]],
    base_ctm: Tuple[float, float, float, float, float, float],
    clone_cache: Dict[Tuple[Any, ...], Optional[pikepdf.Stream]],
) -> Tuple[bytes, bool]:
    """Strip preserved Form Do calls and ops inside preserved regions for ephemeral verification."""
    insts = pikepdf.parse_content_stream(owner)
    xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
    xos_out: Optional[pikepdf.Dictionary] = None
    audit_counter = 1
    fdict = _res_subdict(owner, "/Font")
    fmetas = {str(fn): _parse_font_style_info(fo, ()) for fn, fo in fdict.items() if isinstance(fo, pikepdf.Dictionary)} if fdict else {}

    def _mk_frame(ctm: Tuple[float, float, float, float, float, float]) -> Dict[str, Any]:
        return {
            "ctm": ctm, "out": [], "has_draw": False,
            "fill_cs": None, "fill_col": None, "stroke_cs": None, "stroke_col": None, "w_op": None,
            "em_fill_cs": None, "em_fill_col": None, "em_stroke_cs": None, "em_stroke_col": None, "em_w_op": None,
            "tf_op": None, "tf_fn": None, "tf_fs": 10.0, "th": 1.0,
        }

    def _flush_state(top: Dict[str, Any], roles: Tuple[str, ...] = ("fill", "stroke", "w")) -> None:
        slots: List[Tuple[str, str]] = []
        if "fill" in roles:
            slots.extend([("fill_cs", "em_fill_cs"), ("fill_col", "em_fill_col")])
        if "stroke" in roles:
            slots.extend([("stroke_cs", "em_stroke_cs"), ("stroke_col", "em_stroke_col")])
        if "w" in roles:
            slots.append(("w_op", "em_w_op"))
        for slot, em in slots:
            op_it = top[slot]
            if op_it is not None and op_it is not top[em]:
                top["out"].append(op_it)
                top[em] = op_it

    stack: List[Dict[str, Any]] = [_mk_frame(base_ctm)]
    pending_segs: List[Tuple[str, List[float]]] = []
    pending_insts: List[Any] = []
    pending_clip: Optional[str] = None
    in_bt = False
    bt_block: List[Any] = []
    bt_pending_tf: Optional[Any] = None
    bt_emitted_tf: Optional[Any] = None
    bt_has_show = False
    bt_tm: Tuple[float, float, float, float, float, float] = _MAT_ID
    bt_tlm: Tuple[float, float, float, float, float, float] = _MAT_ID
    bt_tl = 0.0

    for item in insts:
        top = stack[-1]
        if isinstance(item, pikepdf.ContentStreamInlineImage):
            cbox = _bbox_pts([_apply_mat(top["ctm"], u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
            if not (p_rects and _rect_preserved(cbox, p_rects, min_overlap_ratio=0.5)):
                _flush_state(top)
                top["out"].append(item)
                top["has_draw"] = True
            continue

        op = str(item.operator)
        args = item.operands
        if op == "BT":
            in_bt = True
            bt_block = [item]
            bt_pending_tf = top["tf_op"]
            bt_emitted_tf = None
            bt_has_show = False
            bt_tm = bt_tlm = _MAT_ID
            continue
        if in_bt:
            if op == "Tf" and len(args) >= 2:
                bt_pending_tf = item
                top["tf_op"] = item
                top["tf_fn"] = str(args[0])
                top["tf_fs"] = float(args[1])
            elif op == "Tz" and args:
                top["th"] = float(args[0]) / 100.0
                bt_block.append(item)
            elif op == "Tm" and len(args) == 6:
                bt_tm = bt_tlm = tuple(float(v) for v in args)  # type: ignore[assignment]
                bt_block.append(item)
            elif op in ("Td", "TD") and len(args) == 2:
                if op == "TD":
                    bt_tl = -float(args[1])
                bt_tlm = bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, float(args[0]), float(args[1])), bt_tlm)
                bt_block.append(item)
            elif op == "T*":
                bt_tlm = bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -bt_tl), bt_tlm)
                bt_block.append(item)
            elif op == "TL" and len(args) >= 1:
                bt_tl = float(args[0])
                bt_block.append(item)
            elif op in _TEXT_SHOW_OPS:
                if op in ("'", '"'):
                    bt_tlm = bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -bt_tl), bt_tlm)
                pt = _apply_mat(_mat_mul(bt_tm, top["ctm"]), 0.0, 0.0)
                if not (p_rects and any(_point_in_rect(pt, r, tol=0.5) for r in p_rects)):
                    if bt_pending_tf is not None and bt_pending_tf is not bt_emitted_tf:
                        bt_block.append(bt_pending_tf)
                        bt_emitted_tf = bt_pending_tf
                    bt_block.append(item)
                    bt_has_show = True
                adv_pt = _compute_show_op_adv_em(op, args, fmetas.get(top["tf_fn"] or "")) * abs(float(top["tf_fs"])) * float(top["th"])
                if abs(adv_pt) > 1e-6:
                    bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, adv_pt, 0.0), bt_tm)
            elif op == "ET":
                bt_block.append(item)
                if bt_has_show:
                    _flush_state(top)
                    top["out"].extend(bt_block)
                    top["has_draw"] = True
                in_bt = False
                bt_block = []
            else:
                bt_block.append(item)
            continue

        if op == "q":
            nxt = dict(top)
            nxt["out"] = []
            nxt["has_draw"] = False
            stack.append(nxt)
            continue
        if op == "Q":
            pending_segs.clear()
            pending_insts.clear()
            pending_clip = None
            if len(stack) > 1:
                done = stack.pop()
                if done["has_draw"]:
                    parent = stack[-1]
                    parent["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("q")))
                    parent["out"].extend(done["out"])
                    parent["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("Q")))
                    parent["has_draw"] = True
            continue
        if op == "cm" and len(args) == 6:
            top["out"].append(item)
            top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
            continue
        if op == "w" and args:
            top["w_op"] = item
            continue
        if op == "Tf" and len(args) >= 2:
            top["tf_op"] = item
            top["tf_fn"] = str(args[0])
            top["tf_fs"] = float(args[1])
            continue
        if op == "Tz" and args:
            top["th"] = float(args[0]) / 100.0
            top["out"].append(item)
            continue
        if op in ("cs", "CS"):
            slot = "fill_cs" if op == "cs" else "stroke_cs"
            cslot = "fill_col" if op == "cs" else "stroke_col"
            top[slot] = item
            top[cslot] = None
            continue
        if op in ("g", "G", "rg", "RG", "k", "K", "sc", "SC", "scn", "SCN"):
            is_fill = op in ("g", "rg", "k", "sc", "scn")
            if op in ("g", "G", "rg", "RG", "k", "K"):
                top["fill_cs" if is_fill else "stroke_cs"] = None
            top["fill_col" if is_fill else "stroke_col"] = item
            continue
        if op in _PATH_BUILD_OPS:
            pending_segs.append((op, [float(v) for v in args]))
            pending_insts.append(item)
            continue
        if op in ("W", "W*"):
            pending_clip = op
            continue
        if op == "n" or op in _PAINT_ALL_OPS:
            pbox = _path_cmds_bbox(pending_segs, top["ctm"]) if pending_segs else None
            skip_paint = False
            if op in _PAINT_ALL_OPS and p_rects and pbox is not None:
                center = ((pbox[0] + pbox[2]) * 0.5, (pbox[1] + pbox[3]) * 0.5)
                skip_paint = _rect_preserved(pbox, p_rects, min_overlap_ratio=0.5) or any(
                    _point_in_rect(center, r, tol=0.5) for r in p_rects
                )
            if skip_paint:
                if pending_clip:
                    top["out"].extend(pending_insts)
                    top["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator(pending_clip)))
                    top["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("n")))
                    top["has_draw"] = True
            else:
                if op in _PAINT_ALL_OPS:
                    roles_hit: List[str] = []
                    if op in _PAINT_FILL_OPS or op in ("B", "B*", "b", "b*"):
                        roles_hit.append("fill")
                    if op in _PAINT_STROKE_OPS:
                        roles_hit.extend(["stroke", "w"])
                    _flush_state(top, tuple(roles_hit))
                top["out"].extend(pending_insts)
                if pending_clip:
                    top["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator(pending_clip)))
                top["out"].append(item)
                if op in _PAINT_ALL_OPS or pending_clip:
                    top["has_draw"] = True
            pending_segs.clear()
            pending_insts.clear()
            pending_clip = None
            continue
        if op == "Do" and len(args) >= 1:
            nm = str(args[0])
            xo = xos.get(args[0])
            if isinstance(xo, pikepdf.Stream):
                stype = str(xo.get("/Subtype", ""))
                if stype == "/Form":
                    if nm in p_names:
                        continue
                    fm = _get_matrix(xo, "/Matrix")
                    fb = _get_box(xo, "/BBox")
                    fctm = _mat_mul(fm, top["ctm"])
                    fbb = _bbox_pts([
                        _apply_mat(fctm, cx, cy)
                        for cx, cy in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))
                    ])
                    if p_rects and fbb is not None and _rect_preserved(fbb, p_rects, min_overlap_ratio=0.5):
                        continue
                    touches_reg = bool(p_rects and fbb is not None and any(_rects_touch(fbb, r, tol=0.5) for r in p_rects))
                    if p_names or touches_reg:
                        preg_sig = tuple(tuple(round(c, 2) for c in r) for r in p_rects) if touches_reg else ()
                        ckey = (xo.objgen, tuple(round(v, 3) for v in fctm), preg_sig)
                        if ckey in clone_cache:
                            cform = clone_cache[ckey]
                            cdraw = cform is not None
                        else:
                            cform = _clone_stream_in_pdf(pdf, xo)
                            sub_b, cdraw = _strip_preserved_ops_for_audit(
                                pdf, cform, p_names, p_rects if touches_reg else (), fctm, clone_cache
                            )
                            if cdraw:
                                cform.write(sub_b)
                                clone_cache[ckey] = cform
                            else:
                                clone_cache[ckey] = None
                        if not cdraw:
                            continue
                        _flush_state(top)
                        if xos_out is None:
                            xos_out = _unshared_xobject_dict(owner)
                        audit_nm, audit_counter = _next_unique_name(xos_out, "AuditFm", audit_counter)
                        xos_out[audit_nm] = cform
                        top["out"].append(pikepdf.ContentStreamInstruction([audit_nm], pikepdf.Operator("Do")))
                        top["has_draw"] = True
                        continue
                elif stype == "/Image" and p_rects:
                    ibb = _bbox_pts([_apply_mat(top["ctm"], u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                    if ibb and _rect_preserved(ibb, p_rects, min_overlap_ratio=0.5):
                        continue
            _flush_state(top)
            top["out"].append(item)
            top["has_draw"] = True
            continue
        top["out"].append(item)

    used_fonts = {
        str(it.operands[0])
        for it in stack[0]["out"]
        if not isinstance(it, pikepdf.ContentStreamInlineImage) and str(it.operator) == "Tf" and it.operands
    }
    xos_cur = xos_out if xos_out is not None else xos
    for it in stack[0]["out"]:
        if not isinstance(it, pikepdf.ContentStreamInlineImage) and str(it.operator) == "Do" and it.operands:
            k_xo = xos_cur.get(it.operands[0])
            if isinstance(k_xo, pikepdf.Stream) and str(k_xo.get("/Subtype", "")) == "/Form":
                used_fonts.update(_collect_inherited_font_names(k_xo))
    if fdict:
        new_fdict = _clone_owner_font_dict_unshared(owner)
        if new_fdict is not None:
            for fk in list(new_fdict.keys()):
                if str(fk) not in used_fonts:
                    del new_fdict[fk]
    return pikepdf.unparse_content_stream(stack[0]["out"]), stack[0]["has_draw"]


def _build_ephemeral_preserved_audit_pdf(
    pdf_path: str,
    preserve_xobjects: Optional[Sequence[str]],
    preserve_regions_td: Optional[Sequence[Sequence[float]]],
) -> Tuple[str, List[Dict[str, Any]]]:
    """Create temporary audit PDF excluding preserved Form XObjects and regions."""
    p_names = _normalize_xobject_names(preserve_xobjects)
    p_regs = [list(r) for r in (preserve_regions_td or ())]
    fd, tmp_audit = tempfile.mkstemp(prefix=".audit_pres.", suffix=".pdf")
    os.close(fd)
    waived_scopes: List[Dict[str, Any]] = []
    if p_names:
        waived_scopes.append({
            "scope": "preserve_xobject",
            "targets": sorted(p_names),
            "detail": f"Excluded preserved Form XObject(s): {sorted(p_names)}",
        })
    if p_regs:
        waived_scopes.append({
            "scope": "preserve_region",
            "regions_topdown_pt": p_regs,
            "detail": f"Excluded {len(p_regs)} preserved region(s) (top-down pt): {p_regs}",
        })
    with pikepdf.open(pdf_path) as pdf:
        clone_cache: Dict[Tuple[Any, ...], Optional[pikepdf.Stream]] = {}
        for page in pdf.pages:
            p_rects = [_topdown_to_pdf_rect(page.obj, r) for r in p_regs]
            new_b, _ = _strip_preserved_ops_for_audit(pdf, page.obj, p_names, p_rects, _MAT_ID, clone_cache)
            page.obj["/Contents"] = pdf.make_stream(new_b)
        try:
            pdf.remove_unreferenced_resources()
        except Exception:
            pass
        atomic_save_pdf(pdf, tmp_audit)
    return tmp_audit, waived_scopes


def _build_verify_checklist(
    rep: Dict[str, Any],
    domain_buckets: Dict[int, Dict[str, List[str]]],
    summary: Dict[str, Any],
    *,
    active_domains: Sequence[Tuple[int, str]] = _CHECKLIST_DOMAINS,
) -> List[Dict[str, Any]]:
    """Build 8- or 9-domain Preflight Checklist aligned 1:1 with domain error/warning buckets."""
    t0 = rep["typography_and_layout"]
    pt_to_mm = 25.4 / 72.0
    w_mm = round(float(t0["page_size_pt"][0]) * pt_to_mm, 1)
    h_mm = round(float(t0["page_size_pt"][1]) * pt_to_mm, 1)
    paired = rep.get("paired_png")
    paired_str = f"SSIM={paired['ssim']}" if paired else "no paired PNG"

    cops = summary["color_ops"]
    tj_cnt = sum(int(p["ast"].get("tj_micro_kern_count", 0)) for p in rep["pages"])
    td_cnt = sum(int(p["ast"].get("td_char_stepping_count", 0)) for p in rep["pages"])
    xbt_cnt = int(summary.get("cross_bt_char_run_count", 0))
    t0a_cnt = int(summary.get("type0_ascii_word_runs", 0))
    sw_cnt = sum(int(p["ast"].get("type0_midline_switch_count", 0)) for p in rep["pages"])

    d9_mode = summary.get("layout_mode", "off")
    d9_rows = summary.get("layout_row_count", 0)
    d9_fill = summary.get("layout_min_row_fill")
    d9_fr = summary.get("layout_font_ratio")
    d9_src = summary.get("layout_basis") or ("manifest" if summary.get("layout_manifest_used") else "geom-fallback")
    d9_fill_s = f"{d9_fill:.3f}" if d9_fill is not None else "n/a"
    d9_fr_s = f"{d9_fr:.2f}x" if d9_fr is not None else "n/a"

    details = {
        1: f"{w_mm}x{h_mm}mm ({summary['page_count']}p), {paired_str}",
        2: f"{len(rep['fonts'])} font(s) audited",
        3: f"TJ arrays={summary.get('tj_array_count',0)}, fragmented={tj_cnt}, Td={td_cnt}, cross-BT={xbt_cnt}, Type0-ASCII={t0a_cnt}, Type0-switch={sw_cnt}",
        4: f"min={summary['min_font_pt']}pt ({'strict' if summary['strict_fixed_style'] else 'advisory'})",
        5: f"lw=[{summary['min_stroked_width_pt']}, {summary['max_stroked_width_pt']}]pt, ticks={summary['degenerate_tick_artifacts']}",
        6: f"RGB={cops.get('RGB', 0)}, Gray={cops.get('Gray', 0)}, CMYK={cops.get('CMYK', 0)}",
        7: f"paint_ops={summary['paint_ops']:,}, images={summary['images']}",
        8: f"outer_diff={summary['clip_release']['outer_clip_release_max_diff']}, out_px={summary['clip_release']['outside_mediabox_changed_px']}",
        9: f"mode={d9_mode} ({d9_src}), rows={d9_rows}, min_fill={d9_fill_s}, font_ratio={d9_fr_s}",
    }

    checklist: List[Dict[str, Any]] = []
    for dom_id, dom_name in active_domains:
        b = domain_buckets[dom_id]
        n_err = len(b["errors"])
        n_warn = len(b["warnings"])
        status = "FAIL" if n_err > 0 else ("WARN" if n_warn > 0 else "PASS")
        checklist.append({
            "id": dom_id,
            "domain": dom_name,
            "status": status,
            "error_count": n_err,
            "warning_count": n_warn,
            "detail": details[dom_id],
        })
    return checklist


def run_verify(
    pdf_path: str,
    cfg: Dict[str, Any],
    png_path: Optional[str] = None,
    allow_legacy_clips: bool = False,
    strict_fixed_style: Optional[bool] = None,
    strict_fixed_sizes: Optional[bool] = None,
    single_panel: bool = False,
    include_checklist: bool = True,
    from_gate: bool = False,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
    waive_min_font: Optional[str] = None,
    layout_mode: Optional[str] = None,
    layout_manifest: Optional[Any] = None,
    waive_anisotropy: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    eff_manifest, manifest_src = _resolve_layout_manifest([pdf_path], layout_manifest, single_panel=single_panel)
    domain9_active = (not single_panel) and (layout_mode is not None or eff_manifest is not None)
    active_domains: List[Tuple[int, str]] = list(_CHECKLIST_DOMAINS) + ([_LAYOUT_DOMAIN] if domain9_active else [])

    has_preserve = bool(preserve_xobjects or preserve_regions_td)
    tmp_audit: Optional[str] = None
    waived_entries: List[Dict[str, Any]] = []
    real_size_bytes = os.path.getsize(pdf_path)
    if png_path is not None and not os.path.isfile(png_path):
        raise FileNotFoundError(f"Required paired PNG does not exist: {png_path}")
    paired_real = compare_paired_png(pdf_path, png_path) if (has_preserve and png_path and os.path.exists(png_path)) else None

    try:
        inspect_target = pdf_path
        if has_preserve:
            tmp_audit, scope_waivers = _build_ephemeral_preserved_audit_pdf(
                pdf_path, preserve_xobjects, preserve_regions_td
            )
            inspect_target = tmp_audit
            waived_entries.extend(scope_waivers)
        rep = run_inspect(inspect_target, cfg, png_path=None if has_preserve else png_path, single_panel=single_panel)
    finally:
        if tmp_audit and os.path.exists(tmp_audit):
            try:
                os.remove(tmp_audit)
            except OSError:
                pass

    rep["file"] = os.path.abspath(pdf_path)
    rep["size_bytes"] = real_size_bytes
    if has_preserve and paired_real is not None:
        rep["paired_png"] = paired_real

    errors: List[str] = []
    warnings: List[str] = []
    domain_buckets: Dict[int, Dict[str, List[str]]] = {
        dom_id: {"errors": [], "warnings": []} for dom_id, _ in active_domains
    }
    for sw in waived_entries:
        wmsg = f"[WAIVED] {sw['detail']}."
        warnings.append(wmsg)
        domain_buckets[8]["warnings"].append(wmsg)

    gcfg = cfg["geometry_and_color"]
    lcfg = cfg["layout_and_drift"]
    tcfg = cfg["typography"]
    cfg_strict = bool(tcfg.get("strict_fixed_style", False)) or bool(tcfg.get("strict_fixed_sizes", False))
    if strict_fixed_style is not None:
        is_strict = bool(strict_fixed_style)
    elif strict_fixed_sizes is not None:
        is_strict = bool(strict_fixed_sizes)
    else:
        is_strict = cfg_strict

    # 1. File size & multi-page notice
    page_count = rep["metadata"]["page_count"]
    if page_count != 1:
        msg = f"Document has {page_count} pages; all {page_count} pages audited (paired PNG checked against page 1 if provided)."
        warnings.append(msg)
        domain_buckets[1]["warnings"].append(msg)
    if rep["size_bytes"] > int(gcfg["max_file_bytes"]):
        msg = f"File size {rep['size_bytes']:,}B exceeds advisory limit {int(gcfg['max_file_bytes']):,}B."
        warnings.append(msg)
        domain_buckets[1]["warnings"].append(msg)

    d9_info: Optional[Dict[str, Any]] = None
    for idx, pg_rep in enumerate(rep["pages"]):
        prefix = f"[Page {idx + 1}] " if page_count > 1 else ""
        pg_err, pg_warn = _verify_page_entry(
            pg_rep,
            cfg,
            allow_legacy_clips=allow_legacy_clips,
            is_strict=is_strict,
            from_gate=from_gate,
            single_panel=single_panel,
            waive_min_font=waive_min_font,
            waived_out=waived_entries,
            prefix=prefix,
            domain_buckets=domain_buckets,
        )
        errors.extend(pg_err)
        warnings.extend(pg_warn)

        if domain9_active and (idx == 0 or eff_manifest is None):
            d9_res = _verify_domain9_page(
                pdf_path,
                cfg,
                layout_mode=layout_mode,
                manifest=eff_manifest,
                page_idx=idx,
                prefix=prefix,
            )
            if (not from_gate and idx == 0 and eff_manifest and eff_manifest.get("pdf_sha256")
                    and eff_manifest["pdf_sha256"] != _sha256_file(pdf_path)):
                d9_res["warnings"].append("Layout fingerprint differs from the PDF. Check for a stale manifest or edited artwork.")
            if d9_info is None:
                d9_info = d9_res
            for de in d9_res["errors"]:
                errors.append(de)
                domain_buckets[9]["errors"].append(de)
            for dw in d9_res["warnings"]:
                warnings.append(dw)
                domain_buckets[9]["warnings"].append(dw)

    # 6b. Reflow anisotropy passthrough (Q3): a re-cast panel's decoupled
    # affine is policed here, so a stretched panel can no longer reach the
    # plate silently.
    aniso_warnings: List[str] = []
    aniso_errors: List[str] = []
    aniso_notes: List[str] = []
    aniso_payload: Dict[str, Any] = {
        "notes": [],
        "warnings": [],
        "errors": [],
        "waived": [],
        "entries": [],
        "ceiling": _max_reflow_anisotropy(cfg),
        "audited": False,
    }
    aniso_parse_error: Optional[str] = None
    try:
        aniso_waivers = _parse_anisotropy_waivers(waive_anisotropy)
    except ValueError as exc:
        aniso_parse_error = str(exc)
        aniso_waivers = {}
    # A malformed `--waive-anisotropy` must NEVER be able to switch the audit
    # OFF.  The parse error is recorded as an error AND the audit still runs
    # with only the waivers that parsed cleanly (none at all when the parse
    # failed), so a plate that should be BLOCKED can no longer pass with
    # `audited: false`.  A plate COMMITTED with a waiver must re-verify cleanly
    # on its own: the waiver is part of the committed manifest, so it is READ
    # BACK here instead of being a write-only record.  An explicit CLI waiver
    # wins over the recorded one.
    aniso_waivers = {
        **_manifest_anisotropy_waivers(eff_manifest),
        **aniso_waivers,
    }
    aniso_payload = _audit_reflow_anisotropy(eff_manifest, cfg, aniso_waivers)
    aniso_warnings = list(aniso_payload["warnings"])
    aniso_errors = list(aniso_payload["errors"])
    aniso_notes = list(aniso_payload["notes"])
    if aniso_parse_error is not None:
        # The audit therefore ran UNWAIVED.  Say so, otherwise the audit's own
        # hint tells the operator to pass a waiver they already passed.  The
        # nested payload must not hide the parse failure either.
        aniso_errors.append(
            f"[ANISOTROPY-WAIVER] {aniso_parse_error} No CLI waiver was applied, "
            f"so the anisotropy audit ran without any of them."
        )
        aniso_payload["errors"] = list(aniso_errors)
    for w in aniso_warnings:
        warnings.append(w)
        if 9 in domain_buckets:
            domain_buckets[9]["warnings"].append(w)
    for e in aniso_errors:
        errors.append(e)
        if 9 in domain_buckets:
            domain_buckets[9]["errors"].append(e)
    for wv in aniso_payload["waived"]:
        waived_entries.append(wv)

    # 7. Paired PNG drift check (Warning only, page 1)
    paired = rep["paired_png"]
    if paired is not None:
        ssim_thr = float(lcfg.get("paired_png_ssim_warn_threshold", 0.75))
        hard_thr = float(lcfg.get("paired_png_ssim_hard_warn_threshold", 0.35))
        mtime_thr = float(lcfg.get("paired_png_mtime_warn_sec", 60.0))
        if (paired["ssim"] < hard_thr) or (paired["ssim"] < ssim_thr and paired["mtime_diff_sec"] > mtime_thr):
            msg = f"Paired PNG drift warning: SSIM={paired['ssim']} (thr {ssim_thr}, hard {hard_thr}), mtime_diff={paired['mtime_diff_sec']}s."
            warnings.append(msg)
            domain_buckets[1]["warnings"].append(msg)

    pages_rep = rep["pages"]
    agg_cr = {
        "outer_clip_release_max_diff": max((int(p["clip_release"]["outer_clip_release_max_diff"]) for p in pages_rep), default=0),
        "outside_mediabox_changed_px": sum(int(p["clip_release"]["outside_mediabox_changed_px"]) for p in pages_rep),
        "inside_mediabox_changed_px": sum(int(p["clip_release"]["inside_mediabox_changed_px"]) for p in pages_rep),
        "hidden_chars_revealed": sum(int(p["clip_release"]["hidden_chars_revealed"]) for p in pages_rep),
        "leaked_forbidden_tokens": list(
            dict.fromkeys(tok for p in pages_rep for tok in p["clip_release"]["leaked_forbidden_tokens"])
        ),
        "ast_paint_ops_before_after": [
            sum(int(p["clip_release"]["ast_paint_ops_before_after"][0]) for p in pages_rep),
            sum(int(p["clip_release"]["ast_paint_ops_before_after"][1]) for p in pages_rep),
        ],
        "ast_text_ops_before_after": [
            sum(int(p["clip_release"]["ast_text_ops_before_after"][0]) for p in pages_rep),
            sum(int(p["clip_release"]["ast_text_ops_before_after"][1]) for p in pages_rep),
        ],
        "ast_outer_paint_ops_before_after": [
            sum(int(p["clip_release"]["ast_outer_paint_ops_before_after"][0]) for p in pages_rep),
            sum(int(p["clip_release"]["ast_outer_paint_ops_before_after"][1]) for p in pages_rep),
        ],
        "ast_outer_text_ops_before_after": [
            sum(int(p["clip_release"]["ast_outer_text_ops_before_after"][0]) for p in pages_rep),
            sum(int(p["clip_release"]["ast_outer_text_ops_before_after"][1]) for p in pages_rep),
        ],
    }
    total_paint = sum(p["ast"]["total_paint_ops"] for p in pages_rep)
    total_text = sum(p["ast"]["text_show_ops"] for p in pages_rep)
    agg_colors = {"Gray": 0, "RGB": 0, "CMYK": 0, "Pattern": 0, "Other": 0}
    for pg in pages_rep:
        for ck, cv in pg["ast"]["color_op_counts"].items():
            agg_colors[ck] = agg_colors.get(ck, 0) + int(cv)
    summary = {
        "page_count": page_count,
        "size_bytes": rep["size_bytes"],
        "min_font_pt": min((p["typography_and_layout"]["min_font_pt"] for p in pages_rep if p["typography_and_layout"]["min_font_pt"] is not None), default=None),
        "min_stroked_width_pt": min((p["ast"]["min_stroked_width_pt"] for p in pages_rep if p["ast"]["min_stroked_width_pt"] is not None), default=None),
        "max_stroked_width_pt": max((p["ast"].get("max_stroked_width_pt") for p in pages_rep if p["ast"].get("max_stroked_width_pt") is not None), default=None),
        "stroked_bar_rects_count": sum(int(p["ast"].get("stroked_bar_rects_count", 0)) for p in pages_rep),
        "small_square_marker_rects_count": sum(int(p["ast"].get("small_square_marker_rects_count", 0)) for p in pages_rep),
        "small_square_bar_rects_count": sum(int(p["ast"].get("small_square_bar_rects_count", 0)) for p in pages_rep),
        "degenerate_tick_artifacts": sum(int(p["ast"].get("degenerate_fill_stroke_lines", 0)) + int(p["ast"].get("degenerate_zero_area_fills", 0)) for p in pages_rep),
        "tj_array_count": sum(int(p["ast"].get("tj_array_count", 0)) for p in pages_rep),
        "tj_micro_kern_count": sum(int(p["ast"].get("tj_micro_kern_count", 0)) for p in pages_rep),
        "td_char_stepping_count": sum(int(p["ast"].get("td_char_stepping_count", 0)) for p in pages_rep),
        "cross_bt_char_run_count": sum(int(p["typography_and_layout"].get("cross_bt_char_run_count", 0)) for p in pages_rep),
        "type0_ascii_word_runs": sum(int(p["ast"].get("type0_ascii_word_runs", 0)) for p in pages_rep),
        "type0_midline_switch_count": sum(int(p["ast"].get("type0_midline_switch_count", 0)) for p in pages_rep),
        "mn_in_multichar_runs": sum(int(p["ast"].get("mn_in_multichar_runs", 0)) for p in pages_rep),
        "paint_ops": total_paint,
        "text_ops": total_text,
        "color_ops": agg_colors,
        "images": sum(len(p["ast"]["image_placements"]) for p in pages_rep),
        "clip_release": agg_cr,
        "strict_fixed_style": is_strict,
        "strict_fixed_sizes": is_strict,
        "from_gate": bool(from_gate),
        "single_panel": bool(single_panel),
        "waived_count": len(waived_entries),
        "domain9_active": domain9_active,
        "layout_mode": d9_info["layout_mode"] if d9_info else layout_mode,
        "layout_row_count": d9_info["row_count"] if d9_info else 0,
        "layout_min_row_fill": d9_info["min_row_fill_ratio"] if d9_info else None,
        "layout_font_ratio": d9_info["font_ratio"] if d9_info else None,
        "layout_basis": d9_info.get("layout_basis") if d9_info else None,
        "layout_manifest_used": bool(eff_manifest is not None),
        "layout_manifest_file": manifest_src,
    }
    out_res: Dict[str, Any] = {
        "file": rep["file"],
        "status": "PASS" if not errors else "FAIL",
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "notes": aniso_notes,
        "reflow_anisotropy": aniso_payload,
        "waived": waived_entries,
        "paired_png": rep.get("paired_png"),
        "summary": summary,
    }
    if include_checklist:
        out_res["checklist"] = _build_verify_checklist(rep, domain_buckets, summary, active_domains=active_domains)
    return out_res


class BackupRefusalError(RuntimeError):
    """An existing backup could not be hashed, so the overwrite is refused.

    Raised from `run_gate`; `main` catches it to write a BLOCKED report so a
    refused run never leaves the previous run's `gate_decision: COMMITTED` on
    disk for a consumer to read.
    """


def _backup_existing_target(
    out_abs: str, out_dir: str, stem_full: str
) -> Tuple[Optional[str], Optional[str]]:
    """Snapshot the target that is about to be overwritten.

    Returns `(bak_path, orig_backup_path)`: the snapshot written THIS run
    (or the `.orig` when the current target already matched it) and the
    untouched first-overwrite `.orig`.  The `.orig` is NEVER refreshed or
    overwritten; a later overwrite whose current target differs by sha256
    writes a timestamped snapshot instead, so the payload never claims a
    stale backup.  Fail closed if either file cannot be hashed.
    """
    if not os.path.exists(out_abs):
        return None, None
    if os.path.normcase(os.path.basename(out_dir)) == "_backup":
        return None, None
    bak_dir = os.path.join(out_dir, "_backup")
    base_stem, base_ext = os.path.splitext(stem_full)
    cand_bak = os.path.join(bak_dir, f"{base_stem}.orig{base_ext}")
    if _is_same_path(cand_bak, out_abs):
        return None, None
    orig_backup_path = cand_bak
    if not os.path.exists(cand_bak):
        # First overwrite: keep the untouched original as
        # `_backup/<stem>.orig<ext>`.
        _atomic_copy_file(out_abs, cand_bak)
        return cand_bak, orig_backup_path
    try:
        cur_sha = _sha256_file(out_abs)
        bak_sha = _sha256_file(cand_bak)
    except OSError as exc:
        raise BackupRefusalError(
            f"Refusing to overwrite `{out_abs}`: the existing backup "
            f"`{cand_bak}` could not be hashed ({exc})."
        ) from exc
    if bak_sha != cur_sha:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        snap = os.path.join(bak_dir, f"{base_stem}.orig.{stamp}{base_ext}")
        n = 1
        while os.path.exists(snap):
            # same-second collision: uniquify, never fail
            snap = os.path.join(bak_dir, f"{base_stem}.orig.{stamp}_{n}{base_ext}")
            n += 1
        _atomic_copy_file(out_abs, snap)
        return snap, orig_backup_path
    return cand_bak, orig_backup_path


def run_gate(
    src_path: str,
    out_path: str,
    cfg: Dict[str, Any],
    *,
    png_path: Optional[str] = None,
    allow_legacy_clips: bool = False,
    strict_fixed_style: Optional[bool] = None,
    strict_fixed_sizes: Optional[bool] = None,
    single_panel: bool = False,
    include_checklist: bool = True,
    strip_white_bg: bool = True,
    tighten_bboxes: bool = True,
    convert_pure_k_cmyk: Optional[bool] = None,
    clean_tick_bars: Optional[bool] = None,
    preserve_xobjects: Optional[Sequence[str]] = None,
    preserve_regions_td: Optional[Sequence[Sequence[float]]] = None,
    waive_min_font: Optional[str] = None,
    map_strokes: Optional[Sequence[str]] = None,
    enable_stage2: bool = True,
    in_place: bool = False,
    backup_if_exists: bool = True,
    layout_mode: Optional[str] = None,
    layout_manifest: Optional[Any] = None,
    waive_anisotropy: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Fail-closed Gate 1 pipeline: stage `sanitize` (Stage 1 + Stage 2), run `verify`, block commit unless PASS."""
    _guard_no_silent_inplace(src_path, out_path, in_place=in_place)
    ensure_writable_target(out_path)

    eff_manifest, _ = _resolve_layout_manifest([src_path, out_path], layout_manifest, single_panel=single_panel)

    out_abs = os.path.abspath(out_path)
    out_dir = os.path.dirname(out_abs)
    stem_full = os.path.basename(out_abs)
    fd, tmp_stage = tempfile.mkstemp(prefix=f".{stem_full}.tmp.", suffix=".pdf", dir=out_dir)
    os.close(fd)

    bak_path: Optional[str] = None
    #: path of the untouched first-overwrite backup (`_backup/<stem>.orig.pdf`),
    #: reported separately from `bak_path` (the snapshot written THIS run).
    orig_backup_path: Optional[str] = None
    try:
        san_res = run_sanitize(
            src_path,
            tmp_stage,
            cfg,
            strip_white_bg=strip_white_bg,
            tighten_bboxes=tighten_bboxes,
            convert_pure_k_cmyk=convert_pure_k_cmyk,
            clean_tick_bars=clean_tick_bars,
            preserve_xobjects=preserve_xobjects,
            preserve_regions_td=preserve_regions_td,
            map_strokes=map_strokes,
            enable_stage2=enable_stage2,
            in_place=False,
        )
        ver_res = run_verify(
            tmp_stage,
            cfg,
            png_path=png_path,
            allow_legacy_clips=allow_legacy_clips,
            strict_fixed_style=strict_fixed_style,
            strict_fixed_sizes=strict_fixed_sizes,
            single_panel=single_panel,
            include_checklist=include_checklist,
            from_gate=True,
            preserve_xobjects=preserve_xobjects,
            preserve_regions_td=preserve_regions_td,
            waive_min_font=waive_min_font,
            layout_mode=layout_mode,
            layout_manifest=eff_manifest,
            waive_anisotropy=waive_anisotropy,
        )
        ver_res["file"] = out_abs
        san_res["output"] = out_abs
        s2_warns = san_res.get("stage2_warnings", [])
        if s2_warns:
            for sw in s2_warns:
                if sw not in ver_res["warnings"]:
                    ver_res["warnings"].append(sw)
                    if "checklist" in ver_res:
                        dom_target = (
                            3
                            if any(k in sw for k in ("Mid-line Type0", "TTF", "codepoint"))
                            else (6 if "CMYK" in sw else 5)
                        )
                        for row in ver_res["checklist"]:
                            if row["id"] == dom_target:
                                row["warning_count"] = int(row["warning_count"]) + 1
                                if row["status"] == "PASS":
                                    row["status"] = "WARN"
                                break
        ver_res["warning_count"] = len(ver_res["warnings"])

        if ver_res["status"] != "PASS":
            out_payload: Dict[str, Any] = {
                "gate_decision": "BLOCKED",
                "committed": False,
                "status": ver_res["status"],
                "input": os.path.abspath(src_path),
                "output": out_abs,
                "backup": None,
                "error_count": ver_res["error_count"],
                "warning_count": ver_res["warning_count"],
                "errors": ver_res["errors"],
                "warnings": ver_res["warnings"],
                "waived": ver_res.get("waived", []),
                "summary": ver_res["summary"],
                "sanitize": san_res,
                "verify": ver_res,
            }
            if include_checklist and "checklist" in ver_res:
                out_payload["checklist"] = ver_res["checklist"]
            return out_payload

        if backup_if_exists:
            bak_path, orig_backup_path = _backup_existing_target(out_abs, out_dir, stem_full)

        os.replace(tmp_stage, out_abs)
        out_payload = {
            "gate_decision": "COMMITTED",
            "committed": True,
            "status": ver_res["status"],
            "input": os.path.abspath(src_path),
            "output": out_abs,
            "backup": bak_path,
            "backup_original": orig_backup_path,
            "error_count": ver_res["error_count"],
            "warning_count": ver_res["warning_count"],
            "errors": ver_res["errors"],
            "warnings": ver_res["warnings"],
            "waived": ver_res.get("waived", []),
            "summary": ver_res["summary"],
            "sanitize": san_res,
            "verify": ver_res,
        }
        if include_checklist and "checklist" in ver_res:
            out_payload["checklist"] = ver_res["checklist"]
        return out_payload
    finally:
        if os.path.exists(tmp_stage):
            try:
                os.remove(tmp_stage)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Subcommand 4: crop-prune (`--legacy-no-source` strictly locked)
# ---------------------------------------------------------------------------
def _crop_form_stream_ast(
    pdf: pikepdf.Pdf,
    owner: pikepdf.Object,
    clip_pdf: Tuple[float, float, float, float],
    base_ctm: Tuple[float, float, float, float, float, float],
    clone_cache: Dict[Tuple[Tuple[int, int], Tuple[float, ...]], pikepdf.Stream],
    allow_bounded_clip: bool,
) -> Tuple[bytes, int, int, bool]:
    """Physically filter content stream instructions in PDF user-space.

    Caches mutated Form XObjects by `(objgen, round_ctm)` to prevent mutating shared Forms
    across distinct placements. Rejects crossing Bezier/dashed curves unless bounded clip permitted.
    """
    insts = pikepdf.parse_content_stream(owner)
    xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()

    stack: List[Dict[str, Any]] = [{
        "ctm": base_ctm,
        "clip": clip_pdf,
        "dashes": False,
        "lw": 1.0,
        "out": [],
        "has_draw": False,
        "dead": False,
    }]
    pending_segs: List[Tuple[str, List[float]]] = []
    pending_insts: List[Any] = []
    pending_clip: Optional[str] = None
    bt_block: Optional[List[Any]] = None
    bt_tm: Tuple[float, float, float, float, float, float] = _MAT_ID
    kept_ops = 0
    pruned_ops = 0

    for item in insts:
        top = stack[-1]
        if isinstance(item, pikepdf.ContentStreamInlineImage):
            if not top["dead"]:
                cbox = _bbox_pts([_apply_mat(top["ctm"], u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                if cbox and _rects_touch(cbox, clip_pdf, tol=1.0):
                    top["out"].append(item)
                    top["has_draw"] = True
                    kept_ops += 1
                else:
                    pruned_ops += 1
            continue

        op = str(item.operator)
        args = item.operands

        # Inside BT..ET text blocks: keep individual Tj/TJ glyphs intersecting clip_pdf
        if op == "BT":
            bt_block = [item]
            bt_tm = _MAT_ID
            continue
        if bt_block is not None:
            if op == "Tm" and len(args) == 6:
                bt_tm = tuple(float(v) for v in args)  # type: ignore[assignment]
                bt_block.append(item)
            elif op in ("Td", "TD") and len(args) == 2:
                bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, float(args[0]), float(args[1])), bt_tm)
                bt_block.append(item)
            elif op in _TEXT_SHOW_OPS:
                pt = _apply_mat(_mat_mul(bt_tm, top["ctm"]), 0.0, 0.0)
                text_str = str(args[0]) if args else ""
                approx_w = max(4.0, len(text_str) * 4.5) * _mat_scale(top["ctm"])
                gbox = (pt[0] - approx_w, pt[1] - 12.0, pt[0] + approx_w, pt[1] + 12.0)
                if _rects_touch(gbox, clip_pdf, tol=2.0):
                    bt_block.append(item)
                    kept_ops += 1
                else:
                    pruned_ops += 1
            elif op == "ET":
                bt_block.append(item)
                if any(
                    not isinstance(bi, pikepdf.ContentStreamInlineImage) and str(bi.operator) in _TEXT_SHOW_OPS
                    for bi in bt_block
                ):
                    top["out"].extend(bt_block)
                    top["has_draw"] = True
                bt_block = None
            else:
                bt_block.append(item)
            continue

        if op == "q":
            stack.append({
                "ctm": top["ctm"],
                "clip": top["clip"],
                "dashes": top["dashes"],
                "lw": top["lw"],
                "out": [],
                "has_draw": False,
                "dead": top["dead"],
            })
            continue
        if op == "Q":
            pending_segs.clear()
            pending_insts.clear()
            pending_clip = None
            if len(stack) > 1:
                done = stack.pop()
                parent = stack[-1]
                if done["has_draw"]:
                    parent["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("q")))
                    parent["out"].extend(done["out"])
                    parent["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("Q")))
                    parent["has_draw"] = True
            continue
        if op == "cm" and len(args) == 6:
            if not top["dead"]:
                top["out"].append(item)
            top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
            continue
        if op == "d" and len(args) >= 1:
            top["dashes"] = len(args[0]) > 0 if isinstance(args[0], pikepdf.Array) else False
            if not top["dead"]:
                top["out"].append(item)
            continue
        if op == "w" and len(args) >= 1:
            top["lw"] = float(args[0])
            if not top["dead"]:
                top["out"].append(item)
            continue
        if op in _PATH_BUILD_OPS:
            pending_segs.append((op, [float(v) for v in args]))
            pending_insts.append(item)
            continue
        if op in ("W", "W*"):
            pending_clip = op
            continue

        if op == "n" or op in _PAINT_ALL_OPS:
            if top["dead"]:
                pending_segs.clear()
                pending_insts.clear()
                pending_clip = None
                continue
            pts: List[Tuple[float, float]] = []
            for p_op, nums in pending_segs:
                if p_op == "re" and len(nums) == 4:
                    x, y, w, h = nums
                    for cx, cy in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
                        pts.append(_apply_mat(top["ctm"], cx, cy))
                else:
                    for i in range(0, len(nums) - 1, 2):
                        pts.append(_apply_mat(top["ctm"], nums[i], nums[i + 1]))
            bb = _bbox_pts(pts)
            tol = max(1.5, top["lw"])

            if op in _PAINT_ALL_OPS and bb is not None:
                eff_clip = _rect_intersect(top["clip"], clip_pdf)
                if eff_clip and _rects_touch(bb, eff_clip, tol=tol):
                    crosses = bb[0] < eff_clip[0] - 0.5 or bb[1] < eff_clip[1] - 0.5 or bb[2] > eff_clip[2] + 0.5 or bb[3] > eff_clip[3] + 0.5
                    if crosses and all(p_op in ("m", "l") for p_op, _ in pending_segs) and op == "S" and not top["dashes"]:
                        # Exact Liang-Barsky clip on solid pure m/l polylines
                        inv = _mat_inv(top["ctm"])
                        if inv is not None:
                            clipped_insts: List[Any] = []
                            cur_pt: Optional[Tuple[float, float]] = None
                            last_emitted: Optional[Tuple[float, float]] = None
                            for p_op, nums in pending_segs:
                                pt_u = _apply_mat(top["ctm"], nums[0], nums[1])
                                if p_op == "m":
                                    cur_pt = pt_u
                                    last_emitted = None
                                elif p_op == "l" and cur_pt is not None:
                                    seg = _clip_segment_lb(cur_pt, pt_u, eff_clip)
                                    cur_pt = pt_u
                                    if seg:
                                        if last_emitted is None or math.hypot(seg[0][0] - last_emitted[0], seg[0][1] - last_emitted[1]) > 1e-5:
                                            u0 = _apply_mat(inv, seg[0][0], seg[0][1])
                                            clipped_insts.append(pikepdf.ContentStreamInstruction([u0[0], u0[1]], pikepdf.Operator("m")))
                                        u1 = _apply_mat(inv, seg[1][0], seg[1][1])
                                        clipped_insts.append(pikepdf.ContentStreamInstruction([u1[0], u1[1]], pikepdf.Operator("l")))
                                        last_emitted = seg[1]
                            if clipped_insts:
                                top["out"].extend(clipped_insts)
                                if pending_clip:
                                    top["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator(pending_clip)))
                                top["out"].append(item)
                                top["has_draw"] = True
                                kept_ops += 1
                    else:
                        is_curved = any(p_op in ("c", "v", "y") for p_op, _ in pending_segs)
                        is_dashed_stroke = bool(top["dashes"]) and (op in _PAINT_STROKE_OPS)
                        if crosses and (is_curved or is_dashed_stroke) and not allow_bounded_clip:
                            raise RuntimeError(
                                f"Curved or dashed path crosses crop boundary ({bb} vs {eff_clip}); "
                                "refusing geometric bisection/phase distortion. Fix axis limits in upstream source or pass --allow-bounded-clip."
                            )
                        top["out"].extend(pending_insts)
                        if pending_clip:
                            top["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator(pending_clip)))
                        top["out"].append(item)
                        top["has_draw"] = True
                        kept_ops += 1
                else:
                    pruned_ops += 1

            if pending_clip:
                if bb is None:
                    top["dead"] = True
                else:
                    nc = _rect_intersect(top["clip"], bb)
                    if nc is None or not _rects_touch(nc, clip_pdf, tol=tol):
                        top["dead"] = True
                    else:
                        top["clip"] = nc
                        if op == "n":
                            top["out"].extend(pending_insts)
                            top["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator(pending_clip)))
                            top["out"].append(item)

            pending_segs.clear()
            pending_insts.clear()
            pending_clip = None
            continue

        if op == "Do" and len(args) >= 1:
            if top["dead"]:
                continue
            xo = xos.get(args[0])
            if not isinstance(xo, pikepdf.Stream):
                continue
            stype = str(xo.get("/Subtype", ""))
            if stype == "/Image":
                cbox = _bbox_pts([_apply_mat(top["ctm"], u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                if cbox and _rects_touch(cbox, clip_pdf, tol=1.5):
                    top["out"].append(item)
                    top["has_draw"] = True
                    kept_ops += 1
                else:
                    pruned_ops += 1
            elif stype == "/Form":
                fb = _get_box(xo, "/BBox")
                fm = _get_matrix(xo, "/Matrix")
                fctm = _mat_mul(fm, top["ctm"])
                fbb = _bbox_pts([_apply_mat(fctm, u, v) for u, v in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))])
                if not (fbb and _rects_touch(fbb, clip_pdf, tol=2.0)):
                    pruned_ops += 1
                    continue
                cache_key = (xo.objgen, tuple(round(v, 3) for v in fctm))
                if cache_key in clone_cache:
                    cloned_form = clone_cache[cache_key]
                else:
                    cloned_form = _clone_stream_in_pdf(pdf, xo)
                    sub_bytes, sub_kept, sub_pruned, sub_draw = _crop_form_stream_ast(
                        pdf, cloned_form, clip_pdf, fctm, clone_cache, allow_bounded_clip
                    )
                    kept_ops += sub_kept
                    pruned_ops += sub_pruned
                    if not sub_draw:
                        pruned_ops += 1
                        continue
                    cloned_form.write(sub_bytes)
                    # Tighten BBox cleanly to intersection mapped back into Form space if invertible
                    finv = _mat_inv(fctm)
                    if finv:
                        f_clip_corners = [
                            _apply_mat(finv, cx, cy)
                            for cx, cy in ((clip_pdf[0], clip_pdf[1]), (clip_pdf[2], clip_pdf[1]), (clip_pdf[0], clip_pdf[3]), (clip_pdf[2], clip_pdf[3]))
                        ]
                        tight_local = _rect_intersect(_bbox_pts(f_clip_corners) or fb, fb)
                        if tight_local:
                            cloned_form["/BBox"] = pikepdf.Array([round(x, 4) for x in tight_local])
                    clone_cache[cache_key] = cloned_form

                # Bind uniquely named Form resource on owner so cloned forms never collide
                if cloned_form.objgen != xo.objgen:
                    new_nm = pikepdf.Name(f"/CropFm_{len(clone_cache)}")
                    if "/Resources" not in owner:
                        owner["/Resources"] = pikepdf.Dictionary()
                    if "/XObject" not in owner["/Resources"]:
                        owner["/Resources"]["/XObject"] = pikepdf.Dictionary()
                    owner["/Resources"]["/XObject"][new_nm] = cloned_form
                    top["out"].append(pikepdf.ContentStreamInstruction([new_nm], pikepdf.Operator("Do")))
                else:
                    top["out"].append(item)
                top["has_draw"] = True
            continue

        if not top["dead"]:
            top["out"].append(item)

    root = stack[0]
    return pikepdf.unparse_content_stream(root["out"]), kept_ops, pruned_ops, root["has_draw"]


def run_crop_prune(
    src_path: str,
    clip_td: Tuple[float, float, float, float],
    out_path: str,
    reason: str,
    cfg: Dict[str, Any],
    allow_bounded_clip: bool = False,
) -> Dict[str, Any]:
    _guard_no_silent_inplace(src_path, out_path, in_place=False)
    ensure_writable_target(out_path)
    src_sha = _sha256_file(src_path)

    with pikepdf.open(src_path) as pdf:
        page = pdf.pages[0]
        clip_pdf = _topdown_to_pdf_rect(page.obj, clip_td)

        clone_cache: Dict[Tuple[Tuple[int, int], Tuple[float, ...]], pikepdf.Stream] = {}
        ast_before = _stream_ast_diagnostics(pdf, 0, cfg=cfg)
        new_bytes, kept_ops, pruned_ops, _ = _crop_form_stream_ast(
            pdf, page.obj, clip_pdf, _MAT_ID, clone_cache, allow_bounded_clip
        )
        page.obj["/Contents"] = pdf.make_stream(new_bytes)
        new_box = pikepdf.Array([round(v, 4) for v in clip_pdf])
        page.obj["/MediaBox"] = new_box
        if "/CropBox" in page.obj:
            page.obj["/CropBox"] = new_box
        # A crop rect almost never starts at the page's lower-left corner, so
        # the box just written is nearly always non-zero-origin.  Normalise it
        # with the same content translation `run_sanitize` uses; the 200 dpi
        # parity check below compares the SOURCE clipped to `clip_td` against
        # the WHOLE output page, and the translation is device-neutral (proved
        # on fixtures), so the comparison is unaffected.
        # Annotation / destination guard: the same two-pass shape `run_sanitize`
        # uses, with a seen-set created here for this SINGLE page (never
        # module-level - an objgen is (objnum, gennum) and collides between
        # PDFs).  The no-mutation pre-pass runs first so a refusal happens
        # before anything is written.
        crop_seen_annots: Dict[Tuple[int, int], int] = {}
        crop_annots_refused: List[str] = []
        crop_annots_translated = 0
        _cdx = -float(min(clip_pdf[0], clip_pdf[2]))
        _cdy = -float(min(clip_pdf[1], clip_pdf[3]))
        if abs(_cdx) <= PAGE_BOX_ORIGIN_TOL:
            _cdx = 0.0
        if abs(_cdy) <= PAGE_BOX_ORIGIN_TOL:
            _cdy = 0.0
        crop_annots_refused.extend(
            _translate_page_annotations(pdf, 0, 0.0, 0.0,
                                        crop_seen_annots)["annots_refused"])
        if not crop_annots_refused:
            _ainfo = _translate_page_annotations(pdf, 0, _cdx, _cdy,
                                                 crop_seen_annots)
            crop_annots_translated += _ainfo["annots_translated"]
            crop_annots_refused.extend(_ainfo["annots_refused"])
        if crop_annots_refused:
            raise RuntimeError(
                f"Crop-prune aborted before saving `{out_path}`: the zero-origin "
                f"normalisation cannot translate the page annotations "
                f"consistently. {crop_annots_refused[:5]}"
            )
        crop_box_info = _normalize_page_boxes_to_zero_origin(pdf, 0)
        _strip_metadata(pdf)
        try:
            pdf.remove_unreferenced_resources()
        except Exception:
            pass

        atomic_save_pdf(pdf, out_path)

    # Compute pixel parity inside cropped region vs source
    src_d = pymupdf.open(src_path)
    dst_d = pymupdf.open(out_path)
    clip_rect = pymupdf.Rect(min(clip_td[0], clip_td[2]), min(clip_td[1], clip_td[3]), max(clip_td[0], clip_td[2]), max(clip_td[1], clip_td[3]))
    pm_src = src_d[0].get_pixmap(clip=clip_rect, dpi=200, alpha=False)
    pm_dst = dst_d[0].get_pixmap(dpi=200, alpha=False)
    a_src = np.frombuffer(pm_src.samples, dtype=np.uint8).reshape(pm_src.height, pm_src.width, 3)
    a_dst = np.frombuffer(pm_dst.samples, dtype=np.uint8).reshape(pm_dst.height, pm_dst.width, 3)
    h, w = min(a_src.shape[0], a_dst.shape[0]), min(a_src.shape[1], a_dst.shape[1])
    px_diff = int(np.max(np.abs(a_src[:h, :w].astype(np.int16) - a_dst[:h, :w].astype(np.int16))))
    src_d.close()
    dst_d.close()

    with pikepdf.open(out_path) as out_pdf:
        ast_after = _stream_ast_diagnostics(out_pdf, 0, cfg=cfg)

    audit_path = os.path.splitext(os.path.abspath(out_path))[0] + ".legacy_audit.json"
    audit_payload = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "legacy-no-source",
        "reason": reason,
        "source_file": os.path.abspath(src_path),
        "source_sha256": src_sha,
        "output_file": os.path.abspath(out_path),
        "output_sha256": _sha256_file(out_path),
        "clip_rect_topdown": list(clip_td),
        "kept_ops": kept_ops,
        "pruned_ops": pruned_ops,
        "ast_paint_ops_before": ast_before["total_paint_ops"],
        "ast_paint_ops_after": ast_after["total_paint_ops"],
        "ast_text_ops_before": ast_before["text_show_ops"],
        "ast_text_ops_after": ast_after["text_show_ops"],
        "crop_pixel_max_diff_200dpi": px_diff,
        "page_boxes_zero_origin_normalized": bool(crop_box_info["normalized"]),
        "annots_translated": crop_annots_translated,
        "annots_refused": crop_annots_refused,
        "page_box_warnings": (
            ["The source /CropBox was a strict sub-rect of the /MediaBox; the "
             "zero-origin reset sets both boxes to the /MediaBox size, which "
             "widens the visible area."]
            if crop_box_info["cropbox_was_distinct"] else []
        ),
        "warning": "Generated via legacy PDF stream crop; non-reproducible from source data scripts.",
    }
    write_json_report(audit_payload, audit_path)
    audit_payload["legacy_audit_file"] = audit_path
    return audit_payload


# ---------------------------------------------------------------------------
# Subcommand 5: compose (Cairo labels + uniform vector panels + Gate 1 verify)
# ---------------------------------------------------------------------------
def _parse_compose_panel_spec(raw: str) -> Dict[str, Any]:
    """Parse `path:x_pt,y_pt[,w_pt,h_pt][,clip=x0,y0,x1,y1][,type=plot|diagram]` handling Windows drive colons."""
    if ":" not in raw:
        raise ValueError(
            f"Invalid --panel spec `{raw}`; expected `path:x_pt,y_pt[,w_pt,h_pt][,clip=x0,y0,x1,y1][,type=plot|diagram]`."
        )
    path_part, rest = raw.rsplit(":", 1)
    if not path_part.strip():
        raise ValueError(f"Missing PDF path in --panel spec `{raw}`.")
    panel_type = "plot"
    m_type = re.search(r"(?:^|,)(?:panel_type|type)=([A-Za-z0-9_-]+)(?=,|$)", rest)
    if m_type:
        panel_type = m_type.group(1).strip().lower()
        if panel_type not in ("plot", "diagram"):
            raise ValueError(f"Invalid panel_type `{panel_type}` in --panel spec `{raw}` (use `plot` or `diagram`).")
        rest = (rest[: m_type.start()] + rest[m_type.end() :]).strip(",")
    clip_td: Optional[List[float]] = None
    m = re.search(r"(?:^|,)clip=([-+]?\d*\.?\d+(?:,[-+]?\d*\.?\d+){3})(?=,|$)", rest)
    if m:
        clip_td = [float(x) for x in m.group(1).split(",")]
        rest = (rest[: m.start()] + rest[m.end() :]).strip(",")
    nums = [float(x) for x in rest.split(",") if x.strip()]
    if len(nums) not in (2, 4):
        raise ValueError(f"Invalid coordinates `{rest}` in --panel spec `{raw}`; expected 2 or 4 floats.")
    spec: Dict[str, Any] = {"pdf": path_part, "x_pt": nums[0], "y_pt": nums[1], "panel_type": panel_type}
    if len(nums) == 4:
        spec["w_pt"] = nums[2]
        spec["h_pt"] = nums[3]
    if clip_td is not None:
        spec["clip_td"] = clip_td
    return spec


def _parse_plan_panel_spec(raw: str) -> Dict[str, Any]:
    """Parse `path[:type=plot|diagram][,label=A]` for `plan-layout` while preserving Windows drive colons."""
    if os.path.exists(raw):
        return {"pdf": raw, "panel_type": "plot"}
    start_idx = 2 if (len(raw) >= 2 and raw[1] == ":") else 0
    colon_idx = raw.find(":", start_idx)
    if colon_idx == -1:
        return {"pdf": raw, "panel_type": "plot"}
    path_part = raw[:colon_idx]
    rest = raw[colon_idx + 1 :]
    if not path_part.strip():
        raise ValueError(f"Missing PDF path in --panel spec `{raw}`.")
    spec: Dict[str, Any] = {"pdf": path_part, "panel_type": "plot"}
    for tok in [t.strip() for t in rest.split(",") if t.strip()]:
        if "=" in tok:
            k, v = tok.split("=", 1)
            kl, vs = k.strip().lower(), v.strip()
            if kl in ("type", "panel_type"):
                vl = vs.lower()
                if vl not in ("plot", "diagram"):
                    raise ValueError(f"Invalid panel_type `{vs}` in --panel `{raw}`.")
                spec["panel_type"] = vl
            elif kl == "label":
                spec["label"] = vs
            elif kl in ("label_x_pt", "label_y_pt", "label_size_pt"):
                spec[kl] = float(vs)
            else:
                raise ValueError(f"Unknown key `{k}` in plan-layout --panel `{raw}`.")
        elif tok.lower() in ("plot", "diagram"):
            spec["panel_type"] = tok.lower()
        else:
            raise ValueError(f"Invalid token `{tok}` in plan-layout --panel `{raw}`.")
    return spec


def _parse_compose_label_spec(raw: str) -> Dict[str, Any]:
    """Parse `TEXT@x_pt,y_pt[,size_pt[,bold|regular]]` (or `:` if RHS starts with coordinate)."""
    sep = "@" if "@" in raw else ":"
    if sep not in raw:
        raise ValueError(f"Invalid --label spec `{raw}`; expected `TEXT@x_pt,y_pt[,size_pt[,bold|regular]]`.")
    txt, rest = raw.rsplit(sep, 1)
    parts = [p.strip() for p in rest.split(",") if p.strip()]
    if len(parts) < 2 or len(parts) > 4:
        raise ValueError(f"Invalid coordinates/style `{rest}` in --label spec `{raw}`.")
    bold = True
    if len(parts) == 4:
        st = parts[3].lower()
        if st not in ("bold", "regular"):
            raise ValueError(f"Invalid weight `{parts[3]}` in --label spec `{raw}` (use `bold` or `regular`).")
        bold = st == "bold"
    return {
        "text": txt,
        "x_pt": float(parts[0]),
        "y_pt": float(parts[1]),
        "size_pt": float(parts[2]) if len(parts) >= 3 else 12.0,
        "bold": bold,
    }


def _copy_foreign_any(dst_pdf: pikepdf.Pdf, obj: Any) -> Any:
    """Safely copy an object (indirect OR direct Dictionary/Array) into `dst_pdf`."""
    if getattr(obj, "is_indirect", False):
        return dst_pdf.copy_foreign(obj)
    if isinstance(obj, pikepdf.Dictionary):
        return pikepdf.Dictionary({k: _copy_foreign_any(dst_pdf, v) for k, v in obj.items()})
    if isinstance(obj, pikepdf.Array):
        return pikepdf.Array([_copy_foreign_any(dst_pdf, v) for v in obj])
    return obj


def _split_cairo_tick_rows(instructions, fonts):
    """Handle only generated horizontal TrueType numeric labels, never arbitrary input PDFs.
    Cairo can merge widely spaced individual ticks. Keep the exact PDF advances and the
    previous line matrix for a following relative positioning command.
    """
    op = pikepdf.Operator
    make = pikepdf.ContentStreamInstruction
    out = []
    matrix = None
    font = None
    for i, ins in enumerate(instructions):
        name, args = str(ins.operator), ins.operands
        if name == "BT":
            matrix = font = None
        elif name == "Tm":
            matrix = list(map(float,args))
        elif name == "Tf":
            font = fonts.get(args[0]) if float(args[1])==1 else None
        elif name in ("Td","TD","T*","ET","Tj","'",'"',"Tc","Tw","Tz"):
            matrix = None
        elif name == "TJ":
            tm, matrix = matrix, None
            following = str(instructions[i+1].operator) if i+1<len(instructions) else ""
            if (tm and tm[0]>0 and tm[1]==tm[2]==0 and font is not None
                    and str(font.get("/Subtype"))=="/TrueType" and "/Widths" in font
                    and following in ("ET","Tm","Td","TD","T*")):
                array=list(args[0])
                ticks=array[::2]
                gaps=array[1::2]
                if (len(ticks)>=4 and len(gaps)==len(ticks)-1
                        and all(isinstance(t,pikepdf.String) and bytes(t).isdigit() for t in ticks)
                        and all(not isinstance(g,pikepdf.String) and float(g)<=-500 for g in gaps)):
                    widths=font.Widths
                    first=int(font.FirstChar)
                    if all(0<=ch-first<len(widths) and float(widths[ch-first])>0
                           for t in ticks for ch in bytes(t)):
                        advance=0.
                        for j,tick in enumerate(ticks):
                            if j:
                                advance-=float(gaps[j-1])
                                out.append(make([*tm[:4],tm[4]+tm[0]*advance/1000,tm[5]],op("Tm")))
                            out.append(make([tick],op("Tj")))
                            advance+=sum(float(widths[ch-first]) for ch in bytes(tick))
                        if following in ("Td","TD","T*"):
                            out.append(make(tm,op("Tm")))
                        continue
        out.append(ins)
    return out



def _render_cairo_labels_into_page(
    out_pdf: pikepdf.Pdf,
    dst_page: pikepdf.Page,
    page_w_pt: float,
    page_h_pt: float,
    labels: Sequence[Dict[str, Any]],
) -> List[pikepdf.ContentStreamInstruction]:
    """Draw labels using pycairo (never PyMuPDF.insert_text or outer page clips) into page instructions."""
    if not labels:
        return []
    buf = io.BytesIO()
    surf = cairo.PDFSurface(buf, page_w_pt, page_h_pt)
    ctx = cairo.Context(surf)
    for lb in labels:
        txt = str(lb.get("text", ""))
        if not txt:
            continue
        x_pt = float(lb["x_pt"])
        y_pt = float(lb["y_pt"])
        sz = float(lb.get("size_pt", 12.0))
        bold = bool(lb.get("bold", True))
        italic = bool(lb.get("italic", False))
        col = lb.get("color_rgb", [0.0, 0.0, 0.0])
        ctx.save()
        ctx.select_font_face(
            str(lb.get("family", "Arial")),
            cairo.FONT_SLANT_ITALIC if italic else cairo.FONT_SLANT_NORMAL,
            cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL,
        )
        ctx.set_font_size(sz)
        ctx.set_source_rgb(float(col[0]), float(col[1]), float(col[2]))
        ctx.move_to(x_pt, y_pt)
        ctx.show_text(txt)
        ctx.restore()
    surf.finish()

    c_pdf = pikepdf.open(io.BytesIO(buf.getvalue()))
    c_page = c_pdf.pages[0]
    if "/Resources" not in dst_page.obj:
        dst_page.obj["/Resources"] = pikepdf.Dictionary()
    dst_res = dst_page.obj["/Resources"]
    font_map: Dict[str, pikepdf.Name] = {}
    gs_map: Dict[str, pikepdf.Name] = {}

    c_fonts = _res_subdict(c_page.obj, "/Font")
    if c_fonts:
        if "/Font" not in dst_res:
            dst_res["/Font"] = pikepdf.Dictionary()
        idx = 0
        for fk, fv in c_fonts.items():
            nm, idx = _next_unique_name(dst_res["/Font"], "CompF", idx)
            dst_res["/Font"][nm] = _copy_foreign_any(out_pdf, fv)
            font_map[str(fk)] = nm

    c_gs = _res_subdict(c_page.obj, "/ExtGState")
    if c_gs:
        if "/ExtGState" not in dst_res:
            dst_res["/ExtGState"] = pikepdf.Dictionary()
        idx = 0
        for gk, gv in c_gs.items():
            nm, idx = _next_unique_name(dst_res["/ExtGState"], "CompGS", idx)
            dst_res["/ExtGState"][nm] = _copy_foreign_any(out_pdf, gv)
            gs_map[str(gk)] = nm

    remapped: List[pikepdf.ContentStreamInstruction] = [
        pikepdf.ContentStreamInstruction([], pikepdf.Operator("q"))
    ]
    instructions = list(pikepdf.parse_content_stream(c_page.obj))
    for it in _split_cairo_tick_rows(instructions,c_fonts or {}):
        if isinstance(it, pikepdf.ContentStreamInlineImage):
            continue
        op = str(it.operator)
        args = list(it.operands)
        if op == "Tf" and len(args) >= 2 and str(args[0]) in font_map:
            remapped.append(pikepdf.ContentStreamInstruction([font_map[str(args[0])], args[1]], pikepdf.Operator("Tf")))
        elif op == "gs" and args and str(args[0]) in gs_map:
            remapped.append(pikepdf.ContentStreamInstruction([gs_map[str(args[0])]], pikepdf.Operator("gs")))
        else:
            remapped.append(it)
    remapped.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("Q")))
    c_pdf.close()
    return remapped


def _extract_nonwhite_raster_boxes_td(
    pdf_or_path: Any,
    page_idx: int,
    pw_nat: float,
    ph_nat: float,
    image_boxes_td: Sequence[Tuple[float, float, float, float]],
) -> Tuple[List[Tuple[float, float, float, float]], Set[int]]:
    """Inspect raster images composited over white; return non-white td boxes and 100%-white/transparent xrefs."""
    if isinstance(pdf_or_path, (str, os.PathLike)):
        doc = pymupdf.open(str(pdf_or_path))
    else:
        bio = io.BytesIO()
        pdf_or_path.save(bio)
        doc = pymupdf.open("pdf", bio.getvalue())
    nonwhite_boxes: List[Tuple[float, float, float, float]] = []
    white_xrefs: Set[int] = set()
    seen_xref_masks: Dict[int, Optional[Tuple[float, float, float, float]]] = {}
    is_mask_xrefs: Set[int] = set()
    try:
        p = doc[page_idx]
        uu = _pymupdf_page_user_unit(doc, p)
        rot = int(p.rotation) % 360
        rm = p.rotation_matrix
        for info in p.get_image_info(xrefs=True):
            xref = int(info.get("xref", 0))
            if xref <= 0:
                continue
            if xref not in seen_xref_masks:
                try:
                    pm = pymupdf.Pixmap(doc, xref)
                    if pm.colorspace is None:
                        is_mask_xrefs.add(xref)
                        seen_xref_masks[xref] = None
                    else:
                        sm_xref = 0
                        try:
                            kt, kv = doc.xref_get_key(xref, "SMask")
                            if kt == "xref":
                                sm_xref = int(str(kv).split()[0])
                        except Exception:
                            sm_xref = 0
                        if pm.n - (1 if pm.alpha else 0) != 3 or pm.colorspace.n != 3:
                            pm_rgb = pymupdf.Pixmap(pymupdf.csRGB, pm)
                        else:
                            pm_rgb = pm
                        if sm_xref > 0:
                            try:
                                pm_sm = pymupdf.Pixmap(doc, sm_xref)
                                if pm_sm.colorspace and pm_sm.colorspace.n != 1:
                                    pm_sm = pymupdf.Pixmap(pymupdf.csGRAY, pm_sm)
                                if pm_sm.width != pm_rgb.width or pm_sm.height != pm_rgb.height:
                                    pil_sm = Image.frombytes("L", (pm_sm.width, pm_sm.height), pm_sm.samples)
                                    pil_sm = pil_sm.resize((pm_rgb.width, pm_rgb.height), Image.Resampling.BILINEAR)
                                    pm_sm = pymupdf.Pixmap(
                                        pymupdf.csGRAY, pm_rgb.width, pm_rgb.height, pil_sm.tobytes(), False
                                    )
                                if pm_rgb.alpha:
                                    pm_rgb = pymupdf.Pixmap(pm_rgb, 0)
                                pm_rgb = pymupdf.Pixmap(pm_rgb, pm_sm)
                            except Exception:
                                pass
                        if pm_rgb.alpha:
                            rgba = (
                                np.frombuffer(pm_rgb.samples, dtype=np.uint8)
                                .reshape(pm_rgb.height, pm_rgb.width, 4)
                                .astype(np.float32)
                            )
                            alpha = rgba[:, :, 3:4] / 255.0
                            rgb = np.clip(alpha * rgba[:, :, :3] + (1.0 - alpha) * 255.0, 0.0, 255.0).astype(np.uint8)
                        else:
                            rgb = np.frombuffer(pm_rgb.samples, dtype=np.uint8).reshape(pm_rgb.height, pm_rgb.width, 3)
                        ink_m = np.min(rgb, axis=2) < 252
                        if not np.any(ink_m):
                            seen_xref_masks[xref] = None
                        else:
                            ys, xs = np.where(ink_m)
                            iw_px = float(max(1, pm_rgb.width))
                            ih_px = float(max(1, pm_rgb.height))
                            seen_xref_masks[xref] = (
                                float(xs.min()) / iw_px,
                                float(ys.min()) / ih_px,
                                float(xs.max() + 1) / iw_px,
                                float(ys.max() + 1) / ih_px,
                            )
                except Exception:
                    seen_xref_masks[xref] = (0.0, 0.0, 1.0, 1.0)
            frac_bb = seen_xref_masks[xref]
            if frac_bb is None:
                if xref not in is_mask_xrefs:
                    white_xrefs.add(xref)
                continue
            tmat = pymupdf.Matrix(info["transform"])
            pts = [
                pymupdf.Point(u, v) * tmat
                for u in (frac_bb[0], frac_bb[2])
                for v in (frac_bb[1], frac_bb[3])
            ]
            r_sub = pymupdf.Rect(
                min(pt.x for pt in pts),
                min(pt.y for pt in pts),
                max(pt.x for pt in pts),
                max(pt.y for pt in pts),
            )
            if rot != 0:
                r_sub = (r_sub / uu) * rm * uu
            bb_td = _rect_intersect(
                (float(r_sub.x0), float(r_sub.y0), float(r_sub.x1), float(r_sub.y1)),
                (0.0, 0.0, pw_nat, ph_nat),
            )
            if bb_td is not None and image_boxes_td:
                clip_u: Optional[Tuple[float, float, float, float]] = None
                for ib in image_boxes_td:
                    inter_c = _rect_intersect(bb_td, ib)
                    if inter_c is not None:
                        clip_u = _rect_union(clip_u, inter_c)
                bb_td = clip_u
            if bb_td is not None:
                nonwhite_boxes.append(bb_td)
    finally:
        doc.close()
    return nonwhite_boxes, white_xrefs


def _compute_trimmed_content_box_td(
    pdf_path: str,
    cfg: Dict[str, Any],
    page_idx: int = 0,
    pad_pt: Optional[float] = None,
    prims: Optional[Dict[str, Any]] = None,
) -> Tuple[Tuple[float, float, float, float], Optional[Tuple[float, float, float, float]], bool]:
    """Compute tight visible content bbox + pad_pt (falling back to full page when empty or negligible)."""
    lcfg = _get_layout_cfg(cfg)
    eff_pad = float(lcfg.get("trim_pad_pt", 1.75)) if pad_pt is None else max(0.0, float(pad_pt))
    with pikepdf.open(pdf_path) as spdf:
        _, pw_nat, ph_nat = _pdf_user_to_topdown_mat(spdf.pages[page_idx].obj)

    eff_prims = prims if prims is not None else _extract_panel_layout_primitives(pdf_path, page_idx=page_idx, cfg=cfg)
    raw_box: Optional[Tuple[float, float, float, float]] = None
    for it in eff_prims["ink_items"]:
        if it.get("kind") != "image":
            raw_box = _rect_union(raw_box, it["bbox"])
    for ab in eff_prims["axis_boxes"]:
        raw_box = _rect_union(raw_box, ab)
    for sp in eff_prims["text_spans"]:
        if sp.get("is_invisible") or sp.get("is_white"):
            continue
        raw_box = _rect_union(raw_box, sp["bbox"])

    nonwhite_rasters, _ = _extract_nonwhite_raster_boxes_td(
        pdf_path, page_idx, pw_nat, ph_nat, eff_prims["image_boxes"]
    )
    for rb in nonwhite_rasters:
        raw_box = _rect_union(raw_box, rb)

    # Union 300 dpi rendered non-white pixel bounds so shadings, line caps, and glyph overhangs are never clipped
    doc_r = pymupdf.open(pdf_path)
    try:
        pm300 = doc_r[page_idx].get_pixmap(dpi=300, alpha=False)
        arr300 = np.frombuffer(pm300.samples, dtype=np.uint8).reshape(pm300.height, pm300.width, 3)
        ink300 = np.min(arr300, axis=2) < 252
        if np.any(ink300):
            ys, xs = np.where(ink300)
            sx_px = pw_nat / float(max(1, pm300.width))
            sy_px = ph_nat / float(max(1, pm300.height))
            r_px = (
                float(xs.min()) * sx_px,
                float(ys.min()) * sy_px,
                float(xs.max() + 1) * sx_px,
                float(ys.max() + 1) * sy_px,
            )
            raw_box = _rect_union(raw_box, r_px)
    finally:
        doc_r.close()

    if raw_box is not None:
        raw_box = _rect_intersect(raw_box, (0.0, 0.0, pw_nat, ph_nat))

    full_box = (0.0, 0.0, float(pw_nat), float(ph_nat))
    if raw_box is None or (raw_box[2] - raw_box[0]) < 1.0 or (raw_box[3] - raw_box[1]) < 1.0:
        return full_box, raw_box, False

    crop_td = (
        max(0.0, raw_box[0] - eff_pad),
        max(0.0, raw_box[1] - eff_pad),
        min(pw_nat, raw_box[2] + eff_pad),
        min(ph_nat, raw_box[3] + eff_pad),
    )
    margins = (crop_td[0], crop_td[1], pw_nat - crop_td[2], ph_nat - crop_td[3])
    area_ratio = _rect_area(crop_td) / max(1e-6, pw_nat * ph_nat)
    if all(m <= 1.0 for m in margins) or (area_ratio >= 0.985 and max(margins) <= 2.0):
        return full_box, raw_box, False
    return crop_td, raw_box, True


def _prune_out_of_crop_in_pdf(
    spdf: pikepdf.Pdf,
    page_idx: int,
    cfg: Dict[str, Any],
    eff_crop_td: Tuple[float, float, float, float],
    pw_nat: float,
    ph_nat: float,
    to_td: Tuple[float, float, float, float, float, float],
    white_image_xrefs: Set[int],
) -> int:
    """Prune out-of-crop white fill rects, 100%-white images, and invisible/white text ops cleanly in memory."""
    fcfg = cfg.get("fonts", {})
    formula_prefixes = tuple(fcfg.get("allowed_formula_prefixes", ()))
    cx0, cy0, cx1, cy1 = eff_crop_td
    page = spdf.pages[page_idx]
    clone_cache: Dict[Tuple[Tuple[int, int], Tuple[float, ...]], Tuple[pikepdf.Stream, bool, bool]] = {}
    pruned_count = 0

    _STATE_PRESERVE_OPS = {
        "g", "G", "rg", "RG", "k", "K", "cs", "CS", "sc", "SC", "scn", "SCN",
        "gs", "Tr", "Tf", "TL", "Tz", "Tc", "Tw", "Ts",
    }

    def _mk_frame(ctm: Tuple[float, float, float, float, float, float], tpl: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if tpl is None:
            return {
                "ctm": ctm, "out": [], "has_draw": False, "pruned_here": False,
                "fill_cs": "Gray", "fill_vals": [0.0],
                "stroke_cs": "Gray", "stroke_vals": [0.0],
                "ca": 1.0, "CA": 1.0, "tr": 0,
                "tf_fn": None, "tf_fs": 10.0, "tl": 0.0, "th": 1.0,
            }
        return {
            "ctm": tpl["ctm"], "out": [], "has_draw": False, "pruned_here": False,
            "fill_cs": tpl["fill_cs"], "fill_vals": list(tpl["fill_vals"]),
            "stroke_cs": tpl["stroke_cs"], "stroke_vals": list(tpl["stroke_vals"]),
            "ca": tpl["ca"], "CA": tpl["CA"], "tr": tpl["tr"],
            "tf_fn": tpl["tf_fn"], "tf_fs": tpl["tf_fs"], "tl": tpl["tl"], "th": tpl["th"],
        }

    def _extend_out_of_crop_td(bb_td: Optional[Tuple[float, float, float, float]]) -> bool:
        if bb_td is None:
            return False
        return (
            bb_td[0] < cx0 - 0.5
            or bb_td[1] < cy0 - 0.5
            or bb_td[2] > cx1 + 0.5
            or bb_td[3] > cy1 + 0.5
        )

    def _text_outside_or_crossing_trimmed(tbox_td: Optional[Tuple[float, float, float, float]]) -> bool:
        if tbox_td is None:
            return True
        return (
            tbox_td[0] < (-0.25 if cx0 <= 1e-3 else cx0 + 0.25)
            or tbox_td[1] < (-0.25 if cy0 <= 1e-3 else cy0 + 0.25)
            or tbox_td[2] > (pw_nat + 0.25 if cx1 >= pw_nat - 1e-3 else cx1 - 0.25)
            or tbox_td[3] > (ph_nat + 0.25 if cy1 >= ph_nat - 1e-3 else cy1 - 0.25)
        )

    def prune_owner(
        owner: pikepdf.Object,
        is_page: bool,
        base_ctm: Tuple[float, float, float, float, float, float],
        depth: int,
        parent_fdict: Optional[pikepdf.Dictionary],
        parent_gs: Optional[pikepdf.Dictionary],
        visited_stack: Set[Tuple[int, int]],
    ) -> Tuple[bytes, bool, bool]:
        nonlocal pruned_count
        if depth > 8:
            return b"", False, True
        try:
            insts = pikepdf.parse_content_stream(owner)
        except Exception:
            return b"", False, True

        xos = _res_subdict(owner, "/XObject") or pikepdf.Dictionary()
        xos_w: Optional[pikepdf.Dictionary] = None
        prn_counter = 1
        fdict = _res_subdict(owner, "/Font") or parent_fdict or pikepdf.Dictionary()
        gss = _res_subdict(owner, "/ExtGState") or parent_gs or pikepdf.Dictionary()
        fmetas = {
            str(fn): _parse_font_style_info(fo, formula_prefixes)
            for fn, fo in fdict.items()
            if isinstance(fo, pikepdf.Dictionary)
        }

        stack: List[Dict[str, Any]] = [_mk_frame(base_ctm)]
        pending_segs: List[Tuple[str, List[float]]] = []
        pending_insts: List[Any] = []
        pending_clip_op: Optional[str] = None

        in_bt = False
        bt_block: List[Any] = []
        bt_state_tail: List[Any] = []
        bt_has_show = False
        bt_pruned = False
        bt_needs_tm_sync = False
        bt_tm: Tuple[float, float, float, float, float, float] = _MAT_ID
        bt_tlm: Tuple[float, float, float, float, float, float] = _MAT_ID
        changed = False

        for item in insts:
            top = stack[-1]
            if isinstance(item, pikepdf.ContentStreamInlineImage):
                m_td = _mat_mul(top["ctm"], to_td)
                ibb_td = _bbox_pts([_apply_mat(m_td, u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                inter_i = _rect_intersect(ibb_td, eff_crop_td) if ibb_td else None
                if top["ca"] <= 0.0 or inter_i is None:
                    changed = True
                    top["pruned_here"] = True
                    pruned_count += 1
                else:
                    top["out"].append(item)
                    top["has_draw"] = True
                pending_segs.clear()
                pending_insts.clear()
                pending_clip_op = None
                continue

            op = str(item.operator)
            args = item.operands

            if op == "BT":
                in_bt = True
                bt_block = [item]
                bt_state_tail = []
                bt_has_show = False
                bt_pruned = False
                bt_needs_tm_sync = False
                bt_tm = bt_tlm = _MAT_ID
                continue

            if in_bt:
                if op == "Tf" and len(args) >= 2:
                    top["tf_fn"] = str(args[0])
                    top["tf_fs"] = float(args[1])
                    bt_block.append(item)
                    bt_state_tail.append(item)
                elif op == "TL" and args:
                    top["tl"] = float(args[0])
                    bt_block.append(item)
                    bt_state_tail.append(item)
                elif op == "Tz" and args:
                    top["th"] = float(args[0]) / 100.0
                    bt_block.append(item)
                    bt_state_tail.append(item)
                elif op == "Tr" and args:
                    try:
                        top["tr"] = int(args[0])
                    except (TypeError, ValueError):
                        pass
                    bt_block.append(item)
                    bt_state_tail.append(item)
                elif op in ("Tc", "Tw", "Ts"):
                    bt_block.append(item)
                    bt_state_tail.append(item)
                elif op == "gs" and args:
                    gso = gss.get(args[0])
                    if isinstance(gso, pikepdf.Dictionary):
                        if "/ca" in gso:
                            top["ca"] = float(gso["/ca"])
                        if "/CA" in gso:
                            top["CA"] = float(gso["/CA"])
                    bt_block.append(item)
                    bt_state_tail.append(item)
                elif op in ("g", "G"):
                    k = "fill" if op == "g" else "stroke"
                    top[f"{k}_cs"] = "Gray"
                    top[f"{k}_vals"] = [float(v) for v in args]
                    bt_block.append(item)
                    bt_state_tail.append(item)
                elif op in ("rg", "RG"):
                    k = "fill" if op == "rg" else "stroke"
                    top[f"{k}_cs"] = "RGB"
                    top[f"{k}_vals"] = [float(v) for v in args]
                    bt_block.append(item)
                    bt_state_tail.append(item)
                elif op in ("k", "K"):
                    k = "fill" if op == "k" else "stroke"
                    top[f"{k}_cs"] = "CMYK"
                    top[f"{k}_vals"] = [float(v) for v in args]
                    bt_block.append(item)
                    bt_state_tail.append(item)
                elif op in ("cs", "CS") and args:
                    k = "fill" if op == "cs" else "stroke"
                    top[f"{k}_cs"] = _colorspace_family(owner, args[0])
                    bt_block.append(item)
                    bt_state_tail.append(item)
                elif op in ("sc", "SC", "scn", "SCN"):
                    k = "fill" if op.islower() else "stroke"
                    top[f"{k}_vals"] = [float(v) for v in args if isinstance(v, (int, float, Decimal))]
                    bt_block.append(item)
                    bt_state_tail.append(item)
                elif op == "Tm" and len(args) == 6:
                    bt_tm = bt_tlm = tuple(float(v) for v in args)  # type: ignore[assignment]
                    bt_needs_tm_sync = False
                    bt_block.append(item)
                elif op in ("Td", "TD") and len(args) == 2:
                    if op == "TD":
                        top["tl"] = -float(args[1])
                    bt_tlm = bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, float(args[0]), float(args[1])), bt_tlm)
                    bt_needs_tm_sync = False
                    bt_block.append(item)
                elif op == "T*":
                    bt_tlm = bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -top["tl"]), bt_tlm)
                    bt_needs_tm_sync = False
                    bt_block.append(item)
                elif op in _TEXT_SHOW_OPS:
                    if op in ("'", '"'):
                        bt_tlm = bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -top["tl"]), bt_tlm)
                        bt_needs_tm_sync = False
                    tr_mode = int(top["tr"])
                    fill_vis = (tr_mode in (0, 2, 4, 6)) and (top["ca"] > 0.0) and (not _is_white_color(top["fill_cs"], top["fill_vals"]))
                    stroke_vis = (tr_mode in (1, 2, 5, 6)) and (top["CA"] > 0.0) and (not _is_white_color(top["stroke_cs"], top["stroke_vals"]))
                    is_invis_or_white = (not fill_vis) and (not stroke_vis)

                    fm = fmetas.get(top["tf_fn"] or "")
                    adv_em = _compute_show_op_adv_em(op, args, fm)
                    fs_abs = abs(float(top["tf_fs"]))
                    th_v = float(top["th"])
                    adv_real = adv_em * fs_abs * th_v
                    if adv_em <= 1e-6:
                        if op == "TJ" and args and isinstance(args[0], pikepdf.Array):
                            n_b = sum(len(bytes(e)) for e in args[0] if isinstance(e, pikepdf.String))
                        else:
                            str_op = args[-1] if (op == '"' and len(args) >= 3) else (args[0] if args else None)
                            n_b = len(bytes(str_op)) if isinstance(str_op, pikepdf.String) else 1
                        n_ch = max(1, n_b // 2) if (fm and fm.get("is_type0")) else max(1, n_b)
                        adv_est = n_ch * 0.6 * max(fs_abs, 1.0) * th_v
                    else:
                        adv_est = adv_real

                    m_txt_td = _mat_mul(_mat_mul(bt_tm, top["ctm"]), to_td)
                    fs_pad = max(fs_abs, 1.0)
                    tbox_td = _bbox_pts([
                        _apply_mat(m_txt_td, ux, uy)
                        for ux, uy in ((0.0, -0.3 * fs_pad), (adv_est, -0.3 * fs_pad), (0.0, 1.0 * fs_pad), (adv_est, 1.0 * fs_pad))
                    ])
                    if is_invis_or_white and _text_outside_or_crossing_trimmed(tbox_td):
                        changed = True
                        bt_pruned = True
                        bt_needs_tm_sync = True
                        pruned_count += 1
                    else:
                        if bt_needs_tm_sync:
                            bt_block.append(
                                pikepdf.ContentStreamInstruction([_pdf_num(v, 6) for v in bt_tm], pikepdf.Operator("Tm"))
                            )
                            bt_needs_tm_sync = False
                        bt_block.append(item)
                        bt_has_show = True
                    if abs(adv_real) > 1e-6:
                        bt_tm = _mat_mul((1.0, 0.0, 0.0, 1.0, adv_real, 0.0), bt_tm)
                elif op == "ET":
                    bt_block.append(item)
                    if bt_has_show:
                        top["out"].extend(bt_block)
                        top["has_draw"] = True
                        if bt_pruned:
                            top["pruned_here"] = True
                    else:
                        for st_it in bt_state_tail:
                            if not isinstance(st_it, pikepdf.ContentStreamInlineImage) and str(st_it.operator) in _STATE_PRESERVE_OPS:
                                top["out"].append(st_it)
                        top["pruned_here"] = True
                        changed = True
                    in_bt = False
                    bt_block = []
                    bt_state_tail = []
                else:
                    bt_block.append(item)
                continue

            if op == "q":
                stack.append(_mk_frame(top["ctm"], top))
                continue
            if op == "Q":
                pending_segs.clear()
                pending_insts.clear()
                pending_clip_op = None
                if len(stack) > 1:
                    done = stack.pop()
                    parent = stack[-1]
                    if done["has_draw"] or not done["pruned_here"]:
                        parent["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("q")))
                        parent["out"].extend(done["out"])
                        parent["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("Q")))
                        parent["has_draw"] = parent["has_draw"] or done["has_draw"]
                        parent["pruned_here"] = parent["pruned_here"] or done["pruned_here"]
                    else:
                        parent["pruned_here"] = True
                        changed = True
                continue
            if op == "cm" and len(args) == 6:
                top["ctm"] = _mat_mul([float(v) for v in args], top["ctm"])
                top["out"].append(item)
                continue
            if op == "gs" and args:
                gso = gss.get(args[0])
                if isinstance(gso, pikepdf.Dictionary):
                    if "/ca" in gso:
                        top["ca"] = float(gso["/ca"])
                    if "/CA" in gso:
                        top["CA"] = float(gso["/CA"])
                top["out"].append(item)
                continue
            if op == "Tr" and args:
                try:
                    top["tr"] = int(args[0])
                except (TypeError, ValueError):
                    pass
                top["out"].append(item)
                continue
            if op == "Tf" and len(args) >= 2:
                top["tf_fn"] = str(args[0])
                top["tf_fs"] = float(args[1])
                top["out"].append(item)
                continue
            if op == "TL" and args:
                top["tl"] = float(args[0])
                top["out"].append(item)
                continue
            if op == "Tz" and args:
                top["th"] = float(args[0]) / 100.0
                top["out"].append(item)
                continue
            if op in ("g", "G"):
                k = "fill" if op == "g" else "stroke"
                top[f"{k}_cs"] = "Gray"
                top[f"{k}_vals"] = [float(v) for v in args]
                top["out"].append(item)
                continue
            if op in ("rg", "RG"):
                k = "fill" if op == "rg" else "stroke"
                top[f"{k}_cs"] = "RGB"
                top[f"{k}_vals"] = [float(v) for v in args]
                top["out"].append(item)
                continue
            if op in ("k", "K"):
                k = "fill" if op == "k" else "stroke"
                top[f"{k}_cs"] = "CMYK"
                top[f"{k}_vals"] = [float(v) for v in args]
                top["out"].append(item)
                continue
            if op in ("cs", "CS") and args:
                k = "fill" if op == "cs" else "stroke"
                top[f"{k}_cs"] = _colorspace_family(owner, args[0])
                top["out"].append(item)
                continue
            if op in ("sc", "SC", "scn", "SCN"):
                k = "fill" if op.islower() else "stroke"
                top[f"{k}_vals"] = [float(v) for v in args if isinstance(v, (int, float, Decimal))]
                top["out"].append(item)
                continue
            if op in _PATH_BUILD_OPS:
                pending_segs.append((op, [float(v) for v in args]))
                pending_insts.append(item)
                continue
            if op in ("W", "W*"):
                pending_clip_op = op
                continue

            if op == "sh":
                # A shading paints without consuming a path. Treat it as drawing so a
                # Form whose only painting operator is `sh` is never pruned as empty
                # (consistent with the `sh` handling at the other content-stream walkers).
                top["out"].extend(pending_insts)
                if pending_clip_op:
                    top["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator(pending_clip_op)))
                top["out"].append(item)
                top["has_draw"] = True
                pending_segs.clear()
                pending_insts.clear()
                pending_clip_op = None
                continue

            if op == "n" or op in _PAINT_ALL_OPS:
                if op in _PAINT_FILL_OPS and not pending_clip_op and pending_segs:
                    m_td = _mat_mul(top["ctm"], to_td)
                    pts_td: List[Tuple[float, float]] = []
                    for p_op, nums in pending_segs:
                        if p_op == "re" and len(nums) == 4:
                            rx, ry, rw_p, rh_p = nums
                            for cx, cy in ((rx, ry), (rx + rw_p, ry), (rx, ry + rh_p), (rx + rw_p, ry + rh_p)):
                                pts_td.append(_apply_mat(m_td, cx, cy))
                        else:
                            for j in range(0, len(nums) - 1, 2):
                                pts_td.append(_apply_mat(m_td, nums[j], nums[j + 1]))
                    pbox_td = _bbox_pts(pts_td)
                    is_invis_fill = top["ca"] <= 0.0
                    is_white_rect = (
                        pbox_td is not None
                        and _is_orthogonal_rect(pending_segs, m_td)
                        and _is_white_color(top["fill_cs"], top["fill_vals"])
                    )
                    if (is_invis_fill or is_white_rect) and _extend_out_of_crop_td(pbox_td):
                        inter_td = _rect_intersect(pbox_td, eff_crop_td) if pbox_td else None
                        is_axis_aligned = (
                            (abs(m_td[1]) < 1e-6 and abs(m_td[2]) < 1e-6)
                            or (abs(m_td[0]) < 1e-6 and abs(m_td[3]) < 1e-6)
                        )
                        inv_m = _mat_inv(m_td)
                        if (
                            not is_invis_fill
                            and inter_td is not None
                            and _rect_area(inter_td) > 1e-4
                            and is_axis_aligned
                            and inv_m is not None
                        ):
                            l0 = _apply_mat(inv_m, inter_td[0], inter_td[1])
                            l1 = _apply_mat(inv_m, inter_td[2], inter_td[3])
                            lx0, ly0 = min(l0[0], l1[0]), min(l0[1], l1[1])
                            lw_c, lh_c = max(l0[0], l1[0]) - lx0, max(l0[1], l1[1]) - ly0
                            top["out"].append(
                                pikepdf.ContentStreamInstruction(
                                    [_pdf_num(lx0, 6), _pdf_num(ly0, 6), _pdf_num(lw_c, 6), _pdf_num(lh_c, 6)],
                                    pikepdf.Operator("re"),
                                )
                            )
                            top["out"].append(item)
                            top["has_draw"] = True
                        else:
                            top["pruned_here"] = True
                        changed = True
                        pruned_count += 1
                        pending_segs.clear()
                        pending_insts.clear()
                        pending_clip_op = None
                        continue

                top["out"].extend(pending_insts)
                if pending_clip_op:
                    top["out"].append(pikepdf.ContentStreamInstruction([], pikepdf.Operator(pending_clip_op)))
                    top["has_draw"] = True
                top["out"].append(item)
                if op in _PAINT_ALL_OPS:
                    top["has_draw"] = True
                pending_segs.clear()
                pending_insts.clear()
                pending_clip_op = None
                continue

            if op == "Do" and args:
                pending_segs.clear()
                pending_insts.clear()
                pending_clip_op = None
                xo = xos.get(args[0])
                if not isinstance(xo, pikepdf.Stream):
                    top["out"].append(item)
                    top["has_draw"] = True
                    continue
                stype = str(xo.get("/Subtype", ""))
                if stype == "/Image":
                    m_td = _mat_mul(top["ctm"], to_td)
                    ibb_td = _bbox_pts([_apply_mat(m_td, u, v) for u, v in ((0, 0), (1, 0), (0, 1), (1, 1))])
                    xref = xo.objgen[0] if xo.objgen != (0, 0) else 0
                    if (xref in white_image_xrefs or top["ca"] <= 0.0) and _extend_out_of_crop_td(ibb_td):
                        changed = True
                        top["pruned_here"] = True
                        pruned_count += 1
                        continue
                    top["out"].append(item)
                    top["has_draw"] = True
                    continue
                if stype == "/Form":
                    og = xo.objgen
                    if og != (0, 0) and og in visited_stack:
                        top["out"].append(item)
                        top["has_draw"] = True
                        continue
                    fm = _get_matrix(xo, "/Matrix")
                    fctm = _mat_mul(fm, top["ctm"])
                    ckey = (og, tuple(round(v, 3) for v in fctm))
                    if og != (0, 0) and ckey in clone_cache:
                        cached_form, sub_ch, sub_dr = clone_cache[ckey]
                    else:
                        cform = _clone_stream_in_pdf(spdf, xo)
                        if "/Resources" in cform and isinstance(cform["/Resources"], pikepdf.Dictionary):
                            cform["/Resources"] = pikepdf.Dictionary(cform["/Resources"])
                        if og != (0, 0):
                            visited_stack.add(og)
                        try:
                            sub_b, sub_ch, sub_dr = prune_owner(
                                cform, False, fctm, depth + 1, fdict, gss, visited_stack
                            )
                        finally:
                            if og != (0, 0):
                                visited_stack.discard(og)
                        if sub_ch and sub_dr:
                            cform.write(sub_b)
                            cached_form = cform
                        else:
                            cached_form = xo
                        if og != (0, 0):
                            clone_cache[ckey] = (cached_form, sub_ch, sub_dr)

                    if not sub_dr:
                        changed = True
                        top["pruned_here"] = True
                        pruned_count += 1
                        continue
                    if sub_ch:
                        changed = True
                        top["pruned_here"] = True
                        if xos_w is None:
                            xos_w = _unshared_xobject_dict(owner)
                        prn_nm, prn_counter = _next_unique_name(xos_w, "TrimFm", prn_counter)
                        xos_w[prn_nm] = cached_form
                        top["out"].append(pikepdf.ContentStreamInstruction([prn_nm], pikepdf.Operator("Do")))
                        top["has_draw"] = True
                        continue
                    top["out"].append(item)
                    top["has_draw"] = True
                    continue

                top["out"].append(item)
                top["has_draw"] = True
                continue

            top["out"].append(item)

        if not changed:
            return b"", False, stack[0]["has_draw"]
        bs = pikepdf.unparse_content_stream(stack[0]["out"])
        if is_page:
            page.obj["/Contents"] = spdf.make_stream(bs)
        return bs, True, stack[0]["has_draw"]

    prune_owner(page.obj, True, _MAT_ID, 0, None, None, set())
    return pruned_count


# ---------------------------------------------------------------------------
# Reflow-aware layout: per-panel reflow specs, matched by PDF STEM
# ---------------------------------------------------------------------------

#: Keys a reflow spec's PDF paths may live under.  `output_pdf` / `audit_json`
#: name the ARTEFACT and are therefore STRONG match keys; `source_pdf` names
#: the sheet a panel was cut from and is only a WEAK fallback, because several
#: panels may legitimately share one source sheet.
_REFLOW_SPEC_STRONG_KEYS = ("output_pdf", "audit_json")
_REFLOW_SPEC_WEAK_KEYS = ("source_pdf",)

#: The suffix that marks a GATED panel artefact (see `_reflow_gate_target`).
_REFLOW_GATED_SUFFIX = ".gated"


def _pdf_stem(path: str) -> str:
    """Basename of a path without its extension."""
    return os.path.splitext(os.path.basename(str(path)))[0]


def _panel_match_stems(pdf_path: str) -> List[str]:
    """Stems a panel PDF may be matched by, most specific first.

    A gated artefact (`<stem>.gated.pdf`) is matched by BOTH its gated stem
    and the `.gated`-stripped stem, because the engine names the audit after
    the UNGATED output.
    """
    stem = _pdf_stem(pdf_path)
    out: List[str] = []
    if stem.endswith(_REFLOW_GATED_SUFFIX):
        out.append(stem[: -len(_REFLOW_GATED_SUFFIX)])
    out.append(stem)
    return out


def _reflow_spec_match_stems(spec: Dict[str, Any]) -> List[str]:
    """Stems a reflow spec can be matched by, in priority order."""
    out: List[str] = []
    for key in _REFLOW_SPEC_STRONG_KEYS + _REFLOW_SPEC_WEAK_KEYS:
        val = spec.get(key)
        if isinstance(val, str) and val.strip():
            stem = _pdf_stem(val)
            if stem and stem not in out:
                out.append(stem)
    return out


def _load_reflow_spec_file(path: str) -> Dict[str, Any]:
    """Load a reflow spec JSON, read-only, with an actionable error."""
    p = os.path.abspath(str(path))
    if not os.path.isfile(p):
        raise ValueError(f"Reflow spec not found: {p}")
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError(f"Reflow spec unreadable ({p}): {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Reflow spec must be a JSON object: {p}")
    return data


def _reflow_spec_source_cell(spec: Dict[str, Any]) -> Tuple[float, float, float, float]:
    """The `source_cell_td` of a reflow spec, validated.

    This rectangle is the panel's NATURAL geometry: the aspect a re-cast
    preserves, because a re-cast may never change a panel's aspect.
    """
    cell = spec.get("source_cell_td")
    if not isinstance(cell, (list, tuple)) or len(cell) < 4:
        raise ValueError("Reflow spec has no usable `source_cell_td` (four numbers).")
    try:
        x0, y0, x1, y1 = (float(v) for v in cell[:4])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Reflow spec `source_cell_td` is not numeric: {cell!r}") from exc
    if not (x1 > x0 and y1 > y0):
        raise ValueError(f"Reflow spec `source_cell_td` is degenerate: {cell!r}")
    return (x0, y0, x1, y1)


def _index_reflow_specs_by_stem(spec_paths: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """Index reflow specs by every stem they may be matched by.

    Two specs that claim the SAME STRONG stem are a hard error: the planner
    would have to pick one, and picking silently is exactly the failure mode
    this feature exists to remove.  A WEAK stem (the source sheet) may be
    shared, and is only used when no strong match exists and exactly one spec
    claims it.
    """
    index: Dict[str, Dict[str, Any]] = {}
    weak: Dict[str, List[Dict[str, Any]]] = {}
    for sp_path in spec_paths:
        data = _load_reflow_spec_file(sp_path)
        entry = {"path": os.path.abspath(str(sp_path)), "spec": data}
        strong_stems: List[str] = []
        for key in _REFLOW_SPEC_STRONG_KEYS:
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                stem = _pdf_stem(val)
                if stem and stem not in strong_stems:
                    strong_stems.append(stem)
        if not strong_stems:
            raise ValueError(
                f"Reflow spec `{entry['path']}` declares no `output_pdf`/`audit_json` a panel "
                f"could be matched by."
            )
        for stem in strong_stems:
            if stem in index:
                raise ValueError(
                    f"Ambiguous reflow specs: `{index[stem]['path']}` and `{entry['path']}` both "
                    f"claim panel stem `{stem}`. One panel must have exactly one reflow spec."
                )
            index[stem] = entry
        for key in _REFLOW_SPEC_WEAK_KEYS:
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                stem = _pdf_stem(val)
                if stem and stem not in strong_stems:
                    weak.setdefault(stem, []).append(entry)
    for stem, entries in weak.items():
        if len(entries) == 1:
            index.setdefault(stem, entries[0])
    return index


def run_plan_layout(
    cfg: Dict[str, Any],
    *,
    layout_mode: Optional[str] = None,
    spec_path: Optional[str] = None,
    panel_specs: Optional[Sequence[str]] = None,
    page_size_pt: Optional[Tuple[float, float]] = None,
    margin_pt: Optional[float] = None,
    col_gap_mm: Optional[float] = None,
    row_gap_mm: Optional[float] = None,
    layout_out: Optional[str] = None,
    trim_outer_whitespace: Optional[bool] = None,
    reflow_specs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Exact O(N^3) ordered-partition DP solver for Justified Row Packing (`compose --spec` compatible).

    In REFLOW-AWARE mode (`reflow_specs`), every panel's natural aspect comes
    from its reflow spec's `source_cell_td` instead of the delivered PDF's
    MediaBox, because a re-cast may never change a panel's aspect: the
    planner places the panel in a cell of the panel's OWN aspect and the
    per-panel re-cast then fills that cell isotropically.  The font filters
    are neutralised in that mode, because the re-cast re-typesets the text at
    fixed point sizes instead of scaling it.
    """
    lcfg = _get_layout_cfg(cfg)
    tcfg = cfg.get("typography", {})
    hard_min_font = float(tcfg.get("hard_min_pt", 6.0))
    min_solo_aspect = float(lcfg.get("min_solo_panel_aspect", 2.0))
    max_font_ratio = float(lcfg.get("max_cross_panel_font_ratio", 1.25))
    min_row_fill = float(lcfg.get("min_row_fill_ratio", 0.88))
    side_leg_max = float(lcfg.get("side_legend_max_plot_fraction", 0.65))
    trim_pad_pt = float(lcfg.get("trim_pad_pt", 1.75))

    spec_obj: Dict[str, Any] = {}
    raw_panels: List[Dict[str, Any]] = []
    if spec_path:
        with open(spec_path, "r", encoding="utf-8") as fh:
            spec_obj = json.load(fh)
        for item in spec_obj.get("panels", []):
            if isinstance(item, str):
                raw_panels.append(_parse_plan_panel_spec(item))
            else:
                d = dict(item)
                pt = str(d.get("panel_type", d.get("type", "plot"))).lower()
                if pt not in ("plot", "diagram"):
                    raise ValueError(f"Invalid panel_type `{pt}` in spec.")
                d["panel_type"] = pt
                raw_panels.append(d)
    for raw_p in (panel_specs or ()):
        raw_panels.append(_parse_plan_panel_spec(raw_p))

    if not raw_panels:
        raise ValueError("Missing panels: supply `--spec` JSON or at least one `--panel`.")

    # Reflow-aware mode: one reflow spec per panel, matched by PDF STEM.
    reflow_index: Dict[str, Dict[str, Any]] = {}
    if reflow_specs:
        reflow_index = _index_reflow_specs_by_stem(reflow_specs)
    reflow_aware = bool(reflow_index)

    eff_mode = str(layout_mode or spec_obj.get("layout_mode") or "").lower()
    if eff_mode not in ("main", "supp"):
        raise ValueError("Missing or invalid `layout_mode`: pass `--layout-mode main|supp` or set `layout_mode` in `--spec`.")

    if trim_outer_whitespace is not None:
        eff_trim = bool(trim_outer_whitespace)
    elif spec_obj.get("trim_outer_whitespace") is not None:
        eff_trim = bool(spec_obj["trim_outer_whitespace"])
    else:
        eff_trim = bool(lcfg.get("trim_outer_whitespace", True))

    default_margin_pt = float(lcfg.get("page_margin_mm", 15.0)) * MM_TO_PT
    if margin_pt is not None:
        eff_margin = float(margin_pt)
    elif spec_obj.get("margin_pt") is not None:
        eff_margin = float(spec_obj["margin_pt"])
    else:
        eff_margin = default_margin_pt
    if eff_margin < 0.0:
        raise ValueError(f"margin_pt must be >= 0, got {eff_margin}.")

    eff_col_gap_mm = float(col_gap_mm) if col_gap_mm is not None else float(spec_obj.get("col_gap_mm", lcfg.get("col_gap_mm", 5.0)))
    eff_row_gap_mm = float(row_gap_mm) if row_gap_mm is not None else float(spec_obj.get("row_gap_mm", lcfg.get("row_gap_mm", 6.0)))
    col_gap_pt = max(0.0, eff_col_gap_mm * MM_TO_PT)
    row_gap_pt = max(0.0, eff_row_gap_mm * MM_TO_PT)

    eff_page_size: Optional[Tuple[float, float]] = page_size_pt
    if eff_page_size is None and spec_obj.get("page_size_pt"):
        ps = spec_obj["page_size_pt"]
        eff_page_size = (float(ps[0]), float(ps[1]))

    default_page_w = (float(lcfg.get("page_print_width_mm", 180.0)) + 2.0 * float(lcfg.get("page_margin_mm", 15.0))) * MM_TO_PT
    page_w = float(eff_page_size[0]) if eff_page_size is not None else default_page_w
    w_print = page_w - 2.0 * eff_margin
    if w_print <= 1e-6:
        raise ValueError(f"Printable width W_print={w_print:.2f}pt <= 0 (page_w={page_w:.2f}pt, margin_pt={eff_margin:.2f}pt).")

    cfg_max_h_pt = float(lcfg.get("max_page_height_mm", 257.0)) * MM_TO_PT
    if eff_page_size is not None:
        if float(eff_page_size[1]) <= 2.0 * eff_margin + 1e-6:
            raise ValueError(f"Page height {eff_page_size[1]:.2f}pt <= 2 * margin ({2.0 * eff_margin:.2f}pt).")
        max_avail_h_pt = min(float(eff_page_size[1]) - 2.0 * eff_margin, cfg_max_h_pt)
    else:
        max_avail_h_pt = cfg_max_h_pt

    if layout_out:
        _distinct_targets([spec_path, *(reflow_specs or ()), *(r["pdf"] for r in raw_panels)], [layout_out])
        ensure_writable_target(layout_out)

    side_leg_lvl = str(((lcfg.get("policy") or {}).get(eff_mode) or {}).get("side_legend_disguised_fill", "error")).lower()
    pre_bottlenecks: List[Dict[str, Any]] = []

    # Measure native/trimmed panel geometry, typography, and pre-flight plot side-legend policy
    panels: List[Dict[str, Any]] = []
    # One reflow spec describes ONE source panel, so two panels resolving to
    # the SAME spec is a hard error: the second panel would silently inherit
    # the first panel's natural aspect (the spec side is already guarded by
    # `_index_reflow_specs_by_stem`).
    reflow_claimed: Dict[str, int] = {}
    for idx, rp in enumerate(raw_panels):
        pdf_p = str(rp["pdf"])
        if not os.path.exists(pdf_p):
            raise FileNotFoundError(f"Panel PDF not found: {pdf_p}")
        with pikepdf.open(pdf_p) as spdf:
            _check_panel_count(spdf, pdf_p)
            _, pw_nat, ph_nat = _pdf_user_to_topdown_mat(spdf.pages[0].obj)
        prims = _extract_panel_layout_primitives(pdf_p, page_idx=0, cfg=cfg)
        spans = prims["text_spans"]

        crop_td: Optional[Tuple[float, float, float, float]] = None
        is_trimmed = False
        if eff_trim:
            crop_td, _, is_trimmed = _compute_trimmed_content_box_td(
                pdf_p, cfg, page_idx=0, pad_pt=trim_pad_pt, prims=prims
            )
            pw_use = float(crop_td[2] - crop_td[0]) if is_trimmed else float(pw_nat)
            ph_use = float(crop_td[3] - crop_td[1]) if is_trimmed else float(ph_nat)
        else:
            pw_use, ph_use = float(pw_nat), float(ph_nat)

        pan_type = str(rp.get("panel_type", "plot")).lower()
        if pan_type == "plot":
            nw_imgs, white_xrefs_pre = _extract_nonwhite_raster_boxes_td(
                pdf_p, 0, pw_nat, ph_nat, prims["image_boxes"]
            )
            audit_ink = prims["ink_items"]
            if white_xrefs_pre:
                # Filter 100%-white backdrop images before side-legend audit
                audit_ink = [it for it in prims["ink_items"] if it.get("kind") != "image"] + [
                    {"bbox": rb, "kind": "image", "is_stroke": False, "is_fill": True} for rb in nw_imgs
                ]
            src_audit = _audit_panel_plot_layout(
                prims["axis_boxes"],
                audit_ink,
                spans,
                panel_type="plot",
                side_legend_max_plot_fraction=side_leg_max,
            )
            if src_audit["side_legend"] and side_leg_lvl == "error":
                pre_bottlenecks.append({
                    "panel_index": idx,
                    "pdf": pdf_p,
                    "reason": "side_legend_disguised_fill",
                    "detail": (
                        f"Plot panel {idx + 1} (`{os.path.basename(pdf_p)}`) exhibits side-legend disguised fill "
                        f"(axis/content={src_audit['plot_fill_ratio']:.3f} < {side_leg_max:.2f}; {src_audit['side_legend_detail']})."
                    ),
                })

        spans_eff = [
            sp for sp in spans
            if not ((sp.get("is_invisible") or sp.get("is_white")) and is_trimmed and crop_td is not None and not _rects_touch(sp["bbox"], crop_td, tol=0.5))
        ]
        non_formula = [sp["sz"] for sp in spans_eff if not sp["is_formula"]]
        reg_sizes = [sp["sz"] for sp in spans_eff if sp["style"] == "regular"]
        f_min_i = float(min(non_formula)) if non_formula else None
        f_med_i = float(statistics.median(reg_sizes)) if reg_sizes else None
        info: Dict[str, Any] = {
            "index": idx,
            "pdf": pdf_p,
            "panel_type": pan_type,
            "w": pw_use,
            "h": ph_use,
            "native_size_pt": [round(float(pw_nat), 4), round(float(ph_nat), 4)],
            "trimmed": bool(is_trimmed),
            "r": pw_use / max(1e-6, ph_use),
            "f_min": f_min_i,
            "f_med": f_med_i,
            "reg_count": len(reg_sizes),
        }
        if is_trimmed and crop_td is not None and not reflow_aware:
            info["crop_td"] = [round(float(v), 4) for v in crop_td]
        if reflow_aware:
            # The panel's NATURAL geometry is the re-cast source cell: a
            # re-cast preserves the aspect, so the planner must place the
            # panel in a cell of that aspect instead of the delivered
            # MediaBox's.  The delivered PDF's own size becomes irrelevant for
            # the placement (the re-cast fills the cell isotropically).
            hit: Optional[Dict[str, Any]] = None
            for cand in _panel_match_stems(pdf_p):
                if cand in reflow_index:
                    hit = reflow_index[cand]
                    break
            if hit is None:
                raise ValueError(
                    f"REFLOW-AWARE REFUSED: no reflow spec matches panel "
                    f"`{os.path.basename(pdf_p)}` (stem `{_pdf_stem(pdf_p)}`). Every panel needs "
                    f"its own reflow spec in reflow-aware mode; the planner never guesses a "
                    f"panel's natural aspect."
                )
            if hit["path"] in reflow_claimed:
                raise ValueError(
                    f"REFLOW-AWARE REFUSED: duplicate panel basename. Panel "
                    f"`{os.path.basename(pdf_p)}` and panel index "
                    f"{reflow_claimed[hit['path']]} both resolve to the reflow spec "
                    f"`{hit['path']}`. One spec describes one source panel, so the two panels "
                    f"cannot be told apart by their spec; rename one of them."
                )
            reflow_claimed[hit["path"]] = idx
            cell = _reflow_spec_source_cell(hit["spec"])
            src_w = cell[2] - cell[0]
            src_h = cell[3] - cell[1]
            info["w"] = src_w
            info["h"] = src_h
            info["r"] = src_w / src_h
            info["natural_aspect"] = info["r"]
            info["source_cell_td"] = [round(float(v), 4) for v in cell]
            info["reflow_spec"] = hit["path"]
            info["reflow_aware"] = True
            # The delivered PDF's trim state says nothing about the re-cast
            # panel, and a `crop_td` would make `compose` crop the re-cast
            # cell a second time.
            info["trimmed"] = False
            info.pop("crop_td", None)
        for opt_k in ("panel_id", "label", "label_x_pt", "label_y_pt", "label_size_pt", "label_bold"):
            if opt_k in rp:
                info[opt_k] = rp[opt_k]
        panels.append(info)

    if pre_bottlenecks:
        return {
            "version": "1.3.2",
            "status": "INFEASIBLE",
            "feasible": False,
            "layout_mode": eff_mode,
            "trim_outer_whitespace": bool(eff_trim),
            "page_size_pt": [round(page_w, 4), round(eff_page_size[1] if eff_page_size else (max_avail_h_pt + 2.0 * eff_margin), 4)],
            "margin_pt": round(eff_margin, 4),
            "print_width_pt": round(w_print, 4),
            "max_available_height_pt": round(max_avail_h_pt, 4),
            "bottlenecks": pre_bottlenecks,
            "error": "; ".join(b["detail"] for b in pre_bottlenecks),
        }

    n = len(panels)

    # Precompute valid justified rows [a, b)
    row_table: Dict[Tuple[int, int], Dict[str, Any]] = {}
    cand_f_lows: Set[float] = set()

    for a in range(n):
        for b in range(a + 1, n + 1):
            k = b - a
            if k == 1:
                if panels[a]["r"] < min_solo_aspect - 1e-6:
                    continue
            w_rem = w_print - (k - 1) * col_gap_pt
            if w_rem <= 1e-6:
                continue
            sum_r = sum(panels[m]["r"] for m in range(a, b))
            h_row = w_rem / sum_r
            scales = [h_row / panels[m]["h"] for m in range(a, b)]
            # Font filter #1: the hard 6.0 pt floor.  Neutralised in
            # reflow-aware mode: the re-cast re-typesets the text at the
            # spec's fixed point sizes, so the DELIVERED PDF's scaled font
            # size says nothing about the placed panel.
            if not reflow_aware and any(panels[m]["f_min"] is not None and (panels[m]["f_min"] * scales[m - a]) < hard_min_font - 1e-6 for m in range(a, b)):
                continue
            f_meds = [panels[m]["f_med"] * scales[m - a] for m in range(a, b) if panels[m]["f_med"] is not None]
            if f_meds:
                f_rmin = min(f_meds)
                f_rmax = max(f_meds)
                # Font filter #2: the row's cross-panel font ratio.  The
                # `f_meds` are still kept so the solution's font ratio stays
                # reportable and comparable across sweeps; only the REJECTION
                # is neutralised.
                if not reflow_aware and f_rmax > max_font_ratio * f_rmin + 1e-6:
                    continue
                if not reflow_aware:
                    cand_f_lows.add(round(f_rmin, 6))
                    cand_f_lows.add(round(f_rmax / max_font_ratio, 6))
            else:
                f_rmin = None
                f_rmax = None
            row_table[(a, b)] = {
                "a": a,
                "b": b,
                "h_row": h_row,
                "scales": scales,
                "f_min_row": f_rmin,
                "f_max_row": f_rmax,
                "f_meds": f_meds,
                "centered": False,
            }

    # Add last-panel candidates for supp centered matched-scale fallback
    if eff_mode == "supp" and panels[-1]["r"] < min_solo_aspect - 1e-6 and panels[-1]["f_med"] is not None and not reflow_aware:
        pm_last = panels[-1]
        s_min_l = (hard_min_font / pm_last["f_min"]) if pm_last["f_min"] is not None else 0.0
        s_max_l = min(w_print / pm_last["w"], max_avail_h_pt / pm_last["h"])
        if s_min_l <= s_max_l + 1e-6:
            cand_f_lows.add(round(pm_last["f_med"] * max(1.0, s_min_l), 6))
            if pm_last["f_min"] is not None:
                cand_f_lows.add(round(pm_last["f_med"] * s_min_l, 6))
            cand_f_lows.add(round(pm_last["f_med"] * s_max_l / max_font_ratio, 6))

    # In reflow-aware mode the font filters are neutralised, so the sweep runs
    # exactly once with `f_low=None` (no font lower bound to honour).
    sweep_vals: List[Optional[float]] = (
        [None] if reflow_aware else (sorted(cand_f_lows) if cand_f_lows else [None])
    )

    best_feasible: Optional[Dict[str, Any]] = None
    best_unbounded: Optional[Dict[str, Any]] = None

    def solve_for_f_low(f_low: Optional[float], enforce_height: bool) -> Optional[Dict[str, Any]]:
        # dp[b] = (height, scale_dev, row_segments)
        dp: List[Optional[Tuple[float, float, List[Dict[str, Any]]]]] = [None] * (n + 1)
        dp[0] = (0.0, 0.0, [])

        def _better(
            cand_h: float,
            cand_dev: float,
            cur: Optional[Tuple[float, float, List[Dict[str, Any]]]],
        ) -> bool:
            """Is the candidate partition better than the incumbent?"""
            if cur is None:
                return True
            if reflow_aware:
                # Reflow-aware objective: keep the RE-CAST scale as close to
                # 1.0 as possible.  Every panel is re-cast into its cell, so a
                # cell far from the panel's natural source-cell size means a
                # heavy re-cast; the total page height is only the tie-break.
                if cand_dev < cur[1] - 1e-9:
                    return True
                return abs(cand_dev - cur[1]) <= 1e-9 and cand_h < cur[0] - 1e-6
            if cand_h < cur[0] - 1e-6:
                return True
            return abs(cand_h - cur[0]) <= 1e-6 and cand_dev < cur[1]

        for b in range(1, n + 1):
            for a in range(b):
                prev = dp[a]
                if prev is None:
                    continue
                rt = row_table.get((a, b))
                if rt is not None:
                    if f_low is not None and rt["f_min_row"] is not None:
                        if rt["f_min_row"] < f_low - 1e-5 or rt["f_max_row"] > max_font_ratio * f_low + 1e-5:
                            continue
                    cand_h = prev[0] + rt["h_row"] + (row_gap_pt if a > 0 else 0.0)
                    if enforce_height and cand_h > max_avail_h_pt + 1e-5:
                        continue
                    cand_dev = prev[1] + sum((s - 1.0) ** 2 for s in rt["scales"])
                    cur = dp[b]
                    if _better(cand_h, cand_dev, cur):
                        dp[b] = (cand_h, cand_dev, prev[2] + [rt])

        # Special supp odd last panel (a = n-1, b = n) when r_{n-1} < 2.0
        if eff_mode == "supp" and panels[-1]["r"] < min_solo_aspect - 1e-6 and dp[n - 1] is not None:
            prev = dp[n - 1]
            pm_last = panels[-1]
            h_gap = row_gap_pt if (n - 1) > 0 else 0.0
            h_rem = (max_avail_h_pt - prev[0] - h_gap) if enforce_height else 1e9
            s_max_w = w_print / pm_last["w"]
            s_max_h = h_rem / pm_last["h"]
            s_cap = min(s_max_w, s_max_h)
            s_min = (hard_min_font / pm_last["f_min"]) if pm_last["f_min"] is not None else 0.0
            if reflow_aware:
                # The matched-scale rationale ("keep the last panel's font size
                # in line with the previous rows") does not survive the
                # re-cast: every panel is re-typeset at its own fixed point
                # sizes, so the delivered PDF's font metrics do not describe
                # the placed panel.  The last panel therefore takes the
                # LARGEST cell the page allows.
                s_min = 0.0
            if s_cap > 0.0 and s_min <= s_cap + 1e-6:
                prev_scales = [sc for seg in prev[2] for sc in seg["scales"]]
                prev_fmeds = [fv for seg in prev[2] for fv in seg["f_meds"]]
                s_chosen: Optional[float] = None
                if reflow_aware:
                    s_chosen = s_cap
                elif n == 1:
                    s_chosen = min(s_cap, max(1.0, s_min))
                elif pm_last["f_med"] is not None:
                    f_lo_b = f_low if f_low is not None else (min(prev_fmeds) if prev_fmeds else pm_last["f_med"])
                    f_hi_b = max_font_ratio * f_lo_b
                    if prev_fmeds:
                        f_lo_b = max(f_lo_b, max(prev_fmeds) / max_font_ratio)
                        f_hi_b = min(f_hi_b, min(prev_fmeds) * max_font_ratio)
                    s_lo = max(s_min, f_lo_b / pm_last["f_med"])
                    s_hi = min(s_cap, f_hi_b / pm_last["f_med"])
                    if s_lo <= s_hi + 1e-6:
                        target_s = (float(statistics.median(prev_fmeds)) / pm_last["f_med"]) if prev_fmeds else 1.0
                        s_chosen = min(max(s_lo, target_s), max(s_lo, s_hi))
                else:
                    target_s = float(statistics.median(prev_scales)) if prev_scales else 1.0
                    s_chosen = min(s_cap, max(s_min, target_s))

                if s_chosen is not None:
                    h_last = s_chosen * pm_last["h"]
                    cand_h = prev[0] + h_gap + h_last
                    if (not enforce_height) or (cand_h <= max_avail_h_pt + 1e-5):
                        f_med_last = [pm_last["f_med"] * s_chosen] if pm_last["f_med"] is not None else []
                        last_seg = {
                            "a": n - 1,
                            "b": n,
                            "h_row": h_last,
                            "scales": [s_chosen],
                            "f_min_row": f_med_last[0] if f_med_last else None,
                            "f_max_row": f_med_last[0] if f_med_last else None,
                            "f_meds": f_med_last,
                            "centered": True,
                        }
                        cand_dev = prev[1] + (s_chosen - 1.0) ** 2
                        cur = dp[n]
                        if _better(cand_h, cand_dev, cur):
                            dp[n] = (cand_h, cand_dev, prev[2] + [last_seg])

        sol = dp[n]
        if sol is None:
            return None
        tot_h, tot_dev, segs = sol
        all_f = [fv for seg in segs for fv in seg["f_meds"]]
        fr = (max(all_f) / max(1e-6, min(all_f))) if len(all_f) >= 2 else 1.0
        # Font filter #3: the solution-wide cross-panel font ratio.
        if not reflow_aware and len(all_f) >= 2 and fr > max_font_ratio + 1e-5:
            return None
        return {
            "total_height_pt": tot_h,
            "scale_dev": tot_dev,
            "font_ratio": fr,
            "segs": segs,
            "all_f": all_f,
        }

    for f_low in sweep_vals:
        sol_f = solve_for_f_low(f_low, enforce_height=True)
        if sol_f is not None:
            if reflow_aware:
                # The font ratio is derived from the DELIVERED PDFs' median
                # fonts, which the re-cast replaces, so it cannot rank the
                # candidates here.  The re-cast scale deviation leads.
                score = (round(sol_f["scale_dev"], 6), round(sol_f["total_height_pt"], 4))
            else:
                score = (round(sol_f["font_ratio"], 4), round(sol_f["scale_dev"], 6), round(sol_f["total_height_pt"], 4))
            if best_feasible is None or score < best_feasible["score"]:
                best_feasible = {**sol_f, "score": score}
        elif best_unbounded is None:
            sol_u = solve_for_f_low(f_low, enforce_height=False)
            if sol_u is not None:
                best_unbounded = sol_u

    if best_feasible is None:
        # Build fail-closed bottleneck diagnostics using structurally valid partitions
        struct_rows: List[Tuple[int, int, List[float]]] = []
        for a in range(n):
            for b in range(a + 1, n + 1):
                k = b - a
                if k == 1:
                    if eff_mode == "main" and panels[a]["r"] < min_solo_aspect - 1e-6:
                        continue
                    if eff_mode == "supp" and b < n and panels[a]["r"] < min_solo_aspect - 1e-6:
                        continue
                w_rem = w_print - (k - 1) * col_gap_pt
                if w_rem <= 1e-6:
                    continue
                if k == 1 and eff_mode == "supp" and b == n and panels[a]["r"] < min_solo_aspect - 1e-6:
                    s_cap_l = min(w_print / panels[a]["w"], max_avail_h_pt / panels[a]["h"])
                    struct_rows.append((a, b, [s_cap_l]))
                else:
                    h_r = w_rem / sum(panels[m]["r"] for m in range(a, b))
                    struct_rows.append((a, b, [h_r / panels[m]["h"] for m in range(a, b)]))

        reach_l = [False] * (n + 1)
        reach_l[0] = True
        for a, b, _ in struct_rows:
            if reach_l[a]:
                reach_l[b] = True
        reach_r = [False] * (n + 1)
        reach_r[n] = True
        for a, b, _ in reversed(struct_rows):
            if reach_r[b]:
                reach_r[a] = True

        s_struct_max: List[Optional[float]] = [None] * n
        for a, b, sc_list in struct_rows:
            if reach_l[a] and reach_r[b]:
                for m in range(a, b):
                    sc_m = sc_list[m - a]
                    s_struct_max[m] = sc_m if s_struct_max[m] is None else max(s_struct_max[m], sc_m)

        bottlenecks: List[Dict[str, Any]] = []
        for pm in panels:
            idx_m = pm["index"]
            max_s = s_struct_max[idx_m] if s_struct_max[idx_m] is not None else (w_print / pm["w"])
            if pm["f_min"] is not None and pm["f_min"] * max_s < hard_min_font - 1e-6:
                bottlenecks.append({
                    "panel_index": idx_m,
                    "pdf": pm["pdf"],
                    "reason": "min_font_floor",
                    "detail": f"Even at max structural scale (s={max_s:.3f}), min font {pm['f_min'] * max_s:.2f}pt < {hard_min_font:.1f}pt.",
                })
        if eff_mode == "main" and n == 1 and panels[0]["r"] < min_solo_aspect - 1e-6:
            bottlenecks.append({
                "panel_index": 0,
                "pdf": panels[0]["pdf"],
                "reason": "solo_conventional_row",
                "detail": f"Solo panel in `main` mode requires aspect >= {min_solo_aspect:.1f}, got {panels[0]['r']:.2f}.",
            })
        if best_unbounded is not None and best_unbounded["total_height_pt"] > max_avail_h_pt + 1e-5:
            bottlenecks.append({
                "reason": "max_page_height_exceeded",
                "detail": f"Minimum feasible height {best_unbounded['total_height_pt']:.1f}pt exceeds max available height {max_avail_h_pt:.1f}pt.",
            })
        if not bottlenecks:
            # Identify likely cross-panel font ratio bottlenecks or solo-row parity bottlenecks
            fmed_panels = [(pm["index"], pm["pdf"], pm["f_med"]) for pm in panels if pm["f_med"] is not None]
            if len(fmed_panels) >= 2:
                f_lo_p = min(fmed_panels, key=lambda x: x[2])
                f_hi_p = max(fmed_panels, key=lambda x: x[2])
                bottlenecks.append({
                    "panel_indices": [f_lo_p[0], f_hi_p[0]],
                    "reason": "cross_panel_font_ratio_or_row_constraint",
                    "detail": (
                        f"No row partition satisfies min_font >= {hard_min_font:.1f}pt, cross-panel font ratio <= {max_font_ratio:.2f}x "
                        f"(native f_med spans {f_lo_p[2]:.2f}pt on panel {f_lo_p[0]} to {f_hi_p[2]:.2f}pt on panel {f_hi_p[0]}), "
                        f"and `{eff_mode}` row constraints within {max_avail_h_pt:.1f}pt."
                    ),
                })
            else:
                bottlenecks.append({
                    "reason": "no_valid_partition",
                    "detail": f"No ordered partition satisfies `{eff_mode}` layout constraints.",
                })
        return {
            "version": "1.3.2",
            "status": "INFEASIBLE",
            "feasible": False,
            "layout_mode": eff_mode,
            "trim_outer_whitespace": bool(eff_trim),
            "page_size_pt": [round(page_w, 4), round(eff_page_size[1] if eff_page_size else (max_avail_h_pt + 2.0 * eff_margin), 4)],
            "margin_pt": round(eff_margin, 4),
            "print_width_pt": round(w_print, 4),
            "max_available_height_pt": round(max_avail_h_pt, 4),
            "bottlenecks": bottlenecks,
            "error": "; ".join(b["detail"] for b in bottlenecks),
        }

    total_h = best_feasible["total_height_pt"]
    page_h = float(eff_page_size[1]) if eff_page_size is not None else (total_h + 2.0 * eff_margin)

    out_panels: List[Dict[str, Any]] = []
    out_rows: List[Dict[str, Any]] = []
    cur_y = eff_margin
    min_scaled_font: Optional[float] = None
    obs_min_row_fill: Optional[float] = None

    for r_idx, seg in enumerate(best_feasible["segs"]):
        a, b = seg["a"], seg["b"]
        h_row = float(seg["h_row"])
        scales = seg["scales"]
        row_p_indices: List[int] = []
        if seg.get("centered"):
            s0 = float(scales[0])
            pw_placed = s0 * panels[a]["w"]
            cur_x = eff_margin + 0.5 * max(0.0, w_print - pw_placed)
            row_x0, row_x1 = cur_x, cur_x + pw_placed
        else:
            cur_x = eff_margin
            row_x0 = eff_margin
            row_x1 = eff_margin + w_print

        for pos, m in enumerate(range(a, b)):
            pm = panels[m]
            sm = float(scales[pos])
            w_placed = sm * pm["w"]
            h_placed = sm * pm["h"]
            if pm["f_min"] is not None:
                sf = pm["f_min"] * sm
                min_scaled_font = sf if min_scaled_font is None else min(min_scaled_font, sf)
            p_entry: Dict[str, Any] = {
                "index": m,
                "pdf": pm["pdf"],
                "panel_type": pm["panel_type"],
                "row": r_idx,
                "x_pt": round(cur_x, 4),
                "y_pt": round(cur_y, 4),
                "w_pt": round(w_placed, 4),
                "h_pt": round(h_placed, 4),
                "rect_td": [round(cur_x, 4), round(cur_y, 4), round(cur_x + w_placed, 4), round(cur_y + h_placed, 4)],
                "scale": round(sm, 6),
                "scaled_f_med_pt": round(pm["f_med"] * sm, 4) if pm["f_med"] is not None else None,
                "trimmed": bool(pm.get("trimmed", False)),
                "native_size_pt": pm.get("native_size_pt"),
            }
            if pm.get("crop_td") is not None:
                p_entry["crop_td"] = pm["crop_td"]
            if pm.get("reflow_aware"):
                p_entry["reflow_aware"] = True
                p_entry["reflow_spec"] = pm.get("reflow_spec")
                p_entry["source_cell_td"] = pm.get("source_cell_td")
                p_entry["natural_aspect"] = round(float(pm.get("natural_aspect", 0.0)), 6)
            for opt_k in ("panel_id", "label", "label_x_pt", "label_y_pt", "label_size_pt", "label_bold"):
                if opt_k in pm:
                    p_entry[opt_k] = pm[opt_k]
            out_panels.append(p_entry)
            row_p_indices.append(m)
            cur_x += w_placed + col_gap_pt

        row_fill = (row_x1 - row_x0) / w_print
        obs_min_row_fill = row_fill if obs_min_row_fill is None else min(obs_min_row_fill, row_fill)
        out_rows.append({
            "row": r_idx,
            "panel_indices": row_p_indices,
            "rect_td": [round(row_x0, 4), round(cur_y, 4), round(row_x1, 4), round(cur_y + h_row, 4)],
            "row_fill_ratio": round(row_fill, 4),
            "centered": bool(seg.get("centered")),
        })
        cur_y += h_row + row_gap_pt

    result: Dict[str, Any] = {
        "version": "1.3.2",
        "status": "FEASIBLE",
        "feasible": True,
        "layout_mode": eff_mode,
        "trim_outer_whitespace": bool(eff_trim),
        "page_size_pt": [round(page_w, 4), round(page_h, 4)],
        "margin_pt": round(eff_margin, 4),
        "print_width_pt": round(w_print, 4),
        "col_gap_mm": eff_col_gap_mm,
        "row_gap_mm": eff_row_gap_mm,
        "total_height_pt": round(total_h, 4),
        "max_available_height_pt": round(max_avail_h_pt, 4),
        "min_scaled_font_pt": round(min_scaled_font, 4) if min_scaled_font is not None else None,
        "font_consistency_ratio": round(best_feasible["font_ratio"], 4),
        "min_row_fill_ratio": round(obs_min_row_fill, 4) if obs_min_row_fill is not None else None,
        "panels": out_panels,
        "rows": out_rows,
        "labels": list(spec_obj.get("labels", [])) if spec_obj else [],
    }
    if reflow_aware:
        # In reflow-aware mode the panel cells carry the panels' NATURAL
        # (source) aspect, so `scale` / `native_size_pt` / `scaled_f_med_pt`
        # are NOT the PDF-to-cell scale any more: they describe the delivered
        # PDF against the re-cast source cell.  `compose` recomputes the real
        # PDF-to-cell factor from the placed panel's own box.
        result["reflow_aware"] = True
        result["reflow_aware_note"] = (
            "Cells carry each panel's natural (source-cell) aspect. `scale`, `native_size_pt` and "
            "`scaled_f_med_pt` are NOT the PDF-to-cell scale; `compose` recomputes the real factor "
            "from the placed panel's own box."
        )
    if layout_out:
        write_json_report(result, layout_out)
        result["layout_out"] = os.path.abspath(layout_out)
    return result


def _publish_plate(pdf_stage, destination, reports, backup_if_exists):
    """Publish sidecars then PDF. Roll back installed sidecars on ordinary I/O failures.
    Multi-file os.replace cannot provide crash atomicity on every filesystem.
    """
    out_dir = os.path.dirname(destination)
    prior = {}
    done = []
    keep = set()
    def temp():
        fd, path = tempfile.mkstemp(prefix=".plate.", suffix=".json", dir=out_dir)
        os.close(fd)
        temps.append(path)
        return path
    temps = []
    staged = {}
    try:
        for name, report in reports.items():
            ensure_writable_target(name)
            staged[name] = temp()
            write_json_report(report, staged[name])
            prior[name] = None
            if os.path.exists(name):
                prior[name] = temp()
                shutil.copyfile(name, prior[name])
        bak = (_backup_existing_target(destination, out_dir, os.path.basename(destination))
               if backup_if_exists else (None, None))
        try:
            for name, stage in staged.items():
                os.replace(stage, name)
                done.append(name)
            os.replace(pdf_stage, destination)
        except BaseException as cause:
            failures = []
            for name in reversed(done):
                try:
                    if prior[name] is None:
                        os.unlink(name)
                    else:
                        os.replace(prior[name], name)
                except OSError as exc:
                    keep.add(prior[name])
                    failures.append((name, prior[name], str(exc)))
            if failures:
                raise OSError(f"Sidecar recovery required (target, retained copy, error): {failures}") from cause
            raise
        return bak
    finally:
        for tmp in temps:
            if tmp not in keep:
                with contextlib.suppress(OSError):
                    os.remove(tmp)


def _distinct_targets(inputs, outputs):
    """Protect panel sources, recipes and deliverables, including hard-link aliases."""
    protected = [p for p in inputs if p]
    for target in outputs:
        if not target:
            continue
        for p in protected:
            if _is_same_path(os.fspath(target), os.fspath(p)):
                raise ValueError(f"Conflicting input/output paths: {p} and {target}")
        protected.append(target)


def _check_panel_count(pdf, path):
    if len(pdf.pages) != 1:
        raise ValueError(f"Expected one panel page in {path}, got {len(pdf.pages)}. Extract the intended page first.")


def run_compose(
    out_path: str,
    cfg: Dict[str, Any],
    *,
    layout_mode: Optional[str] = None,
    margin_pt: Optional[float] = None,
    spec_path: Optional[str] = None,
    panel_specs: Optional[Sequence[str]] = None,
    label_specs: Optional[Sequence[str]] = None,
    page_size_pt: Optional[Tuple[float, float]] = None,
    allow_nonuniform_scale: bool = False,
    legacy_no_source: bool = False,
    reason: str = "",
    allow_bounded_clip: bool = False,
    allow_legacy_clips: bool = False,
    strict_fixed_style: Optional[bool] = None,
    include_checklist: bool = True,
    backup_if_exists: bool = True,
    trim_outer_whitespace: Optional[bool] = None,
    waive_anisotropy: Optional[Sequence[str]] = None,
    validate_staged=None,
) -> Dict[str, Any]:
    """Compose multi-panel PDF cleanly from verified single panels + Cairo labels, stage via `run_gate` + Domain 9."""
    out_abs = os.path.abspath(out_path)
    layout_out_abs = os.path.splitext(out_abs)[0] + ".layout.json"
    ensure_writable_target(out_abs)
    ensure_writable_target(layout_out_abs)

    out_dir = os.path.dirname(out_abs)
    stem_full = os.path.basename(out_abs)

    lcfg = _get_layout_cfg(cfg)
    default_margin_pt = float(lcfg.get("page_margin_mm", 15.0)) * MM_TO_PT
    side_leg_max = float(lcfg.get("side_legend_max_plot_fraction", 0.65))

    panels: List[Dict[str, Any]] = []
    labels: List[Dict[str, Any]] = []
    eff_page_size = page_size_pt
    spec_obj: Dict[str, Any] = {}
    if spec_path:
        with open(spec_path, "r", encoding="utf-8") as f:
            spec_obj = json.load(f)
        if eff_page_size is None and spec_obj.get("page_size_pt"):
            ps = spec_obj["page_size_pt"]
            eff_page_size = (float(ps[0]), float(ps[1]))
        for p in spec_obj.get("panels", []):
            d = dict(p)
            pt = str(d.get("panel_type", d.get("type", "plot"))).lower()
            if pt not in ("plot", "diagram"):
                raise ValueError(f"Invalid panel_type `{pt}` in `--spec` panel `{d.get('pdf')}`.")
            d["panel_type"] = pt
            panels.append(d)
        for lb in spec_obj.get("labels", []):
            labels.append(dict(lb))
        for lb in spec_obj.get("annotations", []):
            labels.append(dict(lb))
    for raw_p in (panel_specs or ()):
        panels.append(_parse_compose_panel_spec(raw_p))
    for raw_l in (label_specs or ()):
        labels.append(_parse_compose_label_spec(raw_l))

    eff_layout_mode = str(layout_mode or spec_obj.get("layout_mode") or "").lower()
    if eff_layout_mode not in ("main", "supp"):
        raise ValueError("Missing or invalid `layout_mode`: pass `--layout-mode main|supp` or set `layout_mode` in `--spec`.")

    if margin_pt is not None:
        eff_margin = float(margin_pt)
    elif spec_obj.get("margin_pt") is not None:
        eff_margin = float(spec_obj["margin_pt"])
    else:
        eff_margin = default_margin_pt
    if eff_margin < 0.0:
        raise ValueError(f"margin_pt must be >= 0, got {eff_margin}.")

    if eff_page_size is None or eff_page_size[0] <= 0 or eff_page_size[1] <= 0:
        raise ValueError("Missing positive `--page-size W H` (in pt) or `page_size_pt` in `--spec`.")
    if not panels:
        raise ValueError("Missing panels: supply `--spec` JSON or at least one `--panel`.")

    _distinct_targets([spec_path] + [p["pdf"] for p in panels],
                      [out_abs, layout_out_abs, os.path.splitext(out_abs)[0] + ".legacy_audit.json"])
    if not all(math.isfinite(v) for v in (*eff_page_size, eff_margin)):
        raise ValueError("Non-finite page geometry")
    for pan in panels:
        for k in ("x_pt", "y_pt", "w_pt", "h_pt"):
            if pan.get(k) is not None:
                v = float(pan[k])
                if not math.isfinite(v) or (k in ("w_pt", "h_pt") and v <= 0):
                    raise ValueError(f"Invalid panel geometry {k} in {pan['pdf']}")

    # Data Coordinate Immutability: unconditionally reject non-uniform scale opt-in when ANY panel is `plot`
    if allow_nonuniform_scale and any(str(p.get("panel_type", "plot")).lower() == "plot" for p in panels):
        raise ValueError(
            "Data Coordinate Immutability violation: `--allow-nonuniform-scale` is unconditionally prohibited "
            "when any panel has `panel_type='plot'` (permitted only when all panels are `panel_type='diagram'`)."
        )

    has_clip = any(p.get("clip_td") is not None for p in panels)
    if has_clip and (not legacy_no_source or not reason.strip()):
        raise ValueError("Panel `clip=` requires explicit `--legacy-no-source --reason \"<why>\"` for audit logging.")

    aniso_max = float(cfg.get("geometry_and_color", {}).get("stroke_auto_quantize", {}).get("anisotropy_max_ratio", 0.02))
    page_w, page_h = float(eff_page_size[0]), float(eff_page_size[1])
    w_print = page_w - 2.0 * eff_margin

    fd, tmp_stage = tempfile.mkstemp(prefix=f".{stem_full}.compose.", suffix=".pdf", dir=out_dir)
    os.close(fd)
    tmp_files: List[str] = [tmp_stage]
    legacy_audits: List[Dict[str, Any]] = []

    try:
        out_pdf = pikepdf.Pdf.new()
        out_pdf.add_blank_page(page_size=(page_w, page_h))
        dst_page = out_pdf.pages[0]
        if "/Resources" not in dst_page.obj:
            dst_page.obj["/Resources"] = pikepdf.Dictionary()
        if "/XObject" not in dst_page.obj["/Resources"]:
            dst_page.obj["/Resources"]["/XObject"] = pikepdf.Dictionary()

        insts: List[pikepdf.ContentStreamInstruction] = []
        manifest_panels: List[Dict[str, Any]] = []
        for idx, pan in enumerate(panels):
            src_panel = str(pan["pdf"])
            if not os.path.exists(src_panel):
                raise FileNotFoundError(f"Panel PDF not found: {src_panel}")
            pan_type = str(pan.get("panel_type", "plot")).lower()
            eff_src = src_panel
            if pan.get("clip_td") is not None:
                with pikepdf.open(src_panel) as raw_panel:
                    _check_panel_count(raw_panel, src_panel)
                fd_c, tmp_c = tempfile.mkstemp(prefix=f".comp_crop_{idx}.", suffix=".pdf", dir=out_dir)
                os.close(fd_c)
                tmp_files.append(tmp_c)
                aud = run_crop_prune(
                    src_panel,
                    tuple(float(v) for v in pan["clip_td"]),  # type: ignore[arg-type]
                    tmp_c,
                    reason.strip(),
                    cfg,
                    allow_bounded_clip=allow_bounded_clip,
                )
                tmp_aud_file = aud.pop("legacy_audit_file", None)
                if tmp_aud_file:
                    tmp_files.append(tmp_aud_file)
                legacy_audits.append(aud)
                eff_src = tmp_c

            # Determine outer whitespace trimming & compute reference 300 dpi render before trimming/stripping
            trim_pad_pt = float(lcfg.get("trim_pad_pt", 1.75))
            w_spec = pan.get("w_pt")
            h_spec = pan.get("h_pt")
            eff_crop_td: Optional[Tuple[float, float, float, float]] = None
            raw_box_td: Optional[Tuple[float, float, float, float]] = None
            is_trimmed = False
            if pan.get("crop_td") is not None and trim_outer_whitespace is not False:
                eff_crop_td = tuple(float(v) for v in pan["crop_td"][:4])  # type: ignore[assignment]
                _, raw_box_td, _ = _compute_trimmed_content_box_td(eff_src, cfg, page_idx=0, pad_pt=trim_pad_pt)
                is_trimmed = True
            elif pan.get("clip_td") is None and (
                trim_outer_whitespace is True
                or (
                    trim_outer_whitespace is None
                    and not (w_spec is not None and h_spec is not None)
                    and bool(spec_obj.get("trim_outer_whitespace", lcfg.get("trim_outer_whitespace", True)))
                )
            ):
                eff_crop_td, raw_box_td, is_trimmed = _compute_trimmed_content_box_td(
                    eff_src, cfg, page_idx=0, pad_pt=trim_pad_pt
                )

            ref_rgb_300: Optional[np.ndarray] = None
            white_xrefs_src: Set[int] = set()
            if is_trimmed and eff_crop_td is not None:
                d_ref_p = pymupdf.open(eff_src)
                try:
                    pm_ref_p = d_ref_p[0].get_pixmap(dpi=300, alpha=False)
                    ref_rgb_300 = (
                        np.frombuffer(pm_ref_p.samples, dtype=np.uint8)
                        .reshape(pm_ref_p.height, pm_ref_p.width, 3)
                        .copy()
                    )
                finally:
                    d_ref_p.close()

            with pikepdf.open(eff_src) as spdf:
                _check_panel_count(spdf, eff_src)
                to_td_s, pw_nat_s, ph_nat_s = _pdf_user_to_topdown_mat(spdf.pages[0].obj)
                if is_trimmed and eff_crop_td is not None:
                    assert ref_rgb_300 is not None
                    h300, w300 = ref_rgb_300.shape[:2]
                    px_sx = float(w300) / max(1e-6, pw_nat_s)
                    px_sy = float(h300) / max(1e-6, ph_nat_s)
                    ix0 = max(0, int(math.floor(eff_crop_td[0] * px_sx)))
                    iy0 = max(0, int(math.floor(eff_crop_td[1] * px_sy)))
                    ix1 = min(w300, int(math.ceil(eff_crop_td[2] * px_sx)))
                    iy1 = min(h300, int(math.ceil(eff_crop_td[3] * px_sy)))
                    outside_ink = np.min(ref_rgb_300, axis=2) < 252
                    if ix1 > ix0 and iy1 > iy0:
                        outside_ink[iy0:iy1, ix0:ix1] = False
                    if np.any(outside_ink):
                        raise RuntimeError(
                            f"Trim outer whitespace rejected on `{src_panel}`: source has non-white pixels outside crop_td={eff_crop_td}."
                        )

                    if raw_box_td is not None:
                        eps_raw = 1e-3
                        if (
                            eff_crop_td[0] > raw_box_td[0] + eps_raw
                            or eff_crop_td[1] > raw_box_td[1] + eps_raw
                            or eff_crop_td[2] < raw_box_td[2] - eps_raw
                            or eff_crop_td[3] < raw_box_td[3] - eps_raw
                        ):
                            raise RuntimeError(
                                f"Trim outer whitespace rejected on `{src_panel}`: crop_td={eff_crop_td} does not contain raw ink bbox {raw_box_td}."
                            )

                    _remove_bottom_white_backdrops_in_pdf(spdf, 0, cfg, ref_rgb_300)
                    src_img_boxes = _extract_panel_layout_primitives(spdf, page_idx=0, cfg=cfg)["image_boxes"]
                    _, white_xrefs_src = _extract_nonwhite_raster_boxes_td(
                        eff_src, 0, pw_nat_s, ph_nat_s, src_img_boxes
                    )
                    _prune_out_of_crop_in_pdf(
                        spdf, 0, cfg, eff_crop_td, pw_nat_s, ph_nat_s, to_td_s, white_xrefs_src
                    )

                    inv_td_s = _mat_inv(to_td_s)
                    if inv_td_s is None:
                        raise RuntimeError(f"Non-invertible page transform on `{src_panel}`.")
                    cpts_pdf = [
                        _apply_mat(inv_td_s, cx, cy)
                        for cx in (eff_crop_td[0], eff_crop_td[2])
                        for cy in (eff_crop_td[1], eff_crop_td[3])
                    ]
                    crop_pdf_u = _bbox_pts(cpts_pdf)
                    mb_pdf_u = _get_box(spdf.pages[0].obj, "/MediaBox")
                    cb_pdf_u = _get_box(spdf.pages[0].obj, "/CropBox") if "/CropBox" in spdf.pages[0].obj else mb_pdf_u
                    vis_pdf_u = _rect_intersect(mb_pdf_u, cb_pdf_u) or cb_pdf_u
                    final_cb_u = _rect_intersect(crop_pdf_u, vis_pdf_u) if crop_pdf_u else None
                    if final_cb_u is None or (final_cb_u[2] - final_cb_u[0]) <= 1e-4 or (final_cb_u[3] - final_cb_u[1]) <= 1e-4:
                        raise RuntimeError(f"Trimmed CropBox became empty on `{src_panel}`.")
                    spdf.pages[0].obj["/CropBox"] = pikepdf.Array([round(float(v), 6) for v in final_cb_u])

                # Pre-assembly plot side-legend check on isolated (post-prune if trimmed) panel
                pre_side_err: Optional[str] = None
                if pan_type == "plot":
                    src_prims = _extract_panel_layout_primitives(spdf, page_idx=0, cfg=cfg)
                    src_audit = _audit_panel_plot_layout(
                        src_prims["axis_boxes"],
                        src_prims["ink_items"],
                        src_prims["text_spans"],
                        panel_type="plot",
                        side_legend_max_plot_fraction=side_leg_max,
                    )
                    if src_audit["side_legend"]:
                        pre_side_err = (
                            f"Pre-assembly plot panel {idx + 1} (`{os.path.basename(src_panel)}`) exhibits side-legend disguised fill "
                            f"(axis/content={src_audit['plot_fill_ratio']:.3f} < {side_leg_max:.2f}; {src_audit['side_legend_detail']})."
                        )

                form_xo = out_pdf.copy_foreign(spdf.pages[0].as_form_xobject(handle_transformations=True))
                if not form_xo.is_indirect:
                    form_xo = out_pdf.make_indirect(form_xo)
                raw_fb = _get_box(form_xo, "/BBox")
                fm_mat = _get_matrix(form_xo, "/Matrix")
                fb = _bbox_pts([
                    _apply_mat(fm_mat, cx, cy)
                    for cx, cy in ((raw_fb[0], raw_fb[1]), (raw_fb[2], raw_fb[1]), (raw_fb[0], raw_fb[3]), (raw_fb[2], raw_fb[3]))
                ]) or raw_fb
                fw = max(1e-6, fb[2] - fb[0])
                fh = max(1e-6, fb[3] - fb[1])

                if is_trimmed and eff_crop_td is not None:
                    assert ref_rgb_300 is not None
                    with pikepdf.new() as chk_pdf:
                        chk_pg = chk_pdf.add_blank_page(page_size=(pw_nat_s, ph_nat_s))
                        chk_fx = chk_pdf.copy_foreign(form_xo)
                        chk_pg.obj["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/ChkFm": chk_fx})})
                        tx_1 = eff_crop_td[0] - fb[0]
                        ty_1 = (ph_nat_s - eff_crop_td[1] - fh) - fb[1]
                        chk_pg.obj["/Contents"] = chk_pdf.make_stream(
                            f"q 1 0 0 1 {_pdf_num(tx_1)} {_pdf_num(ty_1)} cm /ChkFm Do Q".encode("ascii")
                        )
                        bio_chk = io.BytesIO()
                        chk_pdf.save(bio_chk)
                    d_chk = pymupdf.open("pdf", bio_chk.getvalue())
                    try:
                        pm_chk = d_chk[0].get_pixmap(dpi=300, alpha=False)
                        cur_rgb_300 = np.frombuffer(pm_chk.samples, dtype=np.uint8).reshape(pm_chk.height, pm_chk.width, 3).copy()
                    finally:
                        d_chk.close()
                    if cur_rgb_300.shape != ref_rgb_300.shape:
                        raise RuntimeError(
                            f"Trim 1:1 300 dpi parity shape mismatch on `{src_panel}`: {ref_rgb_300.shape} vs {cur_rgb_300.shape}."
                        )
                    diff_arr = cur_rgb_300.astype(np.int16) - ref_rgb_300.astype(np.int16)
                    max_diff_trim = int(np.max(np.abs(diff_arr)))
                    sig_diff = np.max(np.abs(diff_arr), axis=2) > 2
                    m0_t = np.min(ref_rgb_300, axis=2) < 245
                    m1_t = np.min(cur_rgb_300, axis=2) < 245
                    m0_soft = np.min(ref_rgb_300, axis=2) < 252
                    m1_soft = np.min(cur_rgb_300, axis=2) < 252
                    excess_ink = int(np.sum((m1_t & ~_dilate8(m0_soft)) & sig_diff))
                    missing_ink = int(np.sum((m0_t & ~_dilate8(m1_soft)) & sig_diff))
                    if missing_ink > 0 or excess_ink > 0 or max_diff_trim > 64:
                        raise RuntimeError(
                            f"Trim outer whitespace failed 1:1 300 dpi ink parity on `{src_panel}`: "
                            f"missing_ink={missing_ink}, excess_ink={excess_ink}, max_diff={max_diff_trim}."
                        )

                x_pt = float(pan["x_pt"])
                y_pt = float(pan["y_pt"])
                if w_spec is not None and h_spec is not None:
                    w_pt, h_pt = float(w_spec), float(h_spec)
                    sx, sy = w_pt / fw, h_pt / fh
                    aniso = abs(sx - sy) / max(abs(sx), abs(sy), 1e-9)
                    if aniso > aniso_max:
                        if pan_type == "plot":
                            raise ValueError(
                                f"Data Coordinate Immutability violation: refusing non-uniform aspect scaling on `plot` panel `{src_panel}` "
                                f"(sx={sx:.4f}, sy={sy:.4f}, aniso={aniso:.4f} > {aniso_max})."
                            )
                        if not allow_nonuniform_scale:
                            raise ValueError(
                                f"Refusing non-uniform aspect ratio scaling on `diagram` panel `{src_panel}` "
                                f"(sx={sx:.4f}, sy={sy:.4f}, aniso={aniso:.4f} > {aniso_max}); pass `--allow-nonuniform-scale` to override."
                            )
                    if not allow_nonuniform_scale and sx != sy:
                        fit = min(sx, sy)
                        new_w, new_h = fw * fit, fh * fit
                        x_pt += (w_pt - new_w) / 2
                        y_pt += (h_pt - new_h) / 2
                        w_pt, h_pt, sx, sy = new_w, new_h, fit, fit
                elif w_spec is not None:
                    w_pt = float(w_spec)
                    sx = w_pt / fw
                    sy = sx
                    h_pt = fh * sy
                elif h_spec is not None:
                    h_pt = float(h_spec)
                    sy = h_pt / fh
                    sx = sy
                    w_pt = fw * sx
                else:
                    sx, sy = 1.0, 1.0
                    w_pt, h_pt = fw, fh

                tx = x_pt - sx * fb[0]
                ty = (page_h - y_pt - h_pt) - sy * fb[1]
                panel_nm = pikepdf.Name(f"/CompPanel_{idx + 1}")
                dst_page.obj["/Resources"]["/XObject"][panel_nm] = form_xo
                insts.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("q")))
                insts.append(
                    pikepdf.ContentStreamInstruction(
                        [_pdf_num(sx), 0, 0, _pdf_num(sy), _pdf_num(tx), _pdf_num(ty)],
                        pikepdf.Operator("cm"),
                    )
                )
                insts.append(pikepdf.ContentStreamInstruction([panel_nm], pikepdf.Operator("Do")))
                insts.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("Q")))

                if pan.get("label"):
                    labels.append({
                        "text": str(pan["label"]),
                        "x_pt": float(pan.get("label_x_pt", x_pt + 2.0)),
                        "y_pt": float(pan.get("label_y_pt", y_pt + 10.0)),
                        "size_pt": float(pan.get("label_size_pt", 12.0)),
                        "bold": bool(pan.get("label_bold", True)),
                    })

                mp_entry: Dict[str, Any] = {
                    "index": idx,
                    "pdf": os.path.abspath(src_panel),
                    "panel_type": pan_type,
                    "x_pt": round(x_pt, 4),
                    "y_pt": round(y_pt, 4),
                    "w_pt": round(w_pt, 4),
                    "h_pt": round(h_pt, 4),
                    "rect_td": [round(x_pt, 4), round(y_pt, 4), round(x_pt + w_pt, 4), round(y_pt + h_pt, 4)],
                    "scale_x": round(sx, 6),
                    "scale_y": round(sy, 6),
                    "scale": round(0.5 * (sx + sy), 6),
                    "trimmed": bool(is_trimmed),
                }
                if "panel_id" in pan:
                    mp_entry["panel_id"] = pan["panel_id"]
                if is_trimmed and eff_crop_td is not None:
                    mp_entry["crop_td"] = [round(float(v), 4) for v in eff_crop_td]
                if pan.get("row") is not None:
                    mp_entry["row"] = int(pan["row"])
                if pre_side_err is not None:
                    mp_entry["preassembly_side_legend_error"] = pre_side_err
                manifest_panels.append(mp_entry)

        if labels:
            insts.extend(_render_cairo_labels_into_page(out_pdf, dst_page, page_w, page_h, labels))

        dst_page.obj["/Contents"] = out_pdf.make_stream(pikepdf.unparse_content_stream(insts))

        # Normalize Cairo label fonts/runs cleanly on page stream only without touching embedded panel forms
        if labels:
            panel_pres = [f"/CompPanel_{i + 1}" for i in range(len(panels))]
            inspect_and_fix_fonts(
                out_pdf, cfg, apply_fix_ps=True, apply_fix_tu=False, preserve_xobjects=panel_pres
            )
            st_comp: Dict[str, Any] = {
                "consolidated_text_ops_delta": 0,
                "text_edit_bboxes": [],
                "mn_overlay_bts_added": 0,
                "mn_edit_boxes": [],
                "warnings": [],
            }
            pres_r: Sequence[Tuple[float, float, float, float]] = ()
            _consolidate_midline_type0_in_owner(out_pdf, dst_page.obj, True, cfg, pres_r, st_comp)
            _extract_mn_in_owner(out_pdf, dst_page.obj, True, cfg, pres_r, st_comp)
            comp_pctx = _collect_preserved_context(dst_page, panel_pres, ())
            _ensure_type0_cidtogid_identity(out_pdf, 0, cfg, comp_pctx)

        atomic_save_pdf(out_pdf, tmp_stage)
        out_pdf.close()

        grouped_rows = _group_panels_into_rows(manifest_panels)
        manifest_rows: List[Dict[str, Any]] = []
        for r_idx, r_list in enumerate(grouped_rows):
            rx0 = min(p["x_pt"] for p in r_list)
            ry0 = min(p["y_pt"] for p in r_list)
            rx1 = max(p["x_pt"] + p["w_pt"] for p in r_list)
            ry1 = max(p["y_pt"] + p["h_pt"] for p in r_list)
            for p in r_list:
                manifest_panels[p["index"]]["row"] = r_idx
            manifest_rows.append({
                "row": r_idx,
                "panel_indices": [p["index"] for p in r_list],
                "rect_td": [round(rx0, 4), round(ry0, 4), round(rx1, 4), round(ry1, 4)],
                "row_fill_ratio": round((rx1 - rx0) / max(1e-6, w_print), 4) if w_print > 0 else None,
            })

        aniso_waivers = _parse_anisotropy_waivers(waive_anisotropy)

        tmp_manifest: Dict[str, Any] = {
            "version": "1.3.2",
            "layout_mode": eff_layout_mode,
            "page_size_pt": [round(page_w, 4), round(page_h, 4)],
            "margin_pt": round(eff_margin, 4),
            "print_width_pt": round(w_print, 4),
            "panels": manifest_panels,
            "rows": manifest_rows,
            "labels": labels,
            "anisotropy_waivers": [
                {"stem": k, "reason": v} for k, v in sorted(aniso_waivers.items())
            ],
        }

        fd_ok, verified_path = tempfile.mkstemp(prefix=".verified.", suffix=".pdf", dir=out_dir)
        os.close(fd_ok)
        tmp_files.append(verified_path)
        gate_res = run_gate(
            tmp_stage,
            verified_path,
            cfg,
            allow_legacy_clips=allow_legacy_clips,
            strict_fixed_style=strict_fixed_style,
            single_panel=False,
            include_checklist=include_checklist,
            backup_if_exists=False,
            layout_mode=eff_layout_mode,
            layout_manifest=tmp_manifest,
            waive_anisotropy=[f"{k}:{v}" for k, v in sorted(aniso_waivers.items())],
        )
        ver_res = gate_res["verify"]
        san_res = gate_res["sanitize"]
        san_res["output"] = out_abs
        ver_res["file"] = out_abs
        # Strip temporary staging path from returned `input` keys
        san_res.pop("input", None)

        if gate_res["gate_decision"] != "COMMITTED":
            payload: Dict[str, Any] = {
                "gate_decision": "BLOCKED",
                "committed": False,
                "status": ver_res["status"],
                "layout_mode": eff_layout_mode,
                "output": out_abs,
                "panel_count": len(panels),
                "label_count": len(labels),
                "error_count": ver_res["error_count"],
                "warning_count": ver_res["warning_count"],
                "errors": ver_res["errors"],
                "warnings": ver_res["warnings"],
                "summary": ver_res["summary"],
                "sanitize": san_res,
                "verify": ver_res,
            }
            if include_checklist and "checklist" in ver_res:
                payload["checklist"] = ver_res["checklist"]
            return payload

        # Record live committed ink_bbox_td per panel from final committed PDF and write `<stem>.layout.json` atomically
        post_prims = _extract_panel_layout_primitives(verified_path, page_idx=0, cfg=cfg)
        final_panels: List[Dict[str, Any]] = []
        for mp in manifest_panels:
            fp_entry = {k: v for k, v in mp.items() if k != "preassembly_side_legend_error"}
            r_td = tuple(float(v) for v in fp_entry["rect_td"])
            ib: Optional[Tuple[float, float, float, float]] = None
            for it in post_prims["ink_items"]:
                ic = (0.5 * (it["bbox"][0] + it["bbox"][2]), 0.5 * (it["bbox"][1] + it["bbox"][3]))
                if _point_in_rect(ic, r_td, tol=1.0):
                    ib = _rect_union(ib, it["bbox"])
            for sp in post_prims["text_spans"]:
                if (
                    sp.get("is_panel_label")
                    or sp.get("is_figure_header")
                    or sp.get("is_invisible")
                    or sp.get("is_white")
                    or (sp.get("is_bold_10plus") and not _rects_touch(sp["bbox"], r_td, tol=-0.5))
                ):
                    continue
                sc = (0.5 * (sp["bbox"][0] + sp["bbox"][2]), 0.5 * (sp["bbox"][1] + sp["bbox"][3]))
                inter_sp = _rect_intersect(sp["bbox"], r_td)
                if _point_in_rect(sc, r_td, tol=1.0) or (inter_sp is not None and (_rect_area(inter_sp) / max(1e-6, _rect_area(sp["bbox"]))) >= 0.5):
                    ib = _rect_union(ib, sp["bbox"])
            fp_entry["ink_bbox_td"] = [round(v, 3) for v in ib] if ib is not None else None
            final_panels.append(fp_entry)

        final_manifest = {
            "version": "1.3.2",
            "layout_mode": eff_layout_mode,
            "page_size_pt": [round(page_w, 4), round(page_h, 4)],
            "margin_pt": round(eff_margin, 4),
            "print_width_pt": round(w_print, 4),
            "panels": final_panels,
            "rows": manifest_rows,
            "labels": labels,
            "anisotropy_waivers": [
                {"stem": k, "reason": v} for k, v in sorted(aniso_waivers.items())
            ],
        }
        final_manifest["pdf_sha256"] = _sha256_file(verified_path)
        if validate_staged is not None:
            validate_staged(verified_path)
            if _sha256_file(verified_path) != final_manifest["pdf_sha256"]:
                raise RuntimeError("Validation changed staged PDF")

        reports = {layout_out_abs: final_manifest}
        audit_file = None
        if legacy_audits:
            audit_file = os.path.splitext(out_abs)[0] + ".legacy_audit.json"
            reports[audit_file] = {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "mode": "compose-with-legacy-crop", "reason": reason.strip(),
                "output_file": out_abs, "panel_audits": legacy_audits,
            }
        gate_res["backup"], gate_res["backup_original"] = _publish_plate(
            verified_path, out_abs, reports, backup_if_exists)

        payload = {
            "gate_decision": "COMMITTED",
            "committed": True,
            "status": ver_res["status"],
            "layout_mode": eff_layout_mode,
            "output": out_abs,
            "layout_file": layout_out_abs,
            "backup": gate_res.get("backup"),
            "backup_original": gate_res.get("backup_original"),
            "panel_count": len(panels),
            "label_count": len(labels),
            "legacy_audit_file": audit_file,
            "error_count": ver_res["error_count"],
            "warning_count": ver_res["warning_count"],
            "errors": ver_res["errors"],
            "warnings": ver_res["warnings"],
            "summary": ver_res["summary"],
            "sanitize": san_res,
            "verify": ver_res,
        }
        if include_checklist and "checklist" in ver_res:
            payload["checklist"] = ver_res["checklist"]
        return payload
    finally:
        for tf in tmp_files:
            if tf and os.path.exists(tf):
                try:
                    os.remove(tf)
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------
def _add_preservation_and_waiver_args(sp: argparse.ArgumentParser, *, allow_map_stroke: bool) -> None:
    sp.add_argument(
        "--preserve-xobject",
        action="append",
        default=[],
        metavar="NAME",
        help="Repeatable Form XObject name (with or without leading `/`) preserved untouched across sanitize/verify/gate",
    )
    sp.add_argument(
        "--preserve-region",
        nargs=4,
        action="append",
        type=float,
        default=[],
        metavar=("X0", "Y0", "X1", "Y1"),
        help="Repeatable top-down region in pt preserved untouched across sanitize/verify/gate",
    )
    sp.add_argument(
        "--waive-min-font",
        default=None,
        metavar="REASON",
        help="Waive the 6.0pt minimum font floor error with explicit audit reason recorded as [WAIVED]",
    )
    if allow_map_stroke:
        sp.add_argument(
            "--map-stroke",
            action="append",
            default=[],
            metavar="SRC=DST",
            help="Repeatable optional stroke quantization override in pt (e.g. `0.567=0.75`)",
        )


def _add_verify_gate_args(sp: argparse.ArgumentParser, *, allow_map_stroke: bool = False) -> None:
    """Attach shared Gate 1 verify flags across `verify`, `gate`, `run`, and `sanitize`."""
    sp.add_argument("--png", default=None, help="Optional paired PNG path for SSIM & mtime drift check")
    sp.add_argument("--single-panel", action="store_true", help="Warn if page dimensions >= 200x220 mm (suspected full-page multi-panel layout)")
    sp.add_argument("--allow-legacy-clips", action="store_true", help="Treat internal axes clip expansion as clean")
    sp.add_argument(
        "--strict-fixed-style",
        "--strict-fixed-sizes",
        dest="strict_fixed_style",
        action="store_true",
        help="Upgrade >= 6.0pt off-grid font sizes to blocking Errors (off-grid and (1.0, 2.50]pt line widths always block)",
    )
    sp.add_argument(
        "--no-checklist",
        action="store_true",
        help="Omit 8- or 9-domain preflight checklist table from stdout and JSON output",
    )
    sp.add_argument(
        "--layout-mode",
        choices=["main", "supp"],
        default=None,
        help="Enable Domain 9 (Layout & Row Fill) checks in `main` or `supp` mode",
    )
    sp.add_argument(
        "--layout-manifest",
        default=None,
        help="Optional `<stem>.layout.json` layout manifest (auto-discovered beside PDF when present)",
    )
    _add_preservation_and_waiver_args(sp, allow_map_stroke=allow_map_stroke)


def _print_verify_checklist(ver_res: Dict[str, Any]) -> None:
    if "checklist" in ver_res:
        n_dom = len(ver_res["checklist"])
        print(f"Preflight Checklist ({n_dom} domains):")
        for row in ver_res["checklist"]:
            print(
                f"  [{row['status']:<4}] {row['id']}. {row['domain']:<26} -- {row['detail']}"
                + (f" (err={row['error_count']}, warn={row['warning_count']})" if (row["error_count"] or row["warning_count"]) else "")
            )
    for w in ver_res.get("warnings", []):
        if str(w).startswith("[WAIVED]"):
            print(f"  {w}")


def _resolve_gate_target(args: argparse.Namespace) -> Tuple[Optional[str], Optional[str]]:
    """Validate `-o/--out-pdf` vs `--in-place` consistently for `sanitize` and `gate`."""
    if args.in_place and args.out_pdf is not None and not _is_same_path(args.pdf, args.out_pdf):
        return None, "Conflicting flags: `--in-place` cannot be paired with a different `-o/--out-pdf` target."
    if not args.in_place and not args.out_pdf:
        return None, "Missing target output: specify `-o/--out-pdf` or explicit `--in-place`."
    if not args.in_place and args.out_pdf is not None and _is_same_path(args.pdf, args.out_pdf):
        return None, "Refusing silent in-place overwrite: target `-o` matches input; pass explicit `--in-place` with `gate`."
    return (args.pdf if args.in_place else args.out_pdf), None


# ---------------------------------------------------------------------------
# Subcommand: reflow-panel (vendored engine, v2.0)
#
# Everything in this section imports `scripts/reflow/` LAZILY, from inside a
# function.  Nothing here executes at module import time, so a missing or broken
# `scripts/reflow/` cannot change `fig_preflight`'s import surface, its parser,
# or any existing subcommand.
# ---------------------------------------------------------------------------

class ReflowEngineUnavailable(RuntimeError):
    """The vendored `scripts/reflow/` engine could not be imported."""


class ReflowRefusal(RuntimeError):
    """A fail-closed refusal inside the reflow chain (probe / build / gate)."""

    def __init__(
        self,
        message: str,
        probe: Optional[Dict[str, Any]] = None,
        engine_output: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        #: The probe report, when the refusal happened after the probe ran, so
        #: the caller's JSON report can carry the findings that caused it.
        self.probe = probe
        #: Everything the vendored engine PRINTED during the refused build.
        #: The engine REPORTS its refusal by printing it and returning 2; it
        #: never raises the refusal, so this is the only place the real reason
        #: exists.
        self.engine_output = engine_output or ""


#: Every pass-through flag `r00_spec.add_cli_arguments` declares, in the SAME
#: order.  Order matters: argparse resolves a shared `dest`'s default from the
#: FIRST action that declares it, so `--merge-superscripts` (default `None`)
#: must precede `--no-merge-superscripts` (argparse's implicit `store_false`
#: default of `True`).  Reversed, the engine would see `merge_superscripts=True`
#: as a CLI override and silently override the spec.
#:
#: `--spec`, `-o/--output` and `--audit-json` are deliberately NOT listed: the
#: subcommand re-declares them under the tool's own names (`--spec`,
#: `-o/--out-pdf`, `--audit-json`) so that `--output` keeps its tool-wide
#: meaning (the JSON report path) instead of colliding with the engine's
#: `output_pdf`.
_REFLOW_PASSTHROUGH_ARGS: Tuple[Tuple[Tuple[str, ...], Dict[str, Any]], ...] = (
    (("--dry-run",), {"dest": "dry_run", "action": "store_true", "default": None}),
    (("--allow-decouple-axes", "--decouple-axes-scale"),
     {"dest": "allow_decouple_axes", "action": "store_true", "default": None}),
    (("--no-aspect-lock",), {"dest": "aspect_lock", "action": "store_false", "default": None}),
    (("--aspect-tolerance",), {"dest": "aspect_tolerance", "type": float}),
    (("--data-aspect",), {"dest": "data_aspect"}),
    (("--stroke-policy",), {"dest": "stroke_policy"}),
    (("--accept-stroke-retier",),
     {"dest": "accept_stroke_retier", "action": "store_true", "default": None}),
    (("--marker-scale",), {"dest": "marker_scale", "type": float}),
    (("--tick-length-policy",), {"dest": "tick_length_policy"}),
    (("--cap-length-policy",), {"dest": "cap_length_policy"}),
    (("--tick-pad-policy",), {"dest": "tick_pad_policy"}),
    (("--tick-size-pt",), {"dest": "tick_size_pt", "type": float}),
    (("--merge-superscripts",),
     {"dest": "merge_superscripts", "action": "store_true", "default": None}),
    (("--no-merge-superscripts",), {"dest": "merge_superscripts", "action": "store_false"}),
    (("--out-page",), {"dest": "out_page"}),
    (("--anchor-search-pt",), {"dest": "anchor_search_pt", "type": float}),
    (("--min-label-gap-pt",), {"dest": "min_label_gap_pt", "type": float}),
)

#: The vendored modules the chain needs.  `r01_extract` .. `r08_audit` and the
#: `v0N` verifiers are pulled in transitively by `reflow_panel`.
_REFLOW_REQUIRED_MODULES = ("r00_spec", "r00b_probe", "reflow_panel")


def _reflow_package_dir() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "reflow")


def _load_reflow_engine() -> Dict[str, Any]:
    """Import the vendored engine.  LAZY: only ever called from a handler."""
    import importlib

    pkg_dir = _reflow_package_dir()
    init_py = os.path.join(pkg_dir, "__init__.py")
    if not os.path.isfile(init_py):
        raise ReflowEngineUnavailable(
            f"vendored reflow engine not found at `{pkg_dir}` (missing `__init__.py`). "
            f"The `reflow-panel` subcommand requires `scripts/reflow/`."
        )
    scripts_dir = os.path.dirname(pkg_dir)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    mods: Dict[str, Any] = {}
    try:
        # Importing the package runs its `__init__.py`, which puts `pkg_dir` on
        # `sys.path` so the engine's top-level sibling imports (`import
        # r01_extract`) resolve exactly as they do in the prototype.
        pkg = importlib.import_module("reflow")
    except Exception as exc:  # pragma: no cover - defensive
        raise ReflowEngineUnavailable(
            f"failed to import the vendored reflow package from `{pkg_dir}`: {exc}"
        ) from exc
    pkg_file = os.path.abspath(getattr(pkg, "__file__", "") or "")
    if os.path.dirname(pkg_file) != os.path.abspath(pkg_dir):
        raise ReflowEngineUnavailable(
            f"`import reflow` resolved to `{pkg_file}`, not `{init_py}`; refusing to "
            f"run a foreign module as the reflow engine."
        )

    for name in _REFLOW_REQUIRED_MODULES:
        try:
            m = importlib.import_module(name)
        except Exception as exc:
            raise ReflowEngineUnavailable(
                f"failed to import vendored engine module `{name}` from `{pkg_dir}`: {exc}"
            ) from exc
        m_file = os.path.abspath(getattr(m, "__file__", "") or "")
        if os.path.dirname(m_file) != os.path.abspath(pkg_dir):
            raise ReflowEngineUnavailable(
                f"`import {name}` resolved to `{m_file}`, outside `{pkg_dir}`; refusing "
                f"to run a foreign module as the reflow engine."
            )
        mods[name] = m
    return mods


def _reflow_overrides(args: argparse.Namespace) -> Dict[str, Any]:
    """Build the `r00_spec.load_spec` override dict from a parsed namespace.

    `-o/--out-pdf` is declared under the tool's `out_pdf` dest (the tool-wide
    `--output` is the JSON report path), so it is mapped back onto the engine's
    `output_pdf` field here.
    """
    ov: Dict[str, Any] = {}
    for _opts, kw in _REFLOW_PASSTHROUGH_ARGS:
        dest = kw["dest"]
        val = getattr(args, dest, None)
        if val is not None:
            ov[dest] = val
    out_pdf = getattr(args, "out_pdf", None)
    if out_pdf is not None:
        ov["output_pdf"] = os.path.abspath(out_pdf)
    for dest in ("audit_json", "scratch_root"):
        val = getattr(args, dest, None)
        if val is not None:
            ov[dest] = os.path.abspath(val)
    return ov


def _reflow_gate_target(out_pdf: str) -> str:
    """Where `run_gate` commits the gated reflow panel.

    Derived from the ENGINE output (which `r00_spec` already proved lives under
    `scratch_root`), never from the source input, so the gated artefact can
    never land next to the source PDF.
    """
    out_abs = os.path.abspath(out_pdf)
    stem = os.path.splitext(os.path.basename(out_abs))[0]
    return os.path.join(os.path.dirname(out_abs), f"{stem}.gated.pdf")


#: Tier-2 frame derivation.  These are the SAME constants the read-only
#: measurement used, so the shipped predicate IS the measured predicate.
_TIER2_CONTAIN_TOL_PT = 0.5
_TIER2_STUB_ATTACH_PT = 2.0


def _tier2_edge_counts(box, stubs) -> Dict[str, int]:
    """`{top, bottom, left, right}` tick-stub counts for one candidate box."""
    x0, y0, x1, y1 = (float(v) for v in box)
    top = bottom = left = right = 0
    for tp0, tp1, kind in stubs:
        if kind == "v":
            if not (x0 - _TIER2_STUB_ATTACH_PT <= 0.5 * (tp0[0] + tp1[0])
                    <= x1 + _TIER2_STUB_ATTACH_PT):
                continue
            if min(abs(tp0[1] - y0), abs(tp1[1] - y0)) <= _TIER2_STUB_ATTACH_PT:
                top += 1
            if min(abs(tp0[1] - y1), abs(tp1[1] - y1)) <= _TIER2_STUB_ATTACH_PT:
                bottom += 1
        elif kind == "h":
            if not (y0 - _TIER2_STUB_ATTACH_PT <= 0.5 * (tp0[1] + tp1[1])
                    <= y1 + _TIER2_STUB_ATTACH_PT):
                continue
            if min(abs(tp0[0] - x0), abs(tp1[0] - x0)) <= _TIER2_STUB_ATTACH_PT:
                left += 1
            if min(abs(tp0[0] - x1), abs(tp1[0] - x1)) <= _TIER2_STUB_ATTACH_PT:
                right += 1
    return {"top": top, "bottom": bottom, "left": left, "right": right}


def _tier2_two_adjacent_edges(counts: Dict[str, int]) -> bool:
    """Two NON-OPPOSITE edges carrying stubs.

    Opposite pairs are rejected on purpose: the measured corpus has small data
    boxes (28 x 46 pt) carrying left+right stubs, and accepting them would let
    Tier 2 derive an axes frame from a data box.
    """
    nz = {k for k, v in counts.items() if v}
    if len(nz) < 2:
        return False
    return nz not in ({"top", "bottom"}, {"left", "right"})


def _derive_source_frame_td(src_pdf: str, page_idx: int, region_td):
    """Tier 2: the axes frame inside `region_td`, or a refusal.

    Containment alone is NOT sufficient: on the measured corpus it accepts 18 of
    21 regions of one source sheet, 11 of which are small data boxes.  The
    structural predicate is what makes the answer unique, so it is not optional.

    Returns `(frame, report)`.  Raises `ReflowRefusal` whose message
    distinguishes ZERO candidates from MORE THAN ONE - on real sources the
    failure mode is zero, and a caller told "ambiguous" while facing an empty
    candidate list cannot act on it.
    """
    region = [float(v) for v in region_td]
    try:
        prims = _extract_panel_layout_primitives(src_pdf, page_idx,
                                                 region_td=tuple(region))
    except Exception as exc:
        raise ReflowRefusal(
            f"FRAME DERIVATION ERROR: the read-only layout detector could not read "
            f"`{src_pdf}` (page {page_idx}): {exc}") from exc

    stubs = prims.get("tick_stubs", [])
    tol = _TIER2_CONTAIN_TOL_PT
    contained = [b for b in prims.get("axis_boxes", [])
                 if (region[0] - tol <= b[0] and region[1] - tol <= b[1]
                     and b[2] <= region[2] + tol and b[3] <= region[3] + tol)]
    structural = [b for b in contained
                  if _tier2_two_adjacent_edges(_tier2_edge_counts(b, stubs))]
    report = {
        "region_td": region,
        "contained_count": len(contained),
        "structural_count": len(structural),
        "candidates": [[float(v) for v in b] for b in structural],
    }
    if len(structural) == 1:
        return [float(v) for v in structural[0]], report
    if not structural:
        raise ReflowRefusal(
            f"FRAME DERIVATION REFUSED (0 candidates): no axes frame inside the "
            f"declared cell {[round(v, 3) for v in region]} of `{src_pdf}` (page "
            f"{page_idx}) carries tick stubs on two non-opposite edges. The cell "
            f"holds {len(contained)} detected box(es), none of which is an axes "
            f"frame. Supply `source_frame_td` explicitly in the spec; the "
            f"derivation is fail-closed and never guesses a frame.")
    raise ReflowRefusal(
        f"FRAME DERIVATION REFUSED ({len(structural)} candidates): the declared "
        f"cell {[round(v, 3) for v in region]} of `{src_pdf}` (page {page_idx}) "
        f"contains more than one axes frame: "
        f"{[[round(v, 3) for v in b] for b in structural]}. Supply "
        f"`source_frame_td` explicitly, or narrow `source_cell_td` to one panel.")


def _reflow_build_refusal_message(rc: int, engine_output: Optional[str]) -> str:
    """The message a refused reflow build reports.

    The engine's OWN reason is quoted, so the caller never has to guess why
    the build was refused: "exited 2" on its own says nothing.
    """
    reason = _reflow_output_refusal_reason(engine_output)
    detail = f" Engine reason: {reason}" if reason else ""
    return (
        f"REFUSED: the reflow build exited {rc}; nothing was committed.{detail} "
        f"See the engine output above for the refusing stage."
    )


def _run_reflow_engine_capturing(
    main_fn: Any, argv: Sequence[str]
) -> Tuple[int, str]:
    """Run the vendored engine, capturing everything it PRINTS.

    The engine REPORTS its refusal by PRINTING it (`GATE REFUSED: ...` on
    stderr) and returning 2; it never raises the refusal.  A caller that
    only reads the raised message therefore learns nothing about WHY the
    build was refused.  The printed text is captured here and echoed back
    unchanged, so the operator still sees the engine's own diagnostics.
    """
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    rc: Optional[int] = None
    failure: Optional[BaseException] = None
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = main_fn(list(argv))
    except BaseException as exc:  # noqa: BLE001 - re-raised verbatim below
        failure = exc
    finally:
        out_text = out_buf.getvalue()
        err_text = err_buf.getvalue()
        # Echoing is BEST-EFFORT diagnostics: a console that cannot encode a
        # character the engine printed (U+2212 on a cp1252 console) must NEVER
        # replace the engine's REAL exception.  When the engine RETURNS, the
        # captured text is handed back to the caller as well; when the engine
        # RAISES, the exception is re-raised verbatim and the text reaches only
        # the console (`_run_reflow_chain` cannot attach it to the refusal on
        # that path, because its assignment never happens).
        for stream, text in ((sys.stdout, out_text), (sys.stderr, err_text)):
            if not text:
                continue
            try:
                stream.write(text)
            except Exception:  # noqa: BLE001 - the echo must not mask `failure`
                try:
                    stream.write(text.encode("ascii", "backslashreplace").decode("ascii"))
                except Exception:  # noqa: BLE001 - nothing left to do
                    pass
    if failure is not None:
        raise failure
    return int(rc if rc is not None else 0), out_text + err_text


def _run_reflow_chain(
    spec_path: Optional[str],
    cfg: Dict[str, Any],
    *,
    spec_dict: Optional[Dict[str, Any]] = None,
    overrides: Optional[Dict[str, Any]] = None,
    layout_mode: Optional[str] = None,
    layout_manifest: Optional[Any] = None,
) -> Dict[str, Any]:
    """Probe -> build -> `run_gate`.  Fail-closed at every step.

    `spec_dict` lets a caller hand over a spec assembled IN MEMORY instead of a
    file; `spec_path` is then only recorded in the payload.  A spec that omits
    `source_frame_td` gets it derived by Tier 2 from `source_cell_td` before
    validation, because `r00_spec.validate` runs before any PDF is parsed.

    Returns a payload dict; raises `ReflowRefusal` / `ReflowEngineUnavailable`
    with an actionable message when any step refuses.
    """
    mods = _load_reflow_engine()
    r00 = mods["r00_spec"]
    r00b = mods["r00b_probe"]
    rp = mods["reflow_panel"]

    if spec_dict is not None:
        data = dict(spec_dict)
    else:
        if not spec_path or not os.path.exists(spec_path):
            raise ReflowRefusal(f"SPEC ERROR: spec file not found: {spec_path}")
        try:
            with open(spec_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            raise ReflowRefusal(f"SPEC ERROR: {exc}") from exc
    if not isinstance(data, dict):
        raise ReflowRefusal("SPEC ERROR: spec must be a JSON object")

    # ---- Tier 2: derive `source_frame_td` when the spec omits it -----------
    # An explicit frame always wins; the derivation is only a fallback, and it
    # refuses rather than guessing when the cell holds zero or several frames.
    frame_report: Optional[Dict[str, Any]] = None
    if not data.get("source_frame_td"):
        region = data.get("source_cell_td")
        src = data.get("source_pdf")
        if region is not None and src:
            frame, frame_report = _derive_source_frame_td(
                str(src), int(data.get("source_page") or 0), region)
            data["source_frame_td"] = frame

    try:
        spec = r00.build_spec(data, overrides)
    except r00.SpecError as exc:
        raise ReflowRefusal(f"SPEC ERROR: {exc}") from exc

    src_pdf = str(spec["source_pdf"])
    src_page = int(spec["source_page"])
    scratch_root = str(spec["scratch_root"])
    out_pdf = str(spec["output_pdf"])
    audit_json = str(spec["audit_json"])

    if not os.path.isdir(scratch_root):
        raise ReflowRefusal(
            f"scratch_root does not exist: `{scratch_root}`. Create it first; the "
            f"tool never creates a scratch root implicitly, because a mistyped path "
            f"would silently become a write target."
        )

    # ---- T23b: the source-shape probe runs BEFORE anything is built. --------
    # The merged spec already carries `source_cell_td` / `prune_rects_td` /
    # `prune_match`, so the probe scopes its region-dependent findings to what
    # the engine will actually emit.  This IS a behaviour change to a blocking
    # gate: a source previously UNSUPPORTED can become SUPPORTED.
    try:
        probe_rep = r00b.probe(src_pdf, src_page, r00b.DEFAULT_MAX_RUNS_PER_BT,
                               source_cell_td=tuple(spec["source_cell_td"]),
                               prune_rects_td=list(spec["prune_rects_td"]),
                               prune_match=str(spec.get("prune_match", "bbox")))
    except Exception as exc:
        raise ReflowRefusal(
            f"PROBE ERROR: the read-only source-shape probe could not read "
            f"`{src_pdf}` (page {src_page}): {exc}"
        ) from exc

    print(r00b.format_report(src_pdf, src_page, probe_rep))
    blocking = [f for f in probe_rep["findings"] if f["severity"] == r00b.BLOCK]
    if not probe_rep["supported"]:
        codes = ", ".join(sorted({str(f["code"]) for f in blocking}))
        detail = "; ".join(f"{f['code']} x{f['count']}: {f['detail']}" for f in blocking)
        raise ReflowRefusal(
            f"REFUSED: `{src_pdf}` (page {src_page}) is outside the source class the "
            f"reflow engine can render correctly ({len(blocking)} blocking probe "
            f"finding(s): {codes}). {detail}. There is no override flag: a source the "
            f"engine cannot render correctly must not be renderable at all.",
            probe=probe_rep,
        )

    # ---- build -------------------------------------------------------------
    # The merged spec already carries every CLI override, so the vendored
    # `reflow_panel.main` can be driven with `--spec` alone and its own
    # (all-`None`) overrides leave the merged spec untouched.  The temporary
    # spec is written INSIDE `scratch_root`, never next to the source input.
    stem = os.path.splitext(os.path.basename(out_pdf))[0]
    tmp_spec = os.path.join(scratch_root, f".{stem}.reflow_spec.{os.getpid()}.json")
    engine_output = ""
    try:
        with open(tmp_spec, "w", encoding="utf-8") as fh:
            json.dump(spec, fh, indent=1, default=str)
        try:
            rc, engine_output = _run_reflow_engine_capturing(rp.main, ["--spec", tmp_spec])
        except Exception as exc:
            raise ReflowRefusal(
                f"EMIT ERROR: the reflow build raised {type(exc).__name__}: {exc}",
                probe=probe_rep,
                engine_output=engine_output,
            ) from exc
    finally:
        if os.path.exists(tmp_spec):
            try:
                os.remove(tmp_spec)
            except OSError:
                pass

    payload: Dict[str, Any] = {
        "spec_path": os.path.abspath(spec_path) if spec_path else None,
        "source_pdf": src_pdf,
        "source_page": src_page,
        "scratch_root": scratch_root,
        "probe": probe_rep,
        "source_frame_derivation": frame_report,
        "engine_exit_code": int(rc),
        "dry_run": bool(spec.get("dry_run")),
    }

    if payload["dry_run"]:
        payload["output_pdf"] = None
        payload["audit_json"] = None
        payload["gate"] = None
        payload["status"] = "DRY_RUN"
        payload["gate_decision"] = "DRY_RUN"
        payload["committed"] = False
        return payload

    if rc != 0:
        raise ReflowRefusal(
            _reflow_build_refusal_message(rc, engine_output),
            probe=probe_rep,
            engine_output=engine_output,
        )
    if not os.path.exists(out_pdf):
        raise ReflowRefusal(
            f"REFUSED: the reflow build reported success but `{out_pdf}` does not exist.",
            probe=probe_rep,
        )

    # ---- stage the produced panel through the 9-domain Gate ----------------
    gated = _reflow_gate_target(out_pdf)
    gate_res = run_gate(
        out_pdf,
        gated,
        cfg,
        layout_mode=layout_mode,
        layout_manifest=layout_manifest,
    )
    payload.update({
        "output_pdf": out_pdf,
        "audit_json": audit_json,
        "gated_pdf": os.path.abspath(gated),
        "gate": gate_res,
        "status": gate_res["status"],
        "gate_decision": gate_res["gate_decision"],
        "committed": bool(gate_res.get("committed")),
        "error_count": gate_res["error_count"],
        "warning_count": gate_res["warning_count"],
        "errors": gate_res["errors"],
        "warnings": gate_res["warnings"],
    })
    if gate_res["gate_decision"] != "COMMITTED":
        raise ReflowRefusal(
            f"GATE BLOCKED: the reflowed panel failed the preflight Gate "
            f"({gate_res['error_count']} error(s), {gate_res['warning_count']} "
            f"warning(s)); `{gated}` was NOT written. The engine output `{out_pdf}` "
            f"remains on disk as a scratch artefact only.",
            probe=probe_rep,
        )
    return payload


def _rotated_text_spans(src_pdf: str, page_idx: int):
    """Bounding boxes of text lines whose writing direction is not horizontal."""
    try:
        import pymupdf as fitz
    except Exception:
        try:
            import fitz
        except Exception as exc:
            raise ReflowRefusal(
                f"MINIMAL SPEC REFUSED: PyMuPDF is unavailable, so the rotated-text "
                f"guard cannot run ({exc}); supply a spec file instead.") from exc
    out = []
    with fitz.open(src_pdf) as doc:
        page = doc[page_idx]
        for block in page.get_text("dict").get("blocks", []):
            for line in block.get("lines", []):
                d = line.get("dir", (1.0, 0.0))
                if abs(float(d[0]) - 1.0) > 1e-6 or abs(float(d[1])) > 1e-6:
                    out.append([float(v) for v in line.get("bbox", (0, 0, 0, 0))])
    return out


def _minimal_reflow_spec(args: argparse.Namespace) -> Dict[str, Any]:
    """Assemble a minimal spec IN MEMORY for a standalone single-panel PDF.

    Only what a caller cannot get for free is asked for: the source, the scratch
    root, the two faces and the target cell size.  The axes frame is derived by
    Tier 2 and the target frame by the cell-size derivation, so no frame
    rectangle is hand-computed.

    Nothing is guessed.  A missing input is a refusal, and a source carrying
    rotated text is refused outright: rotated emission has never been executed,
    and the minimal path has no prune rectangles with which to drop the block.
    """
    missing = [name for name, val in (
        ("--source-pdf", getattr(args, "source_pdf", None)),
        ("--scratch-root", getattr(args, "scratch_root", None)),
        ("--font-regular-ttf", getattr(args, "font_regular_ttf", None)),
        ("--font-bold-ttf", getattr(args, "font_bold_ttf", None)),
        ("--target-w-pt", getattr(args, "target_w_pt", None)),
        ("--target-h-pt", getattr(args, "target_h_pt", None)),
    ) if val in (None, "")]
    if missing:
        raise ReflowRefusal(
            "MINIMAL SPEC REFUSED: with no `--spec`, these flags are required: "
            + ", ".join(missing) + ". Supply a spec file instead when the panel "
            "needs prune rectangles or a non-default policy.")

    src = os.path.abspath(str(args.source_pdf))
    page_idx = int(getattr(args, "source_page", 0) or 0)
    scratch = os.path.abspath(str(args.scratch_root))

    # For a standalone panel the page box IS the cell; `compose` trims outer
    # whitespace afterwards.
    try:
        prims = _extract_panel_layout_primitives(src, page_idx)
    except Exception as exc:
        raise ReflowRefusal(
            f"MINIMAL SPEC REFUSED: the read-only layout detector could not read "
            f"`{src}` (page {page_idx}): {exc}") from exc
    cell = [0.0, 0.0, float(prims["page_w"]), float(prims["page_h"])]

    rotated = _rotated_text_spans(src, page_idx)
    if rotated:
        raise ReflowRefusal(
            f"MINIMAL SPEC REFUSED: `{src}` (page {page_idx}) carries "
            f"{len(rotated)} rotated text line(s) (first at "
            f"{[round(v, 2) for v in rotated[0]]}). Rotated emission has never "
            f"been executed, and the minimal spec has no prune rectangles to drop "
            f"the block with. Supply a spec file with `prune_rects_td`.")

    out_pdf = getattr(args, "out_pdf", None)
    if not out_pdf:
        stem = os.path.splitext(os.path.basename(src))[0]
        out_pdf = os.path.join(scratch, f"{stem}.reflow.pdf")

    return {
        "spec_version": 1,
        "source_pdf": src,
        "source_page": page_idx,
        "source_cell_td": cell,
        "prune_rects_td": [],
        "output_pdf": os.path.abspath(str(out_pdf)),
        "scratch_root": scratch,
        "font_regular_ttf": os.path.abspath(str(args.font_regular_ttf)),
        "font_bold_ttf": os.path.abspath(str(args.font_bold_ttf)),
        "target_w_pt": float(args.target_w_pt),
        "target_h_pt": float(args.target_h_pt),
        "out_page": "cell",
    }


def _cmd_reflow_panel(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    """`reflow-panel`: probe -> build -> Gate, with a JSON report."""
    spec_path = getattr(args, "spec", None)
    report: Dict[str, Any] = {
        "subcommand": "reflow-panel",
        "status": "BLOCKED",
        "gate_decision": "BLOCKED",
        "committed": False,
        "spec_path": os.path.abspath(spec_path) if spec_path else None,
        "probe": None,
        "reflow": None,
        "error": None,
    }
    try:
        spec_dict = None if spec_path else _minimal_reflow_spec(args)
        chain = _run_reflow_chain(
            spec_path,
            cfg,
            spec_dict=spec_dict,
            overrides=_reflow_overrides(args),
            layout_mode=getattr(args, "layout_mode", None),
            layout_manifest=getattr(args, "layout_manifest", None),
        )
    except ReflowEngineUnavailable as exc:
        msg = f"REFLOW ENGINE UNAVAILABLE: {exc}"
        print(msg, file=sys.stderr)
        report["error"] = msg
        write_json_report(report, args.output)
        return 2
    except ReflowRefusal as exc:
        msg = str(exc)
        print(msg, file=sys.stderr)
        report["error"] = msg
        report["probe"] = exc.probe
        write_json_report(report, args.output)
        return 2

    report["probe"] = chain.get("probe")
    report["reflow"] = chain
    report["status"] = chain.get("status")
    report["gate_decision"] = chain.get("gate_decision")
    report["committed"] = bool(chain.get("committed"))
    report["route"] = {
        "recommended": True,
        "taken": True,
        "reason": "explicit `reflow-panel` invocation",
        "spec": os.path.abspath(spec_path) if spec_path else None,
    }
    write_json_report(report, args.output)

    if chain.get("dry_run"):
        print(f"Reflow-panel DRY RUN: nothing written. Report: {args.output}")
        return 0
    print(
        f"Reflow-panel COMMITTED -> {chain['gated_pdf']} "
        f"(engine output {chain['output_pdf']}; "
        f"{chain['warning_count']} warning(s)). Report: {args.output}"
    )
    return 0


# ---------------------------------------------------------------------------
# R2: the layout orchestrator (`reflow-layout`)
# ---------------------------------------------------------------------------

#: The font-size ladder the orchestrator walks down before it fails closed.
#: The re-cast re-typesets the text at these FIXED point sizes, so a panel
#: that does not fit at 8.0 pt may still fit at 7.0 pt or 6.0 pt.  The ladder
#: never goes below the profile's 6.0 pt hard floor.
REFLOW_FONT_LADDER_PT: Tuple[float, ...] = (8.0, 7.0, 6.0)

#: How many probes the bounded binary search for the isolated minimum outer
#: cell may spend (bracket probes included).
REFLOW_MIN_CELL_MAX_PROBES = 4

#: A text overflow below this is not an overflow.
_REFLOW_OVERFLOW_TOL_PT = 0.01

#: The engine's refusal text that means "the cell's aspect does not match the
#: source aspect" (as opposed to a content refusal such as D1/D2/D3).
_REFLOW_ASPECT_REFUSAL_MARK = "aspect_lock is ON"

#: The prefix the vendored engine PRINTS its gate refusal with.  The engine
#: never RAISES the refusal: it prints it and returns 2, so the orchestrator
#: has to read what it printed.
_REFLOW_GATE_REFUSAL_PREFIX = "GATE REFUSED:"

#: Every prefix the vendored engine PRINTS a refusal or a hard error with.
#: The SPECIFIC prefix wins over the generic `REFUSED:` summary the engine
#: prints last, so the reported reason is the informative one.
_REFLOW_REFUSAL_PREFIXES: Tuple[str, ...] = (
    "GATE REFUSED:",
    "LABEL GAP REFUSED:",
    "STROKE ACK REQUIRED:",
    "SPEC ERROR:",
    "EXTRACT ERROR:",
    "CLASSIFY ERROR:",
    "EMIT ERROR:",
    "TEXT ERROR:",
    "REFUSED:",
)


def _reflow_output_refusal_reason(text: Optional[str]) -> Optional[str]:
    """The engine's OWN refusal reason, as it printed it.

    The full line is returned (the `LABEL GAP REFUSED: ...` prefix included),
    so the reader can tell WHICH refusal fired, not just its numbers.
    """
    if not text:
        return None
    lines = [ln.strip() for ln in str(text).splitlines()]
    for prefix in _REFLOW_REFUSAL_PREFIXES:
        hits = [ln for ln in lines if ln.startswith(prefix)]
        if hits:
            return hits[-1]
    return None


def _reflow_output_is_aspect_refusal(text: Optional[str]) -> bool:
    """True when the engine refused because the cell's aspect is locked.

    The engine's `aspect_lock` gate PRINTS
    `GATE REFUSED: aspect_lock is ON and anisotropy ... > tolerance ...` and
    returns 2.  The refusal never reaches the caller as an exception, so it
    has to be read from what the engine PRINTED.
    """
    reason = _reflow_output_refusal_reason(text)
    return bool(reason) and _REFLOW_ASPECT_REFUSAL_MARK in reason

#: The verdict the fail-closed report carries when the isolated minimum outer
#: cell does not fit the row's width budget.
REFLOW_NOT_IN_ROW_VERDICT = "not realizable in this row - restructure to a solo row required"

#: The monotonicity argument the bounded binary search rests on.
_REFLOW_MIN_CELL_MONOTONICITY = (
    "At a fixed font size the re-cast emits the SAME content and only the target cell "
    "changes: the axes frame is derived proportionally from the source cell, so the drawn "
    "geometry scales with the cell while the text is re-typeset at a FIXED point size. The "
    "text's absolute extent is therefore constant while the cell grows, so the per-edge "
    "overflow is a non-increasing function of the cell scale. 'Fits' is therefore monotone "
    "in the scale and a bisection is valid."
)


def _reflow_font_ladder(spec: Dict[str, Any]) -> List[float]:
    """The font-size rungs this panel may try, largest first.

    The panel's own `tick_size_pt` is the ceiling: a panel already declared at
    6.0 pt is never re-typed larger.
    """
    try:
        declared = float(spec.get("tick_size_pt", REFLOW_FONT_LADDER_PT[0]))
    except (TypeError, ValueError):
        declared = REFLOW_FONT_LADDER_PT[0]
    rungs = [r for r in REFLOW_FONT_LADDER_PT if r <= declared + 1e-9]
    return rungs or [min(REFLOW_FONT_LADDER_PT)]


def _scan_text_overflow(pdf_path: str, cell_w: float, cell_h: float) -> Dict[str, float]:
    """Per-edge overflow of the TEXT spans that fall outside the cell.

    `page.get_text("dict")` without a clip returns only the spans that
    INTERSECT the page rectangle, so a span lying completely outside the cell
    is dropped silently.  The infinite clip is therefore mandatory here.
    """
    out = {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0}
    try:
        with pymupdf.open(pdf_path) as doc:
            page = doc[0]
            data = page.get_text("dict", clip=pymupdf.INFINITE_RECT())
            for block in data.get("blocks", []):
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        x0, y0, x1, y1 = (float(v) for v in span["bbox"])
                        out["left"] = max(out["left"], 0.0 - x0)
                        out["top"] = max(out["top"], 0.0 - y0)
                        out["right"] = max(out["right"], x1 - cell_w)
                        out["bottom"] = max(out["bottom"], y1 - cell_h)
    except Exception as exc:
        raise ReflowRefusal(
            f"OVERFLOW SCAN ERROR: could not read `{pdf_path}`: {exc}"
        ) from exc
    return {k: round(v, 4) for k, v in out.items() if v > _REFLOW_OVERFLOW_TOL_PT}


def _orchestrator_attempt_spec(
    base_spec: Dict[str, Any],
    *,
    cell_w: float,
    cell_h: float,
    tick_size_pt: float,
    allow_decouple_axes: bool,
    out_dir: str,
    stem: str,
    tag: str,
) -> Dict[str, Any]:
    """The spec for ONE re-cast attempt.

    `target_frame_td` is DROPPED: the engine derives the target frame from the
    target CELL size, and a frame that no longer maps the source cell onto
    that size makes `_resolve_target_frame` refuse the spec.

    `aspect_tolerance` stays at the engine default (0.02): the D1/D2/D3
    detectors run whenever the anisotropy exceeds it, so raising it would
    silently disable the data-circle refusal.

    Every attempt writes to a TEMPORARY name (`.{stem}.{tag}.pdf`): a ladder
    rung, a decoupled retry and a binary-search probe must never leave their
    artefact under the name the user is told to place (`{stem}.pdf`).  Only
    the FINAL successful artefact is promoted onto that name.
    """
    spec = dict(base_spec)
    spec.pop("target_frame_td", None)
    spec["target_w_pt"] = float(cell_w)
    spec["target_h_pt"] = float(cell_h)
    spec["allow_decouple_axes"] = bool(allow_decouple_axes)
    spec["aspect_tolerance"] = 0.02
    spec["tick_size_pt"] = float(tick_size_pt)
    spec["script_size_pt"] = min(
        float(base_spec.get("script_size_pt", 6.0) or 6.0), float(tick_size_pt)
    )
    spec["output_pdf"] = os.path.join(out_dir, f".{stem}.{tag}.pdf")
    spec["audit_json"] = os.path.join(out_dir, f".{stem}.{tag}.audit.json")
    spec["scratch_root"] = out_dir
    return spec


def _orchestrator_attempt_paths(spec: Dict[str, Any]) -> Tuple[str, str, str]:
    """The three artefacts ONE attempt writes: the engine PDF, its audit and
    the gated panel staged from it."""
    out_pdf = str(spec["output_pdf"])
    audit_json = str(spec["audit_json"])
    return out_pdf, audit_json, _reflow_gate_target(out_pdf)


def _orchestrator_clear_targets(out_dir: str, stem: str) -> Dict[str, List[str]]:
    """Back up and remove the artefacts a panel's FINAL names would carry.

    `--out-dir` is the engine's scratch root, but it is also where the final
    panel lands (`{stem}.pdf`), so a stale file under that name would be
    mistaken for this run's output.  Everything carrying a final name is
    therefore backed up (the engine's own `_backup/<name>.orig...`
    convention) and removed BEFORE the first attempt, so a failed run leaves
    NO stale file under the expected name.
    """
    backed_up: List[str] = []
    removed: List[str] = []
    for name in (
        f"{stem}.pdf",
        f"{stem}.gated.pdf",
        f"{stem}.audit.json",
        # The engine's legacy audit name: a stale copy next to the promoted
        # `<stem>.audit.json` would make the anisotropy audit find TWO
        # candidates and fail the plate closed.
        f"{stem}.pdf.reflow.json",
    ):
        path = os.path.join(out_dir, name)
        if not os.path.exists(path):
            continue
        try:
            bak, _orig = _backup_existing_target(path, out_dir, name)
        except BackupRefusalError:
            raise
        if bak:
            backed_up.append(bak)
        try:
            os.remove(path)
            removed.append(path)
        except OSError:
            pass
    return {"backed_up": backed_up, "removed": removed}


def _orchestrator_promote(src: Optional[str], dst: str) -> bool:
    """Move a temporary artefact onto the final name the user places."""
    if not src or not os.path.exists(src):
        return False
    os.replace(src, dst)
    return True


def _orchestrator_run_attempt(
    spec: Dict[str, Any],
    cfg: Dict[str, Any],
    *,
    cell_w: float,
    cell_h: float,
) -> Dict[str, Any]:
    """Run ONE re-cast attempt and measure what came out.

    The engine output survives a Gate block (the Gate only refuses to WRITE
    the gated artefact), so the text overflow can still be measured on it.
    """
    out_pdf = str(spec["output_pdf"])
    audit_json = str(spec["audit_json"])
    res: Dict[str, Any] = {
        "engine_ok": False,
        "gate_committed": False,
        "pdf": None,
        "gated_pdf": None,
        "audit_json": None,
        "overflow": {},
        "refusal": None,
        "engine_output": "",
        "aspect_refusal": False,
        "gate_errors": [],
        "anisotropy": None,
    }
    try:
        chain = _run_reflow_chain(None, cfg, spec_dict=spec)
    except ReflowEngineUnavailable:
        raise
    except ReflowRefusal as exc:
        res["refusal"] = str(exc)
        res["engine_output"] = getattr(exc, "engine_output", "") or ""
        res["aspect_refusal"] = _reflow_output_is_aspect_refusal(res["engine_output"])
    else:
        res["engine_ok"] = True
        res["pdf"] = chain.get("output_pdf")
        res["gated_pdf"] = chain.get("gated_pdf")
        res["audit_json"] = chain.get("audit_json")
        res["gate_committed"] = chain.get("gate_decision") == "COMMITTED"
        res["gate_errors"] = list(chain.get("errors") or [])
    if os.path.exists(out_pdf):
        res["pdf"] = out_pdf
        res["overflow"] = _scan_text_overflow(out_pdf, float(cell_w), float(cell_h))
    if os.path.exists(audit_json):
        res["audit_json"] = audit_json
        res["anisotropy"] = _read_reflow_anisotropy(audit_json)
    return res


def _orchestrator_min_outer_cell(
    base_spec: Dict[str, Any],
    cfg: Dict[str, Any],
    *,
    src_w: float,
    src_h: float,
    base_scale: float,
    tick_size_pt: float,
    out_dir: str,
    stem: str,
    temp_paths: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """The panel's ISOLATED minimum outer cell, aspect preserved.

    Bounded binary search: at most `REFLOW_MIN_CELL_MAX_PROBES` probes, with
    the bracket and the monotonicity argument reported alongside the result.
    Every probe writes to its own TEMPORARY name, so a probe can never leave
    its geometry under the panel's final name.
    """
    probes: List[Dict[str, Any]] = []

    def probe(scale: float, idx: int) -> bool:
        cell_w = scale * src_w
        cell_h = scale * src_h
        spec = _orchestrator_attempt_spec(
            base_spec,
            cell_w=cell_w,
            cell_h=cell_h,
            tick_size_pt=tick_size_pt,
            allow_decouple_axes=False,
            out_dir=out_dir,
            stem=stem,
            tag=f"mincell{idx}",
        )
        if temp_paths is not None:
            temp_paths.extend(_orchestrator_attempt_paths(spec))
        res = _orchestrator_run_attempt(spec, cfg, cell_w=cell_w, cell_h=cell_h)
        fits = bool(res["engine_ok"]) and not res["overflow"]
        probes.append({
            "scale": round(scale, 6),
            "cell_pt": [round(cell_w, 4), round(cell_h, 4)],
            "fits": fits,
            "overflow_pt": res["overflow"],
        })
        return fits

    s_lo = float(base_scale)
    s_hi = s_lo * 4.0
    found = probe(s_hi, 0)
    bracket_lo = s_lo
    if not found:
        s_hi2 = s_lo * 16.0
        found = probe(s_hi2, 1)
        if found:
            bracket_lo = s_hi
            s_hi = s_hi2
        else:
            return {
                "found": False,
                "probes": probes,
                "bracket_scale": [s_lo, s_hi2],
                "minimum_outer_cell_pt": None,
                "monotonicity": _REFLOW_MIN_CELL_MONOTONICITY,
                "note": (
                    "No fitting cell was found within the probe budget: the panel's text "
                    "still overflows the cell at every probed scale."
                ),
            }
    while len(probes) < REFLOW_MIN_CELL_MAX_PROBES:
        mid = 0.5 * (bracket_lo + s_hi)
        if probe(mid, len(probes)):
            s_hi = mid
        else:
            bracket_lo = mid
    return {
        "found": True,
        "probes": probes,
        "bracket_scale": [round(bracket_lo, 6), round(s_hi, 6)],
        "minimum_outer_cell_pt": [round(s_hi * src_w, 4), round(s_hi * src_h, 4)],
        "minimum_scale": round(s_hi, 6),
        "monotonicity": _REFLOW_MIN_CELL_MONOTONICITY,
    }


def _cmd_reflow_layout(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    """`reflow-layout`: plan -> per-panel re-cast -> overflow report.

    For every panel of the planned layout the orchestrator loads the caller's
    reflow spec, drops any `target_frame_td`, sets the solved CELL as the
    target, re-casts the panel, and reports the per-edge text overflow.  A
    panel that does not fit is walked down the font-size ladder and then fails
    CLOSED with the isolated minimum outer cell, the row's width budget and
    an explicit verdict.
    """
    layout_path = os.path.abspath(str(args.layout))
    report: Dict[str, Any] = {
        "subcommand": "reflow-layout",
        "status": "BLOCKED",
        "committed": False,
        "layout": layout_path,
        "out_dir": None,
        "panels": [],
        "errors": [],
    }
    try:
        if not os.path.isfile(layout_path):
            raise ValueError(f"Layout plan not found: {layout_path}")
        with open(layout_path, "r", encoding="utf-8") as fh:
            layout = json.load(fh)
        if not isinstance(layout, dict):
            raise ValueError("Layout plan must be a JSON object.")
        lpanels = list(layout.get("panels") or [])
        if not lpanels:
            raise ValueError("Layout plan contains 0 panels.")
        out_dir = os.path.abspath(str(args.out_dir))
        if not os.path.isdir(out_dir):
            raise ValueError(f"--out-dir does not exist: {out_dir}")
        report["out_dir"] = out_dir

        spec_index = _index_reflow_specs_by_stem(args.reflow_spec or [])

        # Row structure: the width budget of the row a panel belongs to.
        row_members: Dict[int, List[int]] = {}
        for r in layout.get("rows") or []:
            try:
                ridx = int(r.get("row"))
            except (TypeError, ValueError):
                continue
            row_members[ridx] = [int(i) for i in (r.get("panel_indices") or [])]
        if not row_members:
            buckets: Dict[int, List[int]] = {}
            for p in lpanels:
                if p.get("row") is None:
                    continue
                buckets.setdefault(int(p["row"]), []).append(int(p.get("index", 0)))
            row_members = buckets
        lcfg = _get_layout_cfg(cfg)
        col_gap_pt = float(layout.get("col_gap_mm", lcfg.get("col_gap_mm", 5.0))) * MM_TO_PT
        print_width = float(layout.get("print_width_pt", 0.0) or 0.0)

        # One reflow spec describes ONE source panel, so two panels that
        # resolve to the SAME spec are a hard error: the second panel would
        # silently inherit the first panel's natural aspect.  Two panels that
        # share a BASENAME are a hard error too: `--out-dir` names the final
        # artefacts after the stem, so the second panel would overwrite the
        # first one's output.
        claimed_specs: Dict[str, int] = {}
        claimed_stems: Dict[str, int] = {}

        for p in lpanels:
            pdf_p = str(p.get("pdf") or "")
            stem = _pdf_stem(pdf_p)
            entry: Dict[str, Any] = {
                "index": p.get("index"),
                "pdf": pdf_p,
                "stem": stem,
                "row": p.get("row"),
                "status": "FAILED",
                "cell_pt": [float(p.get("w_pt", 0.0)), float(p.get("h_pt", 0.0))],
                "ladder": [],
                "overflow_pt": {},
                "output_pdf": None,
                "gated_pdf": None,
                "anisotropy": None,
            }
            hit = None
            for cand in _panel_match_stems(pdf_p):
                if cand in spec_index:
                    hit = spec_index[cand]
                    break
            if hit is None:
                entry["error"] = (
                    f"No reflow spec matches panel `{os.path.basename(pdf_p)}` (stem `{stem}`)."
                )
                report["panels"].append(entry)
                report["errors"].append(entry["error"])
                continue
            # The BASENAME guard runs FIRST: two panels that share a basename
            # always resolve to the same spec (the match is a pure function of
            # the basename), so the spec guard alone would swallow the case and
            # the `--out-dir` overwrite would never be reported.  Both guards
            # stay hard errors; only which message wins changes.
            if stem in claimed_stems:
                entry["error"] = (
                    f"Duplicate panel basename: panel `{os.path.basename(pdf_p)}` and panel "
                    f"index {claimed_stems[stem]} share the basename `{stem}`, so both would "
                    f"claim the same `--out-dir` artefact names. Rename one of them."
                )
                report["panels"].append(entry)
                report["errors"].append(entry["error"])
                continue
            if hit["path"] in claimed_specs:
                entry["error"] = (
                    f"Duplicate panel basename: panel `{os.path.basename(pdf_p)}` and panel "
                    f"index {claimed_specs[hit['path']]} both resolve to the reflow spec "
                    f"`{hit['path']}`. One spec describes one source panel, so the two panels "
                    f"cannot be told apart by their spec; rename one of them."
                )
                report["panels"].append(entry)
                report["errors"].append(entry["error"])
                continue
            claimed_specs[hit["path"]] = int(p.get("index", len(claimed_specs)))
            claimed_stems[stem] = int(p.get("index", len(claimed_stems)))
            base_spec = hit["spec"]
            cell_w = float(p.get("w_pt", 0.0))
            cell_h = float(p.get("h_pt", 0.0))
            try:
                src = _reflow_spec_source_cell(base_spec)
            except ValueError as exc:
                entry["error"] = str(exc)
                report["panels"].append(entry)
                report["errors"].append(entry["error"])
                continue
            src_w = src[2] - src[0]
            src_h = src[3] - src[1]
            entry["reflow_spec"] = hit["path"]
            entry["source_cell_td"] = [round(float(v), 4) for v in src]
            entry["recast_scale"] = round(cell_w / src_w, 6) if src_w > 0 else None

            # Clear the panel's FINAL names before the first attempt: a stale
            # `{stem}.pdf` would be mistaken for this run's output, and a
            # failed run must leave nothing under the expected name.
            cleared = _orchestrator_clear_targets(out_dir, stem)
            entry["backed_up"] = cleared["backed_up"]
            entry["removed_before_run"] = cleared["removed"]
            temp_paths: List[str] = []

            ladder = _reflow_font_ladder(base_spec)
            chosen: Optional[Dict[str, Any]] = None
            chosen_rung: Optional[float] = None
            hard_refusal: Optional[str] = None
            ceiling_breach = False
            for rung in ladder:
                spec = _orchestrator_attempt_spec(
                    base_spec,
                    cell_w=cell_w,
                    cell_h=cell_h,
                    tick_size_pt=rung,
                    allow_decouple_axes=False,
                    out_dir=out_dir,
                    stem=stem,
                    tag=f"rung{rung:g}".replace(".", "p"),
                )
                temp_paths.extend(_orchestrator_attempt_paths(spec))
                res = _orchestrator_run_attempt(spec, cfg, cell_w=cell_w, cell_h=cell_h)
                attempt = {
                    "tick_size_pt": rung,
                    "allow_decouple_axes": False,
                    "engine_ok": res["engine_ok"],
                    "gate_committed": res["gate_committed"],
                    "overflow_pt": res["overflow"],
                    "refusal": res["refusal"],
                    "anisotropy": res["anisotropy"],
                }
                # Controlled anisotropy: only when the engine refused because
                # the cell's aspect does not match the source aspect.  The
                # engine PRINTS that refusal (it never raises it), so the
                # decision is read from what it printed.  The 0.40 ceiling is
                # enforced right here.
                if (not res["engine_ok"]) and res.get("aspect_refusal"):
                    dspec = _orchestrator_attempt_spec(
                        base_spec,
                        cell_w=cell_w,
                        cell_h=cell_h,
                        tick_size_pt=rung,
                        allow_decouple_axes=True,
                        out_dir=out_dir,
                        stem=stem,
                        tag=f"rung{rung:g}".replace(".", "p") + ".decoupled",
                    )
                    temp_paths.extend(_orchestrator_attempt_paths(dspec))
                    dres = _orchestrator_run_attempt(dspec, cfg, cell_w=cell_w, cell_h=cell_h)
                    attempt["decoupled"] = {
                        "engine_ok": dres["engine_ok"],
                        "gate_committed": dres["gate_committed"],
                        "overflow_pt": dres["overflow"],
                        "refusal": dres["refusal"],
                        "anisotropy": dres["anisotropy"],
                    }
                    if dres["engine_ok"]:
                        aniso = dres["anisotropy"]
                        ceil = _max_reflow_anisotropy(cfg)
                        if aniso is not None and aniso > ceil + 1e-9:
                            attempt["decoupled"]["refused"] = (
                                f"anisotropy {aniso:.6f} exceeds the {ceil:.2f} ceiling"
                            )
                            hard_refusal = (
                                f"the controlled-anisotropy attempt was refused: anisotropy "
                                f"{aniso:.6f} exceeds the {ceil:.2f} ceiling"
                            )
                            ceiling_breach = True
                        else:
                            res = dres
                            attempt["used"] = "decoupled"
                entry["ladder"].append(attempt)
                if ceiling_breach:
                    break
                if not res["engine_ok"]:
                    # The decoupled attempt, when it ran, is the LAST word: its
                    # refusal is the informative one.  Otherwise the isotropic
                    # refusal is.
                    hard_refusal = (
                        (attempt.get("decoupled") or {}).get("refusal")
                        or res["refusal"]
                        or "the reflow engine refused the panel"
                    )
                    # The ladder CONTINUES on an engine refusal: a refusal is
                    # not necessarily size-independent, and the fail-closed
                    # report must name the SMALLEST rung that was tried.
                    continue
                if res["overflow"]:
                    entry["overflow_pt"] = res["overflow"]
                    continue
                if not res["gate_committed"]:
                    hard_refusal = (
                        "the re-cast panel did not pass the preflight Gate: "
                        + "; ".join(res["gate_errors"][:4])
                    )
                    continue
                chosen = res
                chosen_rung = rung
                break

            if chosen is not None:
                # Promote the ONE successful artefact onto the final names.
                final_pdf = os.path.join(out_dir, f"{stem}.pdf")
                final_gated = _reflow_gate_target(final_pdf)
                final_audit = os.path.join(out_dir, f"{stem}.audit.json")
                _orchestrator_promote(chosen.get("pdf"), final_pdf)
                _orchestrator_promote(chosen.get("gated_pdf"), final_gated)
                _orchestrator_promote(chosen.get("audit_json"), final_audit)
                entry["status"] = "OK"
                # The panel-level overflow is the FINAL attempt's: a rung that
                # succeeded carries none, so the field must not keep the overflow
                # measured on an earlier, larger rung.  The per-rung numbers stay
                # in `entry["ladder"]`, so nothing is lost.
                entry["overflow_pt"] = dict(chosen.get("overflow") or {})
                entry["output_pdf"] = final_pdf
                entry["gated_pdf"] = final_gated
                entry["audit_json"] = final_audit
                entry["anisotropy"] = chosen.get("anisotropy")
                entry["tick_size_pt"] = chosen_rung
                for tmp in temp_paths:
                    if os.path.exists(tmp):
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
                report["panels"].append(entry)
                continue

            # ---- fail closed ------------------------------------------------
            k = len(row_members.get(int(p.get("row", -1)) if p.get("row") is not None else -1, [])) or 1
            w_rem = print_width - (k - 1) * col_gap_pt
            base_scale = (cell_w / src_w) if src_w > 0 else 1.0
            smallest_rung = min(ladder)
            min_cell = _orchestrator_min_outer_cell(
                base_spec,
                cfg,
                src_w=src_w,
                src_h=src_h,
                base_scale=base_scale,
                tick_size_pt=smallest_rung,
                out_dir=out_dir,
                stem=stem,
                temp_paths=temp_paths,
            )
            entry["isolated_minimum_outer_cell"] = min_cell
            entry["row_width_budget_pt"] = round(w_rem, 4)
            entry["row_panel_count"] = k
            if min_cell.get("found") and float(min_cell["minimum_outer_cell_pt"][0]) > w_rem + 1e-6:
                entry["verdict"] = REFLOW_NOT_IN_ROW_VERDICT
            else:
                entry["verdict"] = (
                    "the panel fits the row's width budget only if the row is re-planned; "
                    "the rest of the row must give up the difference"
                )
            entry["error"] = hard_refusal or "the panel's text overflows its cell"
            # A failed panel leaves NOTHING under the names the user is told
            # to place; the report says so explicitly.
            for tmp in temp_paths:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            entry["out_dir_state"] = {
                "backed_up": entry.get("backed_up") or [],
                "removed_before_run": entry.get("removed_before_run") or [],
                "remaining_under_final_names": [
                    name for name in (f"{stem}.pdf", f"{stem}.gated.pdf", f"{stem}.audit.json")
                    if os.path.exists(os.path.join(out_dir, name))
                ],
                "note": (
                    "The panel failed closed: no re-cast artefact was promoted, so nothing "
                    "remains under the panel's final names. Any pre-existing file was backed "
                    "up under `_backup/` before the run."
                ),
            }
            report["panels"].append(entry)
            report["errors"].append(f"{stem}: {entry['error']}")

        # ---- row-level verdict ----------------------------------------------
        # A row's height is shared by its panels, so a panel that needs a
        # TALLER cell forces the WHOLE row taller, and the row's width grows
        # with it.  When the row's required width exceeds its width budget,
        # the row cannot host the panel at all: the only remaining option is
        # a solo row.
        by_index = {e.get("index"): e for e in report["panels"]}
        for ridx, members in row_members.items():
            row_entries = [by_index.get(i) for i in members]
            row_entries = [e for e in row_entries if e is not None]
            if not row_entries or not any(e.get("status") == "FAILED" for e in row_entries):
                continue
            solved_h = max(float(e["cell_pt"][1]) for e in row_entries if e.get("cell_pt"))
            solved_w_sum = sum(float(e["cell_pt"][0]) for e in row_entries if e.get("cell_pt"))
            if solved_h <= 0:
                continue
            sum_r = solved_w_sum / solved_h
            h_req = solved_h
            for e in row_entries:
                mc = e.get("isolated_minimum_outer_cell") or {}
                if mc.get("found"):
                    h_req = max(h_req, float(mc["minimum_outer_cell_pt"][1]))
            w_req = h_req * sum_r
            k_row = len(row_entries)
            w_rem_row = print_width - (k_row - 1) * col_gap_pt
            for e in row_entries:
                if e.get("status") != "FAILED":
                    continue
                e["row_required_height_pt"] = round(h_req, 4)
                e["row_required_width_pt"] = round(w_req, 4)
                e["row_width_budget_pt"] = round(w_rem_row, 4)
                if w_req > w_rem_row + 1e-6:
                    e["verdict"] = REFLOW_NOT_IN_ROW_VERDICT
                    e["verdict_reason"] = (
                        f"the row must grow to {h_req:.2f}pt to host the panel's minimum outer "
                        f"cell, which needs {w_req:.2f}pt of the {w_rem_row:.2f}pt row budget"
                    )

        report["committed"] = not report["errors"]
        report["status"] = "COMMITTED" if report["committed"] else "BLOCKED"

        # ---- the compose spec the orchestrator owns ------------------------
        # The plan's panel `pdf` entries still point at the DELIVERED panels,
        # whose aspect differs from the re-cast cell the planner solved, so
        # composing that plan directly would refuse the non-uniform scale.
        # The orchestrator therefore emits a compose spec whose panel entries
        # point at ITS OWN re-cast outputs, so the documented
        # `plan-layout --reflow-aware` -> `reflow-layout` -> `compose --spec`
        # chain needs no hand-edited path.
        report["compose_spec"] = None
        if report["committed"]:
            by_plan_index = {int(p.get("index", -1)): p for p in lpanels}
            compose_panels: List[Dict[str, Any]] = []
            for e in report["panels"]:
                src_entry = by_plan_index.get(int(e.get("index", -2)))
                if src_entry is None or not e.get("output_pdf"):
                    continue
                ce = {
                    k: v for k, v in src_entry.items()
                    if k not in ("pdf", "crop_td", "index")
                }
                ce["pdf"] = e["output_pdf"]
                ce["w_pt"] = float(e["cell_pt"][0])
                ce["h_pt"] = float(e["cell_pt"][1])
                compose_panels.append(ce)
            compose_spec = {
                "version": "1.3.2",
                "layout_mode": layout.get("layout_mode"),
                "page_size_pt": layout.get("page_size_pt"),
                "margin_pt": layout.get("margin_pt"),
                "print_width_pt": layout.get("print_width_pt"),
                "col_gap_mm": layout.get("col_gap_mm"),
                "row_gap_mm": layout.get("row_gap_mm"),
                "panels": compose_panels,
                "rows": layout.get("rows") or [],
                "labels": layout.get("labels") or [],
                "reflow_aware": True,
                "reflow_aware_note": (
                    "The panel entries point at the orchestrator's OWN re-cast outputs, so "
                    "every panel is placed at its re-cast cell's own aspect and `compose` "
                    "never has to scale a panel non-uniformly."
                ),
            }
            compose_path = os.path.abspath(str(args.compose_spec)) if getattr(
                args, "compose_spec", None
            ) else os.path.join(out_dir, f"{_pdf_stem(layout_path)}.compose.json")
            ensure_writable_target(compose_path)
            write_json_report(compose_spec, compose_path)
            report["compose_spec"] = compose_path

        # ---- what remains in `--out-dir` ------------------------------------
        try:
            report["out_dir_remaining"] = sorted(
                name for name in os.listdir(out_dir)
                if os.path.isfile(os.path.join(out_dir, name))
            )
        except OSError:
            report["out_dir_remaining"] = []
    except ReflowEngineUnavailable as exc:
        msg = f"REFLOW ENGINE UNAVAILABLE: {exc}"
        print(msg, file=sys.stderr)
        report["error"] = msg
        write_json_report(report, args.output)
        return 2
    except Exception as exc:
        msg = f"Error: {exc}"
        print(msg, file=sys.stderr)
        report["error"] = msg
        write_json_report(report, args.output)
        return 2

    write_json_report(report, args.output)
    if report["committed"]:
        print(
            f"Reflow-layout COMMITTED ({len(report['panels'])} panel(s)). Report: {args.output}"
        )
        if report.get("compose_spec"):
            print(f"Compose spec: {report['compose_spec']}")
        return 0
    print(
        f"Reflow-layout BLOCKED ({len(report['errors'])} panel(s) failed). Report: {args.output}",
        file=sys.stderr,
    )
    return 2


# ---------------------------------------------------------------------------
# R6: reflow anisotropy passthrough + waiver
# ---------------------------------------------------------------------------

def _reflow_audit_candidates(pdf_path: str) -> List[str]:
    """The reflow audit files a placed panel PDF may be described by.

    `reflow-panel` ALWAYS writes `<stem>.gated.pdf` next to the engine output
    `<stem>.pdf`, and the engine's audit is named after the UNGATED output, so
    the `.gated`-stripping rule is a FIRST-CLASS path, not a manual fallback.
    """
    p = os.path.abspath(str(pdf_path))
    base = os.path.basename(p)
    stem = os.path.splitext(base)[0]
    if stem.endswith(_REFLOW_GATED_SUFFIX):
        stem = stem[: -len(_REFLOW_GATED_SUFFIX)]
    d = os.path.dirname(p)
    cands = [os.path.join(d, base + ".reflow.json")]
    if base.endswith(".gated.pdf"):
        cands.append(os.path.join(d, stem + ".pdf.reflow.json"))
    cands.append(os.path.join(d, stem + ".audit.json"))
    return cands


def _read_reflow_anisotropy(audit_path: str) -> Optional[float]:
    """The anisotropy recorded by a reflow audit, or None when it carries none.

    The value lives at `/affine/anisotropy`; `/gates/anisotropy` carries the
    same number and is accepted as the second source.
    """
    try:
        with open(audit_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for holder in (data.get("affine") or {}, data.get("gates") or {}):
        if not isinstance(holder, dict):
            continue
        val = holder.get("anisotropy")
        if val is not None:
            try:
                return float(val)
            except (TypeError, ValueError):
                return None
    return None


def _parse_anisotropy_waivers(raw: Optional[Sequence[str]]) -> Dict[str, str]:
    """`--waive-anisotropy <stem>:<reason>` -> `{stem: reason}`."""
    out: Dict[str, str] = {}
    for item in raw or ():
        text = str(item)
        if ":" not in text:
            raise ValueError(
                f"Invalid `--waive-anisotropy {text!r}`: expected `<stem>:<reason>`."
            )
        stem, reason = text.split(":", 1)
        stem = stem.strip()
        reason = reason.strip()
        if not stem or not reason:
            raise ValueError(
                f"Invalid `--waive-anisotropy {text!r}`: both a stem and a reason are required."
            )
        out[stem] = reason
    return out


def _manifest_anisotropy_waivers(manifest: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """The anisotropy waivers a COMMITTED layout manifest records.

    `compose` writes the waivers it was given into `<stem>.layout.json`
    (`anisotropy_waivers`), so the plate can be re-verified on its own.  A
    malformed entry is IGNORED rather than fatal: the manifest is an audit
    record, and a broken record must not silently widen the waiver set.
    """
    out: Dict[str, str] = {}
    if not isinstance(manifest, dict):
        return out
    for item in manifest.get("anisotropy_waivers") or []:
        if not isinstance(item, dict):
            continue
        stem = str(item.get("stem") or "").strip()
        reason = str(item.get("reason") or "").strip()
        if stem and reason:
            out[stem] = reason
    return out


def _reflow_isotropy_tolerance(cfg: Dict[str, Any]) -> float:
    """The anisotropy below which a re-cast panel still counts as isotropic.

    The engine's OWN aspect tolerance: a panel under it would never have
    tripped the engine's aspect gate, so reporting it as "decoupled" would
    only add noise (the affine's float residue is around 1e-7).
    """
    gcfg = cfg.get("geometry_and_color") or {}
    try:
        return float(
            (gcfg.get("stroke_auto_quantize") or {}).get("anisotropy_max_ratio", 0.02)
        )
    except (TypeError, ValueError):
        return 0.02


def _audit_reflow_anisotropy(
    manifest: Optional[Dict[str, Any]],
    cfg: Dict[str, Any],
    waivers: Dict[str, str],
) -> Dict[str, Any]:
    """Audit the re-cast anisotropy of every placed panel.

    A panel whose reflow audit cannot be found is reported as a `[NOTE]`
    (anisotropy not policed) rather than passing silently; a panel with MORE
    THAN ONE candidate audit fails closed, because guessing which one
    describes the placed panel would be exactly the silent blind spot this
    check exists to close.
    """
    notes: List[str] = []
    warnings: List[str] = []
    errors: List[str] = []
    waived: List[Dict[str, Any]] = []
    entries: List[Dict[str, Any]] = []
    ceiling = _max_reflow_anisotropy(cfg)
    if manifest is None:
        return {
            "notes": notes,
            "warnings": warnings,
            "errors": errors,
            "waived": waived,
            "entries": entries,
            "ceiling": ceiling,
            "audited": False,
        }
    for p in manifest.get("panels") or []:
        if not isinstance(p, dict):
            continue
        pdf_p = p.get("pdf")
        if not isinstance(pdf_p, str) or not pdf_p:
            continue
        stem = _pdf_stem(pdf_p)
        bare = stem[: -len(_REFLOW_GATED_SUFFIX)] if stem.endswith(_REFLOW_GATED_SUFFIX) else stem
        cands = [c for c in _reflow_audit_candidates(pdf_p) if os.path.isfile(c)]
        entry: Dict[str, Any] = {
            "pdf": os.path.abspath(pdf_p),
            "stem": bare,
            "audit_candidates": [os.path.basename(c) for c in cands],
        }
        if len(cands) > 1:
            msg = (
                f"[ANISOTROPY-AMBIGUOUS] panel `{bare}` has more than one reflow audit "
                f"({', '.join(os.path.basename(c) for c in cands)}); refusing to guess which one "
                f"describes the placed panel."
            )
            errors.append(msg)
            entry["status"] = "ambiguous"
            entries.append(entry)
            continue
        if not cands:
            notes.append(f"[NOTE] no reflow audit for panel `{bare}`; anisotropy not policed")
            entry["status"] = "no_audit"
            entries.append(entry)
            continue
        aniso = _read_reflow_anisotropy(cands[0])
        entry["audit"] = os.path.abspath(cands[0])
        entry["anisotropy"] = aniso
        if aniso is None:
            notes.append(
                f"[NOTE] the reflow audit of panel `{bare}` carries no anisotropy; "
                f"anisotropy not policed"
            )
            entry["status"] = "no_anisotropy"
            entries.append(entry)
            continue
        if aniso > ceiling + 1e-9:
            reason = waivers.get(bare) or waivers.get(stem)
            if reason:
                warnings.append(
                    f"[WAIVED] reflow anisotropy {aniso:.6f} of panel `{bare}` exceeds the "
                    f"{ceiling:.2f} ceiling: {reason}"
                )
                waived.append({
                    "kind": "reflow_anisotropy",
                    "stem": bare,
                    "anisotropy": aniso,
                    "ceiling": ceiling,
                    "detail": reason,
                })
                entry["status"] = "waived"
            else:
                errors.append(
                    f"[ANISOTROPY] reflow anisotropy {aniso:.6f} of panel `{bare}` exceeds the "
                    f"{ceiling:.2f} ceiling; pass `--waive-anisotropy {bare}:<reason>` to waive it"
                )
                entry["status"] = "blocked"
        elif aniso > _reflow_isotropy_tolerance(cfg):
            warnings.append(
                f"[DECOUPLED] panel `{bare}` was re-cast with a decoupled affine "
                f"(anisotropy {aniso:.6f} <= {ceiling:.2f})"
            )
            entry["status"] = "decoupled"
        else:
            entry["status"] = "isotropic"
        entries.append(entry)
    return {
        "notes": notes,
        "warnings": warnings,
        "errors": errors,
        "waived": waived,
        "entries": entries,
        "ceiling": ceiling,
        "audited": True,
    }


# ---------------------------------------------------------------------------
# T23c: read-only reflow-route detector
# ---------------------------------------------------------------------------

#: Font categories (from `inspect_and_fix_fonts`) that recommend the reflow
#: route.  `formula_whitelisted` is deliberately NOT one of them: the profile
#: explicitly whitelists those families, so a Times/STIX formula font is not a
#: reason to re-lay a panel.
_REFLOW_FONT_CATEGORIES = ("forbidden_fallback", "unrecognized")


def _panel_needs_nonuniform_scale(entry: Dict[str, Any], aniso_max: float) -> bool:
    """True when the requested placement needs sx != sy beyond the tolerance.

    Uses the SAME metric `run_compose` refuses on
    (`abs(sx - sy) / max(|sx|, |sy|)`, compared against
    `geometry_and_color.stroke_auto_quantize.anisotropy_max_ratio`) so the
    detector can never disagree with the composer.

    Reuses what the planner/composer ALREADY computed per panel:
      * `compose` records the realised `scale_x` / `scale_y` in the manifest;
      * `plan-layout` records the placed `w_pt` / `h_pt` beside the uniform
        `scale`.  Because `plan-layout` derives the placement from the panel's
        own aspect (`w_pt = scale * w_use`, `h_pt = scale * h_use`), the implied
        `sx` and `sy` are both exactly `scale`, so this branch is structurally
        `False` for a plan-layout payload -- the planner never requests a
        non-uniform scale.
    """
    sx = entry.get("scale_x")
    sy = entry.get("scale_y")
    if sx is None or sy is None:
        sc = entry.get("scale")
        w = entry.get("w_pt")
        h = entry.get("h_pt")
        if sc is None or w is None or h is None:
            return False
        try:
            fsc = float(sc)
            fw, fh = float(w), float(h)
        except (TypeError, ValueError):
            return False
        if fsc <= 0.0 or fw <= 0.0 or fh <= 0.0:
            return False
        # `w_pt / w_use == scale` and `h_pt / h_use == scale` by construction.
        sx = fsc
        sy = fsc
    try:
        fx, fy = float(sx), float(sy)
    except (TypeError, ValueError):
        return False
    if fx <= 0.0 or fy <= 0.0:
        return False
    return abs(fx - fy) / max(abs(fx), abs(fy), 1e-9) > aniso_max


def _detect_reflow_route(
    cfg: Dict[str, Any],
    panel_entries: Sequence[Dict[str, Any]],
) -> Tuple[bool, str]:
    """Read-only detector.  Never mutates anything and never changes a decision.

    Returns `(recommended, reason)`.
    """
    fcfg = cfg.get("fonts", {}) if isinstance(cfg, dict) else {}
    gcfg = cfg.get("geometry_and_color", {}) if isinstance(cfg, dict) else {}
    aniso_max = float(
        gcfg.get("stroke_auto_quantize", {}).get("anisotropy_max_ratio", 0.02)
    )
    forbidden_fb = tuple(fcfg.get("forbidden_fallback_prefixes", ()))
    allowed_txt = tuple(fcfg.get("allowed_text_prefixes", ()))

    font_hits: List[str] = []
    scale_hits: List[str] = []
    seen_pdfs: Set[str] = set()

    for entry in panel_entries:
        if not isinstance(entry, dict):
            continue
        pdf_p = entry.get("pdf")
        if isinstance(pdf_p, str) and pdf_p and pdf_p not in seen_pdfs and os.path.exists(pdf_p):
            seen_pdfs.add(pdf_p)
            try:
                with pikepdf.open(pdf_p) as spdf:
                    frep = inspect_and_fix_fonts(spdf, cfg, apply_fix=False)
            except Exception:
                frep = {"fonts": []}
            for f in frep.get("fonts", []):
                if f.get("category") in _REFLOW_FONT_CATEGORIES:
                    font_hits.append(
                        f"{os.path.basename(pdf_p)}:{f.get('basefont')} ({f.get('category')})"
                    )
        if _panel_needs_nonuniform_scale(entry, aniso_max):
            scale_hits.append(os.path.basename(str(pdf_p)) if pdf_p else f"panel {entry.get('index')}")

    reasons: List[str] = []
    if font_hits:
        reasons.append(
            f"font(s) outside the allowed text prefixes {list(allowed_txt)} / inside the "
            f"forbidden fallback prefixes {list(forbidden_fb)}: {sorted(set(font_hits))[:6]}"
        )
    if scale_hits:
        reasons.append(
            f"requested placement needs a non-uniform scale (> {aniso_max:.4f} aspect "
            f"deviation): {sorted(set(scale_hits))[:6]}"
        )
    return (bool(reasons), "; ".join(reasons) if reasons else "no reflow trigger detected")


def _route_payload(recommended: bool, taken: bool, reason: str, spec: Optional[str]) -> Dict[str, Any]:
    return {
        "recommended": bool(recommended),
        "taken": bool(taken),
        "reason": str(reason),
        "spec": os.path.abspath(spec) if spec else None,
    }


def _run_route_if_requested(
    args: argparse.Namespace,
    cfg: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Run the reflow chain when the caller explicitly asked for the route.

    Returns `(payload, error_message)`.  `payload is None` and `error_message is
    None` means "no route requested" (the default, unchanged path).
    """
    spec_path = getattr(args, "reflow_spec", None)
    route = getattr(args, "route", None)
    if not spec_path and not route:
        return None, None
    if route and route != "reflow-panel":
        return None, f"Unknown `--route {route}`; the only route is `reflow-panel`."
    if not spec_path:
        return None, (
            "Refused: taking the reflow route requires `--reflow-spec <spec.json>`. "
            "The engine needs caller-supplied `source_frame_td` / `target_frame_td` / "
            "`source_cell_td` / `prune_rects_td`; this subcommand cannot derive them, "
            "so there is no automatic route."
        )
    try:
        return _run_reflow_chain(spec_path, cfg), None
    except ReflowEngineUnavailable as exc:
        return None, f"REFLOW ENGINE UNAVAILABLE: {exc}"
    except ReflowRefusal as exc:
        return None, str(exc)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Scientific Figure Preflight & AI Readiness CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_ins = sub.add_parser("inspect")
    sp_ins.add_argument("pdf", help="Input single-panel PDF path")
    sp_ins.add_argument("--png", default=None, help="Optional paired PNG path for SSIM & mtime drift check")
    sp_ins.add_argument("--profile", default=None, help="Optional style_profile.yaml override")
    sp_ins.add_argument("--single-panel", action="store_true", help="Warn if page dimensions >= 200x220 mm (suspected full-page multi-panel layout)")
    sp_ins.add_argument("--output", required=True, help="Required JSON output report path")

    sp_ver = sub.add_parser("verify")
    sp_ver.add_argument("pdf", help="Input single-panel PDF path")
    sp_ver.add_argument("--profile", default=None, help="Optional style_profile.yaml override")
    _add_verify_gate_args(sp_ver, allow_map_stroke=False)
    sp_ver.add_argument(
        "--waive-anisotropy",
        dest="waive_anisotropy",
        action="append",
        default=[],
        metavar="STEM:REASON",
        help=(
            "Repeatable waiver for a re-cast panel whose decoupled anisotropy exceeds "
            "`geometry_and_color.max_reflow_anisotropy_ratio` (default 0.40). A plate "
            "committed with a waiver carries it in its `<stem>.layout.json`, so this flag "
            "is only needed for a panel the manifest does not already cover."
        ),
    )
    sp_ver.add_argument("--output", required=True, help="Required JSON output report path")

    for nm in ("sanitize", "gate"):
        sp = sub.add_parser(nm, aliases=["run"] if nm == "gate" else [])
        sp.add_argument("pdf", help="Input PDF path")
        sp.add_argument("-o", "--out-pdf", default=None, help="Output PDF path (optional only with `--in-place`)")
        sp.add_argument("--in-place", action="store_true", help="Overwrite input path only after fail-closed Gate 1 verify PASS")
        sp.add_argument("--backup", dest="backup_if_exists", action="store_true", default=True, help="Create `_backup/<stem>.orig.pdf` if missing before overwriting an existing target (default)")
        sp.add_argument("--no-backup", dest="backup_if_exists", action="store_false", help="Disable automatic `_backup/<stem>.orig.pdf` creation")
        sp.add_argument("--profile", default=None, help="Optional style_profile.yaml override")
        sp.add_argument("--no-white-strip", action="store_true")
        sp.add_argument("--no-bbox-tighten", action="store_true")
        sp.add_argument("--no-stage2", action="store_true", help="Run Stage 1 structural cleanup only (disable Stage 2 auto-repairs)")
        _add_verify_gate_args(sp, allow_map_stroke=True)
        if nm == "sanitize":
            sp.add_argument("--gate", action="store_true", help="Stage sanitize -> verify -> print checklist -> refuse commit unless PASS (mandatory with `--in-place`)")
        else:
            sp.add_argument("--route", dest="route", choices=["reflow-panel"], default=None, help="Take the `reflow-panel` route (requires `--reflow-spec`; never automatic)")
            sp.add_argument("--reflow-spec", dest="reflow_spec", default=None, help="Reflow spec JSON used when `--route reflow-panel` is requested")
            sp.add_argument(
                "--waive-anisotropy",
                dest="waive_anisotropy",
                action="append",
                default=[],
                metavar="STEM:REASON",
                help=(
                    "Repeatable waiver for a re-cast panel whose decoupled anisotropy exceeds "
                    "`geometry_and_color.max_reflow_anisotropy_ratio` (default 0.40)."
                ),
            )
        sp.add_argument("--output", required=True, help="Required JSON output report path")

    sp_cp = sub.add_parser("crop-prune")
    sp_cp.add_argument("pdf", help="Input legacy multi-panel PDF path")
    sp_cp.add_argument("--clip", nargs=4, type=float, required=True, metavar=("X0", "Y0", "X1", "Y1"), help="Top-down clip box in pt")
    sp_cp.add_argument("-o", "--out-pdf", required=True, help="Output cropped PDF path")
    sp_cp.add_argument("--legacy-no-source", action="store_true", help="Explicitly unlock legacy physical PDF stream cropping")
    sp_cp.add_argument("--reason", default="", help="Required human rationale recorded in <stem>.legacy_audit.json")
    sp_cp.add_argument("--allow-bounded-clip", action="store_true", help="Permit bounded clip wrapper on crossing curved paths")
    sp_cp.add_argument("--profile", default=None, help="Optional style_profile.yaml override")
    sp_cp.add_argument("--output", required=True, help="Required JSON output report path")

    sp_pl = sub.add_parser("plan-layout")
    sp_pl.add_argument("--spec", default=None, help="Optional JSON input spec with panels/settings")
    sp_pl.add_argument("--panel", action="append", default=[], metavar="SPEC", help="Repeatable `path[:type=plot|diagram][,label=A]`")
    sp_pl.add_argument("--layout-mode", choices=["main", "supp"], default=None, help="Layout policy mode (`main` or `supp`)")
    sp_pl.add_argument("--page-size", nargs=2, type=float, default=None, metavar=("W_PT", "H_PT"), help="Target page size in pt")
    sp_pl.add_argument("--margin-pt", type=float, default=None, help="Left/right/top/bottom margin in pt (default from style_profile.yaml)")
    sp_pl.add_argument("--col-gap-mm", type=float, default=None, help="Horizontal column gap in mm")
    sp_pl.add_argument("--row-gap-mm", type=float, default=None, help="Vertical row gap in mm")
    sp_pl.add_argument("--layout-out", default=None, help="Optional secondary path to write planned compose spec JSON when feasible")
    sp_pl.add_argument("--trim-outer-whitespace", dest="trim_outer_whitespace", action="store_true", default=None, help="Trim outer exported whitespace to tight content bbox before DP planning (default from profile)")
    sp_pl.add_argument("--no-trim-outer-whitespace", dest="trim_outer_whitespace", action="store_false", help="Disable outer exported whitespace trimming during planning")
    sp_pl.add_argument("--profile", default=None, help="Optional style_profile.yaml override")
    sp_pl.add_argument("--reflow-spec", dest="reflow_spec", default=None, help="Take the `reflow-panel` route first: run probe -> build -> Gate on this reflow spec JSON before planning")
    sp_pl.add_argument(
        "--reflow-aware",
        dest="reflow_aware",
        action="append",
        default=[],
        metavar="SPEC",
        help=(
            "Repeatable per-panel reflow spec JSON. In reflow-aware mode the planner derives each "
            "panel's natural aspect from that spec's `source_cell_td` instead of the delivered PDF's "
            "MediaBox (a re-cast may never change a panel's aspect), and the font filters are "
            "neutralised because the re-cast re-typesets the text at fixed point sizes. Panels are "
            "matched to specs by PDF STEM, never by list order."
        ),
    )
    sp_pl.add_argument(
        "--output",
        required=True,
        help=(
            "Required JSON output path (directly usable as `compose --spec` outside "
            "reflow-aware mode; in reflow-aware mode compose the spec `reflow-layout` writes)"
        ),
    )

    sp_cmp = sub.add_parser("compose")
    sp_cmp.add_argument("-o", "--out-pdf", required=True, help="Output composed PDF path")
    sp_cmp.add_argument("--layout-mode", choices=["main", "supp"], default=None, help="Required layout mode (`main` or `supp`, or via `spec['layout_mode']`)")
    sp_cmp.add_argument("--margin-pt", type=float, default=None, help="Page margin in pt (default from `layout.page_margin_mm`)")
    sp_cmp.add_argument("--spec", default=None, help="Optional JSON layout spec path")
    sp_cmp.add_argument("--panel", action="append", default=[], metavar="SPEC", help="Repeatable `path:x_pt,y_pt[,w_pt,h_pt][,clip=x0,y0,x1,y1][,type=plot|diagram]`")
    sp_cmp.add_argument("--label", action="append", default=[], metavar="SPEC", help="Repeatable `TEXT@x_pt,y_pt[,size_pt[,bold|regular]]` drawn via pycairo")
    sp_cmp.add_argument("--page-size", nargs=2, type=float, default=None, metavar=("W_PT", "H_PT"), help="Output page size in pt")
    sp_cmp.add_argument("--allow-nonuniform-scale", action="store_true", help="Permit >2%% aspect-ratio distortion ONLY on `panel_type='diagram'`")
    sp_cmp.add_argument("--legacy-no-source", action="store_true", help="Explicitly unlock legacy panel `clip=` cropping with audit log")
    sp_cmp.add_argument("--reason", default="", help="Required audit rationale when any panel specifies `clip=`")
    sp_cmp.add_argument("--allow-bounded-clip", action="store_true", help="Permit bounded clip wrapper on crossing curved paths during panel `clip=`")
    sp_cmp.add_argument("--allow-legacy-clips", action="store_true", help="Treat internal axes clip expansion as clean")
    sp_cmp.add_argument("--strict-fixed-style", "--strict-fixed-sizes", dest="strict_fixed_style", action="store_true")
    sp_cmp.add_argument("--no-checklist", action="store_true")
    sp_cmp.add_argument("--backup", dest="backup_if_exists", action="store_true", default=True)
    sp_cmp.add_argument("--no-backup", dest="backup_if_exists", action="store_false")
    sp_cmp.add_argument("--trim-outer-whitespace", dest="trim_outer_whitespace", action="store_true", default=None, help="Trim outer exported whitespace cleanly via CropBox + 300 dpi parity (default from profile/spec)")
    sp_cmp.add_argument("--no-trim-outer-whitespace", dest="trim_outer_whitespace", action="store_false", help="Disable outer exported whitespace trimming during composition")
    sp_cmp.add_argument("--profile", default=None, help="Optional style_profile.yaml override")
    sp_cmp.add_argument("--reflow-spec", dest="reflow_spec", default=None, help="Take the `reflow-panel` route first: run probe -> build -> Gate on this reflow spec JSON before composing")
    sp_cmp.add_argument(
        "--waive-anisotropy",
        dest="waive_anisotropy",
        action="append",
        default=[],
        metavar="STEM:REASON",
        help=(
            "Repeatable waiver for a re-cast panel whose decoupled anisotropy exceeds "
            "`geometry_and_color.max_reflow_anisotropy_ratio` (default 0.40). Recorded in the "
            "layout manifest and the verification report as `[WAIVED]`."
        ),
    )
    sp_cmp.add_argument("--output", required=True, help="Required JSON output report path")

    # --- reflow-panel (vendored engine, v2.0) --------------------------------
    sp_rf = sub.add_parser("reflow-panel")
    sp_rf.add_argument("--spec", default=None, help="Reflow spec JSON (see `r00_spec.REQUIRED` / `DEFAULTS`). Omit it to have a MINIMAL spec assembled in memory for a standalone single-panel PDF that needs no pruning")
    sp_rf.add_argument("-o", "--out-pdf", dest="out_pdf", default=None, help="Override the spec's `output_pdf` (must stay under `scratch_root`)")
    sp_rf.add_argument("--audit-json", dest="audit_json", default=None, help="Override the spec's `audit_json` (must stay under `scratch_root`)")
    sp_rf.add_argument("--scratch-root", dest="scratch_root", default=None, help="Override the spec's `scratch_root`; must already exist")
    # --- minimal-spec inputs (only read when `--spec` is absent) -------------
    sp_rf.add_argument("--source-pdf", dest="source_pdf", default=None, help="Source panel PDF for the minimal spec")
    sp_rf.add_argument("--source-page", dest="source_page", type=int, default=0, help="Source page index for the minimal spec")
    sp_rf.add_argument("--font-regular-ttf", dest="font_regular_ttf", default=None, help="Regular face TTF for the minimal spec")
    sp_rf.add_argument("--font-bold-ttf", dest="font_bold_ttf", default=None, help="Bold face TTF for the minimal spec")
    sp_rf.add_argument("--target-w-pt", dest="target_w_pt", type=float, default=None, help="Target CELL width in pt; the engine derives `target_frame_td` from it")
    sp_rf.add_argument("--target-h-pt", dest="target_h_pt", type=float, default=None, help="Target CELL height in pt; the engine derives `target_frame_td` from it")
    for _opts, _kw in _REFLOW_PASSTHROUGH_ARGS:
        sp_rf.add_argument(*_opts, **_kw)
    sp_rf.add_argument("--layout-mode", choices=["main", "supp"], default=None, help="Enable Domain 9 (Layout & Row Fill) checks when the produced panel is staged through the Gate")
    sp_rf.add_argument("--layout-manifest", default=None, help="Optional `<stem>.layout.json` layout manifest for the Gate stage")
    sp_rf.add_argument("--profile", default=None, help="Optional style_profile.yaml override")
    sp_rf.add_argument("--output", required=True, help="Required JSON output report path")

    # --- reflow-layout (orchestrator: plan -> per-panel re-cast) -----------
    sp_rl = sub.add_parser("reflow-layout")
    sp_rl.add_argument("--layout", required=True, help="Planned layout JSON (a `plan-layout` output)")
    sp_rl.add_argument(
        "--reflow-spec",
        dest="reflow_spec",
        action="append",
        default=[],
        metavar="SPEC",
        help="Repeatable per-panel reflow spec JSON; panels are matched to specs by PDF STEM",
    )
    sp_rl.add_argument(
        "--out-dir",
        dest="out_dir",
        required=True,
        help="Existing directory the re-cast panels are written to (the engine's scratch root)",
    )
    sp_rl.add_argument(
        "--compose-spec",
        dest="compose_spec",
        default=None,
        help=(
            "Path of the compose spec the orchestrator writes; its panel entries point at the "
            "re-cast outputs, so `compose --spec <this file>` places every panel at its own "
            "aspect with no hand-edited path. Default: `<out-dir>/<layout stem>.compose.json`."
        ),
    )
    sp_rl.add_argument("--profile", default=None, help="Optional style_profile.yaml override")
    sp_rl.add_argument("--output", required=True, help="Required JSON output report path")

    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_profile(args.profile)

    try:
        report_target = getattr(args, "output", None)
        if report_target:
            pdf_target = getattr(args, "out_pdf", None)
            protected = [getattr(args, k, None) for k in
                         ("pdf", "spec", "png", "out_pdf", "layout_manifest", "profile")]
            if pdf_target:
                protected += [os.path.splitext(pdf_target)[0] + ext
                              for ext in (".layout.json", ".legacy_audit.json", ".reflow.json")]
            if args.cmd in ("plan-layout", "compose"):
                panel_parser = _parse_plan_panel_spec if args.cmd == "plan-layout" else _parse_compose_panel_spec
                if args.spec:
                    with open(args.spec, encoding="utf-8-sig") as sf:
                        for rec in json.load(sf).get("panels", []):
                            protected.append((rec if isinstance(rec, dict) else panel_parser(rec))["pdf"])
                protected.extend(panel_parser(raw)["pdf"] for raw in (args.panel or ()))
            if args.cmd == "plan-layout":
                protected.extend(getattr(args,"reflow_aware",None) or ())
            _distinct_targets(protected, [report_target, getattr(args,"layout_out",None)])
        if args.cmd == "reflow-panel":
            return _cmd_reflow_panel(args, cfg)

        if args.cmd == "reflow-layout":
            return _cmd_reflow_layout(args, cfg)

        if args.cmd == "inspect":
            res = run_inspect(args.pdf, cfg, png_path=args.png, single_panel=args.single_panel)
            write_json_report(res, args.output)
            print(f"Inspect OK. Report written to: {args.output}")
            return 0

        if args.cmd in ("sanitize", "gate", "run"):
            eff_out, err_msg = _resolve_gate_target(args)
            if err_msg or eff_out is None:
                print(err_msg, file=sys.stderr)
                write_json_report(
                    {"status": "BLOCKED", "gate_decision": "BLOCKED", "committed": False, "error": err_msg},
                    args.output,
                )
                return 2
            route_payload, route_err = _run_route_if_requested(args, cfg)
            if route_err:
                print(route_err, file=sys.stderr)
                write_json_report(
                    {
                        "status": "BLOCKED",
                        "gate_decision": "BLOCKED",
                        "committed": False,
                        "error": route_err,
                        "route": _route_payload(False, False, route_err, getattr(args, "reflow_spec", None)),
                    },
                    args.output,
                )
                return 2
            use_gate = (args.cmd in ("gate", "run")) or bool(getattr(args, "gate", False))
            if args.in_place and not use_gate:
                msg = "Refused: `--in-place` on `sanitize` requires `--gate` (or use `gate <pdf> --in-place`)."
                print(msg, file=sys.stderr)
                write_json_report(
                    {"status": "BLOCKED", "gate_decision": "BLOCKED", "committed": False, "error": msg},
                    args.output,
                )
                return 2
            pres_x = getattr(args, "preserve_xobject", None) or None
            pres_r = getattr(args, "preserve_region", None) or None
            map_s = getattr(args, "map_stroke", None) or None
            waive_mf = getattr(args, "waive_min_font", None)
            en_stage2 = not bool(getattr(args, "no_stage2", False))
            if use_gate:
                res = run_gate(
                    args.pdf,
                    eff_out,
                    cfg,
                    png_path=args.png,
                    allow_legacy_clips=args.allow_legacy_clips,
                    strict_fixed_style=True if args.strict_fixed_style else None,
                    single_panel=args.single_panel,
                    include_checklist=not args.no_checklist,
                    strip_white_bg=not args.no_white_strip,
                    tighten_bboxes=not args.no_bbox_tighten,
                    preserve_xobjects=pres_x,
                    preserve_regions_td=pres_r,
                    waive_min_font=waive_mf,
                    map_strokes=map_s,
                    enable_stage2=en_stage2,
                    in_place=args.in_place,
                    backup_if_exists=args.backup_if_exists,
                    layout_mode=getattr(args, "layout_mode", None),
                    layout_manifest=getattr(args, "layout_manifest", None),
                    waive_anisotropy=getattr(args, "waive_anisotropy", None),
                )
                _det_rec, _det_reason = _detect_reflow_route(cfg, [{"pdf": args.pdf}])
                res["route"] = _route_payload(
                    _det_rec,
                    route_payload is not None,
                    _det_reason if route_payload is None
                    else f"explicit `--route reflow-panel` / `--reflow-spec`; detector: {_det_reason}",
                    getattr(args, "reflow_spec", None),
                )
                if route_payload is not None:
                    res["reflow"] = route_payload
                write_json_report(res, args.output)
                if not args.no_checklist:
                    _print_verify_checklist(res)
                if res["gate_decision"] == "COMMITTED":
                    print(f"Gate COMMITTED -> {eff_out} (0 errors, {res['warning_count']} warnings). Report: {args.output}")
                    return 0
                print(
                    f"Gate BLOCKED ({res['error_count']} errors, {res['warning_count']} warnings; `{eff_out}` NOT written). Report: {args.output}",
                    file=sys.stderr,
                )
                return 2

            res = run_sanitize(
                args.pdf,
                eff_out,
                cfg,
                strip_white_bg=not args.no_white_strip,
                tighten_bboxes=not args.no_bbox_tighten,
                preserve_xobjects=pres_x,
                preserve_regions_td=pres_r,
                map_strokes=map_s,
                enable_stage2=en_stage2,
                in_place=False,
            )
            write_json_report(res, args.output)
            print(f"Sanitize OK -> {eff_out} (Report: {args.output})")
            return 0

        if args.cmd == "verify":
            res = run_verify(
                args.pdf,
                cfg,
                png_path=args.png,
                allow_legacy_clips=args.allow_legacy_clips,
                strict_fixed_style=True if args.strict_fixed_style else None,
                single_panel=args.single_panel,
                include_checklist=not args.no_checklist,
                from_gate=False,
                preserve_xobjects=getattr(args, "preserve_xobject", None) or None,
                preserve_regions_td=getattr(args, "preserve_region", None) or None,
                waive_min_font=getattr(args, "waive_min_font", None),
                layout_mode=getattr(args, "layout_mode", None),
                layout_manifest=getattr(args, "layout_manifest", None),
                waive_anisotropy=getattr(args, "waive_anisotropy", None),
            )
            write_json_report(res, args.output)
            if not args.no_checklist:
                _print_verify_checklist(res)
            print(f"Verify {res['status']} ({res['error_count']} errors, {res['warning_count']} warnings). Report: {args.output}")
            return 0 if res["status"] == "PASS" else 2

        if args.cmd == "plan-layout":
            route_payload, route_err = _run_route_if_requested(args, cfg)
            if route_err:
                print(route_err, file=sys.stderr)
                write_json_report(
                    {
                        "status": "BLOCKED",
                        "feasible": False,
                        "error": route_err,
                        "route": _route_payload(False, False, route_err, getattr(args, "reflow_spec", None)),
                    },
                    args.output,
                )
                return 2
            res = run_plan_layout(
                cfg,
                layout_mode=args.layout_mode,
                spec_path=args.spec,
                panel_specs=args.panel,
                page_size_pt=tuple(args.page_size) if args.page_size else None,
                margin_pt=args.margin_pt,
                col_gap_mm=args.col_gap_mm,
                row_gap_mm=args.row_gap_mm,
                layout_out=args.layout_out,
                trim_outer_whitespace=args.trim_outer_whitespace,
                reflow_specs=getattr(args, "reflow_aware", None) or None,
            )
            _det_rec, _det_reason = _detect_reflow_route(cfg, res.get("panels") or [])
            res["route"] = _route_payload(
                _det_rec,
                route_payload is not None,
                _det_reason if route_payload is None
                else f"explicit `--reflow-spec`; detector: {_det_reason}",
                getattr(args, "reflow_spec", None),
            )
            if route_payload is not None:
                res["reflow"] = route_payload
            write_json_report(res, args.output)
            if res.get("feasible"):
                print(
                    f"Plan-layout FEASIBLE ({len(res['rows'])} row(s), {len(res['panels'])} panel(s), "
                    f"font_ratio={res['font_consistency_ratio']}x). Spec: {args.output}"
                )
                return 0
            print(f"Plan-layout INFEASIBLE: {res.get('error', '')}. Report: {args.output}", file=sys.stderr)
            return 2

        if args.cmd == "crop-prune":
            if not args.legacy_no_source or not str(args.reason).strip():
                err_msg = "Refused: `crop-prune` requires explicit `--legacy-no-source --reason \"<why>\"`."
                print(err_msg, file=sys.stderr)
                write_json_report({"status": "BLOCKED", "error": err_msg}, args.output)
                return 2
            res = run_crop_prune(
                args.pdf,
                tuple(args.clip),
                args.out_pdf,
                args.reason.strip(),
                cfg,
                allow_bounded_clip=args.allow_bounded_clip,
            )
            write_json_report(res, args.output)
            print(f"Legacy crop-prune OK -> {args.out_pdf} (Audit: {res['legacy_audit_file']})")
            return 0

        if args.cmd == "compose":
            route_payload, route_err = _run_route_if_requested(args, cfg)
            if route_err:
                print(route_err, file=sys.stderr)
                write_json_report(
                    {
                        "status": "BLOCKED",
                        "gate_decision": "BLOCKED",
                        "committed": False,
                        "error": route_err,
                        "route": _route_payload(False, False, route_err, getattr(args, "reflow_spec", None)),
                    },
                    args.output,
                )
                return 2
            res = run_compose(
                args.out_pdf,
                cfg,
                layout_mode=args.layout_mode,
                margin_pt=args.margin_pt,
                spec_path=args.spec,
                panel_specs=args.panel,
                label_specs=args.label,
                page_size_pt=tuple(args.page_size) if args.page_size else None,
                allow_nonuniform_scale=args.allow_nonuniform_scale,
                legacy_no_source=args.legacy_no_source,
                reason=args.reason,
                allow_bounded_clip=args.allow_bounded_clip,
                allow_legacy_clips=args.allow_legacy_clips,
                strict_fixed_style=True if args.strict_fixed_style else None,
                include_checklist=not args.no_checklist,
                backup_if_exists=args.backup_if_exists,
                trim_outer_whitespace=args.trim_outer_whitespace,
                waive_anisotropy=getattr(args, "waive_anisotropy", None),
            )
            # The committed `<stem>.layout.json` already records the realised
            # `scale_x` / `scale_y` per panel, so the detector reads it back
            # read-only instead of re-deriving the placement.
            _det_entries: List[Dict[str, Any]] = []
            _lf = res.get("layout_file")
            if _lf and os.path.exists(_lf):
                try:
                    with open(_lf, "r", encoding="utf-8") as _fh:
                        _det_entries = json.load(_fh).get("panels") or []
                except Exception:
                    _det_entries = []
            _det_rec, _det_reason = _detect_reflow_route(cfg, _det_entries)
            res["route"] = _route_payload(
                _det_rec,
                route_payload is not None,
                _det_reason if route_payload is None
                else f"explicit `--reflow-spec`; detector: {_det_reason}",
                getattr(args, "reflow_spec", None),
            )
            if route_payload is not None:
                res["reflow"] = route_payload
            write_json_report(res, args.output)
            if not args.no_checklist:
                _print_verify_checklist(res)
            if res["gate_decision"] == "COMMITTED":
                print(f"Compose COMMITTED -> {args.out_pdf} (0 errors, {res['warning_count']} warnings). Report: {args.output}")
                return 0
            print(
                f"Compose BLOCKED ({res['error_count']} errors, {res['warning_count']} warnings; `{args.out_pdf}` NOT written). Report: {args.output}",
                file=sys.stderr,
            )
            return 2
    except PermissionError as exc:
        print(f"File locked (PermissionError): {exc}", file=sys.stderr)
        return 1
    except BackupRefusalError as exc:
        # A refused run must not leave the previous run's COMMITTED report on
        # disk: a consumer reading `--output` afterwards would see a lie.  The
        # file itself is already fail-closed (the raise precedes os.replace).
        try:
            write_json_report(
                {"status": "BLOCKED", "gate_decision": "BLOCKED",
                 "committed": False, "error": str(exc)},
                getattr(args, "output", None),
            )
        except Exception:
            pass
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
