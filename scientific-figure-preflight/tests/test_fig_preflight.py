# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "pikepdf>=10.0",
#   "PyMuPDF>=1.24",
#   "fonttools>=4.50",
#   "pyyaml>=6.0",
#   "numpy>=1.26",
#   "matplotlib>=3.8",
#   "pillow>=10.0",
#   "pycairo>=1.25",
# ]
# ///
"""Comprehensive offline self-contained tests for scientific-figure-preflight."""
from __future__ import annotations

import io
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, Tuple
import unittest

import cairo
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pikepdf
import pymupdf

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "scripts")))
import fig_preflight as fp  # noqa: E402
import pub_style as ps  # noqa: E402

ARIAL_TTF = r"C:\Windows\Fonts\arial.ttf"
ARIALBD_TTF = r"C:\Windows\Fonts\arialbd.ttf"


def _make_cairo_text_pages(out_path: str, pages: list) -> None:
    """Create a multi-page Cairo PDF with Arial text/lines and zero `/W` truncation.

    Each item in `pages` is `(width_pt, height_pt, texts, lines)` where:
    - `texts`: sequence of `(x, y_topdown, text, size_pt, is_bold)`
    - `lines`: sequence of `(x0, y0_topdown, x1, y1_topdown, lw_pt)`
    """
    with open(out_path, "wb") as fh:
        w0, h0 = float(pages[0][0]), float(pages[0][1])
        surf = cairo.PDFSurface(fh, w0, h0)
        try:
            ctx = cairo.Context(surf)
            for idx, (pw, ph, texts, lines) in enumerate(pages):
                if idx > 0:
                    surf.set_size(float(pw), float(ph))
                for x0, y0, x1, y1, lw in lines:
                    ctx.set_source_rgb(0.0, 0.0, 0.0)
                    ctx.set_line_width(float(lw))
                    ctx.move_to(float(x0), float(y0))
                    ctx.line_to(float(x1), float(y1))
                    ctx.stroke()
                for x, y, txt, sz, is_bold in texts:
                    weight = cairo.FONT_WEIGHT_BOLD if is_bold else cairo.FONT_WEIGHT_NORMAL
                    ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, weight)
                    ctx.set_font_size(float(sz))
                    ctx.set_source_rgb(0.0, 0.0, 0.0)
                    ctx.move_to(float(x), float(y))
                    ctx.show_text(txt)
                ctx.show_page()
        finally:
            surf.finish()


