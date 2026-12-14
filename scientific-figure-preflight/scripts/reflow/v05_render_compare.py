# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""v05_render_compare.py - catches displaced ink.

Builds the NAIVE-AFFINE reference (the whole source cell pushed through the
non-uniform affine with PyMuPDF's show_pdf_page - exactly the baseline the
reflow is meant to beat), renders it and the reflow output at 300 dpi over the
same cell rect, and asserts that the difference is confined to the DECLARED
difference classes:

  1. the prune rects (present in the reference, absent in the output);
  2. the text bboxes (DejaVu 7.5 pt anisotropically scaled vs Arial 8.0 pt);
  3. the marker windows (round in the output, elliptical in the reference);
  4. the cap / tick windows (fixed length vs scaled);
  5. a dilation of the Layer-1 stroke centrelines by max(w_src, w_out)/2 + 2 px
     (the re-tier).

Outside those masks the residual must be 0 pixels.

Also emits the three-way visual: naive-affine reference | reflow output |
delivered panel.

Usage: uv run scripts/v05_render_compare.py <out.pdf> <audit.json> <report.json>
           <delivered.pdf> <out_png>
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np
import pymupdf
from PIL import Image, ImageDraw

import r02_classify
import vcommon
from vcommon import check, finish

DPI = 300.0
ZOOM = DPI / 72.0
PAD_PX = 2
# S1: the gridlines render at grey 242-244, i.e. 11-13 levels below white.  The
# old threshold of 12 used a strict `>`, so a moved gridline was invisible to
# this check.  Outside the declared difference classes both renders are pure
# white, so a low threshold costs nothing and catches light-grey ink.
DIFF_THRESHOLD = 4


def _pm_rect(mb, origin_x, out_h, rect_td):
    """A DELIVERED-page top-down rect -> a PyMuPDF clip rect for THIS file.

    `(origin_x, out_h)` is the file's own frame (see `vcommon.output_frame`):
    `x_pdf = x_delivered - origin_x` and `y_pdf = out_h - y_delivered`, and
    PyMuPDF normalises `page.rect` to the MediaBox top-left, so

        pm_x = x_td - origin_x - mb[0]
        pm_y = mb[3] - y_pdf = y_td - out_h + mb[3]

    A file whose own coordinates ARE delivered-page coordinates is
    `(origin_x, out_h) = (0.0, delivered_h)`, which reduces this to the old
    `x0 - mb[0]` / `mb[3] - delivered_h + y0`.  A file whose MediaBox origin is
    non-zero AND whose coordinates are delivered coordinates is
    `(0.0, delivered_h)` too - the `- mb[0]` term covers it.

    A single shared `delivered_h` for all three files would be wrong: the three
    renders have three different frames.
    """
    x0, y0, x1, y1 = rect_td
    return pymupdf.Rect(x0 - origin_x - mb[0], y0 - out_h + mb[3],
                        x1 - origin_x - mb[0], y1 - out_h + mb[3])


