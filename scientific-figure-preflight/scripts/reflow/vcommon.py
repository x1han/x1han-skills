# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""vcommon.py - shared helpers for the v01..v06 verification harness.

The harness re-reads the EMITTED PDF with the same extractor the engine used on
the source, so every check is against the file on disk, not against the
engine's own bookkeeping.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pikepdf

import r01_extract
import r05_layer2

TIER_SET = (0.25, 0.5, 0.75, 1.0)

# Deliberately duplicated from r07_emit.TRANSPARENCY_1_4_KEYS: the PDF-version
# check must be able to fail even if the writer's own logic is wrong.
TRANSPARENCY_1_4_KEYS = ("/CA", "/ca", "/AIS", "/BM", "/SMask")
# S4: a page-level transparency group also requires 1.4.  This used to be added
# to the key set by v02 but never matched here, so the branch was dead.
PAGE_1_4_KEYS = ("/Group",)


def pdf_version(path: str) -> str:
    """The %PDF-x.y header version of the file on disk."""
    with open(path, "rb") as fh:
        head = fh.read(16)
    if not head.startswith(b"%PDF-"):
        raise ValueError(f"{path}: not a PDF header: {head!r}")
    return head[5:8].decode("ascii")


def required_version_for_keys(keys) -> str:
    """Minimum PDF version the given ExtGState / page keys require."""
    for k in keys:
        if str(k) in TRANSPARENCY_1_4_KEYS or str(k) in PAGE_1_4_KEYS:
            return "1.4"
    return "1.3"


def _ver_tuple(v: str):
    return tuple(int(p) for p in v.split("."))