class TestScientificFigurePreflight(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="sfp_test_")
        self.cfg = fp.load_profile(None)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    # 1. Wide landscape canvas dynamic clip-release test (> 800 pt, >= 85% outer MediaBox clip)
    def test_wide_canvas_clip_release_catches_hidden_artwork(self) -> None:
        p = os.path.join(self.tmp, "wide_leaky.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(1200, 600))
            # Outer clip covers 87.5% (1050x600 / 1200x600) hiding red artwork at x=1080..1180 (> 900pt)
            stream = b"q 0 0 1050 600 re W n 1 0 0 rg 1080 200 100 100 re f Q"
            pg.Contents = pdf.make_stream(stream)
            pdf.save(p)
        res = fp.run_verify(p, self.cfg)
        self.assertEqual(res["status"], "FAIL")
        self.assertTrue(
            any("clip release" in e.lower() or "outside mediabox" in e.lower() for e in res["errors"]),
            f"Expected wide clip-release leak detection, got {res}",
        )
        # Specifically verify outer_clip_release_max_diff > 0 at x > 900 (previously missed by 800pt cap)
        self.assertGreater(res["summary"]["clip_release"]["outer_clip_release_max_diff"], 50)

    # 2. Dense scatter vector warning + rasterized Flate pass vs JPEG error & <300dpi error
    def test_raster_and_scatter_density_rules(self) -> None:
        # A) > 5,000 vector dots -> Warning
        p_vec = os.path.join(self.tmp, "dense_vec.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(300, 300))
            lines = [b"0.2 0.4 0.8 rg"] + [
                f"{10 + (i % 100) * 2} {10 + (i // 100) * 4} 1 1 re f".encode("ascii")
                for i in range(5200)
            ]
            pg.Contents = pdf.make_stream(b"\n".join(lines))
            pdf.save(p_vec)
        rv = fp.run_verify(p_vec, self.cfg)
        self.assertEqual(rv["status"], "PASS")
        self.assertTrue(any("5,200" in w or "rasterized=True" in w for w in rv["warnings"]))

        # B) Rasterized Flate scatter via matplotlib -> PASS (>= 300 dpi)
        fig, ax = plt.subplots(figsize=(3.0, 3.0))
        rng = np.random.default_rng(7)
        ax.scatter(rng.normal(size=2000), rng.normal(size=2000), s=3, rasterized=True)
        ax.set_xlabel("X score", fontsize=8)
        p_rast = os.path.join(self.tmp, "rast_ok.pdf")
        p_png = os.path.join(self.tmp, "rast_ok.png")
        fig.savefig(p_rast, dpi=400, transparent=True, bbox_inches="tight")
        fig.savefig(p_png, dpi=300, transparent=False, facecolor="white", bbox_inches="tight")
        plt.close(fig)
        rr = fp.run_verify(p_rast, self.cfg, png_path=p_png)
        # Ensure zero JPEG/DPI errors and paired SSIM passes cleanly without false block
        self.assertEqual([e for e in rr["errors"] if "dpi" in e.lower() or "jpeg" in e.lower()], [])
        rep_i = fp.run_inspect(p_rast, self.cfg, png_path=p_png)
        self.assertIsNotNone(rep_i["paired_png"])
        self.assertGreater(rep_i["paired_png"]["ssim"], 0.90)

        # C) Low-DPI image (< 300 dpi) + JPEG -> Errors
        p_bad_img = os.path.join(self.tmp, "low_jpeg.pdf")
        doc = pymupdf.open()
        pg = doc.new_page(width=288, height=288)  # 4x4 inch
        small_arr = np.full((100, 100, 3), 120, dtype=np.uint8)  # 100px / 4in = 25 dpi
        pm = pymupdf.Pixmap(pymupdf.csRGB, 100, 100, small_arr.tobytes(), False)
        pg.insert_image(pg.rect, stream=pm.tobytes("jpg"))
        doc.save(p_bad_img)
        doc.close()
        rb = fp.run_verify(p_bad_img, self.cfg)
        self.assertEqual(rb["status"], "FAIL")
        self.assertTrue(any("DCTDecode" in e or "JPEG" in e for e in rb["errors"]))
        self.assertTrue(any("25." in e and "300" in e for e in rb["errors"]))

    # 3. Heatmap with legitimate internal white NA cell must survive bottom-backdrop strip
    def test_heatmap_preserves_internal_white_na_cells(self) -> None:
        p_src = os.path.join(self.tmp, "heatmap.pdf")
        p_clean = os.path.join(self.tmp, "heatmap_clean.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            # Full-canvas white backdrop (1 g) -> non-white colored cells -> internal white NA cell
            stm = (
                b"1 g 0 0 200 200 re f\n"          # bottommost >=90% backdrop -> should strip
                b"0.2 0.4 0.8 rg 30 30 70 70 re f\n"
                b"0.9 0.3 0.2 rg 100 30 70 70 re f\n"
                b"1 1 1 rg 30 100 70 70 re f\n"    # internal white NA cell -> MUST keep!
                b"0.2 0.4 0.8 rg 100 100 70 70 re f\n"
            )
            pg.Contents = pdf.make_stream(stm)
            pdf.save(p_src)

        san_rep = fp.run_sanitize(p_src, p_clean, self.cfg)
        self.assertEqual(san_rep["white_backdrops_removed"], 1)
        self.assertEqual(san_rep["pixel_max_diff_300dpi"], 0)
        insp = fp.run_inspect(p_clean, self.cfg)
        self.assertEqual(len(insp["ast"]["white_rects"]), 1)
        self.assertEqual(insp["ast"]["white_rects"][0]["bbox"], [30.0, 100.0, 100.0, 170.0])

    # 4. Arial Regular/Bold PostScript normalization + subsetted missing `cmap` safety + ToUnicode repair
    @unittest.skipUnless(os.path.exists(ARIAL_TTF) and os.path.exists(ARIALBD_TTF), "Windows Arial fonts required")
    def test_arial_postscript_and_tounicode_repair_without_cmap_crash(self) -> None:
        p_raw = os.path.join(self.tmp, "arial_raw.pdf")
        p_clean = os.path.join(self.tmp, "arial_clean.pdf")
        doc = pymupdf.open()
        pg = doc.new_page(width=300, height=200)
        pg.insert_font(fontname="ar", fontfile=ARIAL_TTF)
        pg.insert_font(fontname="arb", fontfile=ARIALBD_TTF)
        pg.insert_text((20, 40), "A", fontname="arb", fontsize=12.0)
        pg.insert_text((40, 80), "value - 1.5 \u2212 0.5; unit", fontname="ar", fontsize=8.0)
        pg.insert_text((40, 110), "Tick Label", fontname="ar", fontsize=7.0)  # fixed 7pt grid
        doc.subset_fonts(verbose=False)
        doc.save(p_raw)
        doc.close()

        # Before sanitize: verify catches Arial Regular / Bold missing PostScript name (and ToUnicode artifacts if present)
        rv_raw = fp.run_verify(p_raw, self.cfg)
        self.assertEqual(rv_raw["status"], "FAIL")
        self.assertTrue(any("PostScript naming" in e for e in rv_raw["errors"]))

        san = fp.run_sanitize(p_raw, p_clean, self.cfg)
        self.assertGreaterEqual(san["ps_fonts_normalized"], 2)
        self.assertEqual(san["pixel_max_diff_300dpi"], 0)

        rv_clean = fp.run_verify(p_clean, self.cfg)
        # PS naming & ToUnicode are fixed cleanly, while PyMuPDF truncated /W remains flagged as Error
        self.assertFalse(any("PostScript naming" in e or "ToUnicode" in e for e in rv_clean["errors"]))
        self.assertTrue(any("Type0 /W width mismatch" in e for e in rv_clean["errors"]))
        insp_clean = fp.run_inspect(p_clean, self.cfg)
        self.assertFalse(any(f["needs_ps_normalization"] for f in insp_clean["fonts"]))

        # Cairo-generated Arial PDF passes cleanly with zero /W truncation errors
        p_cairo = os.path.join(self.tmp, "arial_cairo_ok.pdf")
        _make_cairo_text_pages(
            p_cairo,
            [(300, 200, [(20, 40, "A", 12.0, True), (40, 80, "value - 1.5; unit", 8.0, False), (40, 110, "Tick Label", 7.0, False)], [])],
        )
        self.assertEqual(fp.run_verify(p_cairo, self.cfg)["status"], "PASS")

        # Also check U+2212 minus is preserved intact in text extraction
        dchk = pymupdf.open(p_clean)
        txt = dchk[0].get_text("text")
        dchk.close()
        self.assertIn("\u2212", txt)
        self.assertNotIn("\u00a0", txt)
        self.assertNotIn("\u00ad", txt)

    # 5. Two-stage font isolation (`subset_and_merge_pdfs`) preserves WinAnsi widths cleanly
    @unittest.skipUnless(os.path.exists(ARIAL_TTF), "Windows Arial required")
    def test_two_stage_font_isolation_preserves_winansi(self) -> None:
        p_ext = os.path.join(self.tmp, "ext_winansi.pdf")
        p_host = os.path.join(self.tmp, "host_raw.pdf")
        p_merged = os.path.join(self.tmp, "merged.pdf")

        # External PDF using standard Helvetica WinAnsi (or WinAnsi Type1/TrueType)
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(150, 80))
            pg.Resources = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({
                    "/F1": pikepdf.Dictionary({
                        "/Type": pikepdf.Name("/Font"),
                        "/Subtype": pikepdf.Name("/Type1"),
                        "/BaseFont": pikepdf.Name("/Helvetica"),
                        "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                    })
                })
            })
            pg.Contents = pdf.make_stream(b"BT /F1 8 Tf 10 30 Td (Native Equation Box) Tj ET")
            pdf.save(p_ext)

        d_host = pymupdf.open()
        ph = d_host.new_page(width=300, height=200)
        ph.insert_font(fontname="ar", fontfile=ARIAL_TTF)
        ph.insert_text((20, 40), "Host Label", fontname="ar", fontsize=8.0)
        d_host.save(p_host)
        d_host.close()

        fp.subset_and_merge_pdfs(p_host, [(p_ext, (20, 100, 170, 180))], p_merged)
        d_out = pymupdf.open(p_merged)
        txt = d_out[0].get_text("text")
        d_out.close()
        self.assertIn("Host Label", txt)
        self.assertIn("Native Equation Box", txt)

    # 6. Color rules (`RGB + CMYK` Error, `Gray + RGB` Pass, `/Pattern` ok), line width, blend mode
    def test_color_stroke_and_blend_gates(self) -> None:
        # RGB + Gray -> PASS
        p_ok = os.path.join(self.tmp, "gray_rgb.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            pg.Contents = pdf.make_stream(b"0 G 0.5 w 20 20 m 180 20 l S 0.2 0.4 0.8 rg 40 40 50 50 re f")
            pdf.save(p_ok)
        self.assertEqual(fp.run_verify(p_ok, self.cfg)["status"], "PASS")

        # RGB + CMYK + 0.1pt stroke + /Multiply BM -> Errors
        p_bad = os.path.join(self.tmp, "cmyk_mix_hairline_bm.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            pg.Resources = pikepdf.Dictionary({
                "/ExtGState": pikepdf.Dictionary({
                    "/GS1": pikepdf.Dictionary({"/Type": pikepdf.Name("/ExtGState"), "/BM": pikepdf.Name("/Multiply")})
                })
            })
            pg.Contents = pdf.make_stream(b"/GS1 gs 0.1 w 0.2 0.4 0.8 rg 10 10 20 20 re B 0 0 0 0.5 k 40 40 20 20 re f")
            pdf.save(p_bad)
        rb = fp.run_verify(p_bad, self.cfg)
        self.assertEqual(rb["status"], "FAIL")
        self.assertTrue(any("DeviceRGB" in e and "DeviceCMYK" in e for e in rb["errors"]))
        self.assertTrue(any("blend" in e.lower() for e in rb["errors"]))
        self.assertTrue(any("0.25pt" in e for e in rb["errors"]))

    # 7. Paired PNG staleness triggers Warning (NOT Error)
    def test_paired_png_drift_warning_not_error(self) -> None:
        p_pdf = os.path.join(self.tmp, "drift.pdf")
        p_png = os.path.join(self.tmp, "drift.png")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            pg.Contents = pdf.make_stream(b"0 0 0 rg 10 10 180 180 re f")
            pdf.save(p_pdf)
        # Write mismatched white PNG with mtime 120s older
        pm = pymupdf.Pixmap(pymupdf.csRGB, 200, 200, bytes([255] * (200 * 200 * 3)), False)
        pm.save(p_png)
        old_t = time.time() - 180
        os.utime(p_png, (old_t, old_t))
        rv = fp.run_verify(p_pdf, self.cfg, png_path=p_png)
        self.assertEqual(rv["status"], "PASS")
        self.assertTrue(any("Paired PNG drift" in w for w in rv["warnings"]))

    # 8. Legacy lock enforcement, `(xref, CTM)` clone cache, bezier curve refusal, and audit json
    def test_legacy_crop_lock_cache_and_audit(self) -> None:
        p_src = os.path.join(self.tmp, "multi_form.pdf")
        p_out = os.path.join(self.tmp, "cropped.pdf")

        # Must fail cleanly without `--legacy-no-source --reason`
        rc = fp.main(["crop-prune", p_src, "--clip", "0", "0", "100", "100", "-o", p_out, "--output", os.path.join(self.tmp, "blk.json")])
        self.assertEqual(rc, 2)

        # Build a shared Form invoked twice at different CTMs (x=20 and x=220)
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(400, 200))
            shared_form = pdf.make_stream(b"0.2 0.5 0.8 rg 0 0 40 40 re f 0.9 0.2 0.2 rg 120 0 40 40 re f")
            shared_form["/Type"] = pikepdf.Name("/XObject")
            shared_form["/Subtype"] = pikepdf.Name("/Form")
            shared_form["/FormType"] = 1
            shared_form["/BBox"] = pikepdf.Array([0, 0, 170, 50])
            pg.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/Fm": shared_form})})
            # First Do shifts +20: blue at [20..60], red at [140..180]
            # Second Do shifts +220: blue at [220..260] (INSIDE if clip is [0,0,280,200]), red at [340..380] (OUTSIDE)
            pg.Contents = pdf.make_stream(b"q 1 0 0 1 20 80 cm /Fm Do Q q 1 0 0 1 220 80 cm /Fm Do Q")
            pdf.save(p_src)

        audit = fp.run_crop_prune(p_src, (0, 0, 280, 200), p_out, "Testing multi-CTM clone cache", self.cfg)
        self.assertTrue(os.path.exists(audit["legacy_audit_file"]))
        self.assertEqual(audit["crop_pixel_max_diff_200dpi"], 0)
        # Ensure second placement kept its blue box at [220..260] (3 paint ops total: blue1, red1, blue2; red2 pruned!)
        self.assertEqual(audit["ast_paint_ops_after"], 3)

        # Verify curved Bezier path and dashed stroke crossing clip boundary raise RuntimeError cleanly when allow_bounded_clip=False
        p_curve = os.path.join(self.tmp, "curve.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            pg.Contents = pdf.make_stream(b"0 0 0 RG 1 w 10 100 m 80 180 140 20 190 100 c S")
            pdf.save(p_curve)
        with self.assertRaises(RuntimeError):
            fp.run_crop_prune(p_curve, (0, 0, 120, 200), os.path.join(self.tmp, "c_out.pdf"), "curve check", self.cfg)

        p_dash = os.path.join(self.tmp, "dash.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            pg.Contents = pdf.make_stream(b"0 0 0 RG 1 w [4 2] 0 d 10 100 m 190 100 l S")
            pdf.save(p_dash)
        with self.assertRaises(RuntimeError):
            fp.run_crop_prune(p_dash, (0, 0, 120, 200), os.path.join(self.tmp, "d_out.pdf"), "dash check", self.cfg)

    # 8b. Series grouping bundles `q ... cm /Leaf Do Q` into ONE SeriesGrp Form & CLI subprocess E2E
    def test_series_bundling_and_cli_subprocess_e2e(self) -> None:
        p_raw = os.path.join(self.tmp, "leaf_dots.pdf")
        p_san = os.path.join(self.tmp, "leaf_dots_san.pdf")
        r_insp = os.path.join(self.tmp, "insp.json")
        r_san = os.path.join(self.tmp, "san.json")
        r_ver = os.path.join(self.tmp, "ver.json")

        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 200))
            xos = pikepdf.Dictionary()
            inst_lines = []
            for i in range(15):
                # Deliberately draw rectangle wider than BBox [0,0,6,6] on first dot AND non-identity Form /Matrix
                stm = b"0.2 0.4 0.8 rg 0 0 14 6 re f" if i == 0 else b"0.2 0.4 0.8 rg 0 0 5 5 re f"
                lf = pdf.make_stream(stm)
                lf["/Type"] = pikepdf.Name("/XObject")
                lf["/Subtype"] = pikepdf.Name("/Form")
                lf["/FormType"] = 1
                lf["/BBox"] = pikepdf.Array([0, 0, 6, 6])
                if i == 1:
                    lf["/Matrix"] = pikepdf.Array([1, 0, 0, 1, 2, 3])
                nm = pikepdf.Name(f"/Dot_{i}")
                xos[nm] = lf
                inst_lines.append(f"q 1 0 0 1 {20 + i * 10} 80 cm /Dot_{i} Do Q")
            pg.Resources = pikepdf.Dictionary({"/XObject": xos})
            pg.Contents = pdf.make_stream("\n".join(inst_lines).encode("ascii"))
            pdf.save(p_raw)

        cli = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "scripts", "fig_preflight.py"))
        import subprocess
        for cmd in (
            [sys.executable, cli, "inspect", p_raw, "--output", r_insp],
            [sys.executable, cli, "sanitize", p_raw, "-o", p_san, "--output", r_san],
            [sys.executable, cli, "verify", p_san, "--output", r_ver],
        ):
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"CLI failed {cmd}: {proc.stderr}")

        with open(r_san, "r", encoding="utf-8") as f:
            sdata = json.load(f)
        self.assertEqual(sdata["leaf_forms_series_bundled"], 15)
        self.assertEqual(sdata["pixel_max_diff_300dpi"], 0)
        with pikepdf.open(p_san) as psan:
            xos_after = [str(k) for k in psan.pages[0].Resources.XObject.keys()]
            self.assertEqual(xos_after, ["/SeriesGrp_1"], f"Expected 1 bundled SeriesGrp Form, got {xos_after}")
        with open(r_ver, "r", encoding="utf-8") as f:
            vdata = json.load(f)
        self.assertEqual(vdata["status"], "PASS")

    # 8c. fzFrm wrapper unwrapping with internal cm, in-memory rollback guard & Form-BBox hidden leak catch
    def test_fzfrm_inner_cm_rollback_and_form_bbox_leak(self) -> None:
        # Case A: Wrapper with inner `cm` and non-overlapping local child/wrapper BBox preserves 0-px diff
        p_wrap = os.path.join(self.tmp, "fzfrm_cm.pdf")
        p_wrap_clean = os.path.join(self.tmp, "fzfrm_cm_clean.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(250, 150))
            child = pdf.make_stream(b"0.1 0.5 0.8 rg 0 0 40 40 re f")
            child["/Type"] = pikepdf.Name("/XObject")
            child["/Subtype"] = pikepdf.Name("/Form")
            child["/FormType"] = 1
            child["/BBox"] = pikepdf.Array([0, 0, 50, 50])
            wrap = pdf.make_stream(b"1 0 0 1 100 0 cm /Child Do")
            wrap["/Type"] = pikepdf.Name("/XObject")
            wrap["/Subtype"] = pikepdf.Name("/Form")
            wrap["/FormType"] = 1
            wrap["/BBox"] = pikepdf.Array([100, 0, 150, 50])
            wrap["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/Child": child})})
            pg.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/fzFrm0": wrap})})
            pg.Contents = pdf.make_stream(b"/fzFrm0 Do")
            pdf.save(p_wrap)
        san = fp.run_sanitize(p_wrap, p_wrap_clean, self.cfg)
        self.assertEqual(san["fzfrm_wrappers_unwrapped"], 1)
        self.assertEqual(san["pixel_max_diff_300dpi"], 0)
        self.assertEqual(fp.run_verify(p_wrap_clean, self.cfg)["status"], "PASS")

        # Case B: Pixel-altering corruption refuses to overwrite target output
        p_target = os.path.join(self.tmp, "protected_out.pdf")
        shutil.copy2(p_wrap, p_target)
        with open(p_target, "rb") as fh:
            orig_bytes = fh.read()
        from unittest.mock import patch
        with patch.object(fp, "_unwrap_fzfrm_wrappers", side_effect=lambda pdf, page_idx=0: pdf.pages[page_idx].obj.update({"/Contents": pdf.make_stream(b"")}) or 1):
            with self.assertRaises(RuntimeError):
                fp.run_sanitize(p_wrap, p_target, self.cfg)
        with open(p_target, "rb") as fh:
            self.assertEqual(fh.read(), orig_bytes)

        # Case C: Hidden artwork clipped ONLY by Form /BBox (no W n) is caught by verify!
        p_fbleak = os.path.join(self.tmp, "form_bbox_leak.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(150, 150))
            leak_fm = pdf.make_stream(b"0.2 0.2 0.2 rg 10 10 40 40 re f 0.9 0.1 0.1 rg -40 -40 25 25 re f")
            leak_fm["/Type"] = pikepdf.Name("/XObject")
            leak_fm["/Subtype"] = pikepdf.Name("/Form")
            leak_fm["/FormType"] = 1
            leak_fm["/BBox"] = pikepdf.Array([0, 0, 100, 100])
            pg.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/Clipped": leak_fm})})
            pg.Contents = pdf.make_stream(b"/Clipped Do")
            pdf.save(p_fbleak)
        rv_leak = fp.run_verify(p_fbleak, self.cfg)
        self.assertEqual(rv_leak["status"], "FAIL")
        self.assertTrue(any("outside MediaBox" in e for e in rv_leak["errors"]))

    # 8d. `--profile` YAML overrides & ToUnicode beginbfrange + split font repair flags
    @unittest.skipUnless(os.path.exists(ARIAL_TTF), "Windows Arial required")
    def test_profile_overrides_and_bfrange_repair(self) -> None:
        # Custom profile: allow 0.20pt stroke, forbid U+2212, make internal axes expand error, allow non-bold panel labels
        prof_path = os.path.join(self.tmp, "custom_profile.yaml")
        with open(prof_path, "w", encoding="utf-8") as f:
            f.write(
                "fonts:\n"
                "  allow_native_unicode_minus: false\n"
                "typography:\n"
                "  require_bold_panel_labels: false\n"
                "geometry_and_color:\n"
                "  min_line_width_error_pt: 0.15\n"
                "  min_line_width_warn_pt: 0.30\n"
                "  allowed_fixed_line_widths_pt: []\n"
                "  stroke_auto_quantize:\n"
                "    enabled: false\n"
                "clip_release:\n"
                "  internal_axes_expand_level: error\n"
            )
        prof_cfg = fp.load_profile(prof_path)

        p_prof = os.path.join(self.tmp, "prof_test.pdf")
        _make_cairo_text_pages(
            p_prof,
            [(220, 150, [(20, 25, "A", 12.0, False), (20, 80, "Val \u22121.5", 7.0, False)], [(20, 40, 160, 40, 0.20)])],
        )

        p_prof_clean = os.path.join(self.tmp, "prof_clean.pdf")
        fp.run_sanitize(p_prof, p_prof_clean, prof_cfg)
        rv = fp.run_verify(p_prof_clean, prof_cfg)
        self.assertEqual(rv["status"], "PASS", f"Custom min_line_width_error_pt=0.15 should pass 0.20pt stroke: {rv}")
        self.assertTrue(any("[0.15, 0.3)" in w for w in rv["warnings"]))
        self.assertTrue(any("U+2212" in w for w in rv["warnings"]))
        self.assertFalse(any("not Bold" in w for w in rv["warnings"]))

        # Verify `internal_axes_expand_level: error` promotes inside-MediaBox axes clip shift to Error
        p_inclip = os.path.join(self.tmp, "internal_clip.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            pg.Contents = pdf.make_stream(b"q 40 40 100 100 re W n 0.9 0.2 0.2 rg 40 40 140 100 re f Q")
            pdf.save(p_inclip)
        rv_inclip = fp.run_verify(p_inclip, prof_cfg)
        self.assertEqual(rv_inclip["status"], "FAIL")
        self.assertTrue(any("Internal axes clip release" in e for e in rv_inclip["errors"]))

        # Verify beginbfrange multi-entry split repair preserves neighboring mappings
        bfr = b"beginbfrange\n<0003> <0005> <00a0>\nendbfrange\n"
        rep_b, nfix = fp._repair_tounicode_stream(bfr, {"00a0"})
        self.assertEqual(nfix, 1)
        rep_s = rep_b.decode("latin-1")
        self.assertIn("<0003> <0003> <0020>", rep_s)
        self.assertIn("<0004> <0005> <00a1>", rep_s)

    # 9. File lock safety check: deterministic PermissionError before save & mid-atomic-replace, zero .tmp leftovers
    def test_write_lock_leaves_zero_tmp_files(self) -> None:
        import stat
        from unittest.mock import patch

        p_src = os.path.join(self.tmp, "lock_src.pdf")
        p_locked = os.path.join(self.tmp, "locked.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(100, 100))
            pg.Contents = pdf.make_stream(b"0 0 0 rg 10 10 20 20 re f")
            pdf.save(p_src)
        shutil.copy2(p_src, p_locked)
        with open(p_locked, "rb") as fh:
            orig_bytes = fh.read()

        # Case 1: OS read-only file blocks `ensure_writable_target` with real PermissionError -> rc == 1
        os.chmod(p_locked, stat.S_IREAD)
        try:
            rc1 = fp.main(["sanitize", p_src, "-o", p_locked, "--output", os.path.join(self.tmp, "lock_ro.json")])
            self.assertEqual(rc1, 1)
        finally:
            os.chmod(p_locked, stat.S_IWRITE)

        # Case 2: Simulated cross-process write lock at `os.replace` AFTER `.tmp` write -> rc == 1 & `.tmp` cleaned
        with patch("os.replace", side_effect=PermissionError("Simulated Illustrator file lock")):
            rc2 = fp.main(["sanitize", p_src, "-o", p_locked, "--output", os.path.join(self.tmp, "lock_rep.json")])
        self.assertEqual(rc2, 1)
        with open(p_locked, "rb") as fh:
            self.assertEqual(fh.read(), orig_bytes)
        leftover_tmps = [f for f in os.listdir(self.tmp) if ".tmp." in f]
        self.assertEqual(leftover_tmps, [])

    # 10. Phase 4 tests: scatter vs baseline glyph filter, nested bundle, text-aware bbox, CMYK pure-K, CFF/PS, strict sizes, multi-page
    def test_outlined_glyph_filter_vs_scatter_circles(self) -> None:
        # A) 60 symmetric 8-Bezier circle scatter dots aligned in horizontal/vertical grid -> MUST be 0 glyph alerts
        p_dots = os.path.join(self.tmp, "scatter_circles.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(300, 200))
            cmds = ["0.2 0.4 0.8 rg"]
            for i in range(60):
                x0 = 20.0 + (i % 15) * 6.0
                y0 = 40.0 + (i // 15) * 6.0
                # Standard 8-segment Bezier circle ~2.66x2.66pt (`mcccccccc h f`)
                cmds.append(
                    f"{x0} {y0} m "
                    f"{x0+0.7} {y0} {x0+1.33} {y0+0.3} {x0+1.33} {y0+0.8} c "
                    f"{x0+1.33} {y0+1.33} {x0+0.7} {y0+1.33} {x0+1.33} {y0+2.0} c "
                    f"{x0+1.33} {y0+2.5} {x0+0.7} {y0+2.66} {x0} {y0+2.66} c "
                    f"{x0-0.7} {y0+2.66} {x0-1.33} {y0+2.5} {x0-1.33} {y0+2.0} c "
                    f"{x0-1.33} {y0+1.33} {x0-0.7} {y0+1.33} {x0-1.33} {y0+0.8} c "
                    f"{x0-1.33} {y0+0.3} {x0-0.7} {y0} {x0} {y0} c h f"
                )
            pg.Contents = pdf.make_stream("\n".join(cmds).encode("ascii"))
            pdf.save(p_dots)
        insp_d = fp.run_inspect(p_dots, self.cfg)
        self.assertEqual(insp_d["ast"]["suspected_outlined_glyph_paths"], 0)

        # B) Repeated high-frequency multi-line tick digits on co-baselines (> 20 repeats of '0' next to distinct '1'/'5') MUST be caught
        p_ticks = os.path.join(self.tmp, "outlined_ticks.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(400, 200))
            cmds = ["0 g"]
            for grp in range(12):
                bx = 15.0 + grp * 28.0
                # Glyph A (digit '0'-like double loop `m ... m ...`) repeated 24 times across 2 baselines per group
                for dy in (40.0, 90.0):
                    cmds.append(
                        f"{bx} {dy} m {bx+3} {dy} l {bx+3} {dy+6} l {bx} {dy+6} l {bx} {dy} l "
                        f"{bx+1} {dy+1} m {bx+2} {dy+1} l {bx+2} {dy+5} l {bx+1} {dy+5} l {bx+1} {dy+1} l f"
                    )
                    # Distinct Glyph B ('1'-like stem) sitting adjacent on exact same baseline
                    x2 = bx + 5.0
                    cmds.append(
                        f"{x2} {dy} m {x2+2} {dy} l {x2+2} {dy+6} l {x2+1} {dy+6} l {x2+1} {dy+4} l {x2} {dy+4} l {x2} {dy+3} l {x2} {dy} l f"
                    )
                    # Third glyph (repeating Glyph A again -> 3-glyph run with >=2 distinct topologies)
                    x3 = bx + 9.0
                    cmds.append(
                        f"{x3} {dy} m {x3+3} {dy} l {x3+3} {dy+6} l {x3} {dy+6} l {x3} {dy} l "
                        f"{x3+1} {dy+1} m {x3+2} {dy+1} l {x3+2} {dy+5} l {x3+1} {dy+5} l {x3+1} {dy+1} l f"
                    )
            pg.Contents = pdf.make_stream("\n".join(cmds).encode("ascii"))
            pdf.save(p_ticks)
        insp_t = fp.run_inspect(p_ticks, self.cfg)
        self.assertGreaterEqual(insp_t["ast"]["suspected_outlined_glyph_paths"], 40)

    @unittest.skipUnless(os.path.exists(ARIAL_TTF), "Windows Arial required")
    def test_nested_bundle_after_unwrap_and_text_bbox_tighten(self) -> None:
        # 1) /fzFrm0 wrapping /fullpage Form with 8 nested leaf dots: unwrap -> recursive bundle MUST bundle all 8 dots!
        p_nest = os.path.join(self.tmp, "nested_wrap_dots.pdf")
        p_nest_clean = os.path.join(self.tmp, "nested_wrap_dots_clean.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(250, 200))
            xos_full = pikepdf.Dictionary()
            flines = []
            for i in range(8):
                lf = pdf.make_stream(b"0.2 0.4 0.8 rg 0 0 4 4 re f")
                lf["/Type"] = pikepdf.Name("/XObject")
                lf["/Subtype"] = pikepdf.Name("/Form")
                lf["/FormType"] = 1
                lf["/BBox"] = pikepdf.Array([0, 0, 5, 5])
                xos_full[pikepdf.Name(f"/Dot_{i}")] = lf
                flines.append(f"q 1 0 0 1 {20 + i * 15} 50 cm /Dot_{i} Do Q")
            full_fm = pdf.make_stream("\n".join(flines).encode("ascii"))
            full_fm["/Type"] = pikepdf.Name("/XObject")
            full_fm["/Subtype"] = pikepdf.Name("/Form")
            full_fm["/FormType"] = 1
            full_fm["/BBox"] = pikepdf.Array([0, 0, 200, 120])
            full_fm["/Resources"] = pikepdf.Dictionary({"/XObject": xos_full})

            wrap = pdf.make_stream(b"/fullpage Do")
            wrap["/Type"] = pikepdf.Name("/XObject")
            wrap["/Subtype"] = pikepdf.Name("/Form")
            wrap["/FormType"] = 1
            wrap["/BBox"] = pikepdf.Array([0, 0, 200, 120])
            wrap["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/fullpage": full_fm})})
            pg.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/fzFrm0": wrap})})
            pg.Contents = pdf.make_stream(b"/fzFrm0 Do")
            pdf.save(p_nest)

        san = fp.run_sanitize(p_nest, p_nest_clean, self.cfg)
        self.assertEqual(san["fzfrm_wrappers_unwrapped"], 1)
        self.assertEqual(san["leaf_forms_series_bundled"], 8)
        self.assertEqual(san["pixel_max_diff_300dpi"], 0)
        with pikepdf.open(p_nest_clean) as pc:
            pfm = pc.pages[0].Resources.XObject["/PanelFm_1"]
            self.assertEqual([str(k) for k in pfm.Resources.XObject.keys()], ["/SeriesGrp_1"])

        # 2) Text-bearing oversized Form tightens isolated from sibling Form text
        p_tbox = os.path.join(self.tmp, "text_bbox_oversize.pdf")
        p_tbox_clean = os.path.join(self.tmp, "text_bbox_clean.pdf")
        d1 = pymupdf.open()
        pg1 = d1.new_page(width=595, height=842)
        pg1.insert_font(fontname="ar", fontfile=ARIAL_TTF)
        pg1.draw_line((40, 740), (140, 740), color=(0, 0, 0), width=1.0)
        pg1.insert_text((45, 760), "Panel X", fontname="ar", fontsize=8.0)
        buf1 = d1.tobytes()
        d1.close()

        d2 = pymupdf.open()
        pg2 = d2.new_page(width=595, height=842)
        pg2.insert_font(fontname="ar", fontfile=ARIAL_TTF)
        pg2.insert_text((420, 80), "Neighbor Text", fontname="ar", fontsize=8.0)
        buf2 = d2.tobytes()
        d2.close()

        with pikepdf.new() as outp, pikepdf.open(io.BytesIO(buf1)) as p1, pikepdf.open(io.BytesIO(buf2)) as p2:
            pg = outp.add_blank_page(page_size=(595, 842))
            f1 = outp.copy_foreign(p1.pages[0].as_form_xobject())
            f1["/BBox"] = pikepdf.Array([0, 0, 595, 842])
            f2 = outp.copy_foreign(p2.pages[0].as_form_xobject())
            f2["/BBox"] = pikepdf.Array([380, 650, 550, 810])
            pg.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/TextPanel": f1, "/Sibling": f2})})
            pg.Contents = outp.make_stream(b"/TextPanel Do /Sibling Do")
            outp.save(p_tbox)

        san_tb = fp.run_sanitize(p_tbox, p_tbox_clean, self.cfg)
        self.assertGreaterEqual(san_tb["form_bboxes_tightened"], 1)
        self.assertEqual(san_tb["pixel_max_diff_300dpi"], 0)
        with pikepdf.open(p_tbox_clean) as ptc:
            new_bb = fp._get_box(ptc.pages[0].Resources.XObject["/TextPanel"], "/BBox")
            self.assertLess(fp._rect_area(new_bb), 0.15 * (595 * 842), f"Text Form BBox not tightened enough: {new_bb}")
            # Must stay clear of Sibling text at (420, 762 in PDF coords)
            self.assertLess(new_bb[2], 300.0)

    @unittest.skipUnless(os.path.exists(ARIAL_TTF), "Windows Arial required")
    def test_pure_k_cmyk_to_gray_strict_fixed_sizes_and_multipage(self) -> None:
        # 1) Pure-K CMYK (0 0 0 K) converts cleanly to DeviceGray while colored CMYK remains flagged
        p_pk = os.path.join(self.tmp, "pure_k.pdf")
        p_pk_clean = os.path.join(self.tmp, "pure_k_clean.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            pg.Contents = pdf.make_stream(
                b"0 0 0 1 k 10 10 40 40 re f "
                b"0.2 0.4 0.8 rg 60 60 30 30 re f "
                b"0 0 0 0.5 K 1 w 10 120 m 150 120 l S"
            )
            pdf.save(p_pk)
        san_pk = fp.run_sanitize(p_pk, p_pk_clean, self.cfg)
        self.assertEqual(san_pk["cmyk_pure_k_converted"], 2)
        self.assertEqual(san_pk["pixel_max_diff_300dpi"], 0)
        ver_pk = fp.run_verify(p_pk_clean, self.cfg)
        self.assertEqual(ver_pk["status"], "PASS", f"Expected pure-K + RGB -> Gray PASS: {ver_pk}")

        # 2) `--strict-fixed-sizes` upgrades 6.5pt Warning to Error; `< 6.0pt` reports "6.0pt floor"
        p_sz = os.path.join(self.tmp, "grid_test.pdf")
        _make_cairo_text_pages(p_sz, [(220, 150, [(20, 40, "OffGrid Tick", 6.5, False)], [])])
        p_sz_c = os.path.join(self.tmp, "grid_test_c.pdf")
        fp.run_sanitize(p_sz, p_sz_c, self.cfg)
        rv_def = fp.run_verify(p_sz_c, self.cfg)
        self.assertEqual(rv_def["status"], "PASS", f"Expected PASS in advisory mode, got {rv_def}")
        self.assertTrue(any("fixed typography grid" in w for w in rv_def["warnings"]))
        rv_strict = fp.run_verify(p_sz_c, self.cfg, strict_fixed_sizes=True)
        self.assertEqual(rv_strict["status"], "FAIL")
        self.assertTrue(any("fixed typography grid" in e for e in rv_strict["errors"]))

        # 3) Multi-page PDF checks Page 2 errors (e.g. 5.2pt displays "6.0pt floor") & sanitize handles all pages
        p_mp = os.path.join(self.tmp, "multipage.pdf")
        p_mp_c = os.path.join(self.tmp, "multipage_clean.pdf")
        _make_cairo_text_pages(
            p_mp,
            [
                (200, 150, [(20, 50, "Page One OK", 8.0, False)], []),
                (200, 150, [(20, 50, "Tiny", 5.2, False)], []),
            ],
        )
        san_mp = fp.run_sanitize(p_mp, p_mp_c, self.cfg)
        self.assertEqual(san_mp["pages_processed"], 2)
        self.assertEqual(san_mp["pixel_max_diff_300dpi"], 0)
        ver_mp = fp.run_verify(p_mp_c, self.cfg)
        self.assertEqual(ver_mp["status"], "FAIL")
        self.assertTrue(any("[Page 2]" in e and "6.0pt floor" in e for e in ver_mp["errors"]), f"Got {ver_mp['errors']}")

        # 4) Mixed CMYK state-machine transitions (`cs`/`scn`/`k`/`rg` & `0 0 0 0 k` white backdrop removal)
        p_cstate = os.path.join(self.tmp, "cmyk_state.pdf")
        p_cstate_c = os.path.join(self.tmp, "cmyk_state_clean.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 200))
            pg.Contents = pdf.make_stream(
                b"0 0 0 0 k 0 0 220 200 re f "        # pure-K white backdrop -> converts to 1 g -> stripped
                b"/DeviceCMYK cs 0 0 0 1 scn 10 10 30 30 re f "  # pure-K scn -> 0 g (cs_dirty=True)
                b"0.2 0.4 0.8 rg 50 10 30 30 re f "    # explicit rg resets cs_op=/DeviceRGB & clears dirty
                b"0 0 0 1 k 90 10 30 30 re f "         # pure-K k -> 0 g (sets cs_op=/DeviceCMYK, cs_dirty=True)
                b"0 0 0 0.5 scn 130 10 30 30 re f "    # consecutive pure-K scn uses intended_cs=CMYK -> 0.5 g
                b"0.8 0.1 0.1 0 scn 170 10 30 30 re f" # colored scn MUST restore /DeviceCMYK cs first!
            )
            pdf.save(p_cstate)
        san_cs = fp.run_sanitize(p_cstate, p_cstate_c, self.cfg)
        self.assertEqual(san_cs["cmyk_pure_k_converted"], 4)
        self.assertEqual(san_cs["cmyk_chromatic_vectors_converted"], 1)
        self.assertEqual(san_cs["white_backdrops_removed"], 1)
        self.assertEqual(san_cs["pixel_max_diff_300dpi"], 0)
        with pikepdf.open(p_cstate_c) as pcs:
            ops_cs = [str(it.operator) for it in pikepdf.parse_content_stream(pcs.pages[0].obj)]
            # Both pure-K and chromatic CMYK converted cleanly -> zero `k` / `scn` / `cs` CMYK left
            self.assertNotIn("k", ops_cs)
            ast_cs = fp._stream_ast_diagnostics(pcs, 0, cfg=self.cfg)
            self.assertEqual(ast_cs["color_op_counts"]["CMYK"], 0)
            self.assertGreaterEqual(ast_cs["color_op_counts"]["Gray"], 3)
            self.assertGreaterEqual(ast_cs["color_op_counts"]["RGB"], 2)
        self.assertEqual(fp.run_verify(p_cstate_c, self.cfg)["status"], "PASS")

        # 5) CFF `/FontFile3` (`/Type1C` and `/OpenType`) parsing + subset/suffix canonicalization
        from fontTools.fontBuilder import FontBuilder
        from fontTools.pens.t2CharStringPen import T2CharStringPen

        def _make_cff_bytes(ps_name: str, as_otf: bool) -> bytes:
            fb = FontBuilder(1000, isTTF=False)
            fb.setupGlyphOrder([".notdef", "A"])
            fb.setupCharacterMap({65: "A"})
            pen0 = T2CharStringPen(500, None)
            pen1 = T2CharStringPen(600, None)
            pen1.moveTo((100, 0)); pen1.lineTo((100, 700)); pen1.lineTo((500, 700)); pen1.lineTo((500, 0)); pen1.closePath()
            fb.setupCFF(
                ps_name,
                {"FamilyName": "SynthSans", "FullName": f"{ps_name} Full", "Weight": "Bold"},
                {".notdef": pen0.getCharString(), "A": pen1.getCharString()},
                {},
            )
            fb.setupHorizontalMetrics({".notdef": (500, 0), "A": (600, 100)})
            fb.setupHorizontalHeader(ascent=800, descent=-200)
            fb.setupNameTable({"familyName": "SynthSans", "styleName": "Bold", "uniqueFontIdentifier": ps_name, "psName": ps_name})
            fb.setupOS2(usWeightClass=700)
            fb.setupPost()
            if as_otf:
                b_out = io.BytesIO()
                fb.font.save(b_out)
                return b_out.getvalue()
            b_cff = io.BytesIO()
            fb.font["CFF "].cff.compile(b_cff, fb.font)
            return b_cff.getvalue()

        with pikepdf.new() as p_cff:
            s_t1c = p_cff.make_stream(_make_cff_bytes("SynthSans-Bold", as_otf=False))
            s_t1c["/Subtype"] = pikepdf.Name("/Type1C")
            fd_t1c = pikepdf.Dictionary({"/Type": pikepdf.Name("/FontDescriptor"), "/FontFile3": s_t1c})
            m_t1c = fp._read_fontfile_metadata(fd_t1c)
            self.assertEqual(m_t1c["ps_name"], "SynthSans-Bold")
            self.assertEqual(m_t1c["weight"], 700)
            self.assertEqual(m_t1c["family"], "SynthSans")

            s_otf = p_cff.make_stream(_make_cff_bytes("ABCDEF+SynthOTF-Bold", as_otf=True))
            s_otf["/Subtype"] = pikepdf.Name("/OpenType")
            fd_otf = pikepdf.Dictionary({"/Type": pikepdf.Name("/FontDescriptor"), "/FontFile3": s_otf})
            m_otf = fp._read_fontfile_metadata(fd_otf)
            self.assertEqual(m_otf["ps_name"], "SynthOTF-Bold")
            self.assertEqual(m_otf["weight"], 700)

        self.assertEqual(fp._canon_ps_key("Helvetica Regular"), "helvetica")
        self.assertEqual(fp._canon_ps_key("TimesNewRomanPS-ItalicMT"), "timesnewromanpsitalic")

    # 11. Self-contained multi-fixture regression covering legacy Type0 /W, preserved CJK/tiny schema, scatter circles + CMYK, and hairline/fzFrm
    def test_multi_fixture_legacy_and_cmyk_staging_regression(self) -> None:
        from fontTools.fontBuilder import FontBuilder
        from fontTools.pens.ttGlyphPen import TTGlyphPen

        # 1) type0_only: embedded PyMuPDF /ar Type0 /W truncation + Arial Regular PS name + degenerate B-tick
        p_t0 = os.path.join(self.tmp, "syn_type0_only.pdf")
        p_t0_c = os.path.join(self.tmp, "syn_type0_only_clean.pdf")
        if os.path.isfile(ARIAL_TTF):
            doc_ar = pymupdf.open()
            pg_ar = doc_ar.new_page(width=220, height=140)
            pg_ar.insert_font(fontname="ar", fontfile=ARIAL_TTF)
            pg_ar.insert_text((20, 40), "Broken /W widths", fontname="ar", fontsize=8.0)
            doc_ar.subset_fonts(verbose=False)
            bio_ar = io.BytesIO()
            doc_ar.save(bio_ar)
            doc_ar.close()
            with pikepdf.open(bio_ar) as pdf:
                pg = pdf.pages[0]
                old_c = pikepdf.unparse_content_stream(pikepdf.parse_content_stream(pg.obj))
                extra = b"\n0 0 0 RG 0.5 w 20 60 m 30 60 l B\n"
                pg.obj["/Contents"] = pdf.make_stream(old_c + extra)
                pdf.save(p_t0)
            san_t0 = fp.run_sanitize(p_t0, p_t0_c, self.cfg)
            self.assertEqual(san_t0["pixel_max_diff_300dpi"], 0)
            insp_t0 = fp.run_inspect(p_t0_c, self.cfg)
            self.assertFalse(any(f["needs_ps_normalization"] for f in insp_t0["fonts"]))
            self.assertEqual(insp_t0["ast"]["degenerate_fill_stroke_lines"], 0)
            ver_t0 = fp.run_verify(p_t0_c, self.cfg)
            self.assertEqual(ver_t0["status"], "FAIL")
            self.assertTrue(
                ver_t0["errors"] and all(("Type0 /W width mismatch" in e or "lacks /CIDToGIDMap" in e) for e in ver_t0["errors"]),
                f"Unexpected errors on type0_only fixture: {ver_t0['errors']}",
            )

        # 2) Preserved schematic Form with synthetic DengXian /BaseFont + <6pt + CMYK alongside main RGB/CMYK plot
        p_sch = os.path.join(self.tmp, "syn_schema_pres.pdf")
        p_sch_c = os.path.join(self.tmp, "syn_schema_pres_clean.pdf")
        p_sch_g = os.path.join(self.tmp, "syn_schema_pres_gated.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(280, 180))
            f_cjk = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"),
                "/Subtype": pikepdf.Name("/Type0"),
                "/BaseFont": pikepdf.Name("/ABCDEF+DengXian"),
                "/Encoding": pikepdf.Name("/Identity-H"),
            })
            f_ok = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"),
                "/Subtype": pikepdf.Name("/TrueType"),
                "/BaseFont": pikepdf.Name("/ArialMT"),
                "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
            })
            keep_fm = pdf.make_stream(b"0.8 0.2 0.1 0 K 0.5 w 10 10 m 80 10 l S BT /FCJK 4.5 Tf 10 25 Td <0001> Tj ET")
            keep_fm["/Type"], keep_fm["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            keep_fm["/BBox"] = pikepdf.Array([0, 0, 100, 80])
            keep_fm["/Resources"] = pikepdf.Dictionary({"/Font": pikepdf.Dictionary({"/FCJK": f_cjk})})
            pg.obj["/Resources"] = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({"/FA": f_ok}),
                "/XObject": pikepdf.Dictionary({"/KeepSchemaFm": keep_fm}),
            })
            pg.obj["/Contents"] = pdf.make_stream(
                b"q 1 0 0 1 10 90 cm /KeepSchemaFm Do Q "
                b"0.2 0.4 0.8 RG 0.5 w 130 40 m 250 40 l S "
                b"0.7 0.2 0.1 0 K 0.5 w 130 70 m 250 70 l S "
                b"BT /FA 8 Tf 130 110 Td (Main Plot) Tj ET"
            )
            pdf.save(p_sch)
        san_sch = fp.run_sanitize(p_sch, p_sch_c, self.cfg)
        self.assertEqual(san_sch["pixel_max_diff_300dpi"], 0)
        ver_sch_unpres = fp.run_verify(p_sch_c, self.cfg)
        self.assertEqual(ver_sch_unpres["status"], "FAIL")
        self.assertTrue(any("DengXian" in e for e in ver_sch_unpres["errors"]))
        self.assertTrue(any("6.0pt floor" in e for e in ver_sch_unpres["errors"]))
        gate_sch = fp.run_gate(p_sch, p_sch_g, self.cfg, preserve_xobjects=["/KeepSchemaFm"])
        self.assertEqual(gate_sch["gate_decision"], "COMMITTED", f"Preserved schema gate failed: {gate_sch['errors']}")
        self.assertEqual(gate_sch["error_count"], 0)

        # 3) Dense scatter circles (>40 circles) + chromatic CMYK + RGB mix -> 0 false outlined-glyph warnings & clean CMYK->sRGB gate
        p_sc = os.path.join(self.tmp, "syn_scatter_cmyk.pdf")
        p_sc_c = os.path.join(self.tmp, "syn_scatter_cmyk_clean.pdf")
        p_sc_g = os.path.join(self.tmp, "syn_scatter_cmyk_gated.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(260, 180))
            cmds = ["0.1 0.4 0.8 rg"]
            for i in range(45):
                cx = 20.0 + (i % 15) * 14.0
                cy = 30.0 + (i // 15) * 18.0
                r = 2.0
                k = 0.55228 * r
                cmds.append(
                    f"{cx + r:.2f} {cy:.2f} m "
                    f"{cx + r:.2f} {cy + k:.2f} {cx + k:.2f} {cy + r:.2f} {cx:.2f} {cy + r:.2f} c "
                    f"{cx - k:.2f} {cy + r:.2f} {cx - r:.2f} {cy + k:.2f} {cx - r:.2f} {cy:.2f} c "
                    f"{cx - r:.2f} {cy - k:.2f} {cx - k:.2f} {cy - r:.2f} {cx:.2f} {cy - r:.2f} c "
                    f"{cx + k:.2f} {cy - r:.2f} {cx + r:.2f} {cy - k:.2f} {cx + r:.2f} {cy:.2f} c f"
                )
            cmds.append("0.7 0.2 0.1 0 K 0.5 w 20 130 m 220 130 l S")
            pg.obj["/Contents"] = pdf.make_stream("\n".join(cmds).encode("ascii"))
            pdf.save(p_sc)
        fp.run_sanitize(p_sc, p_sc_c, self.cfg)
        self.assertEqual(fp.run_inspect(p_sc_c, self.cfg)["ast"]["suspected_outlined_glyph_paths"], 0)
        gate_sc = fp.run_gate(p_sc, p_sc_g, self.cfg)
        self.assertEqual(gate_sc["gate_decision"], "COMMITTED", f"Scatter CMYK gate failed: {gate_sc['errors']}")
        self.assertEqual(gate_sc["summary"]["color_ops"]["CMYK"], 0)

        # 4) Legacy <0.25pt hairline + fzFrm wrapper -> Stage 1 unwraps fzFrm, standalone verify fails hairline, gate quantizes to 0.25pt
        p_hf = os.path.join(self.tmp, "syn_hair_fzfrm.pdf")
        p_hf_s1 = os.path.join(self.tmp, "syn_hair_fzfrm_s1.pdf")
        p_hf_g = os.path.join(self.tmp, "syn_hair_fzfrm_gated.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 140))
            child = pdf.make_stream(b"0 0 0 RG 0.2119 w 20 60 m 180 60 l S")
            child["/Type"], child["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            child["/FormType"] = 1
            child["/BBox"] = pikepdf.Array([0, 0, 220, 140])
            wrap = pdf.make_stream(b"/Child Do")
            wrap["/Type"], wrap["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            wrap["/FormType"] = 1
            wrap["/BBox"] = pikepdf.Array([0, 0, 220, 140])
            wrap["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/Child": child})})
            pg.obj["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/fzFrm1": wrap})})
            pg.obj["/Contents"] = pdf.make_stream(b"/fzFrm1 Do")
            pdf.save(p_hf)
        san_hf = fp.run_sanitize(p_hf, p_hf_s1, self.cfg, enable_stage2=False)
        self.assertEqual(san_hf["fzfrm_wrappers_unwrapped"], 1)
        self.assertEqual(san_hf["pixel_max_diff_300dpi"], 0)
        ver_hf = fp.run_verify(p_hf_s1, self.cfg)
        self.assertEqual(ver_hf["status"], "FAIL")
        self.assertTrue(any("hairline floor" in e for e in ver_hf["errors"]))
        gate_hf = fp.run_gate(p_hf, p_hf_g, self.cfg)
        self.assertEqual(gate_hf["gate_decision"], "COMMITTED")
        self.assertAlmostEqual(gate_hf["summary"]["min_stroked_width_pt"], 0.25, places=3)


    # 12. Phase 5 tests: fixed line-width tiers <= 1.0pt, 0pt bar warning-only, B-tick cleanup, CMYK guard, ancestor fonts, --single-panel
    def test_fixed_line_widths_and_strict_fixed_style_alias(self) -> None:
        p_ok = os.path.join(self.tmp, "lw_ok.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 150))
            pg.Contents = pdf.make_stream(
                b"0 G 0.25 w 10 20 m 180 20 l S 0.5 w 10 50 m 180 50 l S "
                b"0.75 w 10 65 m 180 65 l S 1.0 w 10 80 m 180 80 l S"
            )
            pdf.save(p_ok)
        rv_ok = fp.run_verify(p_ok, self.cfg, strict_fixed_style=True)
        self.assertEqual(rv_ok["status"], "PASS", f"Fixed [0.25, 0.5, 0.75, 1.0]pt widths must pass strict mode: {rv_ok}")
        self.assertFalse(any("line-width" in w or "maximum cap" in w or "print-advisory" in w for w in rv_ok["warnings"]))

        p_bad = os.path.join(self.tmp, "lw_offgrid_overmax.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 150))
            pg.Contents = pdf.make_stream(b"0 G 0.60 w 10 30 m 180 30 l S 1.45 w 10 70 m 180 70 l S")
            pdf.save(p_bad)
        rv_def = fp.run_verify(p_bad, self.cfg)
        self.assertEqual(rv_def["status"], "FAIL")
        self.assertTrue(any("exceed 1.0pt maximum cap" in e for e in rv_def["errors"]))
        self.assertTrue(any("deviate from fixed line-width tiers" in e for e in rv_def["errors"]))
        self.assertFalse(rv_def["summary"]["strict_fixed_style"])

        for kw in ({"strict_fixed_style": True}, {"strict_fixed_sizes": True}):
            rv_strict = fp.run_verify(p_bad, self.cfg, **kw)
            self.assertEqual(rv_strict["status"], "FAIL")
            self.assertTrue(any("exceed 1.0pt maximum cap" in e for e in rv_strict["errors"]))
            self.assertTrue(any("deviate from fixed line-width tiers" in e for e in rv_strict["errors"]))

        for cli_flag in ("--strict-fixed-style", "--strict-fixed-sizes"):
            rep_cli = os.path.join(self.tmp, f"rep_{cli_flag.strip('-')}.json")
            rc = fp.main(["verify", p_bad, cli_flag, "--output", rep_cli])
            self.assertEqual(rc, 2)

    def test_bar_0pt_stroke_warning_only_never_error(self) -> None:
        p_stroked = os.path.join(self.tmp, "bar_stroked.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 160))
            pg.Contents = pdf.make_stream(
                b"0.5 w 0 0 0 RG 0.2 0.4 0.8 rg 20 20 30 60 re B "
                b"70 20 m 100 20 l 100 80 l 70 80 l h B "
                b"120 20 8.37 40.32 re B"
            )
            pdf.save(p_stroked)
        rv = fp.run_verify(p_stroked, self.cfg, strict_fixed_style=True)
        self.assertEqual(rv["status"], "PASS", f"Stroked closed rects must remain Warning-only under strict mode: {rv}")
        self.assertEqual(rv["summary"]["stroked_bar_rects_count"], 3)
        self.assertTrue(any("0pt stroke" in w for w in rv["warnings"]))

        p_unstroked = os.path.join(self.tmp, "bar_unstroked_mpl.pdf")
        fig, ax = plt.subplots(figsize=(3.3, 2.5))
        ax.bar([0, 1], [3, 5], edgecolor="none", linewidth=0.0)
        fig.savefig(p_unstroked, format="pdf", transparent=True)
        plt.close(fig)
        with pikepdf.open(p_unstroked) as pdf:
            ast_bar = fp._stream_ast_diagnostics(pdf, 0, cfg=self.cfg)
        self.assertEqual(ast_bar["stroked_bar_rects_count"], 0)

    def test_clean_degenerate_tick_bars_matplotlib_and_illustrator(self) -> None:
        p_src = os.path.join(self.tmp, "ticks_mixed.pdf")
        p_clean = os.path.join(self.tmp, "ticks_mixed_clean.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(240, 160))
            pg.Contents = pdf.make_stream(
                b"0.5 w 0 0 0 RG 0 0 0 rg "
                b"20 40 m 17 40 l B "
                b"50 50 m 53 53 l B "
                b"0.2 0.5 0.8 rg 80 40 12 18 re B "
                b"0 0 0 rg 110 40 m 110.5 40 l 110.5 80 l 110 80 l h f "
                b"q 10 10 m 20 10 l W n Q "
                b"0 0 0 rg 140 40 m 143 40 l h f "
                b"140 60 m 143 60 l 143 60 l 140 60 l h f "
                b"140 40 m 143 40 l S "
                b"139 80 5 0 re f 138 80 m 145 80 l S"
            )
            pdf.save(p_src)

        insp0 = fp.run_inspect(p_src, self.cfg)
        self.assertEqual(insp0["ast"]["degenerate_fill_stroke_lines"], 2)
        self.assertEqual(insp0["ast"]["degenerate_zero_area_fills"], 3)

        san = fp.run_sanitize(p_src, p_clean, self.cfg, tighten_bboxes=False)
        self.assertEqual(san["degenerate_ticks_fixed"], 2)
        self.assertEqual(san["degenerate_bars_removed"], 3)
        self.assertEqual(san["pixel_max_diff_300dpi"], 0)

        rv = fp.run_verify(p_clean, self.cfg)
        self.assertEqual(rv["status"], "PASS")
        self.assertEqual(rv["summary"]["degenerate_tick_artifacts"], 0)
        self.assertEqual(rv["summary"]["stroked_bar_rects_count"], 1)

        p_mpl = os.path.join(self.tmp, "live_mpl.pdf")
        p_mpl_clean = os.path.join(self.tmp, "live_mpl_clean.pdf")
        fig, ax = plt.subplots(figsize=(3.3, 2.5))
        ax.plot([0, 1, 2], [1, 3, 2], lw=1.0)
        fig.savefig(p_mpl, format="pdf", transparent=True)
        plt.close(fig)
        insp_mpl = fp.run_inspect(p_mpl, self.cfg)
        self.assertGreater(insp_mpl["ast"]["degenerate_fill_stroke_lines"], 0)
        san_mpl = fp.run_sanitize(p_mpl, p_mpl_clean, self.cfg)
        self.assertGreater(san_mpl["degenerate_ticks_fixed"], 0)
        self.assertEqual(san_mpl["pixel_max_diff_300dpi"], 0)
        rv_mpl = fp.run_verify(p_mpl_clean, self.cfg)
        self.assertEqual(rv_mpl["summary"]["degenerate_tick_artifacts"], 0)

    def test_pure_k_cmyk_triple_guard_catches_corruption(self) -> None:
        from unittest.mock import patch

        p_src = os.path.join(self.tmp, "cmyk_guard.pdf")
        p_out = os.path.join(self.tmp, "cmyk_guard_out.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 160))
            pg.Contents = pdf.make_stream(b"0.1 0.5 0.8 rg 20 20 80 80 re f 0 0 0 1 K 1.0 w 10 120 m 120 120 l S")
            pdf.save(p_src)

        def corrupt_drop_op(pdf_obj: pikepdf.Pdf, page_idx: int = 0, visited_owners=None) -> int:
            pdf_obj.pages[page_idx].obj["/Contents"] = pdf_obj.make_stream(b"0 G 1.0 w 10 120 m 120 120 l S")
            return 1

        def corrupt_chroma(pdf_obj: pikepdf.Pdf, page_idx: int = 0, visited_owners=None) -> int:
            pdf_obj.pages[page_idx].obj["/Contents"] = pdf_obj.make_stream(
                b"0 g 20 20 80 80 re f 0 G 1.0 w 10 120 m 120 120 l S"
            )
            return 1

        for bad_fn in (corrupt_drop_op, corrupt_chroma):
            with patch.object(fp, "_convert_pure_k_cmyk_to_gray", side_effect=bad_fn):
                with self.assertRaises(RuntimeError):
                    fp.run_sanitize(p_src, p_out, self.cfg)
            self.assertFalse(os.path.exists(p_out))
            self.assertEqual([f for f in os.listdir(self.tmp) if ".tmp." in f], [])

    @unittest.skipUnless(os.path.exists(ARIAL_TTF), "Windows Arial required")
    def test_ancestor_font_inheritance_isolated_form_text_bbox(self) -> None:
        p_font_host = os.path.join(self.tmp, "font_host.pdf")
        doc_f = pymupdf.open()
        pf = doc_f.new_page(width=500, height=700)
        pf.insert_font(fontname="ar", fontfile=ARIAL_TTF)
        pf.insert_text((40, 200), "Inherited Axis Label", fontname="ar", fontsize=8.0)
        doc_f.save(p_font_host)
        doc_f.close()

        p_nested = os.path.join(self.tmp, "nested_ancestor_font.pdf")
        p_nested_clean = os.path.join(self.tmp, "nested_ancestor_clean.pdf")
        with pikepdf.open(p_font_host) as pf_pdf, pikepdf.new() as out_pdf:
            pg = out_pdf.add_blank_page(page_size=(500, 700))
            src_res = pf_pdf.pages[0].Resources
            res_cache = {}
            pg.Resources = pikepdf.Dictionary({"/Font": fp._copy_res_entry(out_pdf, src_res["/Font"], res_cache)})
            if "/ExtGState" in src_res:
                pg.Resources["/ExtGState"] = fp._copy_res_entry(out_pdf, src_res["/ExtGState"], res_cache)

            # Inner Form intentionally omits /Resources entirely; inherits font from Page via OuterForm
            host_bytes = pikepdf.unparse_content_stream(pikepdf.parse_content_stream(pf_pdf.pages[0].obj))
            inner = out_pdf.make_stream(b"0 0 0 rg 30 490 5 5 re f\n" + host_bytes)
            inner["/Type"] = pikepdf.Name("/XObject")
            inner["/Subtype"] = pikepdf.Name("/Form")
            inner["/FormType"] = 1
            inner["/BBox"] = pikepdf.Array([0, 0, 500, 700])

            outer = out_pdf.make_stream(b"/InFm Do")
            outer["/Type"] = pikepdf.Name("/XObject")
            outer["/Subtype"] = pikepdf.Name("/Form")
            outer["/FormType"] = 1
            outer["/BBox"] = pikepdf.Array([0, 0, 500, 700])
            outer["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/InFm": inner})})

            pg.Resources["/XObject"] = pikepdf.Dictionary({"/OutFm": outer})
            pg.Contents = out_pdf.make_stream(b"/OutFm Do")
            out_pdf.save(p_nested)

        with pikepdf.open(p_nested) as check_pdf:
            p0 = check_pdf.pages[0]
            outer_f = p0.Resources["/XObject"]["/OutFm"]
            inner_f = outer_f.Resources["/XObject"]["/InFm"]
            tb = fp._extract_isolated_form_text_bbox(inner_f, (0.0, 0.0, 500.0, 700.0), ancestor_owners=[p0.obj, outer_f])
            self.assertIsNotNone(tb)
            self.assertGreater(tb[2] - tb[0], 20.0)

        san = fp.run_sanitize(p_nested, p_nested_clean, self.cfg)
        self.assertGreaterEqual(san["form_bboxes_tightened"], 1)
        self.assertEqual(san["pixel_max_diff_300dpi"], 0)
        with pikepdf.open(p_nested_clean) as c_pdf:
            in_bb = fp._get_box(c_pdf.pages[0].Resources["/XObject"]["/OutFm"].Resources["/XObject"]["/InFm"], "/BBox")
            self.assertLess(fp._rect_area(in_bb), 0.25 * 500.0 * 700.0)
        d_chk = pymupdf.open(p_nested_clean)
        txt = d_chk[0].get_text("text")
        d_chk.close()
        self.assertIn("Inherited", txt)

    def test_single_panel_dimension_warning_inspect_and_verify(self) -> None:
        p_single = os.path.join(self.tmp, "panel_85x65mm.pdf")
        p_a4 = os.path.join(self.tmp, "full_a4.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(241, 184))
            pg.Contents = pdf.make_stream(b"0 G 0.5 w 10 10 m 200 10 l S")
            pdf.save(p_single)
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(595, 842))
            pg.Contents = pdf.make_stream(b"0 G 0.5 w 10 10 m 200 10 l S")
            pdf.save(p_a4)

        insp_s = fp.run_inspect(p_single, self.cfg, single_panel=True)
        self.assertEqual(insp_s["single_panel_warnings"], [])
        rv_s = fp.run_verify(p_single, self.cfg, single_panel=True)
        self.assertEqual(rv_s["status"], "PASS")
        self.assertFalse(any("single-panel limit" in w for w in rv_s["warnings"]))

        insp_a4_cli = os.path.join(self.tmp, "insp_a4.json")
        ver_a4_cli = os.path.join(self.tmp, "ver_a4.json")
        self.assertEqual(fp.main(["inspect", p_a4, "--single-panel", "--output", insp_a4_cli]), 0)
        self.assertEqual(fp.main(["verify", p_a4, "--single-panel", "--output", ver_a4_cli]), 0)
        with open(insp_a4_cli, encoding="utf-8") as f1, open(ver_a4_cli, encoding="utf-8") as f2:
            ji = json.load(f1)
            jv = json.load(f2)
        self.assertTrue(ji["single_panel_check_enabled"])
        self.assertEqual(len(ji["single_panel_warnings"]), 1)
        self.assertEqual(jv["status"], "PASS")
        self.assertTrue(any("single-panel limit" in w for w in jv["warnings"]))

    def test_p1_p2_review_regressions_ctm_profile_faint_cmyk_and_empty_tiers(self) -> None:
        # P1-1: Legacy `--profile` setting only `typography.strict_fixed_sizes: true` must enforce strict mode;
        # isotropic off-grid strokes now block in default verify as well.
        legacy_prof = os.path.join(self.tmp, "legacy_strict_sizes.yaml")
        with open(legacy_prof, "w", encoding="utf-8") as fh:
            fh.write("typography:\n  strict_fixed_sizes: true\n")
        legacy_cfg = fp.load_profile(legacy_prof)
        p_lw = os.path.join(self.tmp, "lw_060.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 150))
            pg.Contents = pdf.make_stream(b"0 G 0.60 w 10 20 m 180 20 l S")
            pdf.save(p_lw)
        rv_lw_def = fp.run_verify(p_lw, self.cfg)
        self.assertEqual(rv_lw_def["status"], "FAIL")
        self.assertTrue(any("fixed line-width tiers" in e for e in rv_lw_def["errors"]))
        rv_leg = fp.run_verify(p_lw, legacy_cfg)
        self.assertEqual(rv_leg["status"], "FAIL")
        self.assertTrue(rv_leg["summary"]["strict_fixed_style"])
        if os.path.exists(ARIAL_TTF):
            p_typo_off = os.path.join(self.tmp, "typo_off_65pt.pdf")
            _make_cairo_text_pages(
                p_typo_off,
                [(220, 150, [(20, 40, "Offgrid size label", 6.5, False)], [(20, 80, 180, 80, 0.50)])],
            )
            rv_typo_def = fp.run_verify(p_typo_off, self.cfg)
            self.assertEqual(rv_typo_def["status"], "PASS", f"6.5pt off-grid typography should warn by default: {rv_typo_def}")
            self.assertTrue(any("fixed typography grid" in w for w in rv_typo_def["warnings"]))
            rv_typo_leg = fp.run_verify(p_typo_off, legacy_cfg)
            self.assertEqual(rv_typo_leg["status"], "FAIL", f"legacy strict_fixed_sizes must fail 6.5pt text: {rv_typo_leg}")
            self.assertTrue(any("fixed typography grid" in e for e in rv_typo_leg["errors"]))
            self.assertTrue(rv_typo_leg["summary"]["strict_fixed_style"])

        # P1-2: 1000x scaled bar (visible 90 x 0.5pt) must NOT be deleted; 0.001x downscaled zero-area bar IS deleted
        p_ctm = os.path.join(self.tmp, "ctm_scaled_bars.pdf")
        p_ctm_clean = os.path.join(self.tmp, "ctm_scaled_clean.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 160))
            fm = pdf.make_stream(b"0 0 0 rg 1000 1000 m 4000 1000 l 4000 1000.5 l 1000 1000.5 l h f")
            fm["/Type"] = pikepdf.Name("/XObject")
            fm["/Subtype"] = pikepdf.Name("/Form")
            fm["/FormType"] = 1
            fm["/BBox"] = pikepdf.Array([0, 0, 5000, 5000])
            fm["/Matrix"] = pikepdf.Array([0.001, 0, 0, 0.001, 0, 0])
            pg.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/Fm": fm})})
            pg.Contents = pdf.make_stream(
                b"0 0 0 rg q 1000 0 0 1000 0 0 cm 0.01 0.08 m 0.1 0.08 l 0.1 0.0805 l 0.01 0.0805 l h f Q /Fm Do"
            )
            pdf.save(p_ctm)
        insp_ctm = fp.run_inspect(p_ctm, self.cfg)
        self.assertEqual(insp_ctm["ast"]["degenerate_zero_area_fills"], 1)
        san_ctm = fp.run_sanitize(p_ctm, p_ctm_clean, self.cfg, tighten_bboxes=False)
        self.assertEqual(san_ctm["degenerate_bars_removed"], 1)
        self.assertEqual(san_ctm["pixel_max_diff_300dpi"], 0)
        self.assertEqual(fp.run_inspect(p_ctm_clean, self.cfg)["ast"]["degenerate_zero_area_fills"], 0)

        # P2-1: Faint ~4% pure-K CMYK gray must pass Pure-K triple guard cleanly
        p_faint = os.path.join(self.tmp, "faint_cmyk.pdf")
        p_faint_clean = os.path.join(self.tmp, "faint_cmyk_clean.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(160, 120))
            pg.Resources = pikepdf.Dictionary({
                "/ExtGState": pikepdf.Dictionary({
                    "/GS1": pikepdf.Dictionary({"/Type": pikepdf.Name("/ExtGState"), "/ca": 0.045})
                })
            })
            pg.Contents = pdf.make_stream(b"q /GS1 gs 0 0 0 1 k 10 10 60 60 re f Q 0 0 0 0.039 k 80 10 60 60 re f")
            pdf.save(p_faint)
        san_f = fp.run_sanitize(p_faint, p_faint_clean, self.cfg)
        self.assertEqual(san_f["cmyk_pure_k_converted"], 2)
        self.assertEqual(san_f["pixel_max_diff_300dpi"], 0)

        # P2-3: Empty `allowed_fixed_line_widths_pt: []` disables fixed-tier warnings while keeping <0.25pt/[0.25,0.35) checks
        empty_prof = os.path.join(self.tmp, "empty_lw_tiers.yaml")
        with open(empty_prof, "w", encoding="utf-8") as fh:
            fh.write("geometry_and_color:\n  allowed_fixed_line_widths_pt: []\n")
        empty_cfg = fp.load_profile(empty_prof)
        rv_empty = fp.run_verify(p_lw, empty_cfg, strict_fixed_style=True)
        self.assertEqual(rv_empty["status"], "PASS")
        self.assertFalse(any("deviate from fixed line-width tiers" in m for m in rv_empty["errors"] + rv_empty["warnings"]))


    # 13. v1.0 seal tests: Pure-K missing_ink + ink-union denominator & O(N) collinear check
    def test_v10_pure_k_missing_ink_guard_and_linear_collinear_scan(self) -> None:
        from unittest.mock import patch

        # A) Disappeared low-contrast 12% gray block (~31 px diff <= 50, zero chroma shift) -> MUST fail missing_ink guard
        p_src = os.path.join(self.tmp, "missing_ink_src.pdf")
        p_out = os.path.join(self.tmp, "missing_ink_out.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(400, 400))
            pg.Contents = pdf.make_stream(b"0 0 0 0.12 k 20 20 60 60 re f 0 0 0 rg 120 120 200 200 re f")
            pdf.save(p_src)

        def drop_gray_block_keep_ast(pdf_obj: pikepdf.Pdf, page_idx: int = 0, visited_owners=None) -> int:
            pdf_obj.pages[page_idx].obj["/Contents"] = pdf_obj.make_stream(
                b"1 g 20 20 60 60 re f 0 0 0 rg 120 120 200 200 re f"
            )
            return 1

        with patch.object(fp, "_convert_pure_k_cmyk_to_gray", side_effect=drop_gray_block_keep_ast):
            with self.assertRaises(RuntimeError) as ctx:
                fp.run_sanitize(p_src, p_out, self.cfg)
        self.assertIn("missing_ink=", str(ctx.exception))
        self.assertFalse(os.path.exists(p_out))
        self.assertEqual([f for f in os.listdir(self.tmp) if ".tmp." in f], [])

        # B) 4,000-vertex collinear polyline vs thin 4,000-vertex ribbon finishes in linear O(N) time
        n_pts = 4000
        collinear_cmds = [("m", [0.0, 50.0])] + [("l", [float(i) * 0.1, 50.0]) for i in range(1, n_pts)] + [("h", [])]
        thin_ribbon_cmds = list(collinear_cmds[:-1]) + [("l", [400.0, 50.05]), ("h", [])]
        t0 = time.perf_counter()
        self.assertTrue(fp._is_collinear_zero_area(collinear_cmds))
        self.assertFalse(fp._is_collinear_zero_area(thin_ribbon_cmds))
        self.assertLess(time.perf_counter() - t0, 0.5)

    # 14. v1.1 tests: pub_style Cairo hybrid export, axes clip preservation, text fragmentation AST, SSIM & checklist
    def test_pub_style_cairo_hybrid_paired_export_passes_strict_verify(self) -> None:
        orig_rc = matplotlib.rcParams.copy()
        try:
            ps.apply_pub_style()
            w_mm, h_mm = ps.PANEL_PRESETS_MM["single"]
            fig, ax = plt.subplots(figsize=(w_mm * ps.MM_TO_INCH, h_mm * ps.MM_TO_INCH), layout="constrained")
            ps.style_axes_corners(ax)
            rng = np.random.default_rng(42)
            ax.axhline(0.0, lw=0.5, color="#4D4D4D", dashes=(3.0, 2.0), zorder=1)
            ax.scatter(rng.normal(size=300), rng.normal(size=300), s=3.0**2, alpha=0.6, rasterized=True, zorder=2)
            x_fit = np.linspace(-2.5, 2.5, 20)
            ax.plot(x_fit, 0.4 * x_fit, lw=1.0, color="#B40426", zorder=3)
            ax.set_title("Cairo Hybrid Panel")
            ax.set_xlabel("X score")
            ax.set_ylabel("Response")
            ax.text(0.05, 0.90, "n = 300", transform=ax.transAxes, fontsize=6.0)
            pdf_p, png_p = ps.save_paired_panel(fig, self.tmp, "panel_pub", raster_dpi=600, png_dpi=300)
            plt.close(fig)

            insp = fp.run_inspect(pdf_p, self.cfg, png_path=png_p, single_panel=True)
            imgs = insp["ast"]["image_placements"]
            self.assertEqual(len(imgs), 1)
            self.assertIn("FlateDecode", imgs[0]["filter"])
            self.assertGreaterEqual(min(imgs[0]["eff_dpi_x"], imgs[0]["eff_dpi_y"]), 550.0)
            self.assertEqual(insp["ast"]["degenerate_fill_stroke_lines"], 0)
            self.assertEqual(insp["ast"]["tj_micro_kern_count"], 0)
            self.assertEqual(insp["ast"]["td_char_stepping_count"], 0)
            self.assertTrue(all(f["encoding"] == "/WinAnsiEncoding" for f in insp["fonts"]))

            rv = fp.run_verify(pdf_p, self.cfg, png_path=png_p, strict_fixed_style=True, single_panel=True)
            self.assertEqual(rv["status"], "PASS", f"Expected strict PASS on pub_style export, got {rv}")
            self.assertFalse(any("Paired PNG drift" in w for w in rv["warnings"]))

            # Also verify `orig_layout=None` stays non-TightLayout even with `figure.autolayout=True`, and multi-panel + inset + colorbar work cleanly
            matplotlib.rcParams["figure.autolayout"] = False
            fig_none, (ax1, ax2) = plt.subplots(1, 2, figsize=(w_mm * ps.MM_TO_INCH, h_mm * ps.MM_TO_INCH))
            self.assertIsNone(fig_none.get_layout_engine())
            matplotlib.rcParams["figure.autolayout"] = True
            im = ax1.imshow(rng.uniform(size=(16, 16)), cmap="coolwarm")
            fig_none.colorbar(im, ax=ax1, shrink=0.75)
            ax_ins = ax2.inset_axes([0.55, 0.55, 0.38, 0.38])
            ax_ins.plot([0, 1], [0, 1], lw=0.5, color="#000000")
            ax2.plot([0, 1], [0.2, 0.8], lw=1.0, color="#B40426")
            mp_pdf, mp_png = ps.save_paired_panel(fig_none, self.tmp, "panel_multi_none", raster_dpi=600, png_dpi=300)
            self.assertNotIsInstance(fig_none.get_layout_engine(), matplotlib.layout_engine.TightLayoutEngine)
            plt.close(fig_none)
            rv_mp = fp.run_verify(mp_pdf, self.cfg, png_path=mp_png, single_panel=True)
            self.assertEqual(rv_mp["status"], "PASS", f"Expected PASS on multi-panel layout=none export, got {rv_mp}")
        finally:
            matplotlib.rcParams.update(orig_rc)

    def test_axes_clip_preservation_vs_85pct_outer_clip_leak(self) -> None:
        # A) 50% internal axes clip preserves outer_clip_release_max_diff == 0 -> PASS
        p_axes = os.path.join(self.tmp, "axes_clip_50pct.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(240, 200))
            # 120 x 200 = 50% of 240 x 200 page; hidden overshoot stays inside MediaBox
            pg.Contents = pdf.make_stream(b"q 20 0 120 200 re W n 1 0 0 rg 110 80 60 40 re f Q")
            pdf.save(p_axes)
        rv_axes = fp.run_verify(p_axes, self.cfg)
        self.assertEqual(rv_axes["status"], "PASS", f"50% axes clip should PASS, got {rv_axes}")
        self.assertEqual(rv_axes["summary"]["clip_release"]["outer_clip_release_max_diff"], 0)
        self.assertGreater(rv_axes["summary"]["clip_release"]["inside_mediabox_changed_px"], 0)

        # B) >= 85% outer page clip hiding artwork -> FAIL
        p_outer = os.path.join(self.tmp, "outer_clip_87pct.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(240, 200))
            # 220 x 190 / (240 x 200) = 87.1% >= 85%
            pg.Contents = pdf.make_stream(b"q 0 0 220 190 re W n 1 0 0 rg 222 80 15 40 re f Q")
            pdf.save(p_outer)
        rv_outer = fp.run_verify(p_outer, self.cfg)
        self.assertEqual(rv_outer["status"], "FAIL")
        self.assertGreater(rv_outer["summary"]["clip_release"]["outer_clip_release_max_diff"], 50)

        # C) Clean 100% & 90% orthogonal outer clips wrapping interior `2 J 1 j` diagonal strokes -> outer_diff == 0 (PASS)
        for idx, (fname, clip_rect) in enumerate([
            ("clean_100pct_2J.pdf", "0 0 200 200 re W n"),
            ("clean_90pct_2J.pdf", "5 5 190 190 re W n"),
        ]):
            p_clean = os.path.join(self.tmp, fname)
            with pikepdf.new() as pdf:
                pg = pdf.add_blank_page(page_size=(200, 200))
                pg.Contents = pdf.make_stream(
                    f"q {clip_rect} 0.8 0.2 0.2 RG 1.0 w 2 J 1 j 17.49 160.51 m 22.55 165.97 l S Q".encode("ascii")
                )
                pdf.save(p_clean)
            rv_clean = fp.run_verify(p_clean, self.cfg)
            self.assertEqual(rv_clean["status"], "PASS", f"{fname} unexpected FAIL: {rv_clean}")
            self.assertEqual(rv_clean["summary"]["clip_release"]["outer_clip_release_max_diff"], 0, fname)

    def test_text_fragmentation_and_type0_width_audit(self) -> None:
        from fontTools.fontBuilder import FontBuilder
        from fontTools.pens.ttGlyphPen import TTGlyphPen

        # 1) TJ micro-kerning -> Error
        p_tj = os.path.join(self.tmp, "tj_kern.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 120))
            pg.Resources = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({
                    "/F1": pikepdf.Dictionary({
                        "/Type": pikepdf.Name("/Font"),
                        "/Subtype": pikepdf.Name("/TrueType"),
                        "/BaseFont": pikepdf.Name("/ArialMT"),
                        "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                    })
                })
            })
            pg.Contents = pdf.make_stream(b"BT /F1 8 Tf 20 60 Td [(T) 0.5 (e) -0.4 (s) 0.3 (t) -0.2 (s)] TJ ET")
            pdf.save(p_tj)
        rv_tj = fp.run_verify(p_tj, self.cfg)
        self.assertEqual(rv_tj["status"], "FAIL")
        self.assertGreaterEqual(rv_tj["summary"]["tj_micro_kern_count"], 1)

        # 2) Td/TD/Tm horizontal single-glyph stepping -> Error
        p_td = os.path.join(self.tmp, "td_step.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 120))
            pg.Resources = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({
                    "/F1": pikepdf.Dictionary({
                        "/Type": pikepdf.Name("/Font"),
                        "/Subtype": pikepdf.Name("/TrueType"),
                        "/BaseFont": pikepdf.Name("/ArialMT"),
                        "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                    })
                })
            })
            pg.Contents = pdf.make_stream(
                b"BT /F1 8 Tf 20 60 Td (a) Tj 5 0 Td (b) Tj 5 0 TD (c) Tj "
                b"1 0 0 1 35 60 Tm (d) Tj 5 0 Td (e) Tj ET"
            )
            pdf.save(p_td)
        rv_td = fp.run_verify(p_td, self.cfg)
        self.assertEqual(rv_td["status"], "FAIL")
        self.assertGreaterEqual(rv_td["summary"]["td_char_stepping_count"], 1)

        # 3) PyMuPDF /ar /W truncation -> Error
        if os.path.exists(ARIAL_TTF):
            p_pymu = os.path.join(self.tmp, "pymupdf_ar.pdf")
            doc = pymupdf.open()
            pg = doc.new_page(width=200, height=120)
            pg.insert_font(fontname="ar", fontfile=ARIAL_TTF)
            pg.insert_text((20, 60), "Broken /W widths", fontname="ar", fontsize=8.0)
            doc.save(p_pymu)
            doc.close()
            rv_pymu = fp.run_verify(p_pymu, self.cfg)
            self.assertEqual(rv_pymu["status"], "FAIL")
            self.assertTrue(any("Type0 /W width mismatch" in e for e in rv_pymu["errors"]))

        # 4) 1-glyph CambriaMath-style subset + binary uint16BE /CIDToGIDMap matching hmtx -> no false Error
        def _make_ttf_bytes(glyph_widths: dict) -> bytes:
            fb = FontBuilder(1000, isTTF=True)
            names = list(glyph_widths.keys())
            fb.setupGlyphOrder(names)
            fb.setupCharacterMap({65 + i: nm for i, nm in enumerate(names[1:])})
            pens = {}
            for nm in names:
                pen = TTGlyphPen(None)
                if nm != ".notdef":
                    pen.moveTo((50, 0)); pen.lineTo((50, 700)); pen.lineTo((450, 700)); pen.lineTo((450, 0)); pen.closePath()
                pens[nm] = pen.glyph()
            fb.setupGlyf(pens)
            fb.setupHorizontalMetrics({nm: (w, 0) for nm, w in glyph_widths.items()})
            fb.setupHorizontalHeader(ascent=800, descent=-200)
            fb.setupNameTable({"familyName": "Arial", "styleName": "Regular", "psName": "ArialMT"})
            fb.setupOS2(usWeightClass=400)
            fb.setupPost()
            fb.setupMaxp()
            bio = io.BytesIO()
            fb.font.save(bio)
            return bio.getvalue()

        p_cid_ok = os.path.join(self.tmp, "cid_binary_and_1glyph.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 140))
            ttf_main = _make_ttf_bytes({".notdef": 500, "g1": 612, "g2": 438, "g3": 555, "g4": 710, "g5": 390})
            ff2_main = pdf.make_stream(ttf_main)
            # Binary uint16BE CIDToGIDMap: CID 10->GID 1, 11->2, 12->3, 13->4, 14->5
            cid_tbl = [0] * 15
            cid_tbl[10], cid_tbl[11], cid_tbl[12], cid_tbl[13], cid_tbl[14] = 1, 2, 3, 4, 5
            cid_map_stream = pdf.make_stream(b"".join(v.to_bytes(2, "big") for v in cid_tbl))
            fd_main = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/FontDescriptor"),
                "/FontName": pikepdf.Name("/ABCDEF+ArialMT"),
                "/FontFile2": ff2_main,
            })
            df_main = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"),
                "/Subtype": pikepdf.Name("/CIDFontType2"),
                "/BaseFont": pikepdf.Name("/ABCDEF+ArialMT"),
                "/FontDescriptor": fd_main,
                "/CIDToGIDMap": cid_map_stream,
                "/W": pikepdf.Array([10, pikepdf.Array([612, 438, 555, 710, 390])]),
            })
            f_main = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"),
                "/Subtype": pikepdf.Name("/Type0"),
                "/BaseFont": pikepdf.Name("/ABCDEF+ArialMT"),
                "/Encoding": pikepdf.Name("/Identity-H"),
                "/DescendantFonts": pikepdf.Array([df_main]),
            })

            # 1-glyph CambriaMath-style subset where /W=835 vs hmtx=835.449 -> must NOT false-error
            ttf_cm = _make_ttf_bytes({".notdef": 835})
            ff2_cm = pdf.make_stream(ttf_cm)
            fd_cm = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/FontDescriptor"),
                "/FontName": pikepdf.Name("/BCDEFG+CambriaMath"),
                "/FontFile2": ff2_cm,
            })
            df_cm = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"),
                "/Subtype": pikepdf.Name("/CIDFontType2"),
                "/BaseFont": pikepdf.Name("/BCDEFG+CambriaMath"),
                "/FontDescriptor": fd_cm,
                "/CIDToGIDMap": pikepdf.Name("/Identity"),
                "/W": pikepdf.Array([0, pikepdf.Array([834])]),
            })
            f_cm = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"),
                "/Subtype": pikepdf.Name("/Type0"),
                "/BaseFont": pikepdf.Name("/BCDEFG+CambriaMath"),
                "/Encoding": pikepdf.Name("/Identity-H"),
                "/DescendantFonts": pikepdf.Array([df_cm]),
            })
            pg.Resources = pikepdf.Dictionary({"/Font": pikepdf.Dictionary({"/F1": f_main, "/F2": f_cm})})
            pg.Contents = pdf.make_stream(b"BT /F1 8 Tf 20 60 Td <000a000b000c> Tj ET")
            pdf.save(p_cid_ok)
        rv_cid = fp.run_verify(p_cid_ok, self.cfg)
        self.assertEqual(rv_cid["status"], "PASS", f"Binary CIDToGIDMap + 1-glyph subset should PASS, got {rv_cid}")

        # 5) WinAnsi <-> Type0 mid-line switch: blocked in unconsolidated verify (v1.2), auto-consolidated by gate Stage 2
        p_sw = os.path.join(self.tmp, "midline_switch.pdf")
        p_sw_out = os.path.join(self.tmp, "midline_switch_clean.pdf")
        _make_cairo_text_pages(p_sw, [(220, 120, [(20, 60, "Delta \u0394\u03bc value", 8.0, False)], [])])
        rv_sw = fp.run_verify(p_sw, self.cfg)
        self.assertEqual(rv_sw["status"], "FAIL")
        self.assertGreaterEqual(rv_sw["summary"]["type0_midline_switch_count"], 1)
        self.assertTrue(any("mid-line WinAnsi<->Type0" in e for e in rv_sw["errors"]))
        gate_sw = fp.run_gate(p_sw, p_sw_out, self.cfg)
        self.assertEqual(gate_sw["gate_decision"], "COMMITTED", f"Stage 2 must consolidate Cairo Track B switch: {gate_sw}")
        self.assertGreaterEqual(gate_sw["sanitize"]["midline_type0_lines_consolidated"], 1)
        self.assertEqual(gate_sw["summary"]["type0_midline_switch_count"], 0)

        # 6) AI-style scaled `Tf /C2_0 1` + `Tm [7 0 0 7 x y]` + `Td 7.41 0` multi-glyph ticks -> PASS, 0 stepping/TJ errors
        p_ai_sim = os.path.join(self.tmp, "ai_scaled_tm_style.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(300, 160))
            df_ai = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"),
                "/Subtype": pikepdf.Name("/CIDFontType2"),
                "/BaseFont": pikepdf.Name("/XJSPWO+ArialMT"),
                "/CIDToGIDMap": pikepdf.Name("/Identity"),
                "/FontDescriptor": pikepdf.Dictionary({
                    "/Type": pikepdf.Name("/FontDescriptor"),
                    "/FontName": pikepdf.Name("/XJSPWO+ArialMT"),
                }),
            })
            pg.Resources = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({
                    "/C2_0": pikepdf.Dictionary({
                        "/Type": pikepdf.Name("/Font"),
                        "/Subtype": pikepdf.Name("/Type0"),
                        "/BaseFont": pikepdf.Name("/XJSPWO+ArialMT"),
                        "/Encoding": pikepdf.Name("/Identity-H"),
                        "/DescendantFonts": pikepdf.Array([df_ai]),
                    }),
                    "/TT1": pikepdf.Dictionary({
                        "/Type": pikepdf.Name("/Font"),
                        "/Subtype": pikepdf.Name("/TrueType"),
                        "/BaseFont": pikepdf.Name("/TYUMSW+ArialMT"),
                        "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                    }),
                })
            })
            pg.Contents = pdf.make_stream(
                b"BT /C2_0 1 Tf 7 0 0 7 40 60 Tm <00ed006b0013> Tj "
                b"7.41 0 Td <0013> Tj 6.353 0 Td <006b0013> Tj "
                b"/TT1 1 Tf -16.403 3.821 Td (10.0) Tj 1.14 3.302 Td (20.0) Tj ET"
            )
            pdf.save(p_ai_sim)
        rv_ai = fp.run_verify(p_ai_sim, self.cfg)
        self.assertEqual(rv_ai["status"], "PASS", f"AI-style scaled Tf 1 + Tm 7 ticks must PASS, got {rv_ai}")
        self.assertEqual(rv_ai["summary"]["tj_micro_kern_count"], 0)
        self.assertEqual(rv_ai["summary"]["td_char_stepping_count"], 0)

    def test_paired_png_ssim_calibration_checklist_and_synthetic_audits(self) -> None:
        # 1) SSIM calibration: 0.35 <= ssim < 0.75 with fresh mtime <= 60s -> 0 drift warnings;
        #    same image with mtime > 60s -> warns; ssim < 0.35 even when fresh -> warns.
        p_pdf = os.path.join(self.tmp, "ssim_cal.pdf")
        p_png_mid = os.path.join(self.tmp, "ssim_mid.png")
        p_png_low = os.path.join(self.tmp, "ssim_low.png")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            cmds = ["0 0 0 rg"] + [f"10 {10 + i * 20} 180 8 re f" for i in range(9)]
            pg.Contents = pdf.make_stream("\n".join(cmds).encode("ascii"))
            pdf.save(p_pdf)

        # Mid-SSIM PNG (5 matched + 4 shifted bars -> ~0.50 SSIM)
        d_mid = pymupdf.open()
        pm_pg = d_mid.new_page(width=200, height=200)
        for i in range(9):
            y0 = 10 + i * 20 if i < 5 else 16 + i * 20
            pm_pg.draw_rect(pymupdf.Rect(10, 200 - (y0 + 8), 190, 200 - y0), color=None, fill=(0, 0, 0))
        pm_pg.get_pixmap(dpi=150, alpha=False).save(p_png_mid)
        d_mid.close()
        ssim_mid = fp.compare_paired_png(p_pdf, p_png_mid)["ssim"]
        self.assertGreaterEqual(ssim_mid, 0.35)
        self.assertLess(ssim_mid, 0.75)

        rv_fresh_mid = fp.run_verify(p_pdf, self.cfg, png_path=p_png_mid)
        self.assertFalse(any("Paired PNG drift" in w for w in rv_fresh_mid["warnings"]))

        old_t = time.time() - 120.0
        os.utime(p_png_mid, (old_t, old_t))
        rv_stale_mid = fp.run_verify(p_pdf, self.cfg, png_path=p_png_mid)
        self.assertTrue(any("Paired PNG drift" in w for w in rv_stale_mid["warnings"]))

        # Low-SSIM PNG (< 0.35) warns even with fresh mtime <= 60s
        pm_low = pymupdf.Pixmap(pymupdf.csRGB, 200, 200, bytes([0] * (200 * 200 * 3)), False)
        pm_low.save(p_png_low)
        ssim_low = fp.compare_paired_png(p_pdf, p_png_low)["ssim"]
        self.assertLess(ssim_low, 0.35)
        rv_fresh_low = fp.run_verify(p_pdf, self.cfg, png_path=p_png_low)
        self.assertTrue(any("Paired PNG drift" in w for w in rv_fresh_low["warnings"]))

        # 2) 8-domain Checklist schema & `--no-checklist` CLI behavior
        self.assertIn("checklist", rv_fresh_mid)
        self.assertEqual(len(rv_fresh_mid["checklist"]), 8)
        expected_domains = [
            "Canvas & Paired PNG",
            "Fonts & Encoding",
            "AI Text-Box Integrity",
            "Fixed Typography",
            "Strokes & Geometry",
            "Color & Transparency",
            "Density & Raster Quality",
            "AI Structure Cleanliness",
        ]
        self.assertEqual([d["domain"] for d in rv_fresh_mid["checklist"]], expected_domains)
        rv_nochk = fp.run_verify(p_pdf, self.cfg, include_checklist=False)
        self.assertNotIn("checklist", rv_nochk)

        import io as _io
        from contextlib import redirect_stdout
        rep_with = os.path.join(self.tmp, "cli_with_chk.json")
        rep_without = os.path.join(self.tmp, "cli_no_chk.json")
        buf_with = _io.StringIO()
        with redirect_stdout(buf_with):
            self.assertEqual(fp.main(["verify", p_pdf, "--output", rep_with]), 0)
        self.assertIn("Preflight Checklist (8 domains):", buf_with.getvalue())
        with open(rep_with, encoding="utf-8") as fh:
            self.assertEqual(len(json.load(fh)["checklist"]), 8)

        buf_without = _io.StringIO()
        with redirect_stdout(buf_without):
            self.assertEqual(fp.main(["verify", p_pdf, "--no-checklist", "--output", rep_without]), 0)
        self.assertNotIn("Preflight Checklist", buf_without.getvalue())
        with open(rep_without, encoding="utf-8") as fh:
            self.assertNotIn("checklist", json.load(fh))

        # 3) Self-contained synthetic reference audits (off-grid strokes -> gate, AdobeSongStd-Light, TJ micro-kern + fresh PNG)
        p_off_lw = os.path.join(self.tmp, "syn_offgrid_lw.pdf")
        p_off_lw_g = os.path.join(self.tmp, "syn_offgrid_lw_gated.pdf")
        _make_cairo_text_pages(p_off_lw, [(240, 140, [(20, 40, "Off-grid stroke", 8.0, False)], [(20, 80, 200, 80, 0.90), (20, 100, 200, 100, 1.35)])])
        r_lw = fp.run_verify(p_off_lw, self.cfg)
        self.assertEqual(r_lw["status"], "FAIL")
        self.assertTrue(
            r_lw["errors"] and all(("fixed line-width tiers" in e or "maximum cap" in e) for e in r_lw["errors"]),
            f"Unexpected non-stroke errors: {r_lw['errors']}",
        )
        self.assertEqual(r_lw["summary"]["tj_micro_kern_count"], 0)
        self.assertEqual(r_lw["summary"]["td_char_stepping_count"], 0)
        rg_lw = fp.run_gate(p_off_lw, p_off_lw_g, self.cfg)
        self.assertEqual(rg_lw["gate_decision"], "COMMITTED")
        self.assertEqual(fp.run_verify(p_off_lw_g, self.cfg)["status"], "PASS")

        p_cjk_syn = os.path.join(self.tmp, "syn_adobesong.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 120))
            f_song = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"),
                "/Subtype": pikepdf.Name("/Type0"),
                "/BaseFont": pikepdf.Name("/AdobeSongStd-Light"),
                "/Encoding": pikepdf.Name("/UniGB-UTF16-H"),
            })
            pg.obj["/Resources"] = pikepdf.Dictionary({"/Font": pikepdf.Dictionary({"/FSong": f_song})})
            pg.obj["/Contents"] = pdf.make_stream(b"BT /FSong 8 Tf 20 60 Td <0041> Tj ET")
            pdf.save(p_cjk_syn)
        r_song = fp.run_verify(p_cjk_syn, self.cfg)
        self.assertEqual(r_song["status"], "FAIL")
        self.assertEqual(r_song["summary"]["clip_release"]["outer_clip_release_max_diff"], 0)
        self.assertTrue(any("AdobeSongStd-Light" in e for e in r_song["errors"]))

        p_tj_png_pdf = os.path.join(self.tmp, "syn_tj_paired.pdf")
        p_tj_png = os.path.join(self.tmp, "syn_tj_paired.png")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 120))
            pg.obj["/Resources"] = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({
                    "/F1": pikepdf.Dictionary({
                        "/Type": pikepdf.Name("/Font"),
                        "/Subtype": pikepdf.Name("/TrueType"),
                        "/BaseFont": pikepdf.Name("/ArialMT"),
                        "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                    })
                })
            })
            pg.obj["/Contents"] = pdf.make_stream(b"0 0 0 rg BT /F1 8 Tf 20 60 Td [(A) 0.4 (B) -0.3 (C) 0.2 (D)] TJ ET")
            pdf.save(p_tj_png_pdf)
        d_tj = pymupdf.open(p_tj_png_pdf)
        d_tj[0].get_pixmap(dpi=300, alpha=False).save(p_tj_png)
        d_tj.close()
        r_tj_p = fp.run_verify(p_tj_png_pdf, self.cfg, png_path=p_tj_png)
        self.assertEqual(r_tj_p["status"], "FAIL")
        self.assertGreater(r_tj_p["summary"]["tj_micro_kern_count"], 0)
        self.assertEqual(r_tj_p["summary"]["clip_release"]["outer_clip_release_max_diff"], 0)
        self.assertFalse(any("Type0 /W width mismatch" in e for e in r_tj_p["errors"]))
        self.assertFalse(any("Paired PNG drift" in w for w in r_tj_p["warnings"]))

    # 15. v1.1.1 tests: P1-2 outer clip AA limits / Form cloning / b_out AST parity, P1-3 ARGB32 & style_legend, P1-1 cross-BT, P2-1 multipage
    def test_v111_outer_clip_aa_thresholds_form_cloning_and_ast_parity(self) -> None:
        from unittest.mock import patch

        # A) <= 64 edge pass vs > 64 edge error on real 100% outer clip + 2 J 1 j diagonal stroke
        p_diag = os.path.join(self.tmp, "diag_100pct.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            pg.Contents = pdf.make_stream(
                b"q 0 0 200 200 re W n 0.8 0.2 0.2 RG 1.0 w 2 J 1 j 17.49 160.51 m 22.55 165.97 l S Q"
            )
            pdf.save(p_diag)
        rv_diag_ok = fp.run_verify(p_diag, self.cfg)
        self.assertEqual(rv_diag_ok["status"], "PASS")
        self.assertEqual(rv_diag_ok["summary"]["clip_release"]["outer_clip_release_max_diff"], 0)

        tight_cfg = fp._deep_merge(self.cfg, {"clip_release": {"outer_clip_edge_aa_max_delta": 15}})
        rv_diag_tight = fp.run_verify(p_diag, tight_cfg)
        self.assertEqual(rv_diag_tight["status"], "FAIL")
        self.assertGreater(rv_diag_tight["summary"]["clip_release"]["outer_clip_release_max_diff"], 15)

        # B) Inside clip_inter: non-edge <= 8 passes vs > 8 fails; 1px edge <= 64 passes vs > 64 fails
        p_box = os.path.join(self.tmp, "clip_inter_box.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            pg.Contents = pdf.make_stream(b"q 0 0 200 200 re W n 0 0 0 rg 60 60 80 80 re f Q")
            pdf.save(p_box)

        real_open = pymupdf.open

        class _PerturbedPixmap:
            def __init__(self, arr: np.ndarray) -> None:
                self.width = arr.shape[1]
                self.height = arr.shape[0]
                self.samples = arr.tobytes()

        class _PerturbedPage:
            def __init__(self, pg_obj: Any, kind: str, delta: int) -> None:
                self._pg = pg_obj
                self._kind = kind
                self._delta = delta

            def get_pixmap(self, *args: Any, **kwargs: Any) -> Any:
                pm = self._pg.get_pixmap(*args, **kwargs)
                arr = np.frombuffer(pm.samples, dtype=np.uint8).reshape(pm.height, pm.width, 3).copy()
                ink = np.min(arr, axis=2) < 252
                edge = fp._dilate8(ink)
                yy, xx = np.ogrid[: arr.shape[0], : arr.shape[1]]
                # Strictly inside clip_inter (with margin=50pt at ~2.08x, [0,200]pt maps to ~[104,521]px)
                roi_mask = (yy >= 120) & (yy <= arr.shape[0] - 120) & (xx >= 120) & (xx <= arr.shape[1] - 120)
                if self._kind == "non_edge":
                    ys, xs = np.where((~edge) & roi_mask)
                else:
                    ys, xs = np.where(edge & (~ink) & roi_mask)
                py, px = int(ys[0]), int(xs[0])
                arr[py, px] = np.clip(arr[py, px].astype(np.int16) - self._delta, 0, 255).astype(np.uint8)
                return _PerturbedPixmap(arr)

            def __getattr__(self, name: str) -> Any:
                return getattr(self._pg, name)

        class _PerturbedDoc:
            def __init__(self, doc_obj: Any, kind: str, delta: int) -> None:
                self._doc = doc_obj
                self._kind = kind
                self._delta = delta

            def __getitem__(self, idx: int) -> Any:
                return _PerturbedPage(self._doc[idx], self._kind, self._delta)

            def __getattr__(self, name: str) -> Any:
                return getattr(self._doc, name)

        for kind, delta, expect_status in (
            ("non_edge", 8, "PASS"),
            ("non_edge", 12, "FAIL"),
            ("edge", 64, "PASS"),
            ("edge", 70, "FAIL"),
        ):
            mem_calls = [0]

            def fake_open(*args: Any, **kwargs: Any) -> Any:
                doc = real_open(*args, **kwargs)
                if args and args[0] == "pdf":
                    mem_calls[0] += 1
                    if mem_calls[0] == 2:
                        return _PerturbedDoc(doc, kind, delta)
                return doc

            with patch.object(fp.pymupdf, "open", side_effect=fake_open):
                rv_p = fp.run_verify(p_box, self.cfg)
            self.assertEqual(rv_p["status"], expect_status, f"kind={kind} delta={delta} got {rv_p}")
            if expect_status == "FAIL":
                self.assertEqual(rv_p["summary"]["clip_release"]["outer_clip_release_max_diff"], delta)
            else:
                self.assertEqual(rv_p["summary"]["clip_release"]["outer_clip_release_max_diff"], 0)

        # C) Non-fzFrm repeated-key same-owner Form cloning: <85% stays preserved while >=85% is caught!
        p_rep_fail = os.path.join(self.tmp, "rep_shared_fail.pdf")
        p_rep_ok = os.path.join(self.tmp, "rep_shared_ok.pdf")
        for out_p, second_scale, second_tx in ((p_rep_fail, 1.9, 0.0), (p_rep_ok, 0.4, 110.0)):
            with pikepdf.new() as pdf:
                pg = pdf.add_blank_page(page_size=(200, 200))
                shared = pdf.make_stream(b"q 0 0 100 100 re W n 0.2 0.4 0.8 rg 10 10 80 80 re f 1 0 0 rg 101 20 8 40 re f Q")
                shared["/Type"] = pikepdf.Name("/XObject")
                shared["/Subtype"] = pikepdf.Name("/Form")
                shared["/FormType"] = 1
                shared["/BBox"] = pikepdf.Array([0, 0, 100, 100])
                pg.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/SharedPanel": shared})})
                pg.Contents = pdf.make_stream(
                    f"q 0.4 0 0 0.4 10 10 cm /SharedPanel Do Q q {second_scale} 0 0 {second_scale} {second_tx} 0 cm /SharedPanel Do Q".encode("ascii")
                )
                pdf.save(out_p)
        rv_rf = fp.run_verify(p_rep_fail, self.cfg)
        self.assertEqual(rv_rf["status"], "FAIL")
        self.assertGreater(rv_rf["summary"]["clip_release"]["outer_clip_release_max_diff"], 50)
        rv_ro = fp.run_verify(p_rep_ok, self.cfg)
        self.assertEqual(rv_ro["status"], "PASS")
        self.assertEqual(rv_ro["summary"]["clip_release"]["outer_clip_release_max_diff"], 0)
        self.assertGreater(rv_ro["summary"]["clip_release"]["inside_mediabox_changed_px"], 0)

        # D) Form-/BBox-only >=85% outer clip (zero W/W* operators) caught in outer mode
        p_fb85 = os.path.join(self.tmp, "form_bbox_90pct.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 200))
            fm = pdf.make_stream(b"0.2 0.2 0.2 rg 20 20 80 80 re f 1 0 0 rg 192 50 6 80 re f")
            fm["/Type"] = pikepdf.Name("/XObject")
            fm["/Subtype"] = pikepdf.Name("/Form")
            fm["/FormType"] = 1
            fm["/BBox"] = pikepdf.Array([0, 0, 190, 190])
            pg.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/MainPanel": fm})})
            pg.Contents = pdf.make_stream(b"/MainPanel Do")
            pdf.save(p_fb85)
        rv_fb85 = fp.run_verify(p_fb85, self.cfg)
        self.assertEqual(rv_fb85["status"], "FAIL")
        self.assertGreater(rv_fb85["summary"]["clip_release"]["outer_clip_release_max_diff"], 50)

        # E) b_out AST mismatch triggers Domain 8 blocking Error
        real_ast = fp._clip_parity_counts
        for mismatch_key in ("total_paint_ops", "text_show_ops"):
            ast_calls = [0]

            def fake_ast(owner, depth=0):
                res = real_ast(owner, depth)
                ast_calls[0] += 1
                # The initial AST is now reused. First independent parity probe is outer release.
                if ast_calls[0] == 1:
                    res = dict(res)
                    res[mismatch_key] = int(res[mismatch_key]) + 1
                return res

            with patch.object(fp, "_clip_parity_counts", side_effect=fake_ast):
                rv_ast = fp.run_verify(p_box, self.cfg)
            self.assertEqual(rv_ast["status"], "FAIL")
            self.assertEqual(rv_ast["checklist"][7]["status"], "FAIL")
            self.assertTrue(any("Outer clip-release AST" in e for e in rv_ast["errors"]))

    def test_v111_pub_style_pure_numpy_argb32_and_style_legend(self) -> None:
        from matplotlib import cbook

        # 1) Pure-NumPy ARGB32 byte/visual parity with partial alpha (<= 1 LSB vs Matplotlib cbook) & im.size == 0 safety
        rgba = np.array(
            [
                [[255, 0, 0, 0], [200, 100, 50, 1], [123, 211, 77, 64], [250, 128, 33, 127]],
                [[10, 240, 180, 128], [99, 177, 222, 200], [0, 0, 255, 255], [255, 255, 255, 255]],
            ],
            dtype=np.uint8,
        )
        h, w = rgba.shape[:2]
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        ctx = cairo.Context(surf)
        ctx.set_operator(cairo.OPERATOR_SOURCE)
        vr = ps.HybridRendererCairo(72.0, raster_dpi=72.0)
        vr.set_context(ctx)
        gc = vr.new_gc()
        vr.draw_image(gc, 0.0, 0.0, np.zeros((0, 0, 4), dtype=np.uint8))  # empty guard
        vr.draw_image(gc, 0.0, 0.0, rgba)
        surf.flush()

        got_u32 = np.frombuffer(surf.get_data(), dtype=np.uint32).reshape(h, w)
        ref_bytes = cbook._unmultiplied_rgba8888_to_premultiplied_argb32(rgba[::-1])
        ref_u32 = np.frombuffer(np.ascontiguousarray(ref_bytes).tobytes(), dtype=np.uint32).reshape(h, w)
        for shift in (0, 8, 16, 24):
            got_ch = ((got_u32 >> shift) & 0xFF).astype(np.int16)
            ref_ch = ((ref_u32 >> shift) & 0xFF).astype(np.int16)
            self.assertLessEqual(int(np.max(np.abs(got_ch - ref_ch))), 1)

        # 2) style_legend across Legend, Axes (incl. inset_axes & ax.artists), and FigureBase/subfigs preserving custom colors
        orig_rc = matplotlib.rcParams.copy()
        try:
            ps.apply_pub_style()
            fig = plt.figure(figsize=(85.0 * ps.MM_TO_INCH, 65.0 * ps.MM_TO_INCH), layout="constrained")
            sfs = fig.subfigures(1, 2)
            ax0 = sfs[0].subplots()
            ax1 = sfs[1].subplots()
            ps.style_axes_corners(ax0)
            ps.style_axes_corners(ax1)
            l_a, = ax0.plot([0, 1], [0, 1], lw=1.0, label="Series A")
            leg_ax0 = ax0.legend(title="Main Leg")
            leg_ax0.get_texts()[0].set_color("#B40426")
            leg_ax0.get_title().set_color("#112233")

            ax_ins = ax1.inset_axes([0.45, 0.45, 0.48, 0.48])
            ax_ins.plot([0, 1], [1, 0], lw=0.5, label="Inset B")
            leg_ins = ax_ins.legend(title="Inset Leg")

            from matplotlib.legend import Legend
            art_leg = Legend(ax1, [l_a], ["Artist Item"], title="Artist Leg", loc="lower left")
            ax1.add_artist(art_leg)
            fig_leg = fig.legend([l_a], ["Fig Item"], title="Fig Leg", loc="upper right")

            # Direct Legend & Axes targets
            self.assertIs(ps.style_legend(leg_ax0), leg_ax0)
            self.assertIs(ps.style_legend(ax1), ax1)
            self.assertIs(ps.style_legend(fig), fig)

            for lg in (leg_ax0, leg_ins, art_leg, fig_leg):
                self.assertEqual(lg.get_title().get_fontsize(), 7.0)
                self.assertEqual(lg.get_title().get_fontweight(), "bold")
                self.assertEqual(lg.get_title().get_fontfamily(), ["Arial", "Helvetica"])
                for it_txt in lg.get_texts():
                    self.assertEqual(it_txt.get_fontsize(), 7.0)
                    self.assertEqual(it_txt.get_fontweight(), "normal")
                    self.assertEqual(it_txt.get_fontfamily(), ["Arial", "Helvetica"])

            # Custom colors untouched
            self.assertEqual(leg_ax0.get_texts()[0].get_color(), "#B40426")
            self.assertEqual(leg_ax0.get_title().get_color(), "#112233")

            pdf_p, png_p = ps.save_paired_panel(fig, self.tmp, "legend_strict_ok", raster_dpi=600, png_dpi=300)
            plt.close(fig)
            rv_leg = fp.run_verify(pdf_p, self.cfg, png_path=png_p, strict_fixed_style=True, single_panel=True)
            self.assertEqual(rv_leg["status"], "PASS", f"Expected strict PASS with style_legend: {rv_leg}")
        finally:
            matplotlib.rcParams.update(orig_rc)

    def test_v111_cross_bt_single_char_detection_and_exemptions(self) -> None:
        import math as _math

        def _make_bt_pdf(out_p: str, stream_str: str, include_formula_font: bool = False) -> None:
            with pikepdf.new() as pdf:
                pg = pdf.add_blank_page(page_size=(300, 300))
                fdict = {
                    "/F1": pikepdf.Dictionary({
                        "/Type": pikepdf.Name("/Font"),
                        "/Subtype": pikepdf.Name("/TrueType"),
                        "/BaseFont": pikepdf.Name("/ArialMT"),
                        "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                    })
                }
                if include_formula_font:
                    fdict["/FF"] = pikepdf.Dictionary({
                        "/Type": pikepdf.Name("/Font"),
                        "/Subtype": pikepdf.Name("/TrueType"),
                        "/BaseFont": pikepdf.Name("/TimesNewRomanPS-ItalicMT"),
                        "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                    })
                pg.Resources = pikepdf.Dictionary({"/Font": pikepdf.Dictionary(fdict)})
                pg.Contents = pdf.make_stream(stream_str.encode("ascii"))
                pdf.save(out_p)

        # 1) 0 deg (0.45 em gap) cross-BT single-glyph split -> FAIL Domain 3
        p_0 = os.path.join(self.tmp, "xbt_0deg.pdf")
        parts_0 = []
        x = 20.0
        for ch, gw in (("T", 6.11), ("e", 5.56), ("s", 5.00), ("t", 2.78)):
            parts_0.append(f"BT /F1 8 Tf {x:.2f} 200 Td ({ch}) Tj ET")
            x += gw * 0.8 + 3.6  # 3.6 pt = 0.45 em at 8 pt
        _make_bt_pdf(p_0, "\n".join(parts_0))
        rv_0 = fp.run_verify(p_0, self.cfg)
        self.assertEqual(rv_0["status"], "FAIL")
        self.assertGreaterEqual(rv_0["summary"]["cross_bt_char_run_count"], 1)
        self.assertEqual(rv_0["checklist"][2]["status"], "FAIL")
        self.assertIn("cross-BT=1", rv_0["checklist"][2]["detail"])

        # 2) 90 deg (0.45 em gap) cross-BT single-glyph split -> FAIL Domain 3
        p_90 = os.path.join(self.tmp, "xbt_90deg.pdf")
        parts_90 = []
        y = 40.0
        for ch, gw in (("A", 5.34), ("x", 4.00), ("i", 1.78), ("s", 4.00)):
            parts_90.append(f"BT /F1 8 Tf 0 1 -1 0 100 {y:.2f} Tm ({ch}) Tj ET")
            y += gw + 3.6
        _make_bt_pdf(p_90, "\n".join(parts_90))
        rv_90 = fp.run_verify(p_90, self.cfg)
        self.assertEqual(rv_90["status"], "FAIL")
        self.assertGreaterEqual(rv_90["summary"]["cross_bt_char_run_count"], 1)

        # 3) 45 deg oblique (0.40 em gap) cross-BT single-glyph split -> FAIL Domain 3
        p_45 = os.path.join(self.tmp, "xbt_45deg.pdf")
        parts_45 = []
        c, s = _math.cos(_math.pi / 4.0), _math.sin(_math.pi / 4.0)
        d = 0.0
        for ch, gw in (("T", 4.89), ("e", 4.45), ("s", 4.00), ("t", 2.22)):
            px, py = 80.0 + d * c, 80.0 + d * s
            parts_45.append(f"BT /F1 8 Tf {c:.5f} {s:.5f} {-s:.5f} {c:.5f} {px:.2f} {py:.2f} Tm ({ch}) Tj ET")
            d += gw + 3.2  # 0.40 em at 8 pt
        _make_bt_pdf(p_45, "\n".join(parts_45))
        rv_45 = fp.run_verify(p_45, self.cfg)
        self.assertEqual(rv_45["status"], "FAIL")
        self.assertGreaterEqual(rv_45["summary"]["cross_bt_char_run_count"], 1)

        # 4) > 0.55 em heatmap labels (A B C D at 1.0 em gap) & exempt formula spans (< 6 pt) -> PASS (min=0 false positives)
        p_ok = os.path.join(self.tmp, "xbt_exempt_ok.pdf")
        parts_ok = []
        hx = 30.0
        for ch in ("A", "B", "C", "D"):
            parts_ok.append(f"BT /F1 8 Tf {hx:.2f} 240 Td ({ch}) Tj ET")
            hx += 16.0  # > 1.3 em gap
        fx = 30.0
        for ch in ("x", "=", "a", "+", "b"):
            parts_ok.append(f"BT /FF 5 Tf {fx:.2f} 120 Td ({ch}) Tj ET")
            fx += 4.5  # 0.45 em-like formula script under 6 pt -> exempt!
        _make_bt_pdf(p_ok, "\n".join(parts_ok), include_formula_font=True)
        rv_ok = fp.run_verify(p_ok, self.cfg)
        self.assertEqual(rv_ok["status"], "PASS", f"Heatmap labels + formula spans should PASS: {rv_ok}")
        self.assertEqual(rv_ok["summary"]["cross_bt_char_run_count"], 0)
        self.assertEqual(rv_ok["summary"]["min_font_pt"], 8.0)

    def test_v111_multipage_formula_min_font_and_clip_release_aggregation(self) -> None:
        p_mp = os.path.join(self.tmp, "mp_v111.pdf")
        with pikepdf.new() as pdf:
            # Page 1: completely clean 8pt Arial, zero outer clip leak
            pg1 = pdf.add_blank_page(page_size=(220, 160))
            fdict = pikepdf.Dictionary({
                "/F1": pikepdf.Dictionary({
                    "/Type": pikepdf.Name("/Font"),
                    "/Subtype": pikepdf.Name("/TrueType"),
                    "/BaseFont": pikepdf.Name("/ArialMT"),
                    "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                }),
                "/FF": pikepdf.Dictionary({
                    "/Type": pikepdf.Name("/Font"),
                    "/Subtype": pikepdf.Name("/TrueType"),
                    "/BaseFont": pikepdf.Name("/TimesNewRomanPS-ItalicMT"),
                    "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                }),
            })
            pg1.Resources = pikepdf.Dictionary({"/Font": fdict})
            pg1.Contents = pdf.make_stream(b"BT /F1 8 Tf 30 80 Td (Page One Clean) Tj ET")

            # Page 2: 8pt Arial + 5.0pt exempt formula subscript + >=85% outer clip leaking outside MediaBox
            pg2 = pdf.add_blank_page(page_size=(220, 160))
            pg2.Resources = pikepdf.Dictionary({"/Font": fdict})
            pg2.Contents = pdf.make_stream(
                b"BT /F1 8 Tf 30 80 Td (Page Two) Tj ET "
                b"BT /FF 5 Tf 80 76 Td (i) Tj ET "
                b"q 0 0 205 150 re W n 1 0 0 rg 208 40 30 80 re f Q"
            )
            pdf.save(p_mp)

        rv = fp.run_verify(p_mp, self.cfg)
        self.assertEqual(rv["status"], "FAIL")
        self.assertEqual(rv["summary"]["min_font_pt"], 8.0)
        self.assertGreater(rv["summary"]["clip_release"]["outer_clip_release_max_diff"], 50)
        self.assertGreater(rv["summary"]["clip_release"]["outside_mediabox_changed_px"], 0)
        self.assertEqual(rv["checklist"][7]["status"], "FAIL")
        self.assertNotIn("outer_diff=0,", rv["checklist"][7]["detail"])

    def test_v112_type0_ascii_words_4char_td_and_fail_closed_gate(self) -> None:
        # 1) Non-formula Type0 /Identity-H encoding ASCII words (ELF3 / chr1 / log) without AIPrivateData -> FAIL Domain 3
        p_t0_bad = os.path.join(self.tmp, "type0_elf3_bad.pdf")
        p_t0_formula = os.path.join(self.tmp, "type0_formula_ok.pdf")
        p_t0_spoof = os.path.join(self.tmp, "type0_spoof_pi.pdf")
        p_t0_ai = os.path.join(self.tmp, "type0_real_ai.pdf")

        # Shared ToUnicode covering bfchar + bfrange Form A + Form B:
        # 0001 -> 'E', 0002..0007 -> 'L','F','3','c','h','r' (Form B array), 0008 -> ' ', 0009 -> Δ
        tounicode_bytes = (
            b"/CIDInit /ProcSet findresource begin\n12 dict begin begincmap\n"
            b"1 begincodespacerange <0000> <ffff> endcodespacerange\n"
            b"2 beginbfchar\n<0008> <0020>\n<0009> <0394>\nendbfchar\n"
            b"2 beginbfrange\n"
            b"<0001> <0001> <0045>\n"
            b"<0002> <0007> [<004c> <0046> <0033> <0063> <0068> <0072>]\n"
            b"endbfrange\nendcmap\n"
        )

        def _make_type0_pdf(out_p: str, basefont: str, hex_glyphs: bytes, *, creator: Optional[str] = None, pi_key: Optional[str] = None) -> None:
            with pikepdf.new() as pdf:
                pg = pdf.add_blank_page(page_size=(260, 140))
                tu = pdf.make_stream(tounicode_bytes)
                fd_dict = pikepdf.Dictionary({
                    "/Type": pikepdf.Name("/FontDescriptor"),
                    "/FontName": pikepdf.Name(f"/ABCDEF+{basefont}"),
                    "/Flags": 4,
                    "/FontBBox": pikepdf.Array([0, -200, 1000, 900]),
                    "/Ascent": 900,
                    "/Descent": -200,
                    "/CapHeight": 700,
                    "/StemV": 80,
                })
                w_vals = [500] * 10
                if os.path.exists(ARIAL_TTF):
                    with open(ARIAL_TTF, "rb") as tfh:
                        ttf_b = tfh.read()
                    fd_dict["/FontFile2"] = pdf.make_stream(ttf_b)
                    _tt = fp.TTFont(io.BytesIO(ttf_b))
                    _upem = float(_tt["head"].unitsPerEm)
                    _go = _tt.getGlyphOrder()
                    _hm = _tt["hmtx"].metrics
                    w_vals = [int(round(_hm[_go[g]][0] * 1000.0 / _upem)) for g in range(10)]
                    _tt.close()
                df = pikepdf.Dictionary({
                    "/Type": pikepdf.Name("/Font"),
                    "/Subtype": pikepdf.Name("/CIDFontType2"),
                    "/BaseFont": pikepdf.Name(f"/ABCDEF+{basefont}"),
                    "/CIDToGIDMap": pikepdf.Name("/Identity"),
                    "/FontDescriptor": fd_dict,
                    "/W": pikepdf.Array([0, pikepdf.Array(w_vals)]),
                })
                f0 = pikepdf.Dictionary({
                    "/Type": pikepdf.Name("/Font"),
                    "/Subtype": pikepdf.Name("/Type0"),
                    "/BaseFont": pikepdf.Name(f"/ABCDEF+{basefont}"),
                    "/Encoding": pikepdf.Name("/Identity-H"),
                    "/DescendantFonts": pikepdf.Array([df]),
                    "/ToUnicode": tu,
                })
                pg.Resources = pikepdf.Dictionary({"/Font": pikepdf.Dictionary({"/F1": f0})})
                pg.Contents = pdf.make_stream(b"BT /F1 8 Tf 30 70 Td " + hex_glyphs + b" Tj ET")
                if pi_key is not None:
                    pg.obj["/PieceInfo"] = pikepdf.Dictionary({
                        "/Illustrator": pikepdf.Dictionary({
                            "/Private": pikepdf.Dictionary({pi_key: 1})
                        })
                    })
                if creator is not None:
                    pdf.docinfo["/Creator"] = creator
                pdf.save(out_p)

        # v1.2 defaults `forbid_type0_ascii_words: false`; enable explicitly to verify AIPrivateData exemption behavior
        t0_ascii_prof = os.path.join(self.tmp, "forbid_type0_ascii.yaml")
        with open(t0_ascii_prof, "w", encoding="utf-8") as fh:
            fh.write("typography:\n  text_fragmentation:\n    forbid_type0_ascii_words: true\n")
        t0_ascii_cfg = fp.load_profile(t0_ascii_prof)

        _make_type0_pdf(p_t0_bad, "ArialMT", b"<00010002000300040008000500060007>")
        self.assertEqual(fp.run_verify(p_t0_bad, self.cfg)["status"], "PASS")
        rv_bad = fp.run_verify(p_t0_bad, t0_ascii_cfg)
        self.assertEqual(rv_bad["status"], "FAIL")
        self.assertGreaterEqual(rv_bad["summary"]["type0_ascii_word_runs"], 1)
        self.assertEqual(rv_bad["checklist"][2]["status"], "FAIL")
        self.assertIn("Type0-ASCII=1", rv_bad["checklist"][2]["detail"])
        self.assertTrue(any("Type0 /Identity-H" in e and "ELF3" in e for e in rv_bad["errors"]))

        # Formula font exempt
        _make_type0_pdf(p_t0_formula, "TimesNewRomanPS-ItalicMT", b"<0001000200030004>")
        rv_fml = fp.run_verify(p_t0_formula, t0_ascii_cfg)
        self.assertEqual(rv_fml["status"], "PASS", f"Formula Type0 font must stay exempt: {rv_fml}")
        self.assertEqual(rv_fml["summary"]["type0_ascii_word_runs"], 0)

        # Spoofed /PieceInfo without Creator: Adobe Illustrator -> still BLOCKED/FAIL
        _make_type0_pdf(p_t0_spoof, "ArialMT", b"<0001000200030004>", creator="Matplotlib v3.7.3", pi_key="/RoundtripVersion")
        rv_sp = fp.run_verify(p_t0_spoof, t0_ascii_cfg)
        self.assertEqual(rv_sp["status"], "FAIL")
        self.assertGreaterEqual(rv_sp["summary"]["type0_ascii_word_runs"], 1)

        # Genuine Adobe Illustrator roundtrip PDF passes direct verify, while `gate` (strips /PieceInfo) blocks it under forbid_type0_ascii_words
        _make_type0_pdf(p_t0_ai, "ArialMT", b"<0001000200030004>", creator="Adobe Illustrator 28.0 (Windows)", pi_key="/AIPDFPrivateData1")
        rv_ai = fp.run_verify(p_t0_ai, t0_ascii_cfg)
        self.assertEqual(rv_ai["status"], "PASS", f"Genuine Illustrator roundtrip should pass verify: {rv_ai}")
        p_ai_gate_out = os.path.join(self.tmp, "ai_gate_blocked.pdf")
        gate_ai = fp.run_gate(p_t0_ai, p_ai_gate_out, t0_ascii_cfg)
        self.assertEqual(gate_ai["gate_decision"], "BLOCKED")
        self.assertFalse(gate_ai["committed"])
        self.assertFalse(os.path.exists(p_ai_gate_out))

        # 2) Cairo Track B symbols (`Δμ`, `≥` mixed with ASCII) -> Gate Stage 2 consolidates cleanly & COMMITS
        p_cairo_tb = os.path.join(self.tmp, "cairo_track_b_gate.pdf")
        p_cairo_tb_out = os.path.join(self.tmp, "cairo_track_b_out.pdf")
        _make_cairo_text_pages(p_cairo_tb, [(220, 120, [(20, 60, "ELF3 \u0394\u03bc \u2265 2 value", 8.0, False)], [])])
        rv_tb_raw = fp.run_verify(p_cairo_tb, self.cfg, single_panel=True)
        self.assertEqual(rv_tb_raw["status"], "FAIL")
        self.assertGreaterEqual(rv_tb_raw["summary"]["type0_midline_switch_count"], 1)
        g_tb = fp.run_gate(p_cairo_tb, p_cairo_tb_out, self.cfg, strict_fixed_style=True, single_panel=True)
        self.assertEqual(g_tb["gate_decision"], "COMMITTED")
        self.assertTrue(g_tb["committed"])
        self.assertEqual(g_tb["summary"]["type0_midline_switch_count"], 0)
        self.assertTrue(os.path.exists(p_cairo_tb_out))

        # 3) 4-character Td stepping (E L F 3 -> 3 steps = td_min_steps=3) -> FAIL Domain 3
        p_td4 = os.path.join(self.tmp, "td_4char_elf3.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 120))
            pg.Resources = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({
                    "/F1": pikepdf.Dictionary({
                        "/Type": pikepdf.Name("/Font"),
                        "/Subtype": pikepdf.Name("/TrueType"),
                        "/BaseFont": pikepdf.Name("/ArialMT"),
                        "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                    })
                })
            })
            pg.Contents = pdf.make_stream(
                b"BT /F1 8 Tf 20 60 Td (E) Tj 6 0 Td (L) Tj 5 0 Td (F) Tj 5 0 Td (3) Tj ET"
            )
            pdf.save(p_td4)
        rv_td4 = fp.run_verify(p_td4, self.cfg)
        self.assertEqual(rv_td4["status"], "FAIL")
        self.assertGreaterEqual(rv_td4["summary"]["td_char_stepping_count"], 1)

        # 4) Silent in-place overwrite guards + CLI flag validation + non-overwrite on BLOCKED + backup on COMMITTED
        with self.assertRaises(ValueError):
            fp.run_sanitize(p_cairo_tb, p_cairo_tb, self.cfg)
        with self.assertRaises(ValueError):
            fp.run_crop_prune(p_cairo_tb, (0.0, 0.0, 50.0, 50.0), p_cairo_tb, "test inplace block", self.cfg)

        rep_tmp = os.path.join(self.tmp, "cli_gate_rep.json")
        # In-place sanitize without --gate MUST fail with exit 2
        self.assertEqual(fp.main(["sanitize", p_cairo_tb, "--in-place", "--output", rep_tmp]), 2)
        # Missing -o and --in-place MUST fail with exit 2
        self.assertEqual(fp.main(["sanitize", p_cairo_tb, "--output", rep_tmp]), 2)
        # Conflicting --in-place and distinct -o MUST fail with exit 2
        self.assertEqual(fp.main(["sanitize", p_cairo_tb, "--in-place", "-o", p_cairo_tb_out, "--gate", "--output", rep_tmp]), 2)
        # Same-path `-o` without `--in-place` MUST exit 2 with BLOCKED JSON report
        self.assertEqual(fp.main(["gate", p_cairo_tb, "-o", p_cairo_tb, "--output", rep_tmp]), 2)
        with open(rep_tmp, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["gate_decision"], "BLOCKED")

        # Fail-closed gate leaves existing destination untouched on FAIL
        p_existing = os.path.join(self.tmp, "existing_prod.pdf")
        with open(p_existing, "wb") as fh:
            fh.write(b"%PDF-1.4\n%SENTINEL")
        rc_blk = fp.main(["gate", p_t0_bad, "-o", p_existing, "--profile", t0_ascii_prof, "--output", rep_tmp])
        self.assertEqual(rc_blk, 2)
        with open(p_existing, "rb") as fh:
            self.assertEqual(fh.read(), b"%PDF-1.4\n%SENTINEL")
        with open(rep_tmp, encoding="utf-8") as fh:
            jblk = json.load(fh)
        self.assertEqual(jblk["gate_decision"], "BLOCKED")
        self.assertFalse(jblk["committed"])

        # Passing gate --in-place creates _backup/<stem>.orig.pdf once and preserves original backup across re-runs
        in_place_dir = os.path.join(self.tmp, "inplace_case")
        os.makedirs(in_place_dir, exist_ok=True)
        p_ip = os.path.join(in_place_dir, "panel_ip.pdf")
        shutil.copy2(p_cairo_tb, p_ip)
        orig_sha = fp._sha256_file(p_ip)
        rc_ip1 = fp.main(["gate", p_ip, "--in-place", "--strict-fixed-style", "--single-panel", "--output", rep_tmp])
        self.assertEqual(rc_ip1, 0)
        bak_p = os.path.join(in_place_dir, "_backup", "panel_ip.orig.pdf")
        self.assertTrue(os.path.exists(bak_p))
        self.assertEqual(fp._sha256_file(bak_p), orig_sha)
        with open(rep_tmp, encoding="utf-8") as fh:
            jok = json.load(fh)
        self.assertEqual(jok["gate_decision"], "COMMITTED")
        self.assertTrue(jok["committed"])
        self.assertEqual([f for f in os.listdir(in_place_dir) if ".tmp." in f], [])

        # Second in-place run preserves the initial .orig.pdf backup intact; `--no-checklist` omits checklist; `--no-backup` respected
        rc_ip2 = fp.main(["sanitize", p_ip, "--gate", "--in-place", "--no-checklist", "--strict-fixed-style", "--single-panel", "--output", rep_tmp])
        self.assertEqual(rc_ip2, 0)
        self.assertEqual(fp._sha256_file(bak_p), orig_sha)
        with open(rep_tmp, encoding="utf-8") as fh:
            j_nc = json.load(fh)
        self.assertNotIn("checklist", j_nc)

        no_bak_dir = os.path.join(self.tmp, "nobak_case")
        os.makedirs(no_bak_dir, exist_ok=True)
        p_nb = os.path.join(no_bak_dir, "panel_nb.pdf")
        shutil.copy2(p_cairo_tb, p_nb)
        self.assertEqual(fp.main(["gate", p_nb, "--in-place", "--no-backup", "--strict-fixed-style", "--single-panel", "--output", rep_tmp]), 0)
        self.assertFalse(os.path.exists(os.path.join(no_bak_dir, "_backup")))

        # Running `gate --in-place` on a file already inside `_backup/` must NOT create nested `_backup/_backup/`
        bak_only_dir = os.path.join(self.tmp, "nested_bak_guard", "_backup")
        os.makedirs(bak_only_dir, exist_ok=True)
        p_in_bak = os.path.join(bak_only_dir, "panel_in_bak.orig.pdf")
        shutil.copy2(p_cairo_tb, p_in_bak)
        self.assertEqual(fp.main(["gate", p_in_bak, "--in-place", "--strict-fixed-style", "--single-panel", "--output", rep_tmp]), 0)
        self.assertFalse(os.path.exists(os.path.join(bak_only_dir, "_backup")))

        # Write-locked target on `gate` leaves zero `.tmp.` files and exits 1 cleanly
        from unittest.mock import patch as _patch
        with _patch("os.replace", side_effect=PermissionError("Simulated AI lock")):
            rc_locked = fp.main(["gate", p_cairo_tb, "-o", p_existing, "--no-backup", "--output", rep_tmp])
            self.assertEqual(rc_locked, 1)
        self.assertEqual([f for f in os.listdir(self.tmp) if ".tmp." in f], [])

    # 15. v1.2 Tests: anisotropic pure-vector baking (with W/W* clips & rotation), text-scope skip, 4-tier quantization & >2.50pt exemption
    def test_v12_anisotropic_baking_clips_vs_text_skip_and_strokes(self) -> None:
        p_mix = os.path.join(self.tmp, "aniso_mix.pdf")
        p_mix_out = os.path.join(self.tmp, "aniso_mix_out.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(320, 220))
            # Pure-vector Form with internal W clip + re + dashed line under anisotropic CTM
            pv_fm = pdf.make_stream(
                b"q 0 0 100 100 re W n 0 G 0.567 w [2 3] 0 d 10 10 80 40 re S "
                b"10 80 m 90 80 l S 0.40 w 10 90 m 90 90 l S Q"
            )
            pv_fm["/Type"] = pikepdf.Name("/XObject")
            pv_fm["/Subtype"] = pikepdf.Name("/Form")
            pv_fm["/FormType"] = 1
            pv_fm["/BBox"] = pikepdf.Array([0, 0, 100, 100])
            # Text-bearing anisotropic Form: must NOT bake strokes and emits non-blocking Domain 5 warning
            txt_fm = pdf.make_stream(
                b"0 G 0.60 w 10 10 m 80 10 l S BT /F1 8 Tf 10 30 Td (OK) Tj ET"
            )
            txt_fm["/Type"] = pikepdf.Name("/XObject")
            txt_fm["/Subtype"] = pikepdf.Name("/Form")
            txt_fm["/FormType"] = 1
            txt_fm["/BBox"] = pikepdf.Array([0, 0, 100, 50])
            txt_fm["/Resources"] = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({
                    "/F1": pikepdf.Dictionary({
                        "/Type": pikepdf.Name("/Font"),
                        "/Subtype": pikepdf.Name("/TrueType"),
                        "/BaseFont": pikepdf.Name("/ArialMT"),
                        "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                    })
                })
            })
            pg.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/PV": pv_fm, "/TX": txt_fm})})
            # Page also draws 3.20pt (>2.50pt exempt cap), 0.45pt, 0.70pt, 1.20pt, and 0.567pt mapped via --map-stroke
            pg.Contents = pdf.make_stream(
                b"q 0.5 0 0 1.4 20 20 cm /PV Do Q "
                b"q 0.5 0 0 1.2 140 20 cm /TX Do Q "
                b"0 G 0.45 w 20 180 m 120 180 l S "
                b"0.70 w 20 190 m 120 190 l S "
                b"1.20 w 20 200 m 120 200 l S "
                b"3.20 w 150 185 m 280 185 l S"
            )
            pdf.save(p_mix)

        # Standalone read-only verify blocks isotropic off-grid strokes while keeping exempt/anisotropic CTM as warnings;
        # gate Stage 2 repairs & passes
        rv_ro = fp.run_verify(p_mix, self.cfg, from_gate=False)
        self.assertEqual(rv_ro["status"], "FAIL")
        self.assertTrue(
            rv_ro["errors"] and all(("fixed line-width tiers" in e or "maximum cap" in e) for e in rv_ro["errors"]),
            f"Unexpected non-stroke errors: {rv_ro['errors']}",
        )
        self.assertTrue(any("exempt cap" in w for w in rv_ro["warnings"]))
        self.assertTrue(any("anisotropic CTM" in w for w in rv_ro["warnings"]))

        res_g = fp.run_gate(p_mix, p_mix_out, self.cfg, map_strokes=["0.567=0.75"])
        self.assertEqual(res_g["gate_decision"], "COMMITTED", f"Gate failed: {res_g['errors']}")
        self.assertEqual(res_g["sanitize"]["anisotropic_forms_baked"], 1)
        self.assertGreaterEqual(res_g["sanitize"]["strokes_quantized"], 4)
        self.assertTrue(any("exempt cap" in w for w in res_g["warnings"]))
        self.assertTrue(any("anisotropic CTM" in w for w in res_g["warnings"]))

        # Verify rotated pure-vector re -> 4-edge expansion passes Guard (a)
        p_rot = os.path.join(self.tmp, "rot_pv.pdf")
        p_rot_out = os.path.join(self.tmp, "rot_pv_out.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 220))
            rfm = pdf.make_stream(b"0 G 0.60 w 10 10 60 40 re S")
            rfm["/Type"] = pikepdf.Name("/XObject")
            rfm["/Subtype"] = pikepdf.Name("/Form")
            rfm["/FormType"] = 1
            rfm["/BBox"] = pikepdf.Array([0, 0, 100, 100])
            pg.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/RF": rfm})})
            pg.Contents = pdf.make_stream(b"q 0 0.6 -1.3 0 180 40 cm /RF Do Q")
            pdf.save(p_rot)
        res_rot = fp.run_gate(p_rot, p_rot_out, self.cfg)
        self.assertEqual(res_rot["gate_decision"], "COMMITTED")
        self.assertEqual(res_rot["sanitize"]["anisotropic_forms_baked"], 1)

        # Hairline < 0.25pt (0.20pt) fails standalone verify, quantizes to 0.25pt in gate
        p_hair = os.path.join(self.tmp, "hair_q.pdf")
        p_hair_out = os.path.join(self.tmp, "hair_q_out.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(160, 100))
            pg.Contents = pdf.make_stream(b"0 G 0.20 w 20 50 m 120 50 l S")
            pdf.save(p_hair)
        self.assertEqual(fp.run_verify(p_hair, self.cfg, from_gate=False)["status"], "FAIL")
        g_hair = fp.run_gate(p_hair, p_hair_out, self.cfg)
        self.assertEqual(g_hair["gate_decision"], "COMMITTED")
        self.assertAlmostEqual(g_hair["summary"]["min_stroked_width_pt"], 0.25, places=3)

    # 16. v1.2 Tests: ICC CMYK + /Indexed + /SMask conversion, Caveat 1 <=20 glyphs warning, and Mn extraction (incl. 90-deg)
    @unittest.skipUnless(os.path.exists(ARIAL_TTF), "Windows Arial required")
    def test_v12_cmyk_indexed_smask_cidtogid_caveat_and_rotated_mn(self) -> None:
        from PIL import Image, ImageCms
        # Build sRGB->CMYK ICC or simple CMYK bytes for 4-ch ICCBased & Indexed CMYK + SMask image
        p_cmyk = os.path.join(self.tmp, "cmyk_img_vec.pdf")
        p_cmyk_out = os.path.join(self.tmp, "cmyk_img_vec_out.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(240, 180))
            # Indexed CMYK 2x2 image with SMask
            lut_bytes = bytes([0, 255, 255, 0, 255, 0, 200, 0])  # red & cyan-green in CMYK
            lut_st = pdf.make_stream(lut_bytes)
            smask = pdf.make_stream(bytes([255, 128, 128, 255]))
            smask["/Type"] = pikepdf.Name("/XObject")
            smask["/Subtype"] = pikepdf.Name("/Image")
            smask["/Width"] = 2
            smask["/Height"] = 2
            smask["/BitsPerComponent"] = 8
            smask["/ColorSpace"] = pikepdf.Name("/DeviceGray")
            im_idx = pdf.make_stream(bytes([0, 1, 1, 0]))
            im_idx["/Type"] = pikepdf.Name("/XObject")
            im_idx["/Subtype"] = pikepdf.Name("/Image")
            im_idx["/Width"] = 2
            im_idx["/Height"] = 2
            im_idx["/BitsPerComponent"] = 8
            im_idx["/ColorSpace"] = pikepdf.Array([pikepdf.Name("/Indexed"), pikepdf.Name("/DeviceCMYK"), 1, lut_st])
            im_idx["/SMask"] = smask
            # Raw DeviceCMYK 2x2 image
            im_raw = pdf.make_stream(bytes([200, 50, 0, 0] * 4))
            im_raw["/Type"] = pikepdf.Name("/XObject")
            im_raw["/Subtype"] = pikepdf.Name("/Image")
            im_raw["/Width"] = 2
            im_raw["/Height"] = 2
            im_raw["/BitsPerComponent"] = 8
            im_raw["/ColorSpace"] = pikepdf.Name("/DeviceCMYK")
            # 4-channel /ICCBased CMYK image (portable LittleCMS fallback if dummy header, or real ICC)
            icc_st = pdf.make_stream(b"DUMMY_ICC_HEADER_FALLBACK")
            icc_st["/N"] = 4
            icc_st["/Alternate"] = pikepdf.Name("/DeviceCMYK")
            im_icc = pdf.make_stream(bytes([100, 180, 20, 0] * 4))
            im_icc["/Type"] = pikepdf.Name("/XObject")
            im_icc["/Subtype"] = pikepdf.Name("/Image")
            im_icc["/Width"] = 2
            im_icc["/Height"] = 2
            im_icc["/BitsPerComponent"] = 8
            im_icc["/ColorSpace"] = pikepdf.Array([pikepdf.Name("/ICCBased"), icc_st])
            pg.Resources = pikepdf.Dictionary({
                "/XObject": pikepdf.Dictionary({"/ImIdx": im_idx, "/ImRaw": im_raw, "/ImIcc": im_icc})
            })
            pg.Contents = pdf.make_stream(
                b"0.8 0.2 0.1 0 k 10 10 40 30 re f "
                b"0.1 0.7 0.2 0 K 0.5 w 60 20 m 120 20 l S "
                b"q 0.4 0 0 0.4 20 80 cm /ImIdx Do Q "
                b"q 0.4 0 0 0.4 110 80 cm /ImRaw Do Q "
                b"q 0.4 0 0 0.4 185 80 cm /ImIcc Do Q"
            )
            pdf.save(p_cmyk)
        g_cm = fp.run_gate(p_cmyk, p_cmyk_out, self.cfg)
        self.assertEqual(g_cm["gate_decision"], "COMMITTED", f"CMYK conversion failed: {g_cm}")
        self.assertGreaterEqual(g_cm["sanitize"]["cmyk_chromatic_vectors_converted"], 2)
        self.assertEqual(g_cm["sanitize"]["cmyk_images_converted"], 3)
        self.assertEqual(g_cm["summary"]["color_ops"]["CMYK"], 0)
        with pikepdf.open(p_cmyk_out) as pout:
            im1 = pout.pages[0]["/Resources"]["/XObject"]["/ImIdx"]
            self.assertEqual(str(im1["/ColorSpace"][1]), "/DeviceRGB")
            self.assertIn("/SMask", im1)

        # Rotated 90-deg + horizontal Cairo Track B with combining Mn U+0302 -> single Type0 + centered Mn overlays
        p_mn = os.path.join(self.tmp, "rot_mn.pdf")
        p_mn_out = os.path.join(self.tmp, "rot_mn_out.pdf")
        with open(p_mn, "wb") as fh:
            surf = cairo.PDFSurface(fh, 240, 180)
            ctx = cairo.Context(surf)
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            ctx.set_font_size(8.0)
            ctx.set_source_rgb(0.0, 0.0, 0.0)
            ctx.move_to(30.0, 40.0)
            ctx.show_text("Group |\u0394\u03bc\u0302| \u2265 2")
            ctx.save()
            ctx.translate(20.0, 140.0)
            ctx.rotate(-math.pi / 2.0)
            ctx.move_to(0.0, 0.0)
            ctx.show_text("|\u0394\u03bc\u0302| log2")
            ctx.restore()
            surf.finish()
        # Standalone verify fails on embedded Mn & mid-line switch; gate repairs cleanly & commits
        self.assertEqual(fp.run_verify(p_mn, self.cfg)["status"], "FAIL")
        g_mn = fp.run_gate(p_mn, p_mn_out, self.cfg)
        self.assertEqual(g_mn["gate_decision"], "COMMITTED", f"Rotated Mn gate failed: {g_mn}")
        self.assertEqual(g_mn["sanitize"]["mn_marks_isolated"], 2)
        self.assertGreaterEqual(g_mn["sanitize"]["midline_type0_lines_consolidated"], 2)
        self.assertEqual(g_mn["summary"]["mn_in_multichar_runs"], 0)
        self.assertEqual(g_mn["summary"]["type0_midline_switch_count"], 0)

        # Caveat 1: Type0 without CIDToGIDMap, 0 mismatches, <= 20 glyphs -> Warning only (PASS); > 20 glyphs -> Error (FAIL)
        from fontTools.subset import Options as _Opt, Subsetter as _Sub
        from fontTools.ttLib import TTFont as _TT
        def _make_cid_missing_pdf(out_p: str, n_glyphs: int) -> None:
            chars = [chr(0x41 + i) for i in range(n_glyphs)] if n_glyphs <= 26 else (
                [chr(0x41 + i) for i in range(26)] + [chr(0x61 + i) for i in range(n_glyphs - 26)]
            )
            tt = _TT(ARIAL_TTF)
            sub = _Sub(_Opt(notdef_outline=True))
            sub.populate(unicodes=[ord(c) for c in chars])
            sub.subset(tt)
            buf = io.BytesIO()
            tt.save(buf)
            upem = float(tt["head"].unitsPerEm)
            hmtx = tt["hmtx"].metrics
            go = tt.getGlyphOrder()
            # Map CID = GID so 0 mismatches
            w_arr = [round(hmtx[gn][0] * 1000.0 / upem, 3) for gn in go]
            tu_lines = [
                "/CIDInit /ProcSet findresource begin 12 dict begin begincmap",
                "/CMapType 2 def 1 begincodespacerange <0000> <FFFF> endcodespacerange",
                f"{len(chars)} beginbfchar",
            ]
            cmap = tt.getBestCmap()
            g2cid = {go.index(cmap[ord(c)]): ord(c) for c in chars}
            show_hex = b"<" + b"".join(gid.to_bytes(2, "big") for gid in sorted(g2cid)) + b">"
            for gid, cp in sorted(g2cid.items()):
                tu_lines.append(f"<{gid:04X}> <{cp:04X}>")
            tu_lines.extend(["endbfchar", "endcmap", "end", "end"])
            with pikepdf.new() as pdf:
                pg = pdf.add_blank_page(page_size=(220, 120))
                ff2 = pdf.make_stream(buf.getvalue())
                fd = pikepdf.Dictionary({"/Type": pikepdf.Name("/FontDescriptor"), "/FontName": pikepdf.Name("/ABCDEF+ArialMT"), "/FontFile2": ff2})
                df = pikepdf.Dictionary({
                    "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/CIDFontType2"),
                    "/BaseFont": pikepdf.Name("/ABCDEF+ArialMT"), "/FontDescriptor": fd,
                    "/W": pikepdf.Array([0, pikepdf.Array(w_arr)]),
                })
                f0 = pikepdf.Dictionary({
                    "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/Type0"),
                    "/BaseFont": pikepdf.Name("/ABCDEF+ArialMT"), "/Encoding": pikepdf.Name("/Identity-H"),
                    "/DescendantFonts": pikepdf.Array([df]), "/ToUnicode": pdf.make_stream("\n".join(tu_lines).encode("ascii")),
                })
                pg.Resources = pikepdf.Dictionary({"/Font": pikepdf.Dictionary({"/F1": f0})})
                pg.Contents = pdf.make_stream(b"BT /F1 8 Tf 20 60 Td " + show_hex + b" Tj ET")
                pdf.save(out_p)

        p_sm = os.path.join(self.tmp, "cid_small.pdf")
        p_lg = os.path.join(self.tmp, "cid_large.pdf")
        _make_cid_missing_pdf(p_sm, 8)
        _make_cid_missing_pdf(p_lg, 24)
        rv_sm = fp.run_verify(p_sm, self.cfg)
        self.assertEqual(rv_sm["status"], "PASS", f"<=20 glyph Type0 with 0 mismatches must only warn: {rv_sm}")
        self.assertTrue(any("lacks /CIDToGIDMap" in w for w in rv_sm["warnings"]))
        rv_lg = fp.run_verify(p_lg, self.cfg)
        self.assertEqual(rv_lg["status"], "FAIL")
        self.assertTrue(any("lacks /CIDToGIDMap" in e for e in rv_lg["errors"]))

    # 17. v1.2 Tests: Guard (d) catches vanished stroke while allowing Mn centering shift
    def test_v12_guard_d_catches_vanished_stroke_and_allows_mn_relocation(self) -> None:
        p_src = os.path.join(self.tmp, "guard_src.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(160, 120))
            pg.Contents = pdf.make_stream(b"0 G 1.0 w 20 60 m 120 60 l S")
            pdf.save(p_src)
        with open(p_src, "rb") as fh:
            b_pre = fh.read()
        d0 = pymupdf.open("pdf", b_pre)
        pm0 = d0[0].get_pixmap(dpi=300, alpha=False)
        arr0 = np.frombuffer(pm0.samples, dtype=np.uint8).reshape(pm0.height, pm0.width, 3).copy()
        d0.close()

        # Simulate vanished line (dropped stroke while AST kept op, e.g. white stroke or offscreen) -> Guard (d) raises
        with pikepdf.open(p_src) as p2:
            p2.pages[0].Contents = p2.make_stream(b"1 G 1.0 w 20 60 m 120 60 l S")
            bio_bad = io.BytesIO()
            p2.save(bio_bad)
        st_bad = {
            "re_to_4edge_expansions": 0, "mn_overlay_bts_added": 0, "consolidated_text_ops_delta": 0,
            "changed_stroke_records": [([("m", [20.0, 60.0]), ("l", [120.0, 60.0])], fp._MAT_ID, 1.0)],
            "strokes_quantized_post_targets": [],
            "mn_edit_boxes": [], "cmyk_region_bboxes": [], "text_edit_bboxes": [], "warnings": [],
        }
        with self.assertRaises(RuntimeError) as ctx_v:
            fp._verify_stage2_4fold_guard(b_pre, bio_bad.getvalue(), [arr0], [st_bad], self.cfg)
        self.assertIn("Guard (d) CC vanished", str(ctx_v.exception))

        # Positive Mn relocation inside mn_edit_boxes passes Guard (d) within ceil(1.2 * fs_px)
        p_mn1 = os.path.join(self.tmp, "mn_shift_pre.pdf")
        _make_cairo_text_pages(p_mn1, [(160, 100, [(30, 50, "\u03bc\u0302", 10.0, False)], [])])
        with open(p_mn1, "rb") as fh:
            b_mn0 = fh.read()
        d_m0 = pymupdf.open("pdf", b_mn0)
        pm_m0 = d_m0[0].get_pixmap(dpi=300, alpha=False)
        arr_m0 = np.frombuffer(pm_m0.samples, dtype=np.uint8).reshape(pm_m0.height, pm_m0.width, 3).copy()
        d_m0.close()
        with pikepdf.open(p_mn1) as p_m:
            st_ok = {
                "re_to_4edge_expansions": 0, "mn_overlay_bts_added": 0, "consolidated_text_ops_delta": 0,
                "changed_stroke_records": [], "strokes_quantized_post_targets": [],
                "mn_edit_boxes": [], "cmyk_region_bboxes": [], "text_edit_bboxes": [], "warnings": [],
            }
            fp._extract_mn_in_owner(p_m, p_m.pages[0].obj, True, self.cfg, (), st_ok)
            bio_m1 = io.BytesIO()
            p_m.save(bio_m1)
        g_ok = fp._verify_stage2_4fold_guard(b_mn0, bio_m1.getvalue(), [arr_m0], [st_ok], self.cfg)
        self.assertTrue(g_ok["guard_passed"])

    # 18. v1.2 Tests: --preserve-xobject, --preserve-region, --waive-min-font, `run` alias, and `compose`
    @unittest.skipUnless(os.path.exists(ARIAL_TTF), "Windows Arial required")
    def test_v12_preservation_waivers_run_alias_and_compose(self) -> None:
        # Build PDF with /KeepPanel (chromatic CMYK + <6pt + 1.6pt stroke) + /FixPanel (0.60pt stroke) + page-level region text
        p_pres = os.path.join(self.tmp, "pres_src.pdf")
        p_pres_out = os.path.join(self.tmp, "pres_out.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(300, 240))
            keep_fm = pdf.make_stream(b"0.9 0.1 0.1 0 K 1.60 w 10 10 m 80 10 l S BT /F1 4.5 Tf 10 30 Td (Tiny) Tj ET")
            keep_fm["/Type"] = pikepdf.Name("/XObject")
            keep_fm["/Subtype"] = pikepdf.Name("/Form")
            keep_fm["/FormType"] = 1
            keep_fm["/BBox"] = pikepdf.Array([0, 0, 100, 100])
            keep_fm["/Resources"] = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({
                    "/F1": pikepdf.Dictionary({
                        "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/TrueType"),
                        "/BaseFont": pikepdf.Name("/ArialMT"), "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                    })
                })
            })
            fix_fm = pdf.make_stream(b"0 G 0.60 w 10 10 m 80 10 l S")
            fix_fm["/Type"] = pikepdf.Name("/XObject")
            fix_fm["/Subtype"] = pikepdf.Name("/Form")
            fix_fm["/FormType"] = 1
            fix_fm["/BBox"] = pikepdf.Array([0, 0, 100, 100])
            pg.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/KeepPanel": keep_fm, "/FixPanel": fix_fm})})
            # KeepPanel top-left; FixPanel bottom-right; tiny preserved region top-right [180..290, 10..60 top-down]
            pg.Contents = pdf.make_stream(
                b"q 1 0 0 1 10 130 cm /KeepPanel Do Q "
                b"q 1 0 0 1 180 20 cm /FixPanel Do Q "
                b"0.7 0.2 0.2 0 K 1.35 w 190 210 m 270 210 l S"
            )
            pdf.save(p_pres)

        with pikepdf.open(p_pres) as pin:
            keep_bytes_orig = bytes(pin.pages[0]["/Resources"]["/XObject"]["/KeepPanel"].read_bytes())

        rep_run = os.path.join(self.tmp, "run_pres.json")
        rc_run = fp.main([
            "run", p_pres, "-o", p_pres_out,
            "--preserve-xobject", "KeepPanel",  # test without leading `/`
            "--preserve-region", "180", "10", "290", "60",
            "--output", rep_run,
        ])
        self.assertEqual(rc_run, 0)
        with open(rep_run, encoding="utf-8") as fh:
            j_run = json.load(fh)
        self.assertEqual(j_run["gate_decision"], "COMMITTED")
        self.assertGreaterEqual(j_run["waived"][0]["targets"].__len__(), 1)
        self.assertTrue(any("[WAIVED]" in w for w in j_run["warnings"]))
        with pikepdf.open(p_pres_out) as pout:
            self.assertEqual(bytes(pout.pages[0]["/Resources"]["/XObject"]["/KeepPanel"].read_bytes()), keep_bytes_orig)

        # `--waive-min-font` allows intentional sub-6pt text with [WAIVED] audit entry
        p_tiny = os.path.join(self.tmp, "tiny_waive.pdf")
        _make_cairo_text_pages(p_tiny, [(180, 120, [(20, 60, "Scale 4.8pt", 4.8, False)], [(20, 80, 120, 80, 0.5)])])
        self.assertEqual(fp.run_verify(p_tiny, self.cfg)["status"], "FAIL")
        rv_w = fp.run_verify(p_tiny, self.cfg, waive_min_font="Micro scalebar legend approved")
        self.assertEqual(rv_w["status"], "PASS")
        self.assertTrue(any("[WAIVED]" in w and "Micro scalebar legend approved" in w for w in rv_w["warnings"]))
        self.assertEqual(rv_w["summary"]["waived_count"], 1)

        # `compose`: two panels + Cairo labels + aspect ratio guard + clip legacy audit
        p_a = os.path.join(self.tmp, "comp_a.pdf")
        p_b = os.path.join(self.tmp, "comp_b.pdf")
        _make_cairo_text_pages(p_a, [(150, 100, [(15, 30, "Panel One", 8.0, False)], [(15, 50, 130, 50, 0.5)])])
        _make_cairo_text_pages(p_b, [(150, 100, [(15, 30, "Panel Two", 8.0, False)], [(15, 50, 130, 50, 1.0)])])
        p_comp = os.path.join(self.tmp, "plate_composed.pdf")
        rep_comp = os.path.join(self.tmp, "plate_composed.json")
        rc_cmp = fp.main([
            "compose", "-o", p_comp, "--layout-mode", "main", "--margin-pt", "20.0", "--page-size", "360", "240",
            "--panel", f"{p_a}:20,20,150,100",
            "--panel", f"{p_b}:190,20,150,100",
            "--label", "A@14,22,12,bold",
            "--label", "B@184,22,12,bold",
            "--output", rep_comp,
        ])
        self.assertEqual(rc_cmp, 0)
        with open(rep_comp, encoding="utf-8") as fh:
            jcmp = json.load(fh)
        self.assertEqual(jcmp["gate_decision"], "COMMITTED")
        self.assertEqual(jcmp["summary"]["clip_release"]["outer_clip_release_max_diff"], 0)
        self.assertEqual(len(jcmp["verify"]["checklist"]), 9)
        self.assertEqual(jcmp["verify"]["checklist"][7]["status"], "PASS")
        self.assertEqual(jcmp["verify"]["checklist"][8]["status"], "PASS")
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "plate_composed.layout.json")))

        # Non-uniform scaling >2% must fail cleanly unless `--allow-nonuniform-scale` (never allowed on `plot`)
        with self.assertRaises(ValueError):
            fp.run_compose(
                os.path.join(self.tmp, "nonuni.pdf"), self.cfg,
                layout_mode="main",
                panel_specs=[f"{p_a}:20,20,150,180"], page_size_pt=(360, 240),
            )

        # `clip=` requires `--legacy-no-source --reason` and emits `<stem>.legacy_audit.json`
        with self.assertRaises(ValueError):
            fp.run_compose(
                os.path.join(self.tmp, "clip_noleg.pdf"), self.cfg,
                layout_mode="main",
                panel_specs=[f"{p_a}:20,20,clip=0,0,100,80"], page_size_pt=(360, 240),
            )
        p_comp_clip = os.path.join(self.tmp, "plate_clipped.pdf")
        r_clip = fp.run_compose(
            p_comp_clip, self.cfg,
            layout_mode="supp", margin_pt=20.0,
            panel_specs=[f"{p_a}:20,20,clip=0,0,120,90"],
            page_size_pt=(360, 240),
            legacy_no_source=True, reason="Trim excess right whitespace from legacy source",
        )
        self.assertEqual(r_clip["gate_decision"], "COMMITTED")
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "plate_clipped.legacy_audit.json")))

        # `compose --spec` JSON layout check
        spec_json = os.path.join(self.tmp, "layout_spec.json")
        p_spec_out = os.path.join(self.tmp, "plate_spec.pdf")
        rep_spec = os.path.join(self.tmp, "plate_spec.json")
        with open(spec_json, "w", encoding="utf-8") as fh:
            json.dump({
                "layout_mode": "main",
                "margin_pt": 20.0,
                "page_size_pt": [360, 240],
                "panels": [
                    {"pdf": p_a, "x_pt": 20, "y_pt": 20, "w_pt": 150, "h_pt": 100},
                    {"pdf": p_b, "x_pt": 190, "y_pt": 20, "w_pt": 150, "h_pt": 100},
                ],
                "labels": [{"text": "A", "x_pt": 14, "y_pt": 22, "size_pt": 12.0, "bold": True}],
            }, fh)
        rc_sp = fp.main(["compose", "-o", p_spec_out, "--spec", spec_json, "--output", rep_spec])
        self.assertEqual(rc_sp, 0)
        self.assertTrue(os.path.exists(p_spec_out))

    # --- v1.2 Regression Tests (Post-Work Fix Loop Coverage) ---

    def _build_valid_cmyk_icc_bytes(self) -> bytes:
        ramp = bytes(range(256))
        clut = bytearray()
        for c in (0.0, 1.0):
            for m in (0.0, 1.0):
                for y in (0.0, 1.0):
                    for k in (0.0, 1.0):
                        r, g, b = (1.0 - c) * (1.0 - k), (1.0 - m) * (1.0 - k), (1.0 - y) * (1.0 - k)
                        x = 0.436 * r + 0.385 * g + 0.143 * b
                        yv = 0.222 * r + 0.717 * g + 0.061 * b
                        z = 0.014 * r + 0.097 * g + 0.714 * b
                        clut += bytes(min(255, max(0, int(round(v / 1.99997 * 255)))) for v in (x, yv, z))
        mat = struct.pack(">9i", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x10000)
        a2b0 = b"mft1\x00\x00\x00\x00" + bytes([4, 3, 2, 0]) + mat + (ramp * 4) + bytes(clut) + (ramp * 3)
        wtpt = b"XYZ \x00\x00\x00\x00" + struct.pack(">3i", int(0.9642 * 65536), 65536, int(0.8249 * 65536))
        desc = b"desc\x00\x00\x00\x00" + struct.pack(">I", 9) + b"TestCMYK\x00" + b"\x00" * 12
        tags = [(b"desc", desc), (b"wtpt", wtpt), (b"A2B0", a2b0)]
        off = 128 + 4 + 12 * len(tags)
        tbl, body = bytearray(struct.pack(">I", len(tags))), bytearray()
        for sig, dat in tags:
            tbl += struct.pack(">4sII", sig, off + len(body), len(dat))
            body += dat + b"\x00" * ((-len(dat)) % 4)
        hdr = bytearray(128)
        struct.pack_into(">I4sI4s4s4s", hdr, 0, 128 + len(tbl) + len(body), b"lcms", 0x02100000, b"prtr", b"CMYK", b"XYZ ")
        hdr[36:40], hdr[40:44] = b"acsp", b"MSFT"
        struct.pack_into(">3i", hdr, 68, int(0.9642 * 65536), 65536, int(0.8249 * 65536))
        return bytes(hdr) + bytes(tbl) + bytes(body)

    def test_v12_reg_png_with_preserve_verify_and_gate(self) -> None:
        p_pdf = os.path.join(self.tmp, "pres_png.pdf")
        p_out = os.path.join(self.tmp, "pres_png_out.pdf")
        p_png = os.path.join(self.tmp, "pres_png.png")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 140))
            keep_fm = pdf.make_stream(b"q 0 1 1 0 k 15 95 60 30 re f Q")
            keep_fm["/Type"] = pikepdf.Name("/XObject")
            keep_fm["/Subtype"] = pikepdf.Name("/Form")
            keep_fm["/BBox"] = pikepdf.Array([0, 0, 220, 140])
            pg.obj["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/KeepFm": keep_fm})})
            pg.obj["/Contents"] = pdf.make_stream(b"/KeepFm Do q 0.5 w 10 30 m 190 30 l S Q")
            pdf.save(p_pdf)
        doc = pymupdf.open(p_pdf)
        doc[0].get_pixmap(dpi=300, alpha=False).save(p_png)
        doc.close()

        rv = fp.run_verify(p_pdf, self.cfg, png_path=p_png, preserve_xobjects=["KeepFm"], preserve_regions_td=[[10, 5, 80, 50]])
        self.assertIsNotNone(rv["paired_png"])
        self.assertGreater(rv["paired_png"]["ssim"], 0.99)
        rg = fp.run_gate(p_pdf, p_out, self.cfg, png_path=p_png, preserve_xobjects=["KeepFm"])
        self.assertEqual(rg["gate_decision"], "COMMITTED")
        self.assertIsNotNone(rg["verify"]["paired_png"])

    def test_v12_reg_preserve_region_isolates_cmyk_fonts_ticks_strokes(self) -> None:
        self.assertTrue(os.path.isfile(ARIAL_TTF), "Arial TTF required on host")
        p_in = os.path.join(self.tmp, "reg_iso_in.pdf")
        p_out = os.path.join(self.tmp, "reg_iso_out.pdf")
        p_rep = os.path.join(self.tmp, "reg_iso.json")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(300, 240))
            t0, cp2g = fp._build_unified_type0_font(pdf, ARIAL_TTF, {ord(c) for c in "ABΔμ\u0302123 "}, "Arial", False, False)
            t0["/BaseFont"] = pikepdf.Name("/Arial#20MT")
            del t0["/DescendantFonts"][0]["/CIDToGIDMap"]

            def enc(s: str) -> bytes:
                return b"".join(cp2g[ord(ch)].to_bytes(2, "big") for ch in s)

            # Top-down [10, 10, 150, 90] => PDF y in [150, 230]
            part_fm = pdf.make_stream(
                b"0.6 0.1 0.1 0 K 0 0 0 1 k 1.35 w 20 180 m 120 180 l S 20 175 m 30 175 l B "
                b"BT /F1 8 Tf 1 0 0 1 20 195 Tm <" + enc("A Δμ\u0302").hex().encode("ascii") + b"> Tj ET "
                b"0.8 0.2 0.1 0 K 0 0 0 1 k 1.35 w 20 40 m 200 40 l S 20 35 m 30 35 l B "
                b"BT /F1 8 Tf 1 0 0 1 20 60 Tm <" + enc("B Δμ\u0302").hex().encode("ascii") + b"> Tj ET"
            )
            part_fm["/Type"] = pikepdf.Name("/XObject")
            part_fm["/Subtype"] = pikepdf.Name("/Form")
            part_fm["/BBox"] = pikepdf.Array([0, 0, 300, 240])
            part_fm["/Matrix"] = pikepdf.Array([1, 0, 0, 1, 0, 0])
            part_fm["/Resources"] = pikepdf.Dictionary({"/Font": pikepdf.Dictionary({"/F1": t0})})

            pg.obj["/Resources"] = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({"/F1": t0}),
                "/XObject": pikepdf.Dictionary({"/PartFm": part_fm}),
            })
            pg.obj["/Contents"] = pdf.make_stream(
                b"0.7 0.2 0.2 0 K 0 0 0 1 k 1.35 w "
                b"20 165 m 110 165 l S 30 160 m 40 160 l B "
                b"BT /F1 8 Tf 1 0 0 1 20 210 Tm <" + enc("A1").hex().encode("ascii") + b"> Tj ET "
                b"20 95 m 180 95 l S 40 90 m 50 90 l B "
                b"BT /F1 8 Tf 1 0 0 1 20 110 Tm <" + enc("B2").hex().encode("ascii") + b"> Tj ET "
                b"/PartFm Do"
            )
            pdf.save(p_in)

        rc = fp.main(["run", p_in, "-o", p_out, "--preserve-region", "10", "10", "150", "90", "--output", p_rep])
        self.assertEqual(rc, 0)
        with open(p_rep, encoding="utf-8") as fh:
            j_rep = json.load(fh)
        self.assertEqual(j_rep["sanitize"]["degenerate_ticks_fixed"], 2)
        self.assertEqual(j_rep["sanitize"]["mn_marks_isolated"], 1)
        with pikepdf.open(p_out) as pout:
            pg0 = pout.pages[0]
            f_orig = pg0["/Resources"]["/Font"]["/F1"]
            self.assertEqual(str(f_orig["/BaseFont"]), "/Arial#20MT")
            self.assertNotIn("/CIDToGIDMap", f_orig["/DescendantFonts"][0])
            self.assertIn("/PresFixF_1", pg0["/Resources"]["/Font"])
            self.assertEqual(str(pg0["/Resources"]["/Font"]["/PresFixF_1"]["/DescendantFonts"][0].get("/CIDToGIDMap")), "/Identity")
            pg_txt = pikepdf.unparse_content_stream(pikepdf.parse_content_stream(pg0.obj)).decode("latin1")
            fm_txt = pikepdf.unparse_content_stream(pikepdf.parse_content_stream(pg0["/Resources"]["/XObject"]["/PartFm"])).decode("latin1")
            self.assertIn("0.7 0.2 0.2 0 K", pg_txt)
            self.assertIn("0 0 0 1 k", pg_txt)
            self.assertIn("1.35 w", pg_txt)
            self.assertIn(" RG", pg_txt)
            self.assertIn("0 g", pg_txt)
            self.assertIn("1 w", pg_txt)
            self.assertIn("0.6 0.1 0.1 0 K", fm_txt)
            self.assertIn("1.35 w", fm_txt)
            # Inside Mn untouched (2 Mn originally across partial Form: 1 kept, 1 extracted -> Mn overlay count == 1)
        doc_in, doc_out = pymupdf.open(p_in), pymupdf.open(p_out)
        pm_i = doc_in[0].get_pixmap(dpi=300, alpha=False)
        pm_o = doc_out[0].get_pixmap(dpi=300, alpha=False)
        ai = np.frombuffer(pm_i.samples, dtype=np.uint8).reshape(pm_i.height, pm_i.width, 3)
        ao = np.frombuffer(pm_o.samples, dtype=np.uint8).reshape(pm_o.height, pm_o.width, 3)
        doc_in.close()
        doc_out.close()
        s = 300.0 / 72.0
        reg_diff = int(np.max(np.abs(ai[int(15 * s):int(85 * s), int(15 * s):int(145 * s)].astype(np.int16) - ao[int(15 * s):int(85 * s), int(15 * s):int(145 * s)].astype(np.int16))))
        self.assertEqual(reg_diff, 0)

    def test_v12_reg_near_tier_strokes_snap_to_exact_tiers(self) -> None:
        p_in = os.path.join(self.tmp, "near_tier_in.pdf")
        p_out = os.path.join(self.tmp, "near_tier_out.pdf")
        p_rep = os.path.join(self.tmp, "near_tier.json")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 140))
            pg.obj["/Contents"] = pdf.make_stream(
                b"0.4851 w 20 30 m 160 30 l S "
                b"0.7354 w 20 60 m 160 60 l S "
                b"0.9806 w 20 90 m 160 90 l S"
            )
            pdf.save(p_in)
        self.assertEqual(fp.main(["run", p_in, "-o", p_out, "--output", p_rep]), 0)
        with pikepdf.open(p_out) as pout:
            exec_w = []
            cur_w = 1.0
            for it in pikepdf.parse_content_stream(pout.pages[0].obj):
                if isinstance(it, pikepdf.ContentStreamInlineImage):
                    continue
                if str(it.operator) == "w":
                    cur_w = float(it.operands[0])
                elif str(it.operator) == "S":
                    exec_w.append(round(cur_w, 4))
        self.assertEqual(sorted(exec_w), [0.5, 0.75, 1.0])

    def test_v12_reg_guard_d_catches_vanished_solid_alongside_baked_dashed(self) -> None:
        p_pre = os.path.join(self.tmp, "gd_pre.pdf")
        p_post = os.path.join(self.tmp, "gd_post.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 140))
            pg.obj["/Contents"] = pdf.make_stream(
                b"q [3 2] 0 d 1 w 20 40 m 180 40 l S Q "
                b"q 0 0 0 RG 1.2 w 20 90 m 180 90 l S Q"
            )
            pdf.save(p_pre)
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 140))
            # Keep dashed stroke identical, vanish solid stroke via white 1 G
            pg.obj["/Contents"] = pdf.make_stream(
                b"q [3 2] 0 d 1 w 20 40 m 180 40 l S Q "
                b"q 1 G 1.2 w 20 90 m 180 90 l S Q"
            )
            pdf.save(p_post)
        with open(p_pre, "rb") as f1, open(p_post, "rb") as f2:
            b_pre, b_post = f1.read(), f2.read()
        doc = pymupdf.open(p_pre)
        pm = doc[0].get_pixmap(dpi=300, alpha=False)
        ref = np.frombuffer(pm.samples, dtype=np.uint8).reshape(pm.height, pm.width, 3).copy()
        doc.close()
        st_bad = {
            "re_to_4edge_expansions": 0,
            "baked_aniso_dashed_records": [([("m", [20.0, 40.0]), ("l", [180.0, 40.0])], fp._MAT_ID, 1.0, 5.0)],
            "mn_overlay_bts_added": 0,
            "consolidated_text_ops_delta": 0,
            "changed_stroke_records": [([("m", [20.0, 90.0]), ("l", [180.0, 90.0])], fp._MAT_ID, 1.2)],
            "strokes_quantized_post_targets": [],
            "mn_edit_boxes": [],
            "cmyk_region_bboxes": [],
            "text_edit_bboxes": [],
            "warnings": [],
        }
        with self.assertRaises(RuntimeError):
            fp._verify_stage2_4fold_guard(b_pre, b_post, [ref], [st_bad], self.cfg)

    def test_v12_reg_consolidate_midline_type0_edges(self) -> None:
        self.assertTrue(os.path.isfile(ARIAL_TTF), "Arial TTF required on host")
        p_in = os.path.join(self.tmp, "cons_edge.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(340, 180))
            # WinAnsi font Fw + Type0 font Ft
            fw = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/TrueType"),
                "/BaseFont": pikepdf.Name("/ArialMT"), "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                "/FirstChar": 32, "/LastChar": 122, "/Widths": pikepdf.Array([500] * 91),
            })
            ft, cp2g = fp._build_unified_type0_font(pdf, ARIAL_TTF, {ord(c) for c in "Δμ| "}, "Arial", False, False)
            # Also a Type0 font with private-use glyph U+E000 (not in Arial TTF cmap)
            fe, cp2ge = fp._build_unified_type0_font(pdf, ARIAL_TTF, {ord(c) for c in "XY "}, "Arial", False, False)
            # Inject fake mapping for CID 500 -> U+E000 in fe ToUnicode
            tu_raw = bytes(fe["/ToUnicode"].read_bytes()).replace(
                b"endbfchar", b"<01f4> <e000>\nendbfchar"
            )
            fe["/ToUnicode"] = pdf.make_stream(tu_raw)

            def t0h(s: str) -> bytes:
                return b"<" + b"".join(cp2g[ord(c)].to_bytes(2, "big") for c in s).hex().encode("ascii") + b">"

            pg.obj["/Resources"] = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({"/Fw": fw, "/Ft": ft, "/Fe": fe})
            })
            # Single BT:
            # 1) Consolidated line preceded by inline graphics op (0.1 0.2 0.7 rg)
            # 2) Separate labels > 1.5*8 = 12pt apart (Td +150 0), with custom color op on 2nd seg -> MUST NOT merge!
            # 3) Missing-glyph U+E000 switch -> MUST NOT crash, warns instead
            pg.obj["/Contents"] = pdf.make_stream(
                b"BT "
                b"0.1 0.2 0.7 rg 1 0 0 1 20 130 Tm /Fw 8 Tf (val ) Tj /Ft 8 Tf " + t0h("|Δμ|").upper() + b" Tj "
                b"1 0 0 1 20 90 Tm /Fw 8 Tf (Left) Tj 120 0 Td 0.8 0.1 0.1 rg /Ft 8 Tf " + t0h("Δ").upper() + b" Tj "
                b"1 0 0 1 20 50 Tm /Fw 8 Tf (Z ) Tj /Fe 8 Tf <01F4> Tj "
                b"ET"
            )
            pdf.save(p_in)
            st = {
                "re_to_4edge_expansions": 0, "baked_aniso_dashed_records": [], "mn_overlay_bts_added": 0,
                "consolidated_text_ops_delta": 0, "changed_stroke_records": [], "strokes_quantized_post_targets": [],
                "mn_edit_boxes": [], "cmyk_region_bboxes": [], "text_edit_bboxes": [], "warnings": [],
            }
            cnt = fp._consolidate_midline_type0_in_owner(pdf, pdf.pages[0].obj, True, self.cfg, (), st)
            self.assertEqual(cnt, 1)
            self.assertEqual(st["consolidated_text_ops_delta"], -1)
            self.assertTrue(any("lacks required codepoints" in w for w in st["warnings"]))
            bio = io.BytesIO()
            pdf.save(bio)
            d_chk = pymupdf.open("pdf", bio.getvalue())
            txt = d_chk[0].get_text()
            d_chk.close()
            self.assertIn("val", txt)
            self.assertIn("Δμ", txt)
            self.assertIn("Left", txt)
            # Confirm color op before wide-gapped 2nd seg preserved
            ops_txt = pikepdf.unparse_content_stream(pikepdf.parse_content_stream(pdf.pages[0].obj)).decode("latin1")
            self.assertIn("0.8 0.1 0.1 rg", ops_txt)
            self.assertIn("0.1 0.2 0.7 rg", ops_txt)

    def test_v12_reg_compose_subprocess_default_label_and_rotation(self) -> None:
        p_rot = os.path.join(self.tmp, "rot90.pdf")
        p_b = os.path.join(self.tmp, "plain_b.pdf")
        p_out = os.path.join(self.tmp, "comp_sub.pdf")
        p_rep = os.path.join(self.tmp, "comp_sub.json")
        _make_cairo_text_pages(p_rot, [(150, 100, [(20, 40, "Rot90", 8.0, False)], [(20, 60, 120, 60, 0.5)])])
        with pikepdf.open(p_rot) as pr:
            pr.pages[0].obj["/Rotate"] = 90
            pr.save(p_rot + ".tmp")
        os.replace(p_rot + ".tmp", p_rot)
        _make_cairo_text_pages(p_b, [(150, 100, [(20, 40, "Panel B", 8.0, False)], [(20, 60, 120, 60, 0.5)])])

        cli = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "scripts", "fig_preflight.py"))
        proc = subprocess.run(
            [
                sys.executable, cli, "compose", "-o", p_out, "--layout-mode", "supp", "--margin-pt", "20.0", "--page-size", "380", "240",
                "--panel", f"{p_rot}:20,25,100,150",
                "--panel", f"{p_b}:160,25,150,100",
                "--label", "A@14,22",
                "--label", "Δμ@154,22",
                "--output", p_rep,
            ],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        with open(p_rep, encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertEqual(rep["gate_decision"], "COMMITTED")
        with pikepdf.open(p_out) as pout:
            fdict = pout.pages[0]["/Resources"]["/Font"]
            t0_maps = [
                str(fo["/DescendantFonts"][0].get("/CIDToGIDMap", ""))
                for fo in fdict.values()
                if isinstance(fo, pikepdf.Dictionary) and str(fo.get("/Subtype")) == "/Type0"
            ]
            self.assertTrue(any(m == "/Identity" for m in t0_maps))

    def test_v12_reg_nested_preserve_xobject_excluded_in_verify(self) -> None:
        self.assertTrue(os.path.isfile(ARIAL_TTF), "Arial TTF required on host")
        for lw, expect in ((0.15, "FAIL"), (0.5, "PASS")):
            p = os.path.join(self.tmp, f"nested_{expect}.pdf")
            with pikepdf.new() as pdf:
                pg = pdf.add_blank_page(page_size=(220, 160))
                t0, cp2g = fp._build_unified_type0_font(pdf, ARIAL_TTF, {ord(c) for c in "Tiny "}, "Arial", False, False)
                hex_b = b"".join(cp2g[ord(c)].to_bytes(2, "big") for c in "Tiny").hex().encode("ascii")
                nested = pdf.make_stream(b"q 0.8 0.2 0 0 k 30 90 40 20 re f BT /Fk 3.2 Tf 1 0 0 1 32 95 Tm <" + hex_b + b"> Tj ET Q")
                nested["/Type"], nested["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
                nested["/BBox"] = pikepdf.Array([0, 0, 220, 160])
                nested["/Resources"] = pikepdf.Dictionary({"/Font": pikepdf.Dictionary({"/Fk": t0})})

                outer = pdf.make_stream(f"q 0 0 0 RG {lw} w 20 40 m 180 40 l S Q /NestedKeep Do".encode("ascii"))
                outer["/Type"], outer["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
                outer["/BBox"] = pikepdf.Array([0, 0, 220, 160])
                outer["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/NestedKeep": nested})})

                pg.obj["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/OuterFm": outer})})
                pg.obj["/Contents"] = pdf.make_stream(b"/OuterFm Do")
                pdf.save(p)
            rv = fp.run_verify(p, self.cfg, preserve_xobjects=["NestedKeep"])
            self.assertEqual(rv["status"], expect)

    def test_v12_reg_multiplaced_aniso_re_shared_iso_and_extgstate_lw(self) -> None:
        p_in = os.path.join(self.tmp, "multi_aniso.pdf")
        p_out = os.path.join(self.tmp, "multi_aniso_out.pdf")
        p_rep = os.path.join(self.tmp, "multi_aniso.json")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(320, 220))
            tile = pdf.make_stream(b"q 1 0 0 RG 1 w 0 0 20 12 re S /GS1 gs 0 20 m 25 20 l S Q")
            tile["/Type"], tile["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            tile["/BBox"] = pikepdf.Array([-5, -5, 40, 40])
            tile["/Resources"] = pikepdf.Dictionary({
                "/ExtGState": pikepdf.Dictionary({"/GS1": pikepdf.Dictionary({"/Type": pikepdf.Name("/ExtGState"), "/LW": 1.2})})
            })
            # IsoParent calls anisotropic placements of Tile at 45 deg and 90 deg
            c45, s45 = math.cos(math.pi / 4), math.sin(math.pi / 4)
            m45 = f"{0.5*c45:.5f} {0.5*s45:.5f} {-1.2*s45:.5f} {1.2*c45:.5f} 60 60".encode("ascii")
            m90 = b"0 0.5 -1.2 0 120 60"
            iso = pdf.make_stream(b"q " + m45 + b" cm /TileVec Do Q q " + m90 + b" cm /TileVec Do Q")
            iso["/Type"], iso["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            iso["/BBox"] = pikepdf.Array([0, 0, 180, 160])
            iso["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/TileVec": tile})})
            pg.obj["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/IsoParent": iso})})
            pg.obj["/Contents"] = pdf.make_stream(b"q 1 0 0 1 10 10 cm /IsoParent Do Q q 0.5 0 0 0.5 160 40 cm /IsoParent Do Q")
            pdf.save(p_in)
        self.assertEqual(fp.main(["run", p_in, "-o", p_out, "--output", p_rep]), 0)
        with open(p_rep, encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertEqual(rep["gate_decision"], "COMMITTED")
        gs = rep["sanitize"]["stage2_guard_summary"]
        self.assertTrue(gs["guard_passed"])
        self.assertEqual(gs["ast_before"]["path_build_ops"], 12)
        self.assertEqual(gs["ast_after"]["path_build_ops"], 20)
        self.assertEqual(gs["ast_after"]["paint_ops"], 8)
        self.assertGreaterEqual(rep["sanitize"]["anisotropic_forms_baked"], 2)

    def test_v12_reg_real_imagecms_cmyk_profile_and_all_smasks(self) -> None:
        icc_bytes = self._build_valid_cmyk_icc_bytes()
        fp._ICCMS_XFORM_CACHE.clear()
        p_in = os.path.join(self.tmp, "img_icc_smask.pdf")
        p_out = os.path.join(self.tmp, "img_icc_smask_out.pdf")
        p_rep = os.path.join(self.tmp, "img_icc_smask.json")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(260, 160))

            def mk_smask(val: int) -> pikepdf.Stream:
                sm = pdf.make_stream(bytes([val] * (200 * 200)))
                sm["/Type"], sm["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Image")
                sm["/Width"], sm["/Height"] = 200, 200
                sm["/ColorSpace"] = pikepdf.Name("/DeviceGray")
                sm["/BitsPerComponent"] = 8
                return sm

            im_raw = pdf.make_stream(bytes([0, 255, 255, 0]) * (200 * 200))
            im_raw["/Type"], im_raw["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Image")
            im_raw["/Width"], im_raw["/Height"], im_raw["/BitsPerComponent"] = 200, 200, 8
            im_raw["/ColorSpace"] = pikepdf.Name("/DeviceCMYK")
            im_raw["/SMask"] = mk_smask(200)

            icc_st = pdf.make_stream(icc_bytes)
            icc_st["/N"] = 4
            im_icc = pdf.make_stream(bytes([255, 0, 255, 0]) * (200 * 200))
            im_icc["/Type"], im_icc["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Image")
            im_icc["/Width"], im_icc["/Height"], im_icc["/BitsPerComponent"] = 200, 200, 8
            im_icc["/ColorSpace"] = pikepdf.Array([pikepdf.Name("/ICCBased"), icc_st])
            im_icc["/SMask"] = mk_smask(160)

            lut_cmyk = bytes([0, 255, 255, 0, 255, 255, 0, 0])
            im_idx = pdf.make_stream(bytes([0, 1] * (100 * 200)))
            im_idx["/Type"], im_idx["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Image")
            im_idx["/Width"], im_idx["/Height"], im_idx["/BitsPerComponent"] = 200, 200, 8
            im_idx["/ColorSpace"] = pikepdf.Array([pikepdf.Name("/Indexed"), pikepdf.Name("/DeviceCMYK"), 1, pikepdf.String(lut_cmyk)])
            im_idx["/SMask"] = mk_smask(120)

            pg.obj["/Resources"] = pikepdf.Dictionary({
                "/XObject": pikepdf.Dictionary({"/ImRaw": im_raw, "/ImIcc": im_icc, "/ImIdx": im_idx})
            })
            pg.obj["/Contents"] = pdf.make_stream(
                b"q 40 0 0 40 20 60 cm /ImRaw Do Q "
                b"q 40 0 0 40 90 60 cm /ImIcc Do Q "
                b"q 40 0 0 40 160 60 cm /ImIdx Do Q"
            )
            pdf.save(p_in)

        self.assertEqual(fp.main(["run", p_in, "-o", p_out, "--output", p_rep]), 0)
        with open(p_rep, encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertEqual(rep["gate_decision"], "COMMITTED")
        self.assertEqual(rep["sanitize"]["cmyk_images_converted"], 3)
        self.assertTrue(bool(fp._ICCMS_XFORM_CACHE.get(icc_bytes)))
        with pikepdf.open(p_out) as pout:
            xos = pout.pages[0]["/Resources"]["/XObject"]
            for name in ("/ImRaw", "/ImIcc", "/ImIdx"):
                im = xos[name]
                self.assertIn("/SMask", im)
                self.assertEqual(str(im["/SMask"]["/ColorSpace"]), "/DeviceGray")
                is_cm, _, _ = fp._resolve_cmyk_spec(pout.pages[0].obj, im["/ColorSpace"])
                self.assertFalse(is_cm)

    def test_v12_reg_shared_form_multipage_stroke_quantization(self) -> None:
        p_in = os.path.join(self.tmp, "shared_stroke_mp.pdf")
        p_out = os.path.join(self.tmp, "shared_stroke_mp_out.pdf")
        p_rep = os.path.join(self.tmp, "shared_stroke_mp.json")
        with pikepdf.new() as pdf:
            pg1 = pdf.add_blank_page(page_size=(300, 160))
            pg2 = pdf.add_blank_page(page_size=(300, 160))
            fm = pdf.make_stream(b"0.4 0.1 0.1 RG 1.35 w 10 20 m 120 20 l S")
            fm["/Type"], fm["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            fm["/BBox"] = pikepdf.Array([0, 0, 140, 50])
            res_d = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/SharedStrokeFm": fm})})
            pg1.obj["/Resources"] = res_d
            pg2.obj["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/SharedStrokeFm": fm})})
            # Page 1: scale 0.5 (1.35*0.5=0.675->0.75) + scale 1.0 (1.35->1.0); Page 2: scale 0.5 (cache hit)
            pg1.obj["/Contents"] = pdf.make_stream(
                b"q 0.5 0 0 0.5 10 20 cm /SharedStrokeFm Do Q q 1 0 0 1 10 80 cm /SharedStrokeFm Do Q"
            )
            pg2.obj["/Contents"] = pdf.make_stream(b"q 0.5 0 0 0.5 10 40 cm /SharedStrokeFm Do Q")
            pdf.save(p_in)

        self.assertEqual(fp.main(["run", p_in, "-o", p_out, "--output", p_rep]), 0)
        with open(p_rep, encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertEqual(rep["gate_decision"], "COMMITTED")
        self.assertTrue(rep["sanitize"]["stage2_guard_summary"]["guard_passed"])
        self.assertEqual(rep["verify"]["summary"]["min_stroked_width_pt"], 0.75)
        self.assertEqual(rep["verify"]["summary"]["max_stroked_width_pt"], 1.0)
        d_chk = pymupdf.open(p_out)
        w1 = sorted({round(float(d.get("width", 0.0)), 3) for d in d_chk[0].get_drawings() if d.get("width")})
        w2 = sorted({round(float(d.get("width", 0.0)), 3) for d in d_chk[1].get_drawings() if d.get("width")})
        d_chk.close()
        self.assertEqual(w1, [0.75, 1.0])
        self.assertEqual(w2, [0.75])

    def test_v12_reg_shared_form_multipage_text_repair(self) -> None:
        p_in = os.path.join(self.tmp, "shared_txt_mp.pdf")
        p_out = os.path.join(self.tmp, "shared_txt_mp_out.pdf")
        p_rep = os.path.join(self.tmp, "shared_txt_mp.json")
        with pikepdf.new() as pdf:
            pg1 = pdf.add_blank_page(page_size=(340, 200))
            pg2 = pdf.add_blank_page(page_size=(340, 200))
            fw = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/TrueType"),
                "/BaseFont": pikepdf.Name("/ArialMT"), "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                "/FirstChar": 32, "/LastChar": 122, "/Widths": pikepdf.Array([500] * 91),
            })
            ft, cp2g = fp._build_unified_type0_font(
                pdf, ARIAL_TTF, {ord(c) for c in "ELF3 FoldΔμ\u0302=1.5 "}, "Arial", False, False
            )
            del ft["/DescendantFonts"][0]["/CIDToGIDMap"]

            def enc(s: str) -> bytes:
                return b"<" + b"".join(cp2g[ord(c)].to_bytes(2, "big") for c in s).hex().encode("ascii") + b">"

            fm = pdf.make_stream(
                b"BT /Fw 8 Tf 1 0 0 1 15 65 Tm (Fold ) Tj /Ft 8 Tf " + enc("Δμ") + b" Tj ET "
                b"BT /Ft 8 Tf 1 0 0 1 15 30 Tm " + enc("ELF3 Δμ\u0302 = 1.5") + b" Tj ET"
            )
            fm["/Type"], fm["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            fm["/BBox"] = pikepdf.Array([0, 0, 280, 90])
            fm["/Resources"] = pikepdf.Dictionary({"/Font": pikepdf.Dictionary({"/Fw": fw, "/Ft": ft})})
            pg1.obj["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/SharedTxtFm": fm})})
            pg2.obj["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/SharedTxtFm": fm})})
            pg1.obj["/Contents"] = pdf.make_stream(
                b"q 1 0 0 1 10 100 cm /SharedTxtFm Do Q q 1 0 0 1 10 5 cm /SharedTxtFm Do Q"
            )
            pg2.obj["/Contents"] = pdf.make_stream(b"q 1 0 0 1 10 55 cm /SharedTxtFm Do Q")
            pdf.save(p_in)

        self.assertEqual(fp.main(["run", p_in, "-o", p_out, "--output", p_rep]), 0)
        with open(p_rep, encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertEqual(rep["gate_decision"], "COMMITTED")
        self.assertTrue(rep["sanitize"]["stage2_guard_summary"]["guard_passed"])
        self.assertEqual(rep["verify"]["summary"]["type0_midline_switch_count"], 0)
        self.assertEqual(rep["sanitize"]["mn_marks_isolated"], 1)
        self.assertEqual(rep["sanitize"]["midline_type0_lines_consolidated"], 1)
        gs_txt = rep["sanitize"]["stage2_guard_summary"]
        self.assertEqual(gs_txt["ast_before"]["text_show_ops"], 9)
        self.assertEqual(gs_txt["ast_after"]["text_show_ops"], 9)
        d_chk = pymupdf.open(p_out)
        self.assertEqual(fp._nfc_base_and_mn(d_chk[0].get_text("text"))[1], 2)
        self.assertEqual(fp._nfc_base_and_mn(d_chk[1].get_text("text"))[1], 1)
        for pno in (0, 1):
            ptxt = d_chk[pno].get_text()
            self.assertIn("Fold", ptxt)
            self.assertIn("ELF3", ptxt)
            self.assertIn("Δμ", ptxt)
        d_chk.close()

    def test_v12_reg_preserve_region_audit_multipage_cache_and_inherited_font(self) -> None:
        p_in = os.path.join(self.tmp, "pres_audit_mp.pdf")
        p_out = os.path.join(self.tmp, "pres_audit_mp_out.pdf")
        p_rep = os.path.join(self.tmp, "pres_audit_mp.json")
        with pikepdf.new() as pdf:
            pg1 = pdf.add_blank_page(page_size=(320, 160))
            pg2 = pdf.add_blank_page(page_size=(320, 160))
            f_keep = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/TrueType"),
                "/BaseFont": pikepdf.Name("/Helvetica"), "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
            })
            f_side = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/TrueType"),
                "/BaseFont": pikepdf.Name("/Helvetica"), "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
            })
            f_tiny = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/TrueType"),
                "/BaseFont": pikepdf.Name("/Helvetica"), "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
            })
            # Top-down [10, 10, 200, 70] => PDF y in [90, 150]; bottom PDF y=30 is non-preserved
            fm_mix = pdf.make_stream(
                b"BT /F_tiny 4.2 Tf 1 0 0 1 25 120 Tm (PresTinyA) Tj ET "
                b"BT /F_keep 8 Tf 1 0 0 1 25 35 Tm (KeepAlpha) Tj ET"
            )
            fm_mix["/Type"], fm_mix["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            fm_mix["/BBox"] = pikepdf.Array([0, 0, 240, 150])

            fm_side = pdf.make_stream(
                b"BT /F_tiny 4.2 Tf 1 0 0 1 40 110 Tm (PresTinyB) Tj ET "
                b"BT /F_side 8 Tf 1 0 0 1 180 35 Tm (KeepBeta) Tj ET"
            )
            fm_side["/Type"], fm_side["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            fm_side["/BBox"] = pikepdf.Array([0, 0, 300, 150])

            for pg in (pg1, pg2):
                pg.obj["/Resources"] = pikepdf.Dictionary({
                    "/Font": pikepdf.Dictionary({"/F_keep": f_keep, "/F_side": f_side, "/F_tiny": f_tiny}),
                    "/XObject": pikepdf.Dictionary({"/SharedMixFm": fm_mix, "/SharedSideFm": fm_side}),
                })
                pg.obj["/Contents"] = pdf.make_stream(b"/SharedMixFm Do /SharedSideFm Do")
            pdf.save(p_in)

        tmp_aud, _ = fp._build_ephemeral_preserved_audit_pdf(p_in, None, [[10.0, 10.0, 200.0, 70.0]])
        try:
            da = pymupdf.open(tmp_aud)
            for pno in (0, 1):
                txt = da[pno].get_text()
                self.assertIn("KeepAlpha", txt)
                self.assertIn("KeepBeta", txt)
                self.assertNotIn("PresTinyA", txt)
                self.assertNotIn("PresTinyB", txt)
            da.close()
        finally:
            if os.path.exists(tmp_aud):
                os.remove(tmp_aud)

        self.assertEqual(
            fp.main(["run", p_in, "-o", p_out, "--preserve-region", "10", "10", "200", "70", "--output", p_rep]),
            0,
        )
        with open(p_rep, encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertEqual(rep["gate_decision"], "COMMITTED")
        self.assertGreaterEqual(rep["verify"]["summary"]["min_font_pt"], 8.0)

    def test_v12_reg_shared_iso_parent_identity_aniso_child_bake(self) -> None:
        p_in = os.path.join(self.tmp, "iso_parent_id_aniso.pdf")
        p_out = os.path.join(self.tmp, "iso_parent_id_aniso_out.pdf")
        p_rep = os.path.join(self.tmp, "iso_parent_id_aniso.json")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(320, 140))
            child = pdf.make_stream(b"q 0.5 0 0 2.0 0 0 cm 1.35 w 0 0 20 12 re S Q")
            child["/Type"], child["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            child["/BBox"] = pikepdf.Array([-10, -10, 60, 60])
            iso = pdf.make_stream(b"q /AnisoChild Do Q")
            iso["/Type"], iso["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            iso["/BBox"] = pikepdf.Array([-20, -20, 80, 80])
            iso["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/AnisoChild": child})})
            pg.obj["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/IsoParent": iso})})
            pg.obj["/Contents"] = pdf.make_stream(b"q 1 0 0 1 30 30 cm /IsoParent Do Q q 1 0 0 1 170 30 cm /IsoParent Do Q")
            pdf.save(p_in)

        self.assertEqual(fp.main(["run", p_in, "-o", p_out, "--output", p_rep]), 0)
        with open(p_rep, encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertEqual(rep["gate_decision"], "COMMITTED")
        gs = rep["sanitize"]["stage2_guard_summary"]
        self.assertTrue(gs["guard_passed"])
        self.assertGreaterEqual(rep["sanitize"]["anisotropic_forms_baked"], 2)
        self.assertEqual(rep["verify"]["summary"]["min_stroked_width_pt"], 1.0)
        self.assertEqual(rep["verify"]["summary"]["max_stroked_width_pt"], 1.0)

    def test_v12_reg_consolidate_color_gap_leading_tf_and_warning_routing(self) -> None:
        p_in = os.path.join(self.tmp, "cons_color_tl_tf.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(320, 200))
            fw = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/TrueType"),
                "/BaseFont": pikepdf.Name("/ArialMT"), "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                "/FirstChar": 32, "/LastChar": 122, "/Widths": pikepdf.Array([500] * 91),
            })
            fw2 = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/TrueType"),
                "/BaseFont": pikepdf.Name("/Helvetica"), "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                "/FirstChar": 32, "/LastChar": 122, "/Widths": pikepdf.Array([500] * 91),
            })
            ft, cp2g = fp._build_unified_type0_font(pdf, ARIAL_TTF, {ord(c) for c in "Δμ "}, "Arial", False, False)
            fe, _ = fp._build_unified_type0_font(pdf, ARIAL_TTF, {ord(c) for c in "XY "}, "Arial", False, False)
            tu_raw = bytes(fe["/ToUnicode"].read_bytes()).replace(b"endbfchar", b"<01f4> <e000>\nendbfchar")
            fe["/ToUnicode"] = pdf.make_stream(tu_raw)

            def t0h(s: str) -> bytes:
                return b"<" + b"".join(cp2g[ord(c)].to_bytes(2, "big") for c in s).hex().encode("ascii") + b">"

            pg.obj["/Resources"] = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({"/Fw": fw, "/Fw2": fw2, "/Ft": ft, "/Fe": fe})
            })
            # Single BT:
            # 1) 0 -18 TD consolidated line ending on /Fw2 8 Tf before trailing T* NextLine
            # 2) Close-spaced color switch between WinAnsi and Type0 (must NOT consolidate)
            pg.obj["/Contents"] = pdf.make_stream(
                b"BT "
                b"1 0 0 1 20 178 Tm 0 -18 TD /Fw 8 Tf (Head ) Tj /Ft 8 Tf " + t0h("Δμ") + b" Tj /Fw2 8 Tf "
                b"T* (NextLine) Tj "
                b"1 0 0 1 20 80 Tm /Fw 8 Tf (ColorA) Tj 1 0 Td 0.8 0.1 0.1 rg /Ft 8 Tf " + t0h("Δ") + b" Tj "
                b"1 0 0 1 20 40 Tm /Fw 8 Tf (Miss ) Tj /Fe 8 Tf <01F4> Tj "
                b"ET"
            )
            pdf.save(p_in)
            st = {
                "re_to_4edge_expansions": 0, "baked_aniso_dashed_records": [], "mn_overlay_bts_added": 0,
                "consolidated_text_ops_delta": 0, "changed_stroke_records": [], "strokes_quantized_post_targets": [],
                "mn_edit_boxes": [], "cmyk_region_bboxes": [], "text_edit_bboxes": [], "warnings": [],
            }
            cnt = fp._consolidate_midline_type0_in_owner(pdf, pdf.pages[0].obj, True, self.cfg, (), st)
            self.assertEqual(cnt, 1)
            ops_txt = pikepdf.unparse_content_stream(pikepdf.parse_content_stream(pdf.pages[0].obj)).decode("latin1")
            self.assertIn("18 TL", ops_txt)
            self.assertIn("/Fw2 8 Tf", ops_txt)
            self.assertIn("0.8 0.1 0.1 rg", ops_txt)
            bio = io.BytesIO()
            pdf.save(bio)
            d_chk = pymupdf.open("pdf", bio.getvalue())
            spans = [
                sp
                for b in d_chk[0].get_text("dict").get("blocks", [])
                for l in b.get("lines", [])
                for sp in l.get("spans", [])
            ]
            d_chk.close()
            next_sp = [sp for sp in spans if "NextLine" in sp.get("text", "")]
            head_sp = [sp for sp in spans if "Head" in sp.get("text", "")]
            self.assertTrue(next_sp and head_sp)
            # In top-down PyMuPDF coords, NextLine stepped 18pt below Head
            self.assertAlmostEqual(next_sp[0]["origin"][1] - head_sp[0]["origin"][1], 18.0, delta=1.5)
            self.assertIn("Helvetica", next_sp[0].get("font", ""))

        # Verify run_gate routes Stage 2 codepoint warning into checklist Domain 3 (not Domain 5)
        p_out = os.path.join(self.tmp, "cons_route_out.pdf")
        p_rep = os.path.join(self.tmp, "cons_route.json")
        rc_blk = fp.main(["run", p_in, "-o", p_out, "--output", p_rep])
        self.assertNotEqual(rc_blk, 0)
        with open(p_rep, encoding="utf-8") as fh:
            rep = json.load(fh)
        dom3 = next(r for r in rep["checklist"] if r["id"] == 3)
        dom5 = next(r for r in rep["checklist"] if r["id"] == 5)
        self.assertGreaterEqual(dom3["warning_count"], 1)
        self.assertEqual(dom5["warning_count"], 0)

    def test_v12_reg_shared_iso_parent_matrix_aniso_child_else_branch(self) -> None:
        p_in = os.path.join(self.tmp, "iso_par_matrix_aniso.pdf")
        p_out = os.path.join(self.tmp, "iso_par_matrix_aniso_out.pdf")
        p_rep = os.path.join(self.tmp, "iso_par_matrix_aniso.json")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(320, 140))
            child = pdf.make_stream(b"1.35 w 0 0 20 12 re S")
            child["/Type"], child["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            child["/BBox"] = pikepdf.Array([-10, -10, 60, 60])
            child["/Matrix"] = pikepdf.Array([0.5, 0, 0, 2.0, 0, 0])
            iso = pdf.make_stream(b"q /AnisoMatrixChild Do Q")
            iso["/Type"], iso["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            iso["/BBox"] = pikepdf.Array([-20, -20, 80, 80])
            iso["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/AnisoMatrixChild": child})})
            pg.obj["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/IsoParentM": iso})})
            pg.obj["/Contents"] = pdf.make_stream(b"q 1 0 0 1 30 30 cm /IsoParentM Do Q q 1 0 0 1 170 30 cm /IsoParentM Do Q")
            pdf.save(p_in)

        self.assertEqual(fp.main(["run", p_in, "-o", p_out, "--output", p_rep]), 0)
        with open(p_rep, encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertEqual(rep["gate_decision"], "COMMITTED")
        self.assertTrue(rep["sanitize"]["stage2_guard_summary"]["guard_passed"])
        self.assertGreaterEqual(rep["sanitize"]["anisotropic_forms_baked"], 2)
        self.assertEqual(rep["verify"]["summary"]["max_stroked_width_pt"], 1.0)

    def test_v12_reg_scaled_tm_bbox_imagemask_nondefer_crosspage_preserve_and_router(self) -> None:
        # 1) Scaled Tm text_edit_bboxes (tscale=7.0 & tscale=0.4) must not double-count Tm scale;
        #    also non-use-defer /ImageMask CMYK fill records bbox safely in Gate Guard (c)
        p_in = os.path.join(self.tmp, "tm_scale_mask.pdf")
        p_out = os.path.join(self.tmp, "tm_scale_mask_out.pdf")
        p_rep = os.path.join(self.tmp, "tm_scale_mask.json")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(340, 220))
            fw = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/TrueType"),
                "/BaseFont": pikepdf.Name("/ArialMT"), "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
                "/FirstChar": 32, "/LastChar": 122, "/Widths": pikepdf.Array([500] * 91),
            })
            fw2 = pikepdf.Dictionary(fw)
            ft, cp2g = fp._build_unified_type0_font(pdf, ARIAL_TTF, {ord(c) for c in "Δμ "}, "Arial", False, False)

            def t0h(s: str) -> bytes:
                return b"<" + b"".join(cp2g[ord(c)].to_bytes(2, "big") for c in s).hex().encode("ascii") + b">"

            im_mask = pdf.make_stream(bytes([0xFF] * (25 * 200)))
            im_mask["/Type"], im_mask["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Image")
            im_mask["/Width"], im_mask["/Height"], im_mask["/BitsPerComponent"] = 200, 200, 1
            im_mask["/ImageMask"] = True
            im_mask["/Decode"] = pikepdf.Array([1, 0])

            # Anisotropic non-pure-vector Form containing text to test Domain 5 warning routing
            fm_npv = pdf.make_stream(b"BT /Fw2 8 Tf 1 0 0 1 5 5 Tm (Note) Tj ET 0.5 w 0 0 40 20 re S")
            fm_npv["/Type"], fm_npv["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            fm_npv["/BBox"] = pikepdf.Array([0, 0, 50, 30])
            fm_npv["/Resources"] = pikepdf.Dictionary({"/Font": pikepdf.Dictionary({"/Fw2": fw2})})

            pg.obj["/Resources"] = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({"/Fw": fw, "/Ft": ft}),
                "/XObject": pikepdf.Dictionary({"/MaskIm": im_mask, "/NpvFm": fm_npv}),
            })
            pg.obj["/Contents"] = pdf.make_stream(
                b"BT /Fw 1 Tf 7 0 0 7 20 180 Tm (Fold ) Tj /Ft 1 Tf " + t0h("Δμ") + b" Tj ET "
                b"BT /Fw 20 Tf 0.4 0 0 0.4 20 140 Tm (Down ) Tj /Ft 20 Tf " + t0h("Δμ") + b" Tj ET "
                b"q 0.8 0.2 0.1 0 k 40 0 0 40 20 30 cm /MaskIm Do Q "
                b"q 1.0 0 0 2.0 160 40 cm /NpvFm Do Q"
            )
            pdf.save(p_in)

        with pikepdf.open(p_in) as p_chk:
            st_d = {
                "re_to_4edge_expansions": 0, "baked_aniso_dashed_records": [], "mn_overlay_bts_added": 0,
                "consolidated_text_ops_delta": 0, "changed_stroke_records": [], "strokes_quantized_post_targets": [],
                "mn_edit_boxes": [], "cmyk_region_bboxes": [], "text_edit_bboxes": [], "warnings": [],
            }
            cnt_d = fp._consolidate_midline_type0_in_owner(p_chk, p_chk.pages[0].obj, True, self.cfg, (), st_d)
            self.assertEqual(cnt_d, 2)
            # First consolidated line has scaled Tm (tscale=7, len=7, eff_fs=7): width must not be ~7x inflated (>120pt)
            b_up, b_dn = st_d["text_edit_bboxes"][0], st_d["text_edit_bboxes"][1]
            self.assertLess(b_up[2] - b_up[0], 90.0)
            self.assertGreater(b_dn[2] - b_dn[0], 25.0)

        self.assertEqual(fp.main(["run", p_in, "-o", p_out, "--output", p_rep]), 0)
        with open(p_rep, encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertEqual(rep["gate_decision"], "COMMITTED")
        self.assertTrue(rep["sanitize"]["stage2_guard_summary"]["guard_passed"])
        dom3 = next(r for r in rep["checklist"] if r["id"] == 3)
        dom5 = next(r for r in rep["checklist"] if r["id"] == 5)
        self.assertEqual(dom3["warning_count"], 0)
        self.assertGreaterEqual(dom5["warning_count"], 1)

        # 2) Cross-page shared preserved Form: preserved on Page 1 via --preserve-region, quantized on Page 2
        p_cp_in = os.path.join(self.tmp, "cross_pres_mp.pdf")
        p_cp_out = os.path.join(self.tmp, "cross_pres_mp_out.pdf")
        p_cp_rep = os.path.join(self.tmp, "cross_pres_mp.json")
        with pikepdf.new() as pdf:
            pg1 = pdf.add_blank_page(page_size=(260, 160))
            pg2 = pdf.add_blank_page(page_size=(260, 160))
            xf = pdf.make_stream(b"0.7 0.2 0.2 0 K 1.35 w 10 10 m 120 10 l S")
            xf["/Type"], xf["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            xf["/BBox"] = pikepdf.Array([0, 0, 140, 30])
            for pg in (pg1, pg2):
                pg.obj["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/CrossFm": xf})})
            # Top-down [10, 10, 200, 70] => PDF y in [90, 150]; Page 1 at y=110 (preserved), Page 2 at y=20 (edited)
            pg1.obj["/Contents"] = pdf.make_stream(b"q 1 0 0 1 20 110 cm /CrossFm Do Q")
            pg2.obj["/Contents"] = pdf.make_stream(b"q 1 0 0 1 20 20 cm /CrossFm Do Q")
            pdf.save(p_cp_in)

        self.assertEqual(
            fp.main(["run", p_cp_in, "-o", p_cp_out, "--preserve-region", "10", "10", "200", "70", "--output", p_cp_rep]),
            0,
        )
        with open(p_cp_rep, encoding="utf-8") as fh:
            rcp = json.load(fh)
        self.assertEqual(rcp["gate_decision"], "COMMITTED")
        with pikepdf.open(p_cp_out) as pout:
            # Page 1 Form remains untouched CMYK 1.35 w, Page 2 Form was detached and repaired to RGB 1.0 w
            p1_txt = b"".join(
                xo.read_bytes() for xo in pout.pages[0]["/Resources"]["/XObject"].values() if isinstance(xo, pikepdf.Stream)
            ).decode("latin1")
            p2_txt = b"".join(
                xo.read_bytes() for xo in pout.pages[1]["/Resources"]["/XObject"].values() if isinstance(xo, pikepdf.Stream)
            ).decode("latin1")
            self.assertIn("0.7 0.2 0.2 0 K", p1_txt)
            self.assertIn("1.35 w", p1_txt)
            self.assertNotIn("0.7 0.2 0.2 0 K", p2_txt)
            self.assertIn("1 w", p2_txt)

    def test_v121_default_verify_blocks_offgrid_and_overmax_before_gate(self) -> None:
        # 1) Isotropic off-tier (0.90pt) and over-max (1.43pt) strokes block standalone verify pre-gate,
        # while exempt >2.50pt schematic stroke (4.0pt) remains Warning-only; gate repairs & passes cleanly.
        p_in = os.path.join(self.tmp, "v121_pregate_strokes.pdf")
        p_out = os.path.join(self.tmp, "v121_postgate_strokes.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(220, 140))
            pg.Contents = pdf.make_stream(
                b"0 0 0 RG 0.90 w 20 30 m 180 30 l S "
                b"0.8 0.1 0.1 RG 1.43 w 20 60 m 180 60 l S "
                b"0.2 0.4 0.8 RG 4.0 w 20 95 m 180 95 l S"
            )
            pdf.save(p_in)

        rv_pre = fp.run_verify(p_in, self.cfg)
        self.assertEqual(rv_pre["status"], "FAIL")
        self.assertTrue(any("exceed 1.0pt maximum cap" in e for e in rv_pre["errors"]))
        self.assertTrue(any("deviate from fixed line-width tiers" in e for e in rv_pre["errors"]))
        self.assertTrue(any("exempt cap" in w for w in rv_pre["warnings"]))
        dom5_pre = next(r for r in rv_pre["checklist"] if r["id"] == 5)
        self.assertEqual(dom5_pre["status"], "FAIL")
        self.assertGreaterEqual(dom5_pre["error_count"], 2)

        rg = fp.run_gate(p_in, p_out, self.cfg)
        self.assertEqual(rg["gate_decision"], "COMMITTED", f"v1.2.1 gate failed: {rg}")
        self.assertTrue(rg["sanitize"]["stage2_guard_summary"]["guard_passed"])
        rv_post = fp.run_verify(p_out, self.cfg)
        self.assertEqual(rv_post["status"], "PASS")
        dom5_post = next(r for r in rv_post["checklist"] if r["id"] == 5)
        self.assertEqual(dom5_post["error_count"], 0)
        ast_post = fp.run_inspect(p_out, self.cfg)["pages"][0]["ast"]
        self.assertEqual(ast_post["line_widths_off_fixed_grid_count"], 0)
        self.assertEqual(ast_post["stroke_widths_over_max_count"], 0)
        self.assertEqual(ast_post["stroke_widths_under_error_count"], 0)
        self.assertEqual(ast_post["stroke_widths_exempt_over_cap_count"], 1)

    # 19. v1.3 Tests: plan-layout DP, compose Data Coordinate Immutability, axis/side-legend, Domain 9, drift & geometric fallback

    def _make_lspine_plot_pdf(
        self,
        out_path: str,
        w_pt: float,
        h_pt: float,
        *,
        ax_rect: Tuple[float, float, float, float],
        ylabel: str = "Y axis",
        xlabel: str = "X axis",
        tick_sz: float = 7.0,
        axis_sz: float = 8.0,
        closed_frame: bool = False,
        side_legend: bool = False,
        left_wide_labels: bool = False,
        legend_frame: bool = False,
        bold_only: bool = False,
    ) -> None:
        """Draw a Cairo PDF plot in top-down coordinates with real L-spine / closed frame, ticks, and optional side legend."""
        ax0, ay0, ax1, ay1 = ax_rect
        with open(out_path, "wb") as fh:
            surf = cairo.PDFSurface(fh, float(w_pt), float(h_pt))
            try:
                ctx = cairo.Context(surf)
                ctx.set_source_rgb(0.0, 0.0, 0.0)
                ctx.set_line_width(0.5)
                if closed_frame:
                    ctx.rectangle(ax0, ay0, ax1 - ax0, ay1 - ay0)
                    ctx.stroke()
                else:
                    ctx.move_to(ax0, ay0)
                    ctx.line_to(ax0, ay1)
                    ctx.stroke()
                    ctx.move_to(ax0, ay1)
                    ctx.line_to(ax1, ay1)
                    ctx.stroke()
                # Outward ticks (3pt)
                for ty in (ay0 + 10.0, 0.5 * (ay0 + ay1), ay1 - 10.0):
                    ctx.move_to(ax0, ty)
                    ctx.line_to(ax0 - 3.0, ty)
                    ctx.stroke()
                for tx in (ax0 + 15.0, 0.5 * (ax0 + ax1), ax1 - 15.0):
                    ctx.move_to(tx, ay1)
                    ctx.line_to(tx, ay1 + 3.0)
                    ctx.stroke()
                # Primary data curve inside plot (1.0 pt)
                ctx.set_source_rgb(0.12, 0.47, 0.71)
                ctx.set_line_width(1.0)
                ctx.move_to(ax0 + 6.0, ay1 - 8.0)
                ctx.line_to(0.5 * (ax0 + ax1), ay0 + 10.0)
                ctx.line_to(ax1 - 6.0, ay0 + 0.5 * (ay1 - ay0))
                ctx.stroke()

                ctx.set_source_rgb(0.0, 0.0, 0.0)
                weight = cairo.FONT_WEIGHT_BOLD if bold_only else cairo.FONT_WEIGHT_NORMAL
                ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, weight)
                ctx.set_font_size(tick_sz)
                if left_wide_labels:
                    for idx_l, lbl in enumerate(("Very long biological pathway A", "Very long biological pathway B")):
                        ctx.move_to(4.0, ay0 + 20.0 + idx_l * 24.0)
                        ctx.show_text(lbl)
                else:
                    ctx.move_to(max(4.0, ax0 - 16.0), ay1 - 8.0)
                    ctx.show_text("0")
                    ctx.move_to(max(4.0, ax0 - 16.0), ay0 + 12.0)
                    ctx.show_text("10")
                    ctx.save()
                    ctx.translate(max(10.0, ax0 - 22.0), 0.5 * (ay0 + ay1) + 12.0)
                    ctx.rotate(-math.pi / 2.0)
                    ctx.set_font_size(axis_sz)
                    ctx.move_to(0.0, 0.0)
                    ctx.show_text(ylabel)
                    ctx.restore()

                ctx.set_font_size(tick_sz)
                ctx.move_to(ax0 + 10.0, min(h_pt - 12.0, ay1 + 11.0))
                ctx.show_text("1.0")
                ctx.set_font_size(axis_sz)
                ctx.move_to(0.5 * (ax0 + ax1) - 12.0, min(h_pt - 4.0, ay1 + 21.0))
                ctx.show_text(xlabel)

                if side_legend:
                    lx0 = ax1 + 12.0
                    ly0 = ay0 + 12.0
                    if legend_frame:
                        ctx.set_line_width(0.5)
                        ctx.rectangle(lx0 - 4.0, ly0 - 10.0, max(45.0, w_pt - lx0), 46.0)
                        ctx.stroke()
                    ctx.set_line_width(1.0)
                    ctx.set_source_rgb(0.12, 0.47, 0.71)
                    ctx.move_to(lx0, ly0)
                    ctx.line_to(lx0 + 14.0, ly0)
                    ctx.stroke()
                    ctx.set_source_rgb(0.85, 0.25, 0.15)
                    ctx.move_to(lx0, ly0 + 16.0)
                    ctx.line_to(lx0 + 14.0, ly0 + 16.0)
                    ctx.stroke()
                    ctx.set_source_rgb(0.0, 0.0, 0.0)
                    ctx.set_font_size(tick_sz)
                    ctx.move_to(lx0 + 18.0, ly0 + 3.0)
                    ctx.show_text("Control group")
                    ctx.move_to(lx0 + 18.0, ly0 + 19.0)
                    ctx.show_text("Treatment group")
                ctx.show_page()
            finally:
                surf.finish()

    def test_v13_compose_requires_layout_mode_and_enforces_data_coord_immutability(self) -> None:
        p_plot = os.path.join(self.tmp, "imm_plot.pdf")
        p_diag = os.path.join(self.tmp, "imm_diag.pdf")
        self._make_lspine_plot_pdf(p_plot, 160, 120, ax_rect=(34, 12, 152, 92))
        _make_cairo_text_pages(p_diag, [(160, 120, [(20, 40, "Diagram Box", 8.0, False)], [(20, 60, 140, 60, 0.5)])])

        # 1) Missing layout_mode rejected (API & CLI)
        with self.assertRaises(ValueError):
            fp.run_compose(
                os.path.join(self.tmp, "no_mode.pdf"),
                self.cfg,
                panel_specs=[f"{p_plot}:20,20,160,120"],
                page_size_pt=(360, 240),
            )
        rc_nomode = fp.main([
            "compose", "-o", os.path.join(self.tmp, "no_mode_cli.pdf"),
            "--page-size", "360", "240",
            "--panel", f"{p_plot}:20,20,160,120",
            "--output", os.path.join(self.tmp, "no_mode_cli.json"),
        ])
        self.assertNotEqual(rc_nomode, 0)

        # 2) allow_nonuniform_scale=True rejected UNCONDITIONALLY whenever any panel has panel_type="plot"
        with self.assertRaises(ValueError):
            fp.run_compose(
                os.path.join(self.tmp, "plot_flag_even_uniform.pdf"),
                self.cfg,
                layout_mode="main",
                margin_pt=20.0,
                panel_specs=[f"{p_plot}:20,20,160,120", f"{p_diag}:190,20,150,112.5,type=diagram"],
                page_size_pt=(360, 240),
                allow_nonuniform_scale=True,
            )
        with self.assertRaises(ValueError):
            fp.run_compose(
                os.path.join(self.tmp, "plot_distort.pdf"),
                self.cfg,
                layout_mode="main",
                margin_pt=20.0,
                panel_specs=[f"{p_plot}:20,20,160,160"],
                page_size_pt=(360, 240),
                allow_nonuniform_scale=True,
            )

        # 3) diagram panel: rejected when allow_nonuniform_scale=False, permitted with explicit opt-in
        with self.assertRaises(ValueError):
            fp.run_compose(
                os.path.join(self.tmp, "diag_no_optin.pdf"),
                self.cfg,
                layout_mode="supp",
                margin_pt=20.0,
                panel_specs=[f"{p_diag}:20,20,320,120,type=diagram"],
                page_size_pt=(360, 240),
                allow_nonuniform_scale=False,
            )
        p_diag_ok = os.path.join(self.tmp, "diag_optin_ok.pdf")
        r_diag = fp.run_compose(
            p_diag_ok,
            self.cfg,
            layout_mode="supp",
            margin_pt=20.0,
            panel_specs=[f"{p_diag}:20,20,320,120,type=diagram"],
            page_size_pt=(360, 240),
            allow_nonuniform_scale=True,
        )
        self.assertEqual(r_diag["gate_decision"], "COMMITTED")
        self.assertNotIn("input", r_diag)
        self.assertNotIn("input", r_diag.get("sanitize", {}))

    def test_v13_plan_layout_dp_main_supp_and_infeasible_diagnostics(self) -> None:
        # 1) Main mode 4 conventional 85x65mm panels -> 2+2 rows, W_print filled, <= max_page_height, >=6pt, <=1.25x
        p_list = []
        w85, h65 = 85.0 * fp.MM_TO_PT, 65.0 * fp.MM_TO_PT
        for i in range(4):
            pp = os.path.join(self.tmp, f"pl_{i}.pdf")
            self._make_lspine_plot_pdf(pp, w85, h65, ax_rect=(36, 12, w85 - 8, h65 - 26), tick_sz=7.0, axis_sz=8.0)
            p_list.append(pp)

        pl_main_json = os.path.join(self.tmp, "plan_main.json")
        pl_main_copy = os.path.join(self.tmp, "plan_main_copy.json")
        rc_pl = fp.main([
            "plan-layout",
            "--layout-mode", "main",
            "--panel", f"{p_list[0]}:label=A,type=plot",
            "--panel", f"{p_list[1]}:label=B,type=plot",
            "--panel", f"{p_list[2]}:label=C,type=plot",
            "--panel", f"{p_list[3]}:label=D,type=plot",
            "--layout-out", pl_main_copy,
            "--output", pl_main_json,
        ])
        self.assertEqual(rc_pl, 0)
        self.assertTrue(os.path.exists(pl_main_copy))
        with open(pl_main_json, encoding="utf-8") as fh:
            spec_main = json.load(fh)
        self.assertTrue(spec_main["feasible"])
        self.assertEqual(len(spec_main["rows"]), 2)
        self.assertEqual([len(r["panel_indices"]) for r in spec_main["rows"]], [2, 2])
        self.assertGreaterEqual(spec_main["min_scaled_font_pt"], 6.0)
        self.assertLessEqual(spec_main["font_consistency_ratio"], 1.25)
        self.assertLessEqual(spec_main["total_height_pt"], 257.0 * fp.MM_TO_PT + 1e-4)

        # Directly usable by `compose --spec`
        p_cmp_from_plan = os.path.join(self.tmp, "from_plan_main.pdf")
        r_cmp = fp.run_compose(p_cmp_from_plan, self.cfg, spec_path=pl_main_json)
        self.assertEqual(r_cmp["gate_decision"], "COMMITTED", f"Compose from plan-layout failed: {r_cmp['errors']}")
        self.assertEqual(len(r_cmp["checklist"]), 9)
        self.assertEqual(r_cmp["checklist"][8]["status"], "PASS")

        # 2) Supp mode 3 panels (r < 2.0) -> [0, 1] + centered matched-scale odd last panel [2]
        res_supp3 = fp.run_plan_layout(self.cfg, layout_mode="supp", panel_specs=p_list[:3])
        self.assertTrue(res_supp3["feasible"])
        self.assertEqual(len(res_supp3["rows"]), 2)
        self.assertEqual(res_supp3["rows"][0]["panel_indices"], [0, 1])
        self.assertEqual(res_supp3["rows"][1]["panel_indices"], [2])
        self.assertTrue(res_supp3["rows"][1]["centered"])
        self.assertGreater(res_supp3["panels"][2]["x_pt"], res_supp3["margin_pt"] + 10.0)
        self.assertLessEqual(res_supp3["font_consistency_ratio"], 1.25)

        # 3) Supp mode N == 1 clamped fallback when r < 2.0
        res_supp1 = fp.run_plan_layout(self.cfg, layout_mode="supp", panel_specs=[p_list[0]])
        self.assertTrue(res_supp1["feasible"])
        self.assertEqual(len(res_supp1["rows"]), 1)
        self.assertTrue(res_supp1["rows"][0]["centered"])
        self.assertAlmostEqual(res_supp1["panels"][0]["scale"], 1.0, places=3)

        # 4) Main mode N == 1 conventional fails closed (`r < 2.0`)
        res_main1_bad = fp.run_plan_layout(self.cfg, layout_mode="main", panel_specs=[p_list[0]])
        self.assertFalse(res_main1_bad["feasible"])
        self.assertEqual(res_main1_bad["status"], "INFEASIBLE")
        self.assertTrue(any(b["reason"] == "solo_conventional_row" for b in res_main1_bad["bottlenecks"]))

        # 5) Enforce max_page_height_mm & fail-closed f_min*s < 6.0 / >1.25x with bottleneck diagnostics
        cfg_short = json.loads(json.dumps(self.cfg))
        cfg_short["layout"]["max_page_height_mm"] = 100.0
        res_tall = fp.run_plan_layout(cfg_short, layout_mode="main", panel_specs=p_list)
        self.assertFalse(res_tall["feasible"])
        self.assertTrue(any(b["reason"] == "max_page_height_exceeded" for b in res_tall["bottlenecks"]))

        p_tiny_txt = os.path.join(self.tmp, "pl_tiny_txt.pdf")
        p_huge_txt = os.path.join(self.tmp, "pl_huge_txt.pdf")
        # Huge wide panel (500pt wide) with 6.0pt text -> scaled to fit half-row (~248pt), 6*0.49=2.98 < 6.0!
        self._make_lspine_plot_pdf(p_tiny_txt, 500.0, 200.0, ax_rect=(40, 20, 480, 170), tick_sz=6.0, axis_sz=6.0)
        res_fmin_bad = fp.run_plan_layout(self.cfg, layout_mode="main", panel_specs=[p_tiny_txt, p_list[0]])
        self.assertFalse(res_fmin_bad["feasible"])
        self.assertTrue(any(b["reason"] == "min_font_floor" and b["panel_index"] == 0 for b in res_fmin_bad["bottlenecks"]))

        # Incompatible median regular font ratio > 1.25x across equal-height panels in main mode
        self._make_lspine_plot_pdf(p_huge_txt, w85, h65, ax_rect=(36, 12, w85 - 8, h65 - 26), tick_sz=11.0, axis_sz=11.0)
        bad_out_layout = os.path.join(self.tmp, "should_not_exist_layout.json")
        bad_report = os.path.join(self.tmp, "infeasible_plan.json")
        rc_inf = fp.main([
            "plan-layout", "--layout-mode", "main",
            "--panel", p_list[0], "--panel", p_huge_txt,
            "--layout-out", bad_out_layout, "--output", bad_report,
        ])
        self.assertEqual(rc_inf, 2)
        self.assertFalse(os.path.exists(bad_out_layout))
        with open(bad_report, encoding="utf-8") as fh:
            j_inf = json.load(fh)
        self.assertFalse(j_inf["feasible"])
        self.assertTrue(j_inf["bottlenecks"])

    def test_v13_axis_detector_side_legend_diagram_exemption_and_compact_preset(self) -> None:
        # 1) Open L-spine plot with side legend -> blocked by compose
        p_leg_l = os.path.join(self.tmp, "side_leg_lspine.pdf")
        self._make_lspine_plot_pdf(p_leg_l, 240, 120, ax_rect=(36, 12, 130, 92), side_legend=True, legend_frame=False)
        axes_l = fp._extract_panel_axis_boxes(p_leg_l, cfg=self.cfg)
        self.assertEqual(len(axes_l), 1)
        r_leg = fp.run_compose(
            os.path.join(self.tmp, "blk_leg_l.pdf"),
            self.cfg,
            layout_mode="supp",
            margin_pt=20.0,
            panel_specs=[f"{p_leg_l}:20,20,240,120"],
            page_size_pt=(280, 160),
        )
        self.assertEqual(r_leg["gate_decision"], "BLOCKED")
        self.assertTrue(any("side-legend" in e for e in r_leg["errors"]))

        # 2) Closed frame plot + closed legend frame box -> legend box excluded from axis_boxes -> still blocked!
        p_leg_c = os.path.join(self.tmp, "side_leg_closed.pdf")
        self._make_lspine_plot_pdf(p_leg_c, 250, 120, ax_rect=(36, 12, 130, 92), closed_frame=True, side_legend=True, legend_frame=True)
        axes_c = fp._extract_panel_axis_boxes(p_leg_c, cfg=self.cfg)
        self.assertEqual(len(axes_c), 1, f"Closed legend box must be excluded from axis_boxes, got {axes_c}")
        r_leg_c = fp.run_compose(
            os.path.join(self.tmp, "blk_leg_c.pdf"),
            self.cfg,
            layout_mode="supp",
            margin_pt=20.0,
            panel_specs=[f"{p_leg_c}:20,20,250,120"],
            page_size_pt=(290, 160),
        )
        self.assertEqual(r_leg_c["gate_decision"], "BLOCKED")

        # 3) Wide left y-axis category labels (< 0.65 axis/content, NO swatches) -> NOT false-blocked by side-legend check
        p_left_lbl = os.path.join(self.tmp, "left_wide_cat.pdf")
        self._make_lspine_plot_pdf(p_left_lbl, 250, 120, ax_rect=(135, 12, 240, 92), left_wide_labels=True)
        r_left_ok = fp.run_compose(
            os.path.join(self.tmp, "ok_left_cat.pdf"),
            self.cfg,
            layout_mode="supp",
            margin_pt=20.0,
            panel_specs=[f"{p_left_lbl}:20,20,250,120"],
            page_size_pt=(290, 160),
        )
        self.assertEqual(r_left_ok["gate_decision"], "COMMITTED", f"Left wide y-labels must not trigger side-legend block: {r_left_ok['errors']}")

        # 4) `diagram` exempt from side-legend & 0.72 checks; `plot` with 0 axis_boxes skips 0.65/0.72 without false positive
        r_diag_ex = fp.run_compose(
            os.path.join(self.tmp, "ok_diag_ex.pdf"),
            self.cfg,
            layout_mode="supp",
            margin_pt=20.0,
            panel_specs=[f"{p_leg_l}:20,20,240,120,type=diagram"],
            page_size_pt=(280, 160),
        )
        self.assertEqual(r_diag_ex["gate_decision"], "COMMITTED")

        p_noaxis = os.path.join(self.tmp, "plot_no_axes.pdf")
        _make_cairo_text_pages(p_noaxis, [(240, 120, [(160, 50, "Legend-like", 7.0, False)], [(140, 50, 152, 50, 1.0)])])
        self.assertEqual(fp._extract_panel_axis_boxes(p_noaxis, cfg=self.cfg), [])
        r_noax = fp.run_compose(
            os.path.join(self.tmp, "ok_noax.pdf"),
            self.cfg,
            layout_mode="supp",
            margin_pt=20.0,
            panel_specs=[f"{p_noaxis}:20,20,240,120,type=plot"],
            page_size_pt=(280, 160),
        )
        self.assertEqual(r_noax["gate_decision"], "COMMITTED")

        # 5) pub_style.PANEL_PRESETS_MM["compact"] (58x55mm) passes 0.72 solo_plot_fill check
        ps.apply_pub_style()
        w_c, h_c = ps.PANEL_PRESETS_MM["compact"]
        self.assertEqual((w_c, h_c), (58.0, 55.0))
        fig, ax = plt.subplots(figsize=(w_c * ps.MM_TO_INCH, h_c * ps.MM_TO_INCH), layout="constrained")
        ps.style_axes_corners(ax)
        ax.plot([1, 2, 3], [10, 40, 20], label="Series A")
        ax.set_xlabel("X score")
        ax.set_ylabel("Y score")
        ax.legend(title="Group", loc="upper left")
        ps.style_legend(fig)
        p_compact, _ = ps.save_paired_panel(fig, self.tmp, "compact_panel")
        plt.close(fig)
        pr_c = fp._extract_panel_layout_primitives(p_compact, cfg=self.cfg)
        pa_c = fp._audit_panel_plot_layout(pr_c["axis_boxes"], pr_c["ink_items"], pr_c["text_spans"], panel_type="plot")
        self.assertIsNotNone(pa_c["plot_fill_ratio"])
        self.assertGreaterEqual(pa_c["plot_fill_ratio"], 0.72)
        self.assertFalse(pa_c["side_legend"])

    def test_v13_domain9_solo_rules_zero_reg_exclusion_drift_and_geom_fallback(self) -> None:
        # 1) main solo conventional FAIL (exit 2) vs wide r>=2.0 PASS
        p_conv = os.path.join(self.tmp, "solo_conv.pdf")
        p_wide = os.path.join(self.tmp, "solo_wide.pdf")
        self._make_lspine_plot_pdf(p_conv, 180, 120, ax_rect=(36, 12, 172, 92))
        self._make_lspine_plot_pdf(p_wide, 320, 120, ax_rect=(36, 12, 312, 92))

        p_conv_out = os.path.join(self.tmp, "solo_conv_comp.pdf")
        p_conv_rep = os.path.join(self.tmp, "solo_conv_comp.json")
        rc_conv = fp.main([
            "compose", "-o", p_conv_out, "--layout-mode", "main", "--margin-pt", "20.0",
            "--page-size", "360", "160", "--panel", f"{p_conv}:20,20,180,120",
            "--output", p_conv_rep,
        ])
        self.assertEqual(rc_conv, 2)
        with open(p_conv_rep, encoding="utf-8") as fh:
            j_conv = json.load(fh)
        self.assertEqual(j_conv["checklist"][8]["status"], "FAIL")

        p_wide_out = os.path.join(self.tmp, "solo_wide_comp.pdf")
        r_wide = fp.run_compose(
            p_wide_out, self.cfg, layout_mode="main", margin_pt=20.0,
            page_size_pt=(360, 160), panel_specs=[f"{p_wide}:20,20,320,120"],
        )
        self.assertEqual(r_wide["gate_decision"], "COMMITTED", f"Wide solo panel should PASS: {r_wide['errors']}")

        # 2) 0-regular-span panel excluded cleanly from 1.25x ratio
        p_bold_only = os.path.join(self.tmp, "bold_only_panel.pdf")
        self._make_lspine_plot_pdf(p_bold_only, 150, 100, ax_rect=(36, 12, 142, 74), bold_only=True)
        p_reg_panel = os.path.join(self.tmp, "reg_panel.pdf")
        self._make_lspine_plot_pdf(p_reg_panel, 150, 100, ax_rect=(36, 12, 142, 74), tick_sz=7.0, axis_sz=8.0)
        p_zreg_out = os.path.join(self.tmp, "zero_reg_comp.pdf")
        r_zreg = fp.run_compose(
            p_zreg_out, self.cfg, layout_mode="main", margin_pt=20.0,
            page_size_pt=(360, 140),
            panel_specs=[f"{p_bold_only}:20,20,150,100", f"{p_reg_panel}:190,20,150,100"],
        )
        self.assertEqual(r_zreg["gate_decision"], "COMMITTED")
        self.assertIsNone(r_zreg["summary"]["layout_font_ratio"])

        # 3) Live .layout.json drift caught on post-compose modified PDF (font ratio drift + ink shift drift)
        p_drift_pdf = os.path.join(self.tmp, "drift_plate.pdf")
        r_ok_d = fp.run_compose(
            p_drift_pdf, self.cfg, layout_mode="main", margin_pt=20.0,
            page_size_pt=(360, 140),
            panel_specs=[f"{p_reg_panel}:20,20,150,100", f"{p_reg_panel}:190,20,150,100"],
            label_specs=["A@14,22,12,bold", "B@184,22,12,bold"],
        )
        self.assertEqual(r_ok_d["gate_decision"], "COMMITTED")
        self.assertEqual(fp.run_verify(p_drift_pdf, self.cfg)["status"], "PASS")
        # Mutate PDF post-compose: widen MediaBox so row fill drops < 0.88 and inject 12pt regular span into Panel 2
        with pikepdf.open(p_drift_pdf, allow_overwriting_input=True) as dpdf:
            pg0 = dpdf.pages[0]
            pg0.obj["/MediaBox"] = pikepdf.Array([0, 0, 520, 140])
            pg0.obj["/Resources"]["/Font"]["/DriftF"] = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/TrueType"),
                "/BaseFont": pikepdf.Name("/ArialMT"), "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
            })
            old_b = pg0.obj["/Contents"].read_bytes()
            pg0.obj["/Contents"] = dpdf.make_stream(old_b + b"\nBT /DriftF 12 Tf 1 0 0 1 220 80 Tm (Drifted) Tj ET\n")
            dpdf.save(p_drift_pdf)
        rv_drift = fp.run_verify(p_drift_pdf, self.cfg)
        self.assertEqual(rv_drift["status"], "FAIL")
        self.assertEqual(len(rv_drift["checklist"]), 9)
        self.assertEqual(rv_drift["checklist"][8]["status"], "FAIL")

        # 4) Domain 9 geometric fallback (no manifest): clustered 12pt Bold + axis boxes + y-axis margin + narrow canvas guard
        p_geom_ok = os.path.join(self.tmp, "geom_fb_ok.pdf")
        with open(p_geom_ok, "wb") as fh:
            # Page 400x220pt, cfg default margin=42.52pt -> W_print=314.96pt; two panels span x=45..355 (fill~98.4%), y=46..160
            surf = cairo.PDFSurface(fh, 400.0, 220.0)
            ctx = cairo.Context(surf)
            for idx_p, x_off in enumerate((45.0, 215.0)):
                ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
                ctx.set_font_size(12.0)
                ctx.set_source_rgb(0.0, 0.0, 0.0)
                ctx.move_to(x_off, 52.0)
                ctx.show_text("A" if idx_p == 0 else "B")
                # Left y-axis title + tick label starting at x_off + 2
                ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
                ctx.set_font_size(8.0)
                ctx.move_to(x_off + 2.0, 105.0)
                ctx.show_text("Ylbl")
                # L-spine from x_off+26..x_off+140, y=54..154
                ctx.set_line_width(0.5)
                ctx.move_to(x_off + 26.0, 54.0)
                ctx.line_to(x_off + 26.0, 154.0)
                ctx.stroke()
                ctx.move_to(x_off + 26.0, 154.0)
                ctx.line_to(x_off + 140.0, 154.0)
                ctx.stroke()
            ctx.show_page()
            surf.finish()
        rv_gok = fp.run_verify(p_geom_ok, self.cfg, layout_mode="main")
        self.assertEqual(rv_gok["status"], "PASS", f"Geometric fallback failed: {rv_gok['errors']}")
        self.assertEqual(len(rv_gok["checklist"]), 9)
        self.assertFalse(rv_gok["summary"]["layout_manifest_used"])
        self.assertGreaterEqual(rv_gok["summary"]["layout_min_row_fill"], 0.88)

        # Narrow canvas guard (page_w <= 2*cfg_margin_pt)
        p_narrow = os.path.join(self.tmp, "narrow_guard.pdf")
        _make_cairo_text_pages(p_narrow, [(70, 120, [(10, 40, "Narrow", 8.0, False)], [(10, 60, 60, 60, 0.5)])])
        rv_nar = fp.run_verify(p_narrow, self.cfg, layout_mode="main")
        self.assertEqual(rv_nar["status"], "FAIL")
        self.assertTrue(any("printable width" in e for e in rv_nar["errors"]))

    def test_v13_full_e2e_plan_compose_verify_and_gate_inplace(self) -> None:
        w85, h65 = 85.0 * fp.MM_TO_PT, 65.0 * fp.MM_TO_PT
        p_1 = os.path.join(self.tmp, "e2e_p1.pdf")
        p_2 = os.path.join(self.tmp, "e2e_p2.pdf")
        self._make_lspine_plot_pdf(p_1, w85, h65, ax_rect=(36, 12, w85 - 8, h65 - 26))
        self._make_lspine_plot_pdf(p_2, w85, h65, ax_rect=(36, 12, w85 - 8, h65 - 26))

        spec_p = os.path.join(self.tmp, "e2e_plan.json")
        plate_p = os.path.join(self.tmp, "e2e_plate.pdf")
        cmp_rep = os.path.join(self.tmp, "e2e_compose.json")
        ver_rep = os.path.join(self.tmp, "e2e_verify.json")
        gate_rep = os.path.join(self.tmp, "e2e_gate.json")

        self.assertEqual(
            fp.main(["plan-layout", "--layout-mode", "main", "--panel", f"{p_1}:label=A", "--panel", f"{p_2}:label=B", "--output", spec_p]),
            0,
        )
        self.assertEqual(
            fp.main(["compose", "-o", plate_p, "--spec", spec_p, "--output", cmp_rep]),
            0,
        )
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "e2e_plate.layout.json")))

        # Standalone verify auto-discovers e2e_plate.layout.json -> 9 domains!
        import io as _io
        from contextlib import redirect_stdout
        buf_v = _io.StringIO()
        with redirect_stdout(buf_v):
            rc_v = fp.main(["verify", plate_p, "--output", ver_rep])
        self.assertEqual(rc_v, 0)
        self.assertIn("Preflight Checklist (9 domains):", buf_v.getvalue())
        with open(ver_rep, encoding="utf-8") as fh:
            jv = json.load(fh)
        self.assertEqual(len(jv["checklist"]), 9)
        self.assertTrue(jv["summary"]["layout_manifest_used"])

        # `--single-panel` stays 8 domains even when sibling .layout.json exists
        rv_sp = fp.run_verify(plate_p, self.cfg, single_panel=True)
        self.assertEqual(len(rv_sp["checklist"]), 8)

        # gate --in-place auto-discovers e2e_plate.layout.json -> 9 domains & commits!
        buf_g = _io.StringIO()
        with redirect_stdout(buf_g):
            rc_g = fp.main(["gate", plate_p, "--in-place", "--output", gate_rep])
        self.assertEqual(rc_g, 0)
        self.assertIn("Preflight Checklist (9 domains):", buf_g.getvalue())
        with open(gate_rep, encoding="utf-8") as fh:
            jg = json.load(fh)
        self.assertEqual(jg["gate_decision"], "COMMITTED")
        self.assertEqual(len(jg["checklist"]), 9)
        self.assertTrue(jg["verify"]["summary"]["layout_manifest_used"])

    def test_v13_missing_coverage_solo_fill_edge_drift_left_legend_and_diagram_cli(self) -> None:
        # 1) solo_plot_fill_below_min: aspect >= 2.0, side_legend=False, 0.65 <= plot_fill_ratio < 0.72 -> BLOCKED
        p_solo_fill = os.path.join(self.tmp, "solo_fill_low.pdf")
        with open(p_solo_fill, "wb") as fh:
            surf = cairo.PDFSurface(fh, 320.0, 120.0)
            ctx = cairo.Context(surf)
            ctx.set_source_rgb(0.0, 0.0, 0.0)
            ctx.set_line_width(0.5)
            # L-spine from x=106..314 (axis_w=208, content_w~308 -> ~0.675 in [0.65, 0.72))
            ctx.move_to(106.0, 12.0)
            ctx.line_to(106.0, 92.0)
            ctx.line_to(314.0, 92.0)
            ctx.stroke()
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            ctx.set_font_size(7.0)
            ctx.move_to(6.0, 48.0)
            ctx.show_text("Long Category Alpha")
            ctx.move_to(200.0, 110.0)
            ctx.show_text("X axis")
            ctx.show_page()
            surf.finish()
        r_sf = fp.run_compose(
            os.path.join(self.tmp, "solo_fill_out.pdf"),
            self.cfg,
            layout_mode="main",
            margin_pt=20.0,
            page_size_pt=(360, 160),
            panel_specs=[f"{p_solo_fill}:20,20,320,120"],
        )
        self.assertEqual(r_sf["gate_decision"], "BLOCKED")
        self.assertTrue(any("Solo plot row 1 axis/content width ratio" in e for e in r_sf["errors"]), msg=r_sf["errors"])

        # 2) Multi-row (>=2 rows) intra-row + cross-row edge_alignment_drift (>2.0pt warning)
        p_a = os.path.join(self.tmp, "drift_a.pdf")
        self._make_lspine_plot_pdf(p_a, 150, 100, ax_rect=(36, 12, 142, 74))
        r_ed = fp.run_compose(
            os.path.join(self.tmp, "edge_drift_out.pdf"),
            self.cfg,
            layout_mode="main",
            margin_pt=20.0,
            page_size_pt=(360, 260),
            panel_specs=[
                f"{p_a}:20,20,150,100",
                f"{p_a}:190,25,150,100",
                f"{p_a}:25,140,150,100",
                f"{p_a}:186,140,150,100",
            ],
        )
        self.assertEqual(r_ed["gate_decision"], "COMMITTED", msg=r_ed["errors"])
        self.assertTrue(any("top-edge alignment drift" in w for w in r_ed["warnings"]), msg=r_ed["warnings"])
        self.assertTrue(any("Cross-row edge alignment drift" in w for w in r_ed["warnings"]), msg=r_ed["warnings"])

        # 3) Left-band side legend WITH paired swatches vs dense flowchart allowed
        p_left_sw = os.path.join(self.tmp, "left_side_leg.pdf")
        with open(p_left_sw, "wb") as fh:
            surf = cairo.PDFSurface(fh, 260.0, 120.0)
            ctx = cairo.Context(surf)
            ctx.set_source_rgb(0.0, 0.0, 0.0)
            ctx.set_line_width(0.5)
            ctx.move_to(130.0, 12.0)
            ctx.line_to(130.0, 92.0)
            ctx.line_to(252.0, 92.0)
            ctx.stroke()
            # Two paired swatches to the left of axis
            ctx.set_line_width(1.0)
            ctx.set_source_rgb(0.1, 0.4, 0.8)
            ctx.move_to(10.0, 35.0)
            ctx.line_to(22.0, 35.0)
            ctx.stroke()
            ctx.set_source_rgb(0.8, 0.2, 0.1)
            ctx.move_to(10.0, 55.0)
            ctx.line_to(22.0, 55.0)
            ctx.stroke()
            ctx.set_source_rgb(0.0, 0.0, 0.0)
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            ctx.set_font_size(7.0)
            ctx.move_to(28.0, 38.0)
            ctx.show_text("Group A")
            ctx.move_to(28.0, 58.0)
            ctx.show_text("Group B")
            ctx.show_page()
            surf.finish()
        r_lsw = fp.run_compose(
            os.path.join(self.tmp, "blk_lsw.pdf"),
            self.cfg,
            layout_mode="supp",
            margin_pt=20.0,
            page_size_pt=(300, 160),
            panel_specs=[f"{p_left_sw}:20,20,260,120"],
        )
        self.assertEqual(r_lsw["gate_decision"], "BLOCKED")
        self.assertTrue(any("left lateral band" in e for e in r_lsw["errors"]), msg=r_lsw["errors"])

        # Dense flowchart left of axis -> allowed!
        p_left_fc = os.path.join(self.tmp, "left_flowchart.pdf")
        with open(p_left_fc, "wb") as fh:
            surf = cairo.PDFSurface(fh, 300.0, 140.0)
            ctx = cairo.Context(surf)
            # Two large filled cards + dense mini blocks + labels on the left
            for y_c in (12.0, 74.0):
                ctx.set_source_rgb(0.92, 0.94, 0.98)
                ctx.rectangle(8.0, y_c, 130.0, 52.0)
                ctx.fill()
                for k in range(12):
                    ctx.set_source_rgb(0.2, 0.5, 0.8)
                    ctx.rectangle(16.0 + (k % 6) * 18.0, y_c + 24.0 + (k // 6) * 10.0, 10.0, 6.0)
                    ctx.fill()
            ctx.set_source_rgb(0.0, 0.0, 0.0)
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            ctx.set_font_size(7.0)
            ctx.move_to(16.0, 26.0)
            ctx.show_text("Stage 1")
            ctx.move_to(16.0, 88.0)
            ctx.show_text("Stage 2")
            ctx.set_line_width(0.5)
            ctx.move_to(165.0, 16.0)
            ctx.line_to(165.0, 112.0)
            ctx.line_to(290.0, 112.0)
            ctx.stroke()
            ctx.show_page()
            surf.finish()
        r_lfc = fp.run_compose(
            os.path.join(self.tmp, "ok_lfc.pdf"),
            self.cfg,
            layout_mode="supp",
            margin_pt=20.0,
            page_size_pt=(340, 180),
            panel_specs=[f"{p_left_fc}:20,20,300,140"],
        )
        self.assertEqual(r_lfc["gate_decision"], "COMMITTED", msg=r_lfc["errors"])

        # 4) Positive CLI `fp.main(["compose", ..., "--allow-nonuniform-scale", ...])` on diagram-only panels -> exit 0 / COMMITTED
        p_d1 = os.path.join(self.tmp, "cli_diag1.pdf")
        _make_cairo_text_pages(p_d1, [(160, 120, [(20, 40, "Workflow Step", 8.0, False)], [(20, 60, 140, 60, 0.5)])])
        p_d_out = os.path.join(self.tmp, "cli_diag_out.pdf")
        p_d_rep = os.path.join(self.tmp, "cli_diag_rep.json")
        rc_d = fp.main([
            "compose", "-o", p_d_out, "--layout-mode", "supp", "--margin-pt", "20",
            "--page-size", "360", "160",
            "--panel", f"{p_d1}:20,20,320,120,type=diagram",
            "--allow-nonuniform-scale",
            "--output", p_d_rep,
        ])
        self.assertEqual(rc_d, 0)
        with open(p_d_rep, encoding="utf-8") as fh:
            jd = json.load(fh)
        self.assertEqual(jd["gate_decision"], "COMMITTED")

    # 20. v1.3.1 Tests (A1-A4)
    def test_v131_a1_figure_header_separation_panel_regex_and_rot_userunit(self) -> None:
        p_hdr = os.path.join(self.tmp, "hdr_supp.pdf")
        with open(p_hdr, "wb") as fh:
            surf = cairo.PDFSurface(fh, 595.3, 841.9)
            ctx = cairo.Context(surf)
            ctx.set_source_rgb(0.0, 0.0, 0.0)
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            ctx.set_font_size(12.0)
            # Page header near top (y=20 > margin_min_pt=2.0, < eff_margin=42.52)
            ctx.move_to(24.0, 20.0)
            ctx.show_text("Supplementary Figure 5")
            # Two rows with valid panel labels A, B, C, D
            for x0, y0, lbl in ((45.0, 56.0, "A"), (310.0, 56.0, "B1"), (45.0, 236.0, "(C)"), (310.0, 236.0, "D.")):
                ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
                ctx.set_font_size(12.0)
                ctx.move_to(x0, y0)
                ctx.show_text(lbl)
                ctx.set_line_width(0.5)
                ctx.move_to(x0 + 30.0, y0 + 10.0)
                ctx.line_to(x0 + 30.0, y0 + 130.0)
                ctx.line_to(x0 + 235.0, y0 + 130.0)
                ctx.stroke()
                ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
                ctx.set_font_size(7.0)
                ctx.move_to(x0 + 10.0, y0 + 70.0)
                ctx.show_text("10")
            ctx.show_page()
            surf.finish()

        _, _, spans_h = fp._extract_text_spans_td(p_hdr, self.cfg)
        hdr_s = [s for s in spans_h if s["txt"] == "Supplementary Figure 5"][0]
        self.assertTrue(hdr_s["is_figure_header"])
        self.assertFalse(hdr_s["is_panel_label"])
        for lbl in ("A", "B1", "(C)", "D."):
            sp_l = [s for s in spans_h if s["txt"] == lbl][0]
            self.assertTrue(sp_l["is_panel_label"], msg=sp_l)
            self.assertFalse(sp_l["is_figure_header"])

        for extra_hdr in ("Figure 1.", "Extended Data Fig. 2:", "Supp. Fig. S3 — Summary"):
            self.assertTrue(fp._FIG_HEADER_RE.match(extra_hdr), msg=extra_hdr)
            self.assertFalse(fp._PANEL_LABEL_RE.match(extra_hdr), msg=extra_hdr)

        rv = fp.run_verify(p_hdr, self.cfg, layout_mode="supp")
        self.assertEqual(rv["status"], "PASS", msg=rv["errors"])
        self.assertEqual(rv["summary"]["layout_row_count"], 2)

        # Figure header violating margin_min_pt=2.0pt is caught by Domain 9 boundary guard
        p_hdr_bad = os.path.join(self.tmp, "hdr_bad.pdf")
        with open(p_hdr_bad, "wb") as fh:
            surf = cairo.PDFSurface(fh, 595.3, 841.9)
            ctx = cairo.Context(surf)
            ctx.set_source_rgb(0.0, 0.0, 0.0)
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            ctx.set_font_size(12.0)
            ctx.move_to(0.2, 10.0)
            ctx.show_text("Figure 2.")
            ctx.move_to(45.0, 56.0)
            ctx.show_text("A")
            ctx.set_line_width(0.5)
            ctx.move_to(75.0, 66.0)
            ctx.line_to(75.0, 180.0)
            ctx.line_to(545.0, 180.0)
            ctx.stroke()
            ctx.show_page()
            surf.finish()
        rv_bad = fp.run_verify(p_hdr_bad, self.cfg, layout_mode="supp")
        self.assertEqual(rv_bad["status"], "FAIL")
        self.assertTrue(any("violates page boundary margin" in e for e in rv_bad["errors"]), msg=rv_bad["errors"])

        # /Rotate=90 + /UserUnit=2.0 + white 4pt span preserved for Domain 4 + 3 Tr invisible flag
        p_ru = os.path.join(self.tmp, "rot_uu_white.pdf")
        with pikepdf.new() as pdf:
            pg = pdf.add_blank_page(page_size=(200, 100))
            pg.obj["/Rotate"] = 90
            pg.obj["/UserUnit"] = 2.0
            pg.obj["/Resources"] = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({
                    "/F1": pikepdf.Dictionary({"/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/Type1"), "/BaseFont": pikepdf.Name("/Helvetica")})
                })
            })
            pg.obj["/Contents"] = pdf.make_stream(
                b"BT /F1 2 Tf 1 1 1 rg 1 0 0 1 30 80 Tm (WhiteSmall) Tj ET "
                b"BT /F1 5 Tf 3 Tr 0 0 0 rg 1 0 0 1 30 50 Tm (Invis) Tj ET"
            )
            pdf.save(p_ru)
        pw_ru, ph_ru, sp_ru = fp._extract_text_spans_td(p_ru, self.cfg)
        self.assertAlmostEqual(pw_ru, 200.0, delta=0.5)
        self.assertAlmostEqual(ph_ru, 400.0, delta=0.5)
        ws = [s for s in sp_ru if s["txt"] == "WhiteSmall"][0]
        ivs = [s for s in sp_ru if s["txt"] == "Invis"][0]
        self.assertTrue(ws["is_white"])
        self.assertFalse(ws["is_invisible"])
        self.assertTrue(ivs["is_invisible"])
        self.assertAlmostEqual(abs(ws["dy"]), 1.0, delta=0.05)  # Rotated 90deg from horizontal!
        self.assertEqual(fp.run_verify(p_ru, self.cfg)["status"], "FAIL")  # 4pt white span caught by Domain 4

    def test_v131_a2_occupancy_mask_left_flowchart_and_valley_split(self) -> None:
        # 1) Overlapping items stay <= 1.0 via 2D occupancy grid; hollow stroked frame marks border only
        axis_boxes = [(180.0, 20.0, 320.0, 100.0)]
        ink_overlap = [
            {"bbox": (10.0, 30.0, 40.0, 80.0), "kind": "vector", "is_stroke": True, "is_fill": False},
        ]
        # Add 10 overlapping small swatches inside the hollow stroked box
        for k in range(10):
            ink_overlap.append({"bbox": (15.0, 35.0 + k * 2.0, 30.0, 45.0 + k * 2.0), "kind": "vector", "is_stroke": False, "is_fill": True})
        spans_ov = [{"txt": "Label", "bbox": (45.0, 40.0, 80.0, 48.0), "dx": 1.0, "dy": 0.0, "is_bold_10plus": False, "is_panel_label": False}]
        pa_ov = fp._audit_panel_plot_layout(axis_boxes, ink_overlap, spans_ov, panel_type="plot")
        # The fixture must trigger the left band, otherwise the occupancy invariant
        # below would silently stop being exercised.
        self.assertTrue(pa_ov["side_legend"], msg=pa_ov["side_legend_detail"])
        m_ir = fp.re.search(r"ink_ratio=([0-9.]+)", pa_ov["side_legend_detail"] or "")
        self.assertIsNotNone(m_ir)
        self.assertLessEqual(float(m_ir.group(1)), 1.0)

        # 2) Geometric fallback [axisless_diagram_A | plot_B | plot_C] splits cleanly at valley without midpoint slicing
        p_fb = os.path.join(self.tmp, "valley_fb.pdf")
        with open(p_fb, "wb") as fh:
            surf = cairo.PDFSurface(fh, 595.3, 300.0)
            ctx = cairo.Context(surf)
            ctx.set_source_rgb(0.0, 0.0, 0.0)
            # Panel A: label at x=45, wide diagram card x=[45..205] (axis-less!)
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            ctx.set_font_size(12.0)
            ctx.move_to(45.0, 56.0)
            ctx.show_text("A")
            ctx.set_source_rgb(0.92, 0.94, 0.98)
            ctx.rectangle(45.0, 65.0, 160.0, 130.0)
            ctx.fill()
            for k in range(16):
                ctx.set_source_rgb(0.2, 0.4, 0.8)
                ctx.rectangle(55.0 + (k % 8) * 17.0, 90.0 + (k // 8) * 20.0, 10.0, 8.0)
                ctx.fill()
            ctx.set_source_rgb(0.0, 0.0, 0.0)
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            ctx.set_font_size(7.0)
            ctx.move_to(55.0, 80.0)
            ctx.show_text("Diagram Step")

            # Panel B: label at x=218, y-ticks at x=224, axis at x=245..385
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            ctx.set_font_size(12.0)
            ctx.move_to(218.0, 56.0)
            ctx.show_text("B")
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            ctx.set_font_size(7.0)
            ctx.move_to(224.0, 110.0)
            ctx.show_text("10")
            ctx.set_line_width(0.5)
            ctx.move_to(245.0, 65.0)
            ctx.line_to(245.0, 195.0)
            ctx.line_to(385.0, 195.0)
            ctx.stroke()

            # Panel C: label at x=402, y-ticks at x=408, axis at x=425..550
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            ctx.set_font_size(12.0)
            ctx.move_to(402.0, 56.0)
            ctx.show_text("C")
            ctx.select_font_face("Arial", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            ctx.set_font_size(7.0)
            ctx.move_to(408.0, 110.0)
            ctx.show_text("20")
            ctx.move_to(425.0, 65.0)
            ctx.line_to(425.0, 195.0)
            ctx.line_to(550.0, 195.0)
            ctx.stroke()
            ctx.show_page()
            surf.finish()
        rv_fb = fp.run_verify(p_fb, self.cfg, layout_mode="main")
        self.assertEqual(rv_fb["status"], "PASS", msg=rv_fb["errors"])

    def test_v131_a3_trim_whitespace_rot_userunit_pruning_and_notrim(self) -> None:
        # 1) Trimming outer whitespace lifts a 5.8pt plot inside large margins to FEASIBLE (>= 6.0pt)
        p_pad = os.path.join(self.tmp, "padded_58.pdf")
        self._make_lspine_plot_pdf(
            p_pad, 520.0, 240.0, ax_rect=(65.0, 28.0, 475.0, 198.0), tick_sz=5.8, axis_sz=7.0
        )
        pl_notrim = fp.run_plan_layout(self.cfg, layout_mode="supp", panel_specs=[p_pad], trim_outer_whitespace=False)
        self.assertFalse(pl_notrim["feasible"])
        self.assertTrue(any(b["reason"] == "min_font_floor" for b in pl_notrim["bottlenecks"]))

        pl_trim_json = os.path.join(self.tmp, "pl_trim.json")
        rc_pt = fp.main([
            "plan-layout", "--layout-mode", "supp", "--panel", f"{p_pad}:label=A",
            "--trim-outer-whitespace", "--output", pl_trim_json,
        ])
        self.assertEqual(rc_pt, 0)
        with open(pl_trim_json, encoding="utf-8") as fh:
            j_pt = json.load(fh)
        self.assertEqual(j_pt["version"], "1.3.2")
        self.assertTrue(j_pt["trim_outer_whitespace"])
        self.assertTrue(j_pt["feasible"])
        self.assertTrue(j_pt["panels"][0]["trimmed"])
        self.assertGreaterEqual(j_pt["min_scaled_font_pt"], 6.0)
        self.assertEqual(j_pt["panels"][0]["native_size_pt"], [520.0, 240.0])

        # Verify --no-trim-outer-whitespace CLI returns exit 2
        pl_nt_json = os.path.join(self.tmp, "pl_notrim.json")
        rc_nt = fp.main([
            "plan-layout", "--layout-mode", "supp", "--panel", p_pad,
            "--no-trim-outer-whitespace", "--output", pl_nt_json,
        ])
        self.assertEqual(rc_nt, 2)

        # 2) Compose with /Rotate=90, /UserUnit=2.0, non-zero MediaBox, white/invisible margin text,
        #    white fill rects, 100%-white & partial-white raster images, AND multi-placed shared nested Form!
        p_complex = os.path.join(self.tmp, "complex_trim_src.pdf")
        with pikepdf.new() as pdf:
            # MediaBox=[10, 20, 210, 120] (200x100 user units) * UserUnit=2.0, Rotate=90 => display 200x400pt
            pg = pdf.add_blank_page(page_size=(200, 100))
            pg.obj["/MediaBox"] = pikepdf.Array([10, 20, 210, 120])
            pg.obj["/Rotate"] = 90
            pg.obj["/UserUnit"] = 2.0
            ft_w = pikepdf.Dictionary({
                "/Type": pikepdf.Name("/Font"), "/Subtype": pikepdf.Name("/TrueType"),
                "/BaseFont": pikepdf.Name("/ArialMT"), "/Encoding": pikepdf.Name("/WinAnsiEncoding"),
            })
            # 100%-white raster backdrop
            w_im = pdf.make_stream(bytes([255, 255, 255] * 100))
            w_im["/Type"], w_im["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Image")
            w_im["/Width"], w_im["/Height"], w_im["/BitsPerComponent"] = 10, 10, 8
            w_im["/ColorSpace"] = pikepdf.Name("/DeviceRGB")

            # Partial-white raster image (only middle 160x160 of 400x400 is blue -> >= 300 dpi)
            pw_arr = np.full((400, 400, 3), 255, dtype=np.uint8)
            pw_arr[120:280, 120:280] = [30, 90, 200]
            p_im = pdf.make_stream(pw_arr.tobytes())
            p_im["/Type"], p_im["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Image")
            p_im["/Width"], p_im["/Height"], p_im["/BitsPerComponent"] = 400, 400, 8
            p_im["/ColorSpace"] = pikepdf.Name("/DeviceRGB")

            # Shared Form XObject with an interior rect AND white text + white rect at x=30..45
            shared_fm = pdf.make_stream(
                b"0 0 0 RG 0.25 w 0 0 20 10 re S "
                b"1 1 1 rg 28 0 18 10 re f "
                b"BT /Fa 4 Tf 1 1 1 rg 1 0 0 1 30 2 Tm (FmWhite) Tj ET"
            )
            shared_fm["/Type"], shared_fm["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            shared_fm["/BBox"] = pikepdf.Array([-5, -5, 65, 25])
            shared_fm["/Resources"] = pikepdf.Dictionary({"/Font": pikepdf.Dictionary({"/Fa": ft_w})})

            wrap_fm = pdf.make_stream(
                b"q 1 0 0 1 70 52 cm /ShFm Do Q "
                b"q 1 0 0 1 135 52 cm /ShFm Do Q"
            )
            wrap_fm["/Type"], wrap_fm["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            wrap_fm["/BBox"] = pikepdf.Array([0, 0, 210, 120])
            wrap_fm["/Resources"] = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/ShFm": shared_fm})})

            pg.obj["/Resources"] = pikepdf.Dictionary({
                "/Font": pikepdf.Dictionary({"/Fa": ft_w}),
                "/ExtGState": pikepdf.Dictionary({"/GS0": pikepdf.Dictionary({"/Type": pikepdf.Name("/ExtGState"), "/ca": 0.0})}),
                "/XObject": pikepdf.Dictionary({"/WIm": w_im, "/PIm": p_im, "/WrapFm": wrap_fm}),
            })
            # Visible artwork stays in user [65..155] x [48..80]; outer edges have white backdrop,
            # white fill rect, white image, 3 Tr, ca=0, 1 1 1 rg text, and nested WrapFm with 2 ShFm placements
            pg.obj["/Contents"] = pdf.make_stream(
                b"1 1 1 rg 10 20 200 100 re f "
                b"q 200 0 0 100 10 20 cm /WIm Do Q "
                b"q 40 0 0 30 70 50 cm /PIm Do Q "
                b"0 0 0 RG 0.25 w 65 48 90 32 re S "
                b"/WrapFm Do "
                b"1 1 1 rg 12 22 25 12 re f "
                b"BT /Fa 4 Tf 1 1 1 rg 1 0 0 1 14 25 Tm (WhiteMargin) Tj ET "
                b"BT /Fa 4 Tf 3 Tr 0 0 0 rg 1 0 0 1 180 105 Tm (Tr3Margin) Tj ET "
                b"q /GS0 gs BT /Fa 4 Tf 0 0 0 rg 1 0 0 1 180 25 Tm (Alpha0Margin) Tj ET Q"
            )
            pdf.save(p_complex)

        crop_c, raw_c, trimmed_c = fp._compute_trimmed_content_box_td(p_complex, self.cfg)
        self.assertTrue(trimmed_c)
        self.assertLess(crop_c[2] - crop_c[0], 190.0)
        self.assertLess(crop_c[3] - crop_c[1], 360.0)

        p_cmp_c = os.path.join(self.tmp, "complex_trim_out.pdf")
        r_cmp_c = fp.run_compose(
            p_cmp_c, self.cfg, layout_mode="supp", margin_pt=20.0, page_size_pt=(360, 440),
            panel_specs=[f"{p_complex}:20,20,type=diagram"],
        )
        self.assertEqual(r_cmp_c["gate_decision"], "COMMITTED", msg=r_cmp_c["errors"])
        self.assertEqual(r_cmp_c["verify"]["summary"]["clip_release"]["hidden_chars_revealed"], 0)
        self.assertEqual(r_cmp_c["verify"]["summary"]["clip_release"]["inside_mediabox_changed_px"], 0)

        # --no-trim-outer-whitespace in compose CLI skips trimming cleanly on a padded clean vector panel
        p_nt_src = os.path.join(self.tmp, "clean_padded_nt.pdf")
        _make_cairo_text_pages(p_nt_src, [(200, 140, [(60, 70, "Clean", 8.0, False)], [(50, 50, 150, 50, 0.5)])])
        p_cmp_nt = os.path.join(self.tmp, "complex_notrim_out.pdf")
        p_rep_nt = os.path.join(self.tmp, "complex_notrim_rep.json")
        rc_cnt = fp.main([
            "compose", "-o", p_cmp_nt, "--layout-mode", "supp", "--margin-pt", "20",
            "--page-size", "240", "180",
            "--panel", f"{p_nt_src}:20,20,type=diagram",
            "--no-trim-outer-whitespace",
            "--output", p_rep_nt,
        ])
        self.assertEqual(rc_cnt, 0)
        with open(os.path.splitext(p_cmp_nt)[0] + ".layout.json", encoding="utf-8") as fh:
            man_nt = json.load(fh)
        self.assertEqual(man_nt["version"], "1.3.2")
        self.assertFalse(man_nt["panels"][0]["trimmed"])

    def test_v131_a4_plan_side_legend_and_manifest_full_page_margin(self) -> None:
        # 1) plan-layout fails closed on side-legend plot panel and does not write --layout-out
        p_sleg = os.path.join(self.tmp, "plan_sleg.pdf")
        self._make_lspine_plot_pdf(p_sleg, 240, 120, ax_rect=(36, 12, 130, 92), side_legend=True)
        out_l = os.path.join(self.tmp, "should_not_write.json")
        res_pl = fp.run_plan_layout(self.cfg, layout_mode="supp", panel_specs=[f"{p_sleg}:type=plot"], layout_out=out_l)
        self.assertFalse(res_pl["feasible"])
        self.assertEqual(res_pl["status"], "INFEASIBLE")
        self.assertFalse(os.path.exists(out_l))
        self.assertTrue(any(b["reason"] == "side_legend_disguised_fill" for b in res_pl["bottlenecks"]))

        # 2) Manifest mode full-page margin scan catches stray artwork outside rect_td & eff_margin,
        #    while allowing declared label inside [margin_min_pt, page - margin_min_pt] and rejecting < margin_min_pt
        p_reg = os.path.join(self.tmp, "man_reg.pdf")
        self._make_lspine_plot_pdf(p_reg, 150, 100, ax_rect=(36, 12, 142, 74))
        p_man = os.path.join(self.tmp, "man_plate.pdf")
        r_m = fp.run_compose(
            p_man, self.cfg, layout_mode="main", margin_pt=20.0, page_size_pt=(360, 140),
            panel_specs=[f"{p_reg}:20,20,150,100", f"{p_reg}:190,20,150,100"],
            label_specs=["A@14,22,12,bold", "B@184,22,12,bold"],
            trim_outer_whitespace=False,
        )
        self.assertEqual(r_m["gate_decision"], "COMMITTED", msg=r_m["errors"])
        self.assertEqual(fp.run_verify(p_man, self.cfg)["status"], "PASS")

        # Inject a stray vector line at x=5..15 (outside all rect_td AND outside eff_margin=20pt)
        with pikepdf.open(p_man, allow_overwriting_input=True) as dpdf:
            pg0 = dpdf.pages[0]
            old_b = pg0.obj["/Contents"].read_bytes()
            pg0.obj["/Contents"] = dpdf.make_stream(old_b + b"\n0 0 0 RG 0.5 w 5 30 m 15 30 l S\n")
            dpdf.save(p_man)
        rv_stray = fp.run_verify(p_man, self.cfg)
        self.assertEqual(rv_stray["status"], "FAIL")
        self.assertTrue(any("violates margin" in e for e in rv_stray["errors"]), msg=rv_stray["errors"])

        # Also test declared label < margin_min_pt (2.0pt) is caught
        p_man_lbl = os.path.join(self.tmp, "man_plate_lbl.pdf")
        r_m2 = fp.run_compose(
            p_man_lbl, self.cfg, layout_mode="main", margin_pt=20.0, page_size_pt=(360, 140),
            panel_specs=[f"{p_reg}:20,20,150,100", f"{p_reg}:190,20,150,100"],
            label_specs=["A@0.3,22,12,bold", "B@184,22,12,bold"],
            trim_outer_whitespace=False,
        )
        self.assertEqual(r_m2["gate_decision"], "BLOCKED")
        self.assertTrue(any("violates page boundary margin" in e for e in r_m2["errors"]), msg=r_m2["errors"])

    def test_v131_f1_panel_label_regex_roman_paren_and_lowercase_flag(self) -> None:
        # Uppercase default: single letter, letter+digits, parenthesised, trailing . : )
        for ok in ("A", "B1", "C12", "(D)", "E.", "F:", "G)", "IV", "VI", "IX", "XII"):
            self.assertTrue(fp._PANEL_LABEL_RE.match(ok), msg=ok)
        # Capitalised words and multi-letter non-roman labels must stay unmatched
        for bad in ("Fig", "The", "And", "AB", "ABC", "Supplementary Figure 5", "Figure 1."):
            self.assertFalse(fp._PANEL_LABEL_RE.match(bad), msg=bad)
        # Lowercase stays off by default so post-hoc grouping letters (a/b/c) are not anchors
        for low in ("a", "(b)", "c.", "d1"):
            self.assertFalse(fp._PANEL_LABEL_RE.match(low), msg=low)

        self.assertIs(fp._panel_label_re(None), fp._PANEL_LABEL_RE)
        self.assertIs(fp._panel_label_re(self.cfg), fp._PANEL_LABEL_RE)
        cfg_low = fp._deep_merge(self.cfg, {"typography": {"panel_label_allow_lowercase": True}})
        self.assertIs(fp._panel_label_re(cfg_low), fp._PANEL_LABEL_RE_LOWER)
        for low in ("a", "(b)", "c.", "d1", "A", "IV"):
            self.assertTrue(fp._panel_label_re(cfg_low).match(low), msg=low)
        for bad in ("Fig", "The", "AB"):
            self.assertFalse(fp._panel_label_re(cfg_low).match(bad), msg=bad)

    def test_v131_f2_prune_keeps_shading_only_form(self) -> None:
        # A nested Form whose only painting operator is `sh` must never be pruned as empty.
        p_sh = os.path.join(self.tmp, "shading_only_form.pdf")
        with pikepdf.new() as pdf:
            shading = pikepdf.Dictionary({
                "/ShadingType": 2,
                "/ColorSpace": pikepdf.Name("/DeviceRGB"),
                "/Coords": pikepdf.Array([0, 0, 100, 0]),
                "/Function": pikepdf.Dictionary({
                    "/FunctionType": 2,
                    "/Domain": pikepdf.Array([0, 1]),
                    "/C0": pikepdf.Array([0, 0, 0]),
                    "/C1": pikepdf.Array([0, 0, 0]),
                    "/N": 1,
                }),
            })
            fm_sh = pdf.make_stream(b"/Sh0 sh")
            fm_sh["/Type"], fm_sh["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            fm_sh["/BBox"] = pikepdf.Array([0, 0, 100, 50])
            fm_sh["/Resources"] = pikepdf.Dictionary({"/Shading": pikepdf.Dictionary({"/Sh0": shading})})

            # Negative control: a Form that genuinely draws nothing must still be pruned.
            fm_empty = pdf.make_stream(b"q Q")
            fm_empty["/Type"], fm_empty["/Subtype"] = pikepdf.Name("/XObject"), pikepdf.Name("/Form")
            fm_empty["/BBox"] = pikepdf.Array([0, 0, 100, 50])

            pg = pdf.add_blank_page(page_size=(200, 100))
            pg.obj["/Resources"] = pikepdf.Dictionary({
                "/XObject": pikepdf.Dictionary({"/FmSh": fm_sh, "/FmEmpty": fm_empty})
            })
            pg.obj["/Contents"] = pdf.make_stream(b"q /FmSh Do Q q /FmEmpty Do Q")
            pdf.save(p_sh)

        with pikepdf.open(p_sh) as spdf:
            to_td, pw_nat, ph_nat = fp._pdf_user_to_topdown_mat(spdf.pages[0].obj)
            n_pruned = fp._prune_out_of_crop_in_pdf(
                spdf, 0, self.cfg, (0.0, 0.0, pw_nat, ph_nat), pw_nat, ph_nat, to_td, set()
            )
            self.assertEqual(n_pruned, 1, msg="only the empty Form should be pruned")
            ops = [str(it.operator) for it in pikepdf.parse_content_stream(spdf.pages[0].obj)]
            self.assertEqual(ops.count("Do"), 1, msg=ops)
            names = [
                str(it.operands[0])
                for it in pikepdf.parse_content_stream(spdf.pages[0].obj)
                if str(it.operator) == "Do"
            ]
            self.assertEqual(names, ["/FmSh"], msg=names)


if __name__ == "__main__":
    unittest.main(verbosity=2)