def _render(pdf_path, rect_td, origin_x, out_h):
    doc = pymupdf.open(pdf_path)
    try:
        pg = doc[0]
        mb = [float(v) for v in (pg.mediabox if hasattr(pg, "mediabox")
                                 else (0, 0, pg.rect.width, pg.rect.height))]
        # PyMuPDF normalises; recover the real MediaBox from pikepdf
        import pikepdf
        p = pikepdf.open(pdf_path)
        mb = [float(v) for v in p.pages[0].obj["/MediaBox"]]
        p.close()
        clip = _pm_rect(mb, origin_x, out_h, rect_td)
        pix = pg.get_pixmap(matrix=pymupdf.Matrix(ZOOM, ZOOM), clip=clip, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        return arr[:, :, :3].copy(), (clip.x0, clip.y0)
    finally:
        doc.close()


def _verify_three_way(png_path, hh, ww, ref_shape, out_shape, del_shape):
    """S8: assert the three-way strip was really written and is non-trivial.

    Returns (ok, detail).  The old code passed `True` unconditionally, so this
    check could never fail and contributed nothing to the count.
    """
    if not os.path.exists(png_path):
        return False, f"{png_path} does not exist"
    size = os.path.getsize(png_path)
    if size <= 0:
        return False, f"{png_path} is empty"
    try:
        with Image.open(png_path) as im:
            im.load()
            got = im.size
            mode = im.mode
            arr = np.asarray(im.convert("L"))
    except Exception as exc:                          # pragma: no cover
        return False, f"{png_path} could not be read back: {exc}"
    want = (ww * 3 + 24 * 2, hh)
    if got != want:
        return False, f"strip size {got} != expected {want} (hh={hh}, ww={ww})"
    if mode not in ("RGB", "L"):
        return False, f"unexpected image mode {mode}"
    nonwhite = int((arr < 250).sum())
    if nonwhite < 1000:
        return False, (f"strip is blank: only {nonwhite} non-white pixels "
                       f"(ref {ref_shape}, out {out_shape}, delivered {del_shape})")
    return True, (f"{os.path.basename(png_path)} {got[0]}x{got[1]} px, "
                  f"{size} bytes, {nonwhite} non-white px")


def _build_naive_reference(path, spec, aff):
    doc = pymupdf.open()
    pw, ph = spec["delivered_page_size_pt"]
    page = doc.new_page(width=float(pw), height=float(ph))
    src = pymupdf.open(spec["source_pdf"])
    x0, y0, x1, y1 = spec["source_cell_td"]
    tx0 = aff["sx"] * x0 + aff["tx"]
    ty0 = aff["sy"] * y0 + aff["ty"]
    tx1 = aff["sx"] * x1 + aff["tx"]
    ty1 = aff["sy"] * y1 + aff["ty"]
    # keep_proportion=False is essential: the default True would scale the clip
    # UNIFORMLY, which is not the naive affine baseline this check is about.
    page.show_pdf_page(pymupdf.Rect(min(tx0, tx1), min(ty0, ty1), max(tx0, tx1), max(ty0, ty1)),
                       src, spec["source_page"], clip=pymupdf.Rect(x0, y0, x1, y1),
                       keep_proportion=False)
    doc.save(path)
    doc.close()
    src.close()
    return [min(tx0, tx1), min(ty0, ty1), max(tx0, tx1), max(ty0, ty1)]


def main(argv) -> int:
    out_pdf, audit_path, report_path = argv[1], argv[2], argv[3]
    delivered_pdf = argv[4] if len(argv) > 4 else None
    out_png = argv[5] if len(argv) > 5 else None
    audit = vcommon.load_audit(audit_path)
    spec = audit["spec"]
    aff = audit["affine"]
    checks = []
    delivered_h = float(spec["delivered_page_size_pt"][1])
    # P0: the emitted page is a LOCAL zero-origin window, so its frame is the
    # audit's `(origin_x, out_h)`.  The naive reference and the delivered panel
    # are in delivered coordinates, i.e. `(0.0, delivered_h)`.
    frame = vcommon.output_frame(audit)
    out_origin_x, out_h = frame["origin_x"], frame["out_h"]
    work_dir = os.path.dirname(report_path)

    ref_path = os.path.join(work_dir, "v05_naive_affine_reference.pdf")
    cell_td = _build_naive_reference(ref_path, spec, aff)

    ref_img, _ = _render(ref_path, cell_td, 0.0, delivered_h)
    out_img, _ = _render(out_pdf, cell_td, out_origin_x, out_h)
    raw_shapes = (ref_img.shape, out_img.shape)
    hh = min(ref_img.shape[0], out_img.shape[0])
    ww = min(ref_img.shape[1], out_img.shape[1])
    ref_img = ref_img[:hh, :ww]
    out_img = out_img[:hh, :ww]
    checks.append(check("reference and output renders cover the same pixel window",
                        abs(raw_shapes[0][0] - raw_shapes[1][0]) <= 2
                        and abs(raw_shapes[0][1] - raw_shapes[1][1]) <= 2,
                        f"raw shapes {raw_shapes}; compared on the common "
                        f"{hh}x{ww} window (PyMuPDF rounds the clip to device pixels)"))

    H, W = ref_img.shape[:2]
    origin = (cell_td[0], cell_td[1])

    def to_px(x_td, y_td):
        return ((x_td - origin[0]) * ZOOM, (y_td - origin[1]) * ZOOM)

    mask = Image.new("L", (W, H), 0)
    draw = ImageDraw.Draw(mask)

    def box(x0, y0, x1, y1):
        a = to_px(min(x0, x1), min(y0, y1))
        b = to_px(max(x0, x1), max(y0, y1))
        draw.rectangle([a[0] - PAD_PX, a[1] - PAD_PX, b[0] + PAD_PX, b[1] + PAD_PX], fill=255)

    # ---- 1. prune rects (mapped by the naive affine) ----------------------
    for pr in spec["prune_rects_td"]:
        r = pr["rect"]
        box(aff["sx"] * r[0] + aff["tx"], aff["sy"] * r[1] + aff["ty"],
            aff["sx"] * r[2] + aff["tx"], aff["sy"] * r[3] + aff["ty"])

    # ---- 2. text bboxes ---------------------------------------------------
    src = vcommon.parse(spec["source_pdf"], spec["source_page"])
    cls = r02_classify.classify(src, spec)
    for tb in cls["cell_prims"]:
        if type(tb).__name__ != "TextBlock":
            continue
        bb = tb.bbox(src.fonts)
        if bb is None:
            continue
        bbt = (bb[0], src.page_h - bb[3], bb[2], src.page_h - bb[1])
        box(aff["sx"] * bbt[0] + aff["tx"], aff["sy"] * bbt[1] + aff["ty"],
            aff["sx"] * bbt[2] + aff["tx"], aff["sy"] * bbt[3] + aff["ty"])
    outp = vcommon.parse_output(out_pdf, audit)
    for tb in outp.text_blocks:
        bb = tb.bbox(outp.fonts)
        if bb is None:
            continue
        # `bb` is in the emitted file's own PDF coords.  `outp.y_flip` (= out_h)
        # already turns the y into a delivered top-down y, but the x stays
        # LOCAL and `box()` works in delivered coords - without `out_origin_x`
        # the mask lands `origin_x` pt too far left.
        bbt = (bb[0] + out_origin_x, outp.y_flip - bb[3],
               bb[2] + out_origin_x, outp.y_flip - bb[1])
        box(*bbt)

    # ---- 3. marker windows ------------------------------------------------
    max_ink = 0.0
    for e in audit["emission_log"]:
        if e["kind"] != "marker":
            continue
        d = e["detail"]
        max_ink = max(max_ink, d["ink_width_pt"], d["ink_height_pt"])
    for e in audit["emission_log"]:
        if e["kind"] != "marker":
            continue
        d = e["detail"]
        ax, ay = d["target_anchor_td"]
        half = max_ink / 2.0 + 1.5
        box(ax - half, ay - half, ax + half, ay + half)

    # ---- 4. cap / tick windows -------------------------------------------
    for e in audit["emission_log"]:
        if e["kind"] == "cap":
            d = e["detail"]
            cx, cy = d["target_centre_td"]
            half = max(d["source_length_pt"], d["emitted_length_pt"]) / 2.0 + 1.5
            box(cx - half, cy - 1.5, cx + half, cy + 1.5)
        elif e["kind"] == "tick":
            d = e["detail"]
            ox, oy = d["target_on_spine_td"]
            ux, uy = d["direction_td"]
            L = max(d["source_length_pt"], d["emitted_length_pt"]) + 1.5
            box(ox, oy, ox + ux * L, oy + uy * L)
            box(ox - 1.5, oy - 1.5, ox + 1.5, oy + 1.5)

    # ---- 5. Layer-1 centreline dilation ----------------------------------
    # S1: the mask must describe where the OUTPUT's ink actually is, so it is
    # built from the emitted file's own geometry, not from the engine's log.
    # With the log-derived mask a displaced primitive kept its ORIGINAL mask
    # position, which masked the reference's ink there and hid the defect
    # entirely - and a primitive pushed off the page was invisible to any
    # threshold, because the reference's ink at the original position was
    # masked away.
    l1_log = [e for e in audit["emission_log"]
              if e["kind"] in ("path", "cap", "tick", "marker")]
    if len(outp.paths) != len(l1_log):
        checks.append(check("output path count matches the emission log", False,
                            f"output paths={len(outp.paths)} log={len(l1_log)}"))
        return finish(report_path, checks, {"output_pdf": out_pdf})
    src_by_index = {}
    for p in cls["cell_prims"]:
        if type(p).__name__ == "PathPrim":
            src_by_index[p.idx] = p
    for p, e in zip(outp.paths, l1_log):
        if not e["role"].startswith("L1_"):
            continue
        # Same mixed-frame trap as the text bboxes above: the y is already a
        # delivered top-down y, the x is LOCAL and must be shifted back.
        pts = [(x + out_origin_x, y) for (x, y) in p.pts_td(outp.y_flip)]
        if len(pts) < 2:
            continue
        w_out = float(p.gstate.lw) if p.gstate.lw else float(e["emitted_width_pt"])
        # the naive reference keeps the SOURCE width, anisotropically scaled
        sp = src_by_index.get(e["source_index"])
        w_src = float(sp.gstate.lw) if sp is not None and sp.gstate.lw else w_out
        half = max(w_src, w_out) / 2.0 * ZOOM + PAD_PX
        flat = []
        for q in pts:
            px = to_px(*q)
            flat.extend([px[0], px[1]])
        # one polyline with curved joints, plus a square cap at every vertex, so
        # the notch where two separate spine paths meet is covered as well
        draw.line(flat, fill=255, width=int(round(2 * half)), joint="curve")
        for q in pts:
            px = to_px(*q)
            draw.rectangle([px[0] - half, px[1] - half, px[0] + half, px[1] + half],
                           fill=255)

    # ---- 6. dropped gridlines ---------------------------------------------
    # When drop_gridlines is on the output has no gridline at all, so the
    # reference's gridline ink would be unmasked residual.  Mask the affine
    # image of every dropped source gridline.
    if bool(spec.get("drop_gridlines", False)):
        for sp in cls["cell_prims"]:
            if type(sp).__name__ != "PathPrim" or getattr(sp, "role", "") != "L1_GRID":
                continue
            spts = [tuple(q) for q in sp.pts_td(src.page_h)]
            if len(spts) < 2:
                continue
            w_src = float(sp.gstate.lw) if sp.gstate.lw else 0.5
            half = w_src / 2.0 * ZOOM + PAD_PX
            flat = []
            for q in spts:
                px = to_px(aff["sx"] * q[0] + aff["tx"], aff["sy"] * q[1] + aff["ty"])
                flat.extend([px[0], px[1]])
            draw.line(flat, fill=255, width=int(round(2 * half)), joint="curve")
            for q in spts:
                px = to_px(aff["sx"] * q[0] + aff["tx"], aff["sy"] * q[1] + aff["ty"])
                draw.rectangle([px[0] - half, px[1] - half, px[0] + half, px[1] + half],
                               fill=255)

    mask_arr = np.asarray(mask) > 0

    diff = np.abs(ref_img.astype(np.int16) - out_img.astype(np.int16)).max(axis=2)
    changed = diff > DIFF_THRESHOLD
    residual = changed & ~mask_arr

    n_changed = int(changed.sum())
    n_residual = int(residual.sum())
    checks.append(check("ink difference is confined to the declared difference classes",
                        n_residual == 0,
                        f"{n_changed} differing pixels total (threshold "
                        f"{DIFF_THRESHOLD} grey levels), {n_residual} outside the "
                        f"mask (mask covers {int(mask_arr.sum())} of {W * H} px)"))

    # ---- three-way visual -------------------------------------------------
    visual = None
    if delivered_pdf and os.path.exists(delivered_pdf) and out_png:
        try:
            del_img, _ = _render(delivered_pdf, cell_td, 0.0, delivered_h)
        except Exception as exc:                      # pragma: no cover
            del_img = None
            checks.append(check("delivered panel render produced", False, str(exc)))
        if del_img is not None:
            hh = max(ref_img.shape[0], out_img.shape[0], del_img.shape[0])
            ww = max(ref_img.shape[1], out_img.shape[1], del_img.shape[1])

            def pad(a):
                canvas = np.full((hh, ww, 3), 255, dtype=np.uint8)
                canvas[:a.shape[0], :a.shape[1]] = a
                return canvas

            gap = np.full((hh, 24, 3), 200, dtype=np.uint8)
            strip = np.concatenate([pad(ref_img), gap, pad(out_img), gap, pad(del_img)],
                                   axis=1)
            Image.fromarray(strip).save(out_png)
            visual = out_png
            # S8: this used to be `check(..., True, out_png)` - a check that
            # could not fail.  It now reads the file back off disk and asserts
            # it exists, has the expected strip geometry and is not blank.
            ok_vis, vis_detail = _verify_three_way(out_png, hh, ww,
                                                   ref_img.shape, out_img.shape,
                                                   del_img.shape)
            checks.append(check("three-way 300 dpi visual written and non-trivial",
                                ok_vis, vis_detail))

    # diff image for the author
    diff_png = os.path.join(work_dir, "v05_diff_masked.png")
    vis = np.full((H, W, 3), 255, dtype=np.uint8)
    vis[changed] = (255, 0, 0)
    vis[residual] = (0, 0, 255)
    Image.fromarray(vis).save(diff_png)

    return finish(report_path, checks, {
        "output_pdf": out_pdf,
        "naive_reference_pdf": ref_path,
        "diff_png": diff_png,
        "three_way_png": visual,
        "dpi": DPI,
        "differing_pixels": n_changed,
        "residual_pixels_outside_mask": n_residual,
        "mask_pixels": int(mask_arr.sum()),
        "total_pixels": W * H,
    })


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