def load_audit(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_report(path: str, obj: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=1, default=str)
    os.replace(tmp, path)


def parse(path: str, page_index: int = 0, y_flip: float | None = None):
    """Re-parse an emitted PDF page into the primitive IR.

    `y_flip` is the PDF y that maps to top-down 0.  For the EMITTED file use
    `parse_output`, which takes it from `audit["output"]["out_h"]`; this
    entry point is for the SOURCE pdf, whose `y_flip` is its own MediaBox top.
    """
    return r01_extract.extract_page(path, page_index, y_flip=y_flip)


class FrameError(ValueError):
    """The audit does not carry the emitted file's coordinate frame."""


def output_frame(audit: dict) -> dict:
    """The emitted file's coordinate frame, read from the audit.

    The emitted page is a LOCAL, zero-origin window onto the delivered page:

        x_pdf = x_delivered - origin_x
        y_pdf = out_h - y_delivered

    so a y read back with the `out_h` flip is ALREADY a delivered-page top-down
    y, while an x read back from the file is LOCAL and needs `+ origin_x`
    before it can be compared with a spec / affine / audit-log value.  Every
    cross-comparison in v01..v06 that mixes the two frames must say so
    explicitly - a silent mismatch is exactly the class of bug this pair exists
    to prevent.

    Fails closed: an audit without `output.out_h` and
    `output.delivered_origin_pt` is refused rather than defaulting to the
    delivered page height, which would silently restore the old frame.
    """
    out = audit.get("output") or {}
    if "out_h" not in out or "delivered_origin_pt" not in out:
        raise FrameError(
            "audit['output'] carries no 'out_h' / 'delivered_origin_pt', so the "
            "emitted file's coordinate frame is unknown; refusing to guess the "
            "delivered page height. Re-run the engine - the audit is written by "
            "r08_audit.build_audit.")
    origin = out["delivered_origin_pt"]
    if not isinstance(origin, (list, tuple)) or len(origin) != 2:
        raise FrameError(
            f"audit['output']['delivered_origin_pt'] must be [llx, lly]; got "
            f"{origin!r}")
    # S4: close the zero-origin loop.  `rect_td` is the DELIVERED-PAGE rect of
    # the emitted window, so the y of `delivered_origin_pt` is exactly
    # `delivered_page_height - rect_td[3]`.  This function is shared by
    # v01..v06, so a frame that drifted here would corrupt every verifier at
    # once: refuse rather than measure against a silently wrong frame.
    if "rect_td" not in out:
        raise FrameError(
            "audit['output'] carries no 'rect_td', so the emitted window cannot "
            "be reconciled with 'delivered_origin_pt'; refusing to guess. "
            "Re-run the engine - the audit is written by r08_audit.build_audit.")
    rect_td = out["rect_td"]
    if not isinstance(rect_td, (list, tuple)) or len(rect_td) != 4:
        raise FrameError(
            f"audit['output']['rect_td'] must be [x0, y0, x1, y1]; got "
            f"{rect_td!r}")
    page_size = (audit.get("spec") or {}).get("delivered_page_size_pt")
    if not isinstance(page_size, (list, tuple)) or len(page_size) != 2:
        raise FrameError(
            "audit['spec'] carries no 'delivered_page_size_pt', so the "
            "delivered page height is unknown; refusing to guess.")
    page_h = float(page_size[1])
    want_lly = page_h - float(rect_td[3])
    if abs(float(origin[1]) - want_lly) > 1e-6:
        raise FrameError(
            f"audit['output']['delivered_origin_pt'][1] = {float(origin[1])!r} "
            f"does not equal delivered_page_height - rect_td[3] = {want_lly!r} "
            f"(page_h={page_h!r}); the emitted frame is inconsistent with the "
            f"declared window.")
    return {"out_h": float(out["out_h"]),
            "origin_x": float(origin[0]),
            "delivered_origin_pt": [float(origin[0]), float(origin[1])]}


def parse_output(path: str, audit: dict, page_index: int = 0):
    """Re-parse the EMITTED page, flipping y with the file's own `out_h`.

    `y_flip` is the PDF y that maps to top-down 0.  It must come from
    `audit["output"]["out_h"]`: with the zero-origin local box the delivered
    page height is NOT that constant, and using it would shift every emitted y
    by `delivered_h - out_h`.
    """
    fr = output_frame(audit)
    return r01_extract.extract_page(path, page_index, y_flip=fr["out_h"])


def td(page, p):
    return (p[0], page.y_flip - p[1])


def pm_to_td(mediabox, out_h: float, x: float, y: float):
    """PyMuPDF page coords -> the emitted file's top-down pt.

    PyMuPDF normalises page.rect to the MediaBox top-left, so the MediaBox
    origin has to be added back.  `out_h` is THIS file's y-flip constant (see
    `output_frame`), so the returned y is a delivered-page top-down y while the
    returned x is the file's own LOCAL x.
    """
    return (x + mediabox[0], out_h - mediabox[3] + y)


def scan_text_ops(path: str, page_index: int = 0):
    """Raw per-BT op scan of the emitted content stream (independent of r01)."""
    pdf = pikepdf.open(path)
    try:
        page = pdf.pages[page_index]
        blocks = []
        cur = None
        n_do = 0
        for inst in pikepdf.parse_content_stream(page.obj):
            if isinstance(inst, pikepdf.ContentStreamInlineImage):
                continue
            op = str(inst.operator)
            a = list(inst.operands)
            if op == "BT":
                cur = {"ops": [], "fonts": [], "sizes": []}
            elif op == "ET":
                if cur is not None:
                    blocks.append(cur)
                cur = None
            elif cur is not None:
                cur["ops"].append((op, a))
                if op == "Tf":
                    cur["fonts"].append(str(a[0]))
                    cur["sizes"].append(float(a[1]))
            elif op == "Do":
                n_do += 1
        return {"blocks": blocks, "n_do": n_do}
    finally:
        pdf.close()


def font_objects(path: str, page_index: int = 0):
    """Return {resource: {...}} describing every font object on the page."""
    pdf = pikepdf.open(path)
    try:
        res = pdf.pages[page_index].obj.get("/Resources", pikepdf.Dictionary())
        fonts = res.get("/Font", pikepdf.Dictionary())
        out = {}
        for name, f in fonts.items():
            rec = {
                "resource": str(name),
                "subtype": str(f.get("/Subtype", "")),
                "basefont": str(f.get("/BaseFont", "")),
                "encoding": str(f.get("/Encoding", "")),
                "has_tounicode": "/ToUnicode" in f,
                "has_descendants": "/DescendantFonts" in f,
            }
            if "/DescendantFonts" in f and len(f["/DescendantFonts"]):
                d = f["/DescendantFonts"][0]
                rec["descendant_subtype"] = str(d.get("/Subtype", ""))
                rec["has_dw"] = "/DW" in d
                rec["has_w"] = "/W" in d
                cid = d.get("/CIDToGIDMap")
                rec["cidtogidmap"] = (str(cid) if cid is not None else None)
                rec["cidtogidmap_is_identity"] = (
                    cid is not None and not isinstance(cid, pikepdf.Stream)
                    and str(cid) == "/Identity")
                fd = d.get("/FontDescriptor")
                rec["has_fontfile2"] = bool(fd is not None and "/FontFile2" in fd)
                if fd is not None and "/FontFile2" in fd:
                    rec["fontfile2_bytes"] = bytes(fd["/FontFile2"].read_bytes())
                if "/W" in d:
                    rec["w_array"] = d["/W"]
            out[str(name)] = rec
        return out
    finally:
        pdf.close()


def check(name: str, ok: bool, detail) -> dict:
    return {"check": name, "passed": bool(ok), "detail": detail}


# --------------------------------------------------------------- geometry ---
def axis_segments(drawings, mb, out_h: float):
    """Axis-aligned straight segments from get_drawings(), top-down pt.

    Returns (horiz, vert); each entry carries the bbox endpoints, the length and
    the drawing's effective stroke width / type.  `out_h` is the file's own
    y-flip constant, so the y values are delivered-page top-down and the x
    values are the file's LOCAL x (see `output_frame`).
    """
    horiz, vert = [], []
    for d in drawings:
        r = d["rect"]
        x0, y0 = pm_to_td(mb, out_h, r.x0, r.y0)
        x1, y1 = pm_to_td(mb, out_h, r.x1, r.y1)
        w, h = abs(x1 - x0), abs(y1 - y0)
        if h <= 1e-6 and w > 0:
            horiz.append({"x0": min(x0, x1), "x1": max(x0, x1),
                          "y": 0.5 * (y0 + y1), "len": w,
                          "width": d.get("width"), "type": d.get("type")})
        elif w <= 1e-6 and h > 0:
            vert.append({"y0": min(y0, y1), "y1": max(y0, y1),
                         "x": 0.5 * (x0 + x1), "len": h,
                         "width": d.get("width"), "type": d.get("type")})
    return horiz, vert


def axes_frame(horiz, vert, long_frac: float = 0.9):
    """Identify the bottom spine and the left spine EXPLICITLY (M2).

    The two gridlines are exactly as long as the bottom spine, so a
    max(length) tie-break cannot tell them apart - and the frame's bottom y was
    therefore never actually compared against the declared target.  The bottom
    spine is the LONG horizontal at the LARGEST top-down y; the left spine is
    the LONG vertical at the SMALLEST x.
    """
    if not horiz or not vert:
        return None
    max_h = max(s["len"] for s in horiz)
    max_v = max(s["len"] for s in vert)
    long_h = [s for s in horiz if s["len"] >= long_frac * max_h]
    long_v = [s for s in vert if s["len"] >= long_frac * max_v]
    bottom = max(long_h, key=lambda s: s["y"])
    left = min(long_v, key=lambda s: s["x"])
    return {
        "bottom_spine": bottom,
        "left_spine": left,
        "frame_td": [bottom["x0"], left["y0"], bottom["x1"], bottom["y"]],
        "n_long_horiz": len(long_h),
        "n_long_vert": len(long_v),
    }


def axis_ticks(horiz, vert, frame_td, max_len: float, tol: float):
    """Ticks: short axis-aligned segments with exactly one endpoint on a spine."""
    fx0, fy0, fx1, fy1 = frame_td
    x_ticks, y_ticks = [], []
    for s in vert:
        if s["len"] > max_len + 1e-6:
            continue
        if abs(s["y0"] - fy1) <= tol:
            x_ticks.append({"on": (s["x"], fy1), "tip": (s["x"], s["y1"]),
                            "length": s["len"], "width": s["width"]})
        elif abs(s["y1"] - fy1) <= tol:
            x_ticks.append({"on": (s["x"], fy1), "tip": (s["x"], s["y0"]),
                            "length": s["len"], "width": s["width"]})
    for s in horiz:
        if s["len"] > max_len + 1e-6:
            continue
        if abs(s["x1"] - fx0) <= tol:
            y_ticks.append({"on": (fx0, s["y"]), "tip": (s["x0"], s["y"]),
                            "length": s["len"], "width": s["width"]})
        elif abs(s["x0"] - fx1) <= tol:
            y_ticks.append({"on": (fx1, s["y"]), "tip": (s["x1"], s["y"]),
                            "length": s["len"], "width": s["width"]})
    return x_ticks, y_ticks


# ---------------------------------------------------------- marker shapes ---
def _shape_key(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0, y0 = min(xs), min(ys)
    return [(x - x0, y - y0) for (x, y) in pts]


def source_form_shapes(src, tol: float = 1e-6):
    """Shape signatures of the SOURCE marker Forms, read from the source PDF.

    A signature is the Form's construction point set translated so its own
    minimum corner is at the origin, so it is independent of where the marker
    sits on the page.  Used to identify marker paths in the EMITTED file
    without consulting the engine's emission log.
    """
    out = []
    for m in src.markers:
        scale = r05_layer2._assert_translate_only(m)
        pts = [(scale * px, -scale * py) for (px, py) in r05_layer2.form_points(m)]
        out.append({"name": str(m.name), "n_pts": len(pts),
                    "key": _shape_key(pts)})
    return out


def emitted_marker_paths(page, shapes, tol: float = 1e-6):
    """Emitted paths whose SHAPE matches a source marker Form.

    Returns (matches, unmatched_path_indices).  A marker that has been squashed,
    rotated or resized does not match and therefore does not count as a marker
    - which is exactly what makes this a measurement of the file.
    """
    matches = []
    for i, p in enumerate(page.paths):
        pts = [tuple(q) for q in p.pts_td(page.y_flip)]
        if len(pts) < 3:
            continue
        key = _shape_key(pts)
        for s in shapes:
            if s["n_pts"] != len(key):
                continue
            err = max(max(abs(a[0] - b[0]), abs(a[1] - b[1]))
                      for a, b in zip(key, s["key"]))
            if err <= tol:
                matches.append({"path_index": i, "form": s["name"],
                                "shape_error_pt": err})
                break
    return matches


def finish(report_path: str, checks: list, extra: dict | None = None) -> int:
    failed = [c for c in checks if not c["passed"]]
    out = {"checks": checks, "n_checks": len(checks),
           "n_failed": len(failed), "passed": not failed}
    if extra:
        out.update(extra)
    write_report(report_path, out)
    for c in checks:
        print(f"  [{'PASS' if c['passed'] else 'FAIL'}] {c['check']}: {c['detail']}")
    print(f"{'ALL PASS' if not failed else 'FAILED'} "
          f"({len(checks) - len(failed)}/{len(checks)}) -> {report_path}")
    return 0 if not failed else 1
