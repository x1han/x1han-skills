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
"""Tests for the layout-regularity gates: intra-row cell height, reflow
anisotropy passthrough, and the text-overflow scan.

These cover the parts of `scripts/fig_preflight.py` that make a LAYOUT
irregularity visible instead of silently tolerated:

* the Domain 9 intra-row equal-height gate, which is measured on the manifest
  `cell` (`rect_td`) heights and whose severity is per layout mode -- the SAME
  manifest must fail in `main` and only warn in `supp`;
* the reflow-anisotropy passthrough, which fails closed when a placed panel
  carries MORE THAN ONE candidate reflow audit, and which lets an explicit
  `--waive-anisotropy <stem>:<reason>` permit an anisotropy above the
  `geometry_and_color.max_reflow_anisotropy_ratio` ceiling;
* the text-overflow scan, which MUST use an infinite clip: the default
  `page.get_text("dict")` clip silently drops a span that lies completely
  outside the page, so a clipped-away overflow would never be reported;
* the `reflow-layout` ORCHESTRATOR: the aspect refusal it must READ from the
  engine's printed output (the engine never raises it), the decoupled retry
  and the 0.40 anisotropy ceiling that hang off it, the font ladder it must
  keep walking after an engine refusal, the "not realizable in this row"
  verdict, and the `--out-dir` bookkeeping that must never leave a stale
  artefact under the panel's final name;
* the FAIL-CLOSED edges of those features: a malformed `--waive-anisotropy`
  must never switch the anisotropy audit off, a console that cannot encode
  what the engine printed must never replace the engine's real exception, the
  panel-level `overflow_pt` must describe the FINAL attempt, and both
  duplicate-panel guards must be reachable.

Run:  uv run tests/test_layout_regularity.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_SKILL = os.path.dirname(_HERE)
_SCRIPTS = os.path.join(_SKILL, "scripts")
sys.path.insert(0, _SCRIPTS)
#: The VENDORED engine, for the REAL refusal text the orchestrator must read.
sys.path.insert(0, os.path.join(_SCRIPTS, "reflow"))

import pikepdf  # noqa: E402

import fig_preflight as fp  # noqa: E402
import r03_affine as r03  # noqa: E402


def _font(basefont: str = "/Helvetica") -> pikepdf.Dictionary:
    d = pikepdf.Dictionary()
    d["/Type"] = pikepdf.Name("/Font")
    d["/Subtype"] = pikepdf.Name("/Type1")
    d["/BaseFont"] = pikepdf.Name(basefont)
    d["/Encoding"] = pikepdf.Name("/WinAnsiEncoding")
    d["/FirstChar"] = 0
    d["/LastChar"] = 255
    d["/Widths"] = pikepdf.Array([500] * 256)
    return d


def write_rect_page(path: str, size_pt, rects) -> str:
    """A page carrying one filled rectangle per `(x0, y0, x1, y1)` TOP-DOWN rect."""
    pdf = pikepdf.new()
    page_w, page_h = float(size_pt[0]), float(size_pt[1])
    page = pdf.add_blank_page(page_size=(page_w, page_h))
    res = pikepdf.Dictionary()
    res["/Font"] = pikepdf.Dictionary({"/F1": _font()})
    page.obj["/Resources"] = res
    ops = []
    for x0, y0, x1, y1 in rects:
        ops.append(b"q 0 0 0 rg")
        ops.append(
            f"{x0:.4f} {page_h - y1:.4f} {x1 - x0:.4f} {y1 - y0:.4f} re f".encode("ascii")
        )
        ops.append(b"Q")
    page.obj["/Contents"] = pdf.make_stream(b"\n".join(ops))
    pdf.save(path)
    pdf.close()
    return path


def write_text_page(path: str, size_pt, texts) -> str:
    """A page carrying one `BT ... Tj` per `(x_pt, y_pdf_pt, text)`."""
    pdf = pikepdf.new()
    page_w, page_h = float(size_pt[0]), float(size_pt[1])
    page = pdf.add_blank_page(page_size=(page_w, page_h))
    res = pikepdf.Dictionary()
    res["/Font"] = pikepdf.Dictionary({"/F1": _font()})
    page.obj["/Resources"] = res
    ops = []
    for x, y, txt in texts:
        safe = txt.replace("(", "").replace(")", "")
        ops.append(b"BT /F1 12 Tf")
        ops.append(f"{x:.4f} {y:.4f} Td ({safe}) Tj".encode("ascii"))
        ops.append(b"ET")
    page.obj["/Contents"] = pdf.make_stream(b"\n".join(ops))
    pdf.save(path)
    pdf.close()
    return path


def _result(**kw) -> dict:
    """The result shape `_orchestrator_run_attempt` returns."""
    res = {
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
    res.update(kw)
    return res


def _write_attempt_artefacts(spec: dict, anisotropy: float) -> None:
    """Write the three artefacts ONE attempt produces."""
    out_pdf = str(spec["output_pdf"])
    audit_json = str(spec["audit_json"])
    write_rect_page(out_pdf, (100.0, 50.0), [(5.0, 5.0, 95.0, 45.0)])
    with open(audit_json, "w", encoding="utf-8") as fh:
        json.dump({"affine": {"sx": 1.0, "sy": 0.5, "anisotropy": anisotropy}}, fh)
    write_rect_page(fp._reflow_gate_target(out_pdf), (100.0, 50.0), [(5.0, 5.0, 95.0, 45.0)])


def _orch_layout(panels, *, print_width: float = 528.0) -> dict:
    """A minimal `plan-layout` output for the orchestrator."""
    out_panels = []
    for i, p in enumerate(panels):
        w = float(p.get("w_pt", 300.0))
        h = float(p.get("h_pt", 150.0))
        out_panels.append({
            "index": p.get("index", i),
            "pdf": p["pdf"],
            "panel_type": p.get("panel_type", "plot"),
            "row": p.get("row", 0),
            "x_pt": 36.0,
            "y_pt": 36.0,
            "w_pt": w,
            "h_pt": h,
            "rect_td": [36.0, 36.0, 36.0 + w, 36.0 + h],
            "scale": 1.0,
            "trimmed": False,
        })
    return {
        "version": "1.3.2",
        "status": "FEASIBLE",
        "feasible": True,
        "layout_mode": "main",
        "page_size_pt": [600.0, 400.0],
        "margin_pt": 36.0,
        "print_width_pt": print_width,
        "col_gap_mm": 5.0,
        "row_gap_mm": 6.0,
        "panels": out_panels,
        "rows": [{
            "row": 0,
            "panel_indices": [p["index"] for p in out_panels],
            "rect_td": [36.0, 36.0, 36.0 + print_width, 186.0],
            "row_fill_ratio": 1.0,
        }],
        "labels": [],
    }


def _run_orchestrator(case, layout_path: str, spec_paths, *, out_dir=None) -> int:
    """Drive `reflow-layout` through its CLI entry point."""
    out_dir = out_dir or os.path.join(case.root, "out")
    os.makedirs(out_dir, exist_ok=True)
    args = argparse.Namespace(
        layout=layout_path,
        reflow_spec=list(spec_paths),
        out_dir=out_dir,
        compose_spec=None,
        profile=None,
        output=case.p("report.json"),
    )
    return fp._cmd_reflow_layout(args, case.cfg)


def _orch_report(case) -> dict:
    with open(case.p("report.json"), encoding="utf-8") as fh:
        return json.load(fh)


#: The DEFAULT (non-reflow-aware) `plan-layout` payload, frozen.  It is
#: byte-identical between the pre-change engine and this one, so any change
#: to the DP objective shows up here instead of in a plate.
_DEFAULT_PLAN_LAYOUT_GOLDEN = r'''{
 "col_gap_mm": 5.0,
 "feasible": true,
 "font_consistency_ratio": 1.0,
 "labels": [],
 "layout_mode": "main",
 "margin_pt": 36.0,
 "max_available_height_pt": 328.0,
 "min_row_fill_ratio": 1.0,
 "min_scaled_font_pt": null,
 "page_size_pt": [
  600.0,
  400.0
 ],
 "panels": [
  {
   "crop_td": [
    8.0821,
    8.0821,
    191.75,
    91.75
   ],
   "h_pt": 83.9778,
   "index": 0,
   "native_size_pt": [
    200.0,
    100.0
   ],
   "panel_type": "plot",
   "pdf": "<ROOT>\\panel_a.pdf",
   "rect_td": [
    36.0,
    36.0,
    220.3483,
    119.9778
   ],
   "row": 0,
   "scale": 1.003705,
   "scaled_f_med_pt": null,
   "trimmed": true,
   "w_pt": 184.3483,
   "x_pt": 36.0,
   "y_pt": 36.0
  },
  {
   "crop_td": [
    8.09,
    8.0851,
    111.91,
    151.75
   ],
   "h_pt": 83.9778,
   "index": 1,
   "native_size_pt": [
    120.0,
    160.0
   ],
   "panel_type": "diagram",
   "pdf": "<ROOT>\\panel_b.pdf",
   "rect_td": [
    234.5216,
    36.0,
    295.2085,
    119.9778
   ],
   "row": 0,
   "scale": 0.58454,
   "scaled_f_med_pt": null,
   "trimmed": true,
   "w_pt": 60.6869,
   "x_pt": 234.5216,
   "y_pt": 36.0
  },
  {
   "crop_td": [
    8.09,
    8.09,
    231.91,
    81.91
   ],
   "h_pt": 83.9778,
   "index": 2,
   "native_size_pt": [
    240.0,
    90.0
   ],
   "panel_type": "plot",
   "pdf": "<ROOT>\\panel_c.pdf",
   "rect_td": [
    309.3817,
    36.0,
    564.0,
    119.9778
   ],
   "row": 0,
   "scale": 1.137603,
   "scaled_f_med_pt": null,
   "trimmed": true,
   "w_pt": 254.6183,
   "x_pt": 309.3817,
   "y_pt": 36.0
  }
 ],
 "print_width_pt": 528.0,
 "row_gap_mm": 6.0,
 "rows": [
  {
   "centered": false,
   "panel_indices": [
    0,
    1,
    2
   ],
   "rect_td": [
    36.0,
    36.0,
    564.0,
    119.9778
   ],
   "row": 0,
   "row_fill_ratio": 1.0
  }
 ],
 "status": "FEASIBLE",
 "total_height_pt": 83.9778,
 "trim_outer_whitespace": true,
 "version": "1.3.2"
}'''


class _Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="sfp_layout_")
        self.root = self._tmp.name
        self.cfg = fp.load_profile(None)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def p(self, name: str) -> str:
        return os.path.join(self.root, name)


class IntraRowCellHeightGate(_Tmp):
    """Domain 9 must measure the manifest CELL heights, per layout mode."""

    def _manifest(self, panel_pdf: str):
        # Two panels in ONE row whose CELL heights differ by 10 pt.
        return {
            "version": "1.3.2",
            "layout_mode": "main",
            "page_size_pt": [200.0, 100.0],
            "margin_pt": 5.0,
            "print_width_pt": 190.0,
            "panels": [
                {
                    "index": 0,
                    "pdf": panel_pdf,
                    "panel_type": "diagram",
                    "x_pt": 10.0,
                    "y_pt": 10.0,
                    "w_pt": 80.0,
                    "h_pt": 50.0,
                    "rect_td": [10.0, 10.0, 90.0, 60.0],
                },
                {
                    "index": 1,
                    "pdf": panel_pdf,
                    "panel_type": "diagram",
                    "x_pt": 100.0,
                    "y_pt": 10.0,
                    "w_pt": 90.0,
                    "h_pt": 60.0,
                    "rect_td": [100.0, 10.0, 190.0, 70.0],
                },
            ],
            "rows": [
                {
                    "row": 0,
                    "panel_indices": [0, 1],
                    "rect_td": [10.0, 10.0, 190.0, 70.0],
                    "row_fill_ratio": 0.947,
                }
            ],
            "labels": [],
        }

    def _pdf(self) -> str:
        return write_rect_page(
            self.p("plate.pdf"), (200.0, 100.0), [(10.0, 10.0, 90.0, 60.0), (100.0, 10.0, 190.0, 70.0)]
        )

    def test_main_mode_blocks_a_height_mismatch(self) -> None:
        pdf = self._pdf()
        res = fp._verify_domain9_page(pdf, self.cfg, layout_mode="main", manifest=self._manifest(pdf))
        hits = [e for e in res["errors"] if "cell heights differ" in e]
        self.assertTrue(hits, f"expected an intra-row height error, got {res['errors']}")

    def test_supp_mode_only_warns_on_the_same_manifest(self) -> None:
        """The policy inversion: the SAME manifest must not block in `supp`."""
        pdf = self._pdf()
        res = fp._verify_domain9_page(pdf, self.cfg, layout_mode="supp", manifest=self._manifest(pdf))
        self.assertFalse([e for e in res["errors"] if "cell heights differ" in e])
        self.assertTrue([w for w in res["warnings"] if "cell heights differ" in w])

    def test_equal_cell_heights_do_not_fire(self) -> None:
        pdf = self._pdf()
        manifest = self._manifest(pdf)
        manifest["panels"][1]["h_pt"] = 50.0
        manifest["panels"][1]["rect_td"] = [100.0, 10.0, 190.0, 60.0]
        res = fp._verify_domain9_page(pdf, self.cfg, layout_mode="main", manifest=manifest)
        self.assertFalse([e for e in res["errors"] if "cell heights differ" in e])

    def test_tolerance_comes_from_the_config(self) -> None:
        pdf = self._pdf()
        cfg = fp.load_profile(None)
        cfg["layout"]["max_intra_row_height_delta_pt"] = 20.0
        res = fp._verify_domain9_page(pdf, cfg, layout_mode="main", manifest=self._manifest(pdf))
        self.assertFalse([e for e in res["errors"] if "cell heights differ" in e])


class ReflowAnisotropyPassthrough(_Tmp):
    """The reflow audit of a placed panel must be found, and policed."""

    def _panel(self) -> str:
        pdf = write_rect_page(self.p("P1.pdf"), (100.0, 50.0), [(10.0, 10.0, 90.0, 40.0)])
        return pdf

    def _audit(self, name: str, anisotropy: float) -> str:
        path = self.p(name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"affine": {"sx": 1.0, "sy": 0.5, "anisotropy": anisotropy}}, fh)
        return path

    def _manifest(self, panel_pdf: str):
        return {
            "version": "1.3.2",
            "layout_mode": "main",
            "panels": [{"index": 0, "pdf": panel_pdf, "panel_type": "plot"}],
            "rows": [],
            "labels": [],
        }

    def test_both_audit_files_fail_closed(self) -> None:
        """Two candidate audits: the tool must refuse to guess which one wins."""
        panel = self._panel()
        self._audit("P1.pdf.reflow.json", 0.10)
        self._audit("P1.audit.json", 0.10)
        res = fp._audit_reflow_anisotropy(self._manifest(panel), self.cfg, {})
        self.assertTrue(
            [e for e in res["errors"] if "ANISOTROPY-AMBIGUOUS" in e],
            f"expected an ambiguity error, got {res}",
        )

    def test_no_audit_is_a_note_not_a_silent_pass(self) -> None:
        panel = self._panel()
        res = fp._audit_reflow_anisotropy(self._manifest(panel), self.cfg, {})
        self.assertFalse(res["errors"])
        self.assertTrue([n for n in res["notes"] if "anisotropy not policed" in n])

    def test_anisotropy_above_the_ceiling_blocks(self) -> None:
        panel = self._panel()
        self._audit("P1.audit.json", 0.526099)
        res = fp._audit_reflow_anisotropy(self._manifest(panel), self.cfg, {})
        self.assertTrue([e for e in res["errors"] if "ANISOTROPY" in e], res)

    def test_waiver_permits_anisotropy_above_the_ceiling(self) -> None:
        panel = self._panel()
        self._audit("P1.audit.json", 0.526099)
        res = fp._audit_reflow_anisotropy(
            self._manifest(panel), self.cfg, {"P1": "the source panel is already anisotropic"}
        )
        self.assertFalse([e for e in res["errors"] if "ANISOTROPY" in e], res)
        self.assertTrue([w for w in res["warnings"] if "[WAIVED]" in w], res)
        self.assertEqual(len(res["waived"]), 1)
        self.assertEqual(res["waived"][0]["stem"], "P1")

    def test_waiver_argument_is_parsed_as_stem_and_reason(self) -> None:
        waivers = fp._parse_anisotropy_waivers(["P1:the source is anisotropic"])
        self.assertEqual(waivers, {"P1": "the source is anisotropic"})
        with self.assertRaises(ValueError):
            fp._parse_anisotropy_waivers(["P1"])
        with self.assertRaises(ValueError):
            fp._parse_anisotropy_waivers(["P1:"])

    def test_gated_panel_finds_the_ungated_audit(self) -> None:
        """`reflow-panel` always writes `<stem>.gated.pdf`; the audit is named
        after the UNGATED output, so the `.gated`-stripping path is first-class."""
        panel = self._panel()
        gated = self.p("P1.gated.pdf")
        with open(panel, "rb") as src, open(gated, "wb") as dst:
            dst.write(src.read())
        self._audit("P1.audit.json", 0.526099)
        res = fp._audit_reflow_anisotropy(self._manifest(gated), self.cfg, {})
        self.assertEqual(len(res["entries"]), 1)
        self.assertEqual(res["entries"][0]["status"], "blocked")
        self.assertAlmostEqual(res["entries"][0]["anisotropy"], 0.526099, places=6)


class TextOverflowScan(_Tmp):
    """The overflow scan must see the spans the default clip drops."""

    def test_infinite_clip_finds_a_fully_outside_span(self) -> None:
        pdf = write_text_page(
            self.p("outside.pdf"),
            (100.0, 50.0),
            [(10.0, 20.0, "INSIDE"), (110.0, 20.0, "OUTSIDE")],
        )
        import pymupdf

        with pymupdf.open(pdf) as doc:
            page = doc[0]
            clipped = page.get_text("dict")
            infinite = page.get_text("dict", clip=pymupdf.INFINITE_RECT())

        def _spans(data):
            return [
                sp
                for blk in data.get("blocks", [])
                for ln in blk.get("lines", [])
                for sp in ln.get("spans", [])
            ]

        self.assertEqual(len(_spans(clipped)), 1, "the default clip is expected to drop the outside span")
        self.assertEqual(len(_spans(infinite)), 2, "the infinite clip must keep every span")

    def test_scan_reports_the_per_edge_overflow(self) -> None:
        pdf = write_text_page(
            self.p("outside.pdf"),
            (100.0, 50.0),
            [(10.0, 20.0, "INSIDE"), (110.0, 20.0, "OUTSIDE")],
        )
        overflow = fp._scan_text_overflow(pdf, 100.0, 50.0)
        self.assertIn("right", overflow)
        self.assertGreater(overflow["right"], 1.0)
        self.assertNotIn("left", overflow)

    def test_scan_reports_a_bottom_overflow(self) -> None:
        pdf = write_text_page(
            self.p("below.pdf"),
            (100.0, 50.0),
            [(10.0, 20.0, "INSIDE"), (10.0, -12.0, "BELOW")],
        )
        overflow = fp._scan_text_overflow(pdf, 100.0, 50.0)
        self.assertIn("bottom", overflow)
        self.assertGreater(overflow["bottom"], 1.0)

    def test_scan_is_clean_for_text_inside_the_cell(self) -> None:
        pdf = write_text_page(self.p("inside.pdf"), (100.0, 50.0), [(10.0, 20.0, "INSIDE")])
        self.assertEqual(fp._scan_text_overflow(pdf, 100.0, 50.0), {})


class ReflowAwarePlanner(_Tmp):
    """`plan-layout --reflow-aware` takes the panel's aspect from its spec."""

    def test_natural_aspect_comes_from_the_source_cell(self) -> None:
        panel = write_rect_page(self.p("panel.pdf"), (200.0, 100.0), [(10.0, 10.0, 190.0, 90.0)])
        spec = {
            "spec_version": 1,
            "source_pdf": panel,
            "source_page": 0,
            "source_cell_td": [0.0, 0.0, 300.0, 100.0],
            "prune_rects_td": [],
            "output_pdf": self.p("panel.reflow.pdf"),
            "audit_json": self.p("panel.reflow.json"),
            "scratch_root": self.root,
            "font_regular_ttf": r"C:\Windows\Fonts\arial.ttf",
            "font_bold_ttf": r"C:\Windows\Fonts\arialbd.ttf",
        }
        spec_path = self.p("spec.json")
        with open(spec_path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh)

        res = fp.run_plan_layout(
            self.cfg,
            layout_mode="main",
            panel_specs=[f"{panel}:type=diagram"],
            page_size_pt=(400.0, 400.0),
            reflow_specs=[spec_path],
        )
        self.assertTrue(res["feasible"], res)
        self.assertTrue(res.get("reflow_aware"))
        entry = res["panels"][0]
        # The delivered PDF's aspect is 2.0; the source cell's is 3.0.
        self.assertAlmostEqual(entry["natural_aspect"], 3.0, places=6)
        self.assertAlmostEqual(entry["w_pt"] / entry["h_pt"], 3.0, places=4)

    def test_a_panel_without_a_matching_spec_is_refused(self) -> None:
        panel = write_rect_page(self.p("panel.pdf"), (200.0, 100.0), [(10.0, 10.0, 190.0, 90.0)])
        spec = {
            "spec_version": 1,
            "source_pdf": self.p("other_source.pdf"),
            "source_page": 0,
            "source_cell_td": [0.0, 0.0, 300.0, 100.0],
            "prune_rects_td": [],
            "output_pdf": self.p("other.reflow.pdf"),
            "audit_json": self.p("other.reflow.json"),
            "scratch_root": self.root,
            "font_regular_ttf": r"C:\Windows\Fonts\arial.ttf",
            "font_bold_ttf": r"C:\Windows\Fonts\arialbd.ttf",
        }
        spec_path = self.p("spec.json")
        with open(spec_path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh)
        with self.assertRaises(ValueError) as ctx:
            fp.run_plan_layout(
                self.cfg,
                layout_mode="main",
                panel_specs=[f"{panel}:type=diagram"],
                page_size_pt=(400.0, 400.0),
                reflow_specs=[spec_path],
            )
        self.assertIn("REFLOW-AWARE REFUSED", str(ctx.exception))


class DuplicatePanelBasename(_Tmp):
    """Two panels that resolve to the SAME reflow spec are a hard error."""

    def _spec(self, stem: str):
        spec = {
            "spec_version": 1,
            "source_pdf": self.p(f"{stem}.pdf"),
            "source_page": 0,
            "source_cell_td": [0.0, 0.0, 300.0, 100.0],
            "prune_rects_td": [],
            "output_pdf": self.p(f"{stem}.reflow.pdf"),
            "audit_json": self.p(f"{stem}.reflow.json"),
            "scratch_root": self.root,
            "font_regular_ttf": r"C:\Windows\Fonts\arial.ttf",
            "font_bold_ttf": r"C:\Windows\Fonts\arialbd.ttf",
        }
        path = self.p("spec.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh)
        return path

    def _panel(self, sub: str) -> str:
        d = os.path.join(self.root, sub)
        os.makedirs(d, exist_ok=True)
        return write_rect_page(os.path.join(d, "panel.pdf"), (200.0, 100.0), [(10.0, 10.0, 190.0, 90.0)])

    def test_planner_refuses_two_panels_with_the_same_spec(self) -> None:
        """The planner must not let the second panel inherit the first's aspect."""
        spec_path = self._spec("panel")
        a = self._panel("dir_a")
        b = self._panel("dir_b")
        with self.assertRaises(ValueError) as ctx:
            fp.run_plan_layout(
                self.cfg,
                layout_mode="main",
                panel_specs=[f"{a}:type=diagram", f"{b}:type=diagram"],
                page_size_pt=(400.0, 400.0),
                reflow_specs=[spec_path],
            )
        self.assertIn("duplicate panel basename", str(ctx.exception).lower())

    def test_orchestrator_refuses_two_panels_with_the_same_spec(self) -> None:
        spec_path = self._spec("panel")
        a = self._panel("dir_a")
        b = self._panel("dir_b")
        layout = _orch_layout([{"index": 0, "pdf": a}, {"index": 1, "pdf": b}])
        layout_path = self.p("plan.json")
        with open(layout_path, "w", encoding="utf-8") as fh:
            json.dump(layout, fh)
        rc = _run_orchestrator(self, layout_path, [spec_path])
        self.assertEqual(rc, 2)
        report = json.load(open(self.p("report.json"), encoding="utf-8"))
        self.assertTrue(
            any("duplicate panel basename" in e.lower() for e in report["errors"]),
            report["errors"],
        )


class ReflowEngineRefusalIsRead(_Tmp):
    """The engine PRINTS its refusal; the orchestrator must READ it."""

    def _real_gate_text(self, *, locked: bool, decouple: bool) -> str:
        """The REAL engine's gate refusal text, produced by the REAL engine."""
        spec = {
            "aspect_lock": locked,
            "allow_decouple_axes": decouple,
            "aspect_tolerance": 0.02,
            "data_aspect": "free",
            "source_frame_td": [0.0, 0.0, 100.0, 100.0],
            "target_frame_td": [0.0, 0.0, 100.0, 50.0],
        }
        aff = r03.compute_affine(spec)
        with self.assertRaises(r03.GateError) as ctx:
            r03.run_gates(spec, aff, None, [])
        return str(ctx.exception)

    def test_the_real_aspect_refusal_is_detected(self) -> None:
        text = self._real_gate_text(locked=True, decouple=False)
        self.assertIn("aspect_lock is ON", text)
        self.assertTrue(
            fp._reflow_output_is_aspect_refusal(f"GATE REFUSED: {text}"),
            text,
        )

    def test_a_non_aspect_refusal_is_not_mistaken_for_one(self) -> None:
        self.assertFalse(
            fp._reflow_output_is_aspect_refusal("GATE REFUSED: D2 data circle detected: [...]")
        )
        self.assertFalse(fp._reflow_output_is_aspect_refusal(""))
        self.assertFalse(fp._reflow_output_is_aspect_refusal(None))

    def test_every_printed_refusal_prefix_is_surfaced(self) -> None:
        """The engine prints several refusal kinds; all must reach the report."""
        for prefix, tail in (
            ("GATE REFUSED:", "aspect_lock is ON and anisotropy 0.5 > tolerance 0.02"),
            ("LABEL GAP REFUSED:", "-2.744757 < 1.5"),
            ("STROKE ACK REQUIRED:", "the stroke re-tier is not acknowledged"),
            ("SPEC ERROR:", "output_pdf must live under scratch_root"),
            ("EMIT ERROR:", "the emitter failed"),
            ("TEXT ERROR:", "the text plan failed"),
            ("REFUSED:", "a gate fired; nothing was written."),
        ):
            reason = fp._reflow_output_refusal_reason(f"noise\n{prefix} {tail}\n")
            self.assertIsNotNone(reason, prefix)
            self.assertTrue(reason.startswith(prefix), (prefix, reason))
            self.assertIn(tail.split(";")[0].strip(), reason, prefix)

    def test_a_specific_prefix_wins_over_the_generic_summary(self) -> None:
        text = (
            "GATE REFUSED: aspect_lock is ON and anisotropy 0.5 > tolerance 0.02\n"
            "REFUSED: a gate fired; nothing was written.\n"
        )
        reason = fp._reflow_output_refusal_reason(text)
        self.assertIn("aspect_lock is ON", reason)
        self.assertTrue(fp._reflow_output_is_aspect_refusal(text))

    def test_the_refusal_message_quotes_the_engine_reason(self) -> None:
        """The orchestrator error must carry the engine's REAL reason."""
        text = self._real_gate_text(locked=True, decouple=False)
        msg = fp._reflow_build_refusal_message(2, f"GATE REFUSED: {text}")
        self.assertIn("exited 2", msg)
        self.assertIn("aspect_lock is ON", msg)
        self.assertNotEqual(msg.strip(), "REFUSED: the reflow build exited 2; nothing was committed.")


class ReflowOrchestratorLadder(_Tmp):
    """The orchestrator's ladder, the decoupled retry and the 0.40 ceiling."""

    def setUp(self) -> None:
        super().setUp()
        self._orig_attempt = fp._orchestrator_run_attempt

    def tearDown(self) -> None:
        fp._orchestrator_run_attempt = self._orig_attempt
        super().tearDown()

    def _stub(self, handler):
        calls = []

        def fake(spec, cfg, *, cell_w, cell_h):
            calls.append({
                "allow_decouple_axes": bool(spec.get("allow_decouple_axes")),
                "tick_size_pt": float(spec.get("tick_size_pt")),
                "target_w_pt": float(spec.get("target_w_pt")),
                "target_h_pt": float(spec.get("target_h_pt")),
            })
            return handler(spec, cfg, cell_w, cell_h)

        fp._orchestrator_run_attempt = fake
        return calls

    def _aspect_text(self) -> str:
        spec = {
            "aspect_lock": True,
            "allow_decouple_axes": False,
            "aspect_tolerance": 0.02,
            "data_aspect": "free",
            "source_frame_td": [0.0, 0.0, 100.0, 100.0],
            "target_frame_td": [0.0, 0.0, 100.0, 50.0],
        }
        aff = r03.compute_affine(spec)
        try:
            r03.run_gates(spec, aff, None, [])
        except r03.GateError as exc:
            return f"GATE REFUSED: {exc}"
        raise AssertionError("the engine gate was expected to refuse")

    def _plan_and_spec(self, cell=(300.0, 150.0), print_width=528.0):
        panel = write_rect_page(self.p("panel.pdf"), (300.0, 150.0), [(10.0, 10.0, 290.0, 140.0)])
        layout = _orch_layout(
            [{"index": 0, "pdf": panel, "w_pt": cell[0], "h_pt": cell[1]}],
            print_width=print_width,
        )
        layout_path = self.p("plan.json")
        with open(layout_path, "w", encoding="utf-8") as fh:
            json.dump(layout, fh)
        spec = {
            "spec_version": 1,
            "source_pdf": panel,
            "source_page": 0,
            "source_cell_td": [0.0, 0.0, 200.0, 100.0],
            "prune_rects_td": [],
            "output_pdf": self.p("panel.reflow.pdf"),
            "audit_json": self.p("panel.reflow.json"),
            "scratch_root": self.root,
            "font_regular_ttf": r"C:\Windows\Fonts\arial.ttf",
            "font_bold_ttf": r"C:\Windows\Fonts\arialbd.ttf",
        }
        spec_path = self.p("spec.json")
        with open(spec_path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh)
        return layout_path, spec_path

    def test_an_aspect_refusal_takes_the_decoupled_path(self) -> None:
        """The controlled-anisotropy branch must actually be reachable."""
        layout_path, spec_path = self._plan_and_spec()
        text = self._aspect_text()

        def handler(spec, cfg, cell_w, cell_h):
            if spec.get("allow_decouple_axes"):
                _write_attempt_artefacts(spec, anisotropy=0.10)
                return _result(
                    engine_ok=True,
                    gate_committed=True,
                    pdf=str(spec["output_pdf"]),
                    gated_pdf=fp._reflow_gate_target(str(spec["output_pdf"])),
                    audit_json=str(spec["audit_json"]),
                    anisotropy=0.10,
                )
            return _result(
                refusal=f"REFUSED: the reflow build exited 2; nothing was committed. "
                        f"Engine reason: {text.split('GATE REFUSED: ', 1)[1]}",
                engine_output=text,
                aspect_refusal=fp._reflow_output_is_aspect_refusal(text),
            )

        calls = self._stub(handler)
        rc = _run_orchestrator(self, layout_path, [spec_path])
        self.assertEqual(rc, 0, _orch_report(self))
        self.assertTrue(any(c["allow_decouple_axes"] for c in calls), calls)
        entry = _orch_report(self)["panels"][0]
        self.assertEqual(entry["status"], "OK")
        self.assertEqual(entry["ladder"][0]["used"], "decoupled")

    def test_the_anisotropy_ceiling_is_enforced_on_the_decoupled_path(self) -> None:
        layout_path, spec_path = self._plan_and_spec()
        text = self._aspect_text()

        def handler(spec, cfg, cell_w, cell_h):
            if spec.get("allow_decouple_axes"):
                _write_attempt_artefacts(spec, anisotropy=0.53)
                return _result(
                    engine_ok=True,
                    gate_committed=True,
                    pdf=str(spec["output_pdf"]),
                    gated_json=None,
                    gated_pdf=fp._reflow_gate_target(str(spec["output_pdf"])),
                    audit_json=str(spec["audit_json"]),
                    anisotropy=0.53,
                )
            return _result(
                refusal="REFUSED: the reflow build exited 2; nothing was committed.",
                engine_output=text,
                aspect_refusal=fp._reflow_output_is_aspect_refusal(text),
            )

        self._stub(handler)
        rc = _run_orchestrator(self, layout_path, [spec_path])
        self.assertEqual(rc, 2)
        report = _orch_report(self)
        entry = report["panels"][0]
        self.assertEqual(entry["status"], "FAILED")
        self.assertIn("0.40 ceiling", entry["error"])
        self.assertIn("anisotropy 0.530000", entry["error"])

    def test_the_ladder_walks_on_a_non_aspect_engine_refusal(self) -> None:
        """A non-aspect refusal must NOT stop the ladder at the first rung."""
        layout_path, spec_path = self._plan_and_spec()

        def handler(spec, cfg, cell_w, cell_h):
            return _result(
                refusal="REFUSED: the reflow build exited 2; nothing was committed. "
                        "Engine reason: D2 data circle detected: [...]",
                engine_output="GATE REFUSED: D2 data circle detected: [...]",
                aspect_refusal=False,
            )

        calls = self._stub(handler)
        rc = _run_orchestrator(self, layout_path, [spec_path])
        self.assertEqual(rc, 2)
        entry = _orch_report(self)["panels"][0]
        self.assertEqual([a["tick_size_pt"] for a in entry["ladder"]], [8.0, 7.0, 6.0])
        # 3 ladder rungs + the 2 bounded minimum-cell probes.
        self.assertEqual(len(calls), 5)
        self.assertIn("D2 data circle", entry["error"])

    def test_the_not_realizable_verdict_is_reported(self) -> None:
        """A panel whose minimum outer cell does not fit the row is told so."""
        layout_path, spec_path = self._plan_and_spec(cell=(300.0, 150.0), print_width=220.0)

        def handler(spec, cfg, cell_w, cell_h):
            # The panel only fits once the cell is wide enough.
            overflow = {"right": 1.0} if cell_w < 400.0 else {}
            _write_attempt_artefacts(spec, anisotropy=0.0)
            return _result(
                engine_ok=True,
                gate_committed=True,
                pdf=str(spec["output_pdf"]),
                gated_pdf=fp._reflow_gate_target(str(spec["output_pdf"])),
                audit_json=str(spec["audit_json"]),
                overflow=overflow,
                anisotropy=0.0,
            )

        self._stub(handler)
        rc = _run_orchestrator(self, layout_path, [spec_path])
        self.assertEqual(rc, 2)
        entry = _orch_report(self)["panels"][0]
        self.assertEqual(entry["status"], "FAILED")
        self.assertEqual(entry["verdict"], fp.REFLOW_NOT_IN_ROW_VERDICT)
        self.assertTrue(entry["isolated_minimum_outer_cell"]["found"])


class ReflowOrchestratorOutDir(_Tmp):
    """`--out-dir` must never leave a stale artefact under the final name."""

    def setUp(self) -> None:
        super().setUp()
        self._orig_attempt = fp._orchestrator_run_attempt

    def tearDown(self) -> None:
        fp._orchestrator_run_attempt = self._orig_attempt
        super().tearDown()

    def _plan_and_spec(self):
        panel = write_rect_page(self.p("panel.pdf"), (300.0, 150.0), [(10.0, 10.0, 290.0, 140.0)])
        layout = _orch_layout([{"index": 0, "pdf": panel}])
        layout_path = self.p("plan.json")
        with open(layout_path, "w", encoding="utf-8") as fh:
            json.dump(layout, fh)
        spec = {
            "spec_version": 1,
            "source_pdf": panel,
            "source_page": 0,
            "source_cell_td": [0.0, 0.0, 200.0, 100.0],
            "prune_rects_td": [],
            "output_pdf": self.p("panel.reflow.pdf"),
            "audit_json": self.p("panel.reflow.json"),
            "scratch_root": self.root,
            "font_regular_ttf": r"C:\Windows\Fonts\arial.ttf",
            "font_bold_ttf": r"C:\Windows\Fonts\arialbd.ttf",
        }
        spec_path = self.p("spec.json")
        with open(spec_path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh)
        return layout_path, spec_path

    def _failing_stub(self):
        def handler(spec, cfg, cell_w, cell_h):
            _write_attempt_artefacts(spec, anisotropy=0.0)
            return _result(
                engine_ok=True,
                gate_committed=True,
                pdf=str(spec["output_pdf"]),
                gated_pdf=fp._reflow_gate_target(str(spec["output_pdf"])),
                audit_json=str(spec["audit_json"]),
                overflow={"right": 1.0},
                anisotropy=0.0,
            )

        fp._orchestrator_run_attempt = handler

    def test_an_existing_target_is_backed_up_and_removed_on_failure(self) -> None:
        layout_path, spec_path = self._plan_and_spec()
        out_dir = os.path.join(self.root, "out")
        os.makedirs(out_dir, exist_ok=True)
        sentinel = os.path.join(out_dir, "panel.pdf")
        with open(sentinel, "wb") as fh:
            fh.write(b"SENTINEL")
        self._failing_stub()
        rc = _run_orchestrator(self, layout_path, [spec_path], out_dir=out_dir)
        self.assertEqual(rc, 2)
        report = _orch_report(self)
        entry = report["panels"][0]
        self.assertTrue(entry["backed_up"], entry)
        backup = entry["backed_up"][0]
        self.assertTrue(os.path.isfile(backup))
        with open(backup, "rb") as fh:
            self.assertEqual(fh.read(), b"SENTINEL")
        self.assertFalse(os.path.exists(sentinel), "a stale artefact must not survive")
        self.assertEqual(entry["out_dir_state"]["remaining_under_final_names"], [])

    def test_a_failed_run_leaves_no_probe_artefact_behind(self) -> None:
        layout_path, spec_path = self._plan_and_spec()
        out_dir = os.path.join(self.root, "out")
        os.makedirs(out_dir, exist_ok=True)
        self._failing_stub()
        rc = _run_orchestrator(self, layout_path, [spec_path], out_dir=out_dir)
        self.assertEqual(rc, 2)
        leftovers = [n for n in os.listdir(out_dir) if n.startswith(".panel.")]
        self.assertEqual(leftovers, [], leftovers)
        self.assertNotIn("panel.pdf", os.listdir(out_dir))

    def test_a_successful_run_promotes_the_artefact_and_the_compose_spec(self) -> None:
        layout_path, spec_path = self._plan_and_spec()
        out_dir = os.path.join(self.root, "out")
        os.makedirs(out_dir, exist_ok=True)

        def handler(spec, cfg, cell_w, cell_h):
            _write_attempt_artefacts(spec, anisotropy=0.0)
            return _result(
                engine_ok=True,
                gate_committed=True,
                pdf=str(spec["output_pdf"]),
                gated_pdf=fp._reflow_gate_target(str(spec["output_pdf"])),
                audit_json=str(spec["audit_json"]),
                anisotropy=0.0,
            )

        fp._orchestrator_run_attempt = handler
        rc = _run_orchestrator(self, layout_path, [spec_path], out_dir=out_dir)
        self.assertEqual(rc, 0, _orch_report(self))
        final = os.path.join(out_dir, "panel.pdf")
        self.assertTrue(os.path.isfile(final))
        report = _orch_report(self)
        self.assertEqual(report["panels"][0]["output_pdf"], final)
        compose_path = report["compose_spec"]
        self.assertTrue(compose_path and os.path.isfile(compose_path))
        with open(compose_path, encoding="utf-8") as fh:
            compose_spec = json.load(fh)
        self.assertEqual(compose_spec["panels"][0]["pdf"], final)
        self.assertEqual(
            [n for n in os.listdir(out_dir) if n.startswith(".panel.")], []
        )


class AnisotropyWaiverIsReadBack(_Tmp):
    """A plate COMMITTED with a waiver must re-verify on its own."""

    def _panel(self) -> str:
        return write_rect_page(self.p("P1.pdf"), (100.0, 50.0), [(10.0, 10.0, 90.0, 40.0)])

    def _audit(self, name: str, anisotropy: float) -> None:
        with open(self.p(name), "w", encoding="utf-8") as fh:
            json.dump({"affine": {"sx": 1.0, "sy": 0.5, "anisotropy": anisotropy}}, fh)

    def _manifest(self, panel_pdf: str, waivers):
        return {
            "version": "1.3.2",
            "layout_mode": "main",
            "page_size_pt": [200.0, 100.0],
            "margin_pt": 5.0,
            "print_width_pt": 190.0,
            "panels": [{
                "index": 0,
                "pdf": panel_pdf,
                "panel_type": "plot",
                "x_pt": 10.0,
                "y_pt": 10.0,
                "w_pt": 100.0,
                "h_pt": 50.0,
                "rect_td": [10.0, 10.0, 110.0, 60.0],
            }],
            "rows": [],
            "labels": [],
            "anisotropy_waivers": waivers,
        }

    def test_the_manifest_waiver_is_read_back_by_verify(self) -> None:
        panel = self._panel()
        self._audit("P1.audit.json", 0.526099)
        manifest = self._manifest(panel, [{"stem": "P1", "reason": "the source panel is stretched"}])
        manifest_path = self.p("plate.layout.json")
        with open(manifest_path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh)
        res = fp.run_verify(self.p("P1.pdf"), self.cfg, layout_manifest=manifest_path)
        aniso_errors = [e for e in res["errors"] if "[ANISOTROPY]" in e]
        self.assertEqual(aniso_errors, [], aniso_errors)
        self.assertTrue([w for w in res["warnings"] if "[WAIVED]" in w], res["warnings"])

    def test_without_the_waiver_the_panel_is_blocked(self) -> None:
        panel = self._panel()
        self._audit("P1.audit.json", 0.526099)
        manifest = self._manifest(panel, [])
        manifest_path = self.p("plate.layout.json")
        with open(manifest_path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh)
        res = fp.run_verify(self.p("P1.pdf"), self.cfg, layout_manifest=manifest_path)
        self.assertTrue([e for e in res["errors"] if "[ANISOTROPY]" in e], res["errors"])

    def test_a_cli_waiver_still_works(self) -> None:
        panel = self._panel()
        self._audit("P1.audit.json", 0.526099)
        manifest = self._manifest(panel, [])
        manifest_path = self.p("plate.layout.json")
        with open(manifest_path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh)
        res = fp.run_verify(
            self.p("P1.pdf"),
            self.cfg,
            layout_manifest=manifest_path,
            waive_anisotropy=["P1:the source panel is stretched"],
        )
        self.assertEqual([e for e in res["errors"] if "[ANISOTROPY]" in e], [])

    def test_the_verify_subparser_accepts_the_waiver_flag(self) -> None:
        parser = fp.build_parser()
        args = parser.parse_args([
            "verify", self.p("P1.pdf"), "--output", self.p("out.json"),
            "--waive-anisotropy", "P1:the source panel is stretched",
        ])
        self.assertEqual(args.waive_anisotropy, ["P1:the source panel is stretched"])

    def test_a_malformed_manifest_waiver_is_ignored(self) -> None:
        panel = self._panel()
        self._audit("P1.audit.json", 0.526099)
        manifest = self._manifest(panel, [{"stem": "P1"}, {"reason": "no stem"}, "junk"])
        self.assertEqual(fp._manifest_anisotropy_waivers(manifest), {})


class AnisotropyWaiverParseIsFailClosed(_Tmp):
    """A malformed `--waive-anisotropy` must never switch the audit OFF."""

    def _panel(self) -> str:
        return write_rect_page(self.p("P1.pdf"), (100.0, 50.0), [(10.0, 10.0, 90.0, 40.0)])

    def _audit(self, anisotropy: float) -> None:
        with open(self.p("P1.audit.json"), "w", encoding="utf-8") as fh:
            json.dump({"affine": {"sx": 1.0, "sy": 0.5, "anisotropy": anisotropy}}, fh)

    def _manifest_path(self, panel_pdf: str) -> str:
        manifest = {
            "version": "1.3.2",
            "layout_mode": "main",
            "page_size_pt": [200.0, 100.0],
            "margin_pt": 5.0,
            "print_width_pt": 190.0,
            "panels": [{
                "index": 0,
                "pdf": panel_pdf,
                "panel_type": "plot",
                "x_pt": 10.0,
                "y_pt": 10.0,
                "w_pt": 100.0,
                "h_pt": 50.0,
                "rect_td": [10.0, 10.0, 110.0, 60.0],
            }],
            "rows": [],
            "labels": [],
            "anisotropy_waivers": [],
        }
        path = self.p("plate.layout.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh)
        return path

    def _verify(self, manifest_path: str, waive):
        return fp.run_verify(
            self.p("P1.pdf"),
            self.cfg,
            layout_manifest=manifest_path,
            waive_anisotropy=waive,
        )

    def test_a_malformed_waiver_cannot_silence_the_audit(self) -> None:
        """The parse error is an error AND the audit still runs: a plate that
        should be BLOCKED can no longer pass with `audited: false`."""
        panel = self._panel()
        self._audit(0.526099)
        manifest_path = self._manifest_path(panel)
        for bad in (["P1"], ["P1:"], [":"], ["P1:a valid reason", "P2"]):
            with self.subTest(waive=bad):
                res = self._verify(manifest_path, bad)
                self.assertTrue(
                    [e for e in res["errors"] if "[ANISOTROPY-WAIVER]" in e],
                    res["errors"],
                )
                self.assertTrue(
                    [e for e in res["errors"] if "[ANISOTROPY]" in e],
                    res["errors"],
                )
                self.assertTrue(
                    res["reflow_anisotropy"]["audited"], res["reflow_anisotropy"]
                )
                # The nested audit payload must not hide the parse failure
                # either: a consumer reading only `reflow_anisotropy` has to see
                # that no CLI waiver was applied.
                self.assertTrue(
                    [
                        e for e in res["reflow_anisotropy"]["errors"]
                        if "[ANISOTROPY-WAIVER]" in e
                    ],
                    res["reflow_anisotropy"],
                )
                self.assertEqual(res["status"], "FAIL")

    def test_a_well_formed_waiver_still_waives(self) -> None:
        panel = self._panel()
        self._audit(0.526099)
        manifest_path = self._manifest_path(panel)
        res = self._verify(manifest_path, ["P1:the source panel is stretched"])
        self.assertEqual(
            [e for e in res["errors"] if "[ANISOTROPY" in e], [], res["errors"]
        )
        self.assertTrue([w for w in res["warnings"] if "[WAIVED]" in w], res["warnings"])


class EngineOutputCapture(_Tmp):
    """The engine PRINTS its refusal: the capture must keep it, and a console
    that cannot encode what was printed must never replace the engine's REAL
    exception."""

    def test_the_printed_refusal_is_captured_and_returned(self) -> None:
        def main_fn(argv):
            print("engine noise")
            print(
                "GATE REFUSED: aspect_lock is ON and anisotropy 0.5 > tolerance 0.02",
                file=sys.stderr,
            )
            return 2

        rc, captured = fp._run_reflow_engine_capturing(main_fn, ["--spec", "x.json"])
        self.assertEqual(rc, 2)
        self.assertIn("engine noise", captured)
        self.assertTrue(fp._reflow_output_is_aspect_refusal(captured), captured)

    def test_a_console_that_cannot_encode_never_masks_the_engine_exception(self) -> None:
        class _CharmapConsole:
            """A console that raises on a character it cannot encode."""

            def __init__(self) -> None:
                self.writes = []

            def write(self, text):
                text.encode("cp1252")  # raises UnicodeEncodeError on U+2212
                self.writes.append(text)
                return len(text)

            def flush(self):
                pass

        def main_fn(argv):
            print("GATE REFUSED: aspect_lock is ON and anisotropy \u22120.5 > tolerance 0.02")
            raise ValueError("ENGINE BOOM")

        out_console, err_console = _CharmapConsole(), _CharmapConsole()
        with mock.patch.object(sys, "stdout", out_console), mock.patch.object(
            sys, "stderr", err_console
        ):
            with self.assertRaises(ValueError) as ctx:
                fp._run_reflow_engine_capturing(main_fn, [])
        self.assertEqual(str(ctx.exception), "ENGINE BOOM")
        # The echo degraded instead of exploding.
        self.assertEqual(len(out_console.writes), 1, out_console.writes)
        self.assertNotIn("\u2212", out_console.writes[0])
        self.assertIn("\\u2212", out_console.writes[0])


class OrchestratorReadsTheEngineOutput(ReflowOrchestratorLadder):
    """The decoupled retry must hang off what the engine PRINTED.

    Every other orchestrator test stubs `_orchestrator_run_attempt`, so the
    wiring `_run_reflow_chain` -> `ReflowRefusal.engine_output` ->
    `res["aspect_refusal"]` had NO coverage: reverting it left the whole suite
    green.  Only the ENGINE is replaced here, so the real attempt code runs.
    """

    def setUp(self) -> None:
        super().setUp()
        self._orig_chain = fp._run_reflow_chain
        self.chain_calls = []

    def tearDown(self) -> None:
        fp._run_reflow_chain = self._orig_chain
        super().tearDown()

    def _engine(self, engine_output: str, *, anisotropy: float = 0.10):
        def chain(
            spec_path,
            cfg,
            *,
            spec_dict=None,
            overrides=None,
            layout_mode=None,
            layout_manifest=None,
        ):
            spec = dict(spec_dict or {})
            self.chain_calls.append({
                "allow_decouple_axes": bool(spec.get("allow_decouple_axes")),
                "tick_size_pt": float(spec.get("tick_size_pt", 0.0)),
            })
            if not spec.get("allow_decouple_axes"):
                raise fp.ReflowRefusal(
                    "REFUSED: the reflow build exited 2; nothing was committed.",
                    engine_output=engine_output,
                )
            _write_attempt_artefacts(spec, anisotropy=anisotropy)
            return {
                "output_pdf": str(spec["output_pdf"]),
                "gated_pdf": fp._reflow_gate_target(str(spec["output_pdf"])),
                "audit_json": str(spec["audit_json"]),
                "gate_decision": "COMMITTED",
                "errors": [],
            }

        fp._run_reflow_chain = chain

    def test_the_real_attempt_reads_the_printed_aspect_refusal(self) -> None:
        layout_path, spec_path = self._plan_and_spec()
        self._engine(self._aspect_text())
        rc = _run_orchestrator(self, layout_path, [spec_path])
        self.assertEqual(rc, 0, _orch_report(self))
        self.assertTrue(
            any(c["allow_decouple_axes"] for c in self.chain_calls), self.chain_calls
        )
        entry = _orch_report(self)["panels"][0]
        self.assertEqual(entry["status"], "OK")
        self.assertEqual(entry["ladder"][0]["used"], "decoupled")

    def test_the_attempt_marks_only_a_real_aspect_refusal(self) -> None:
        for text, expected in (
            (self._aspect_text(), True),
            ("GATE REFUSED: D2 data circle detected: [...]", False),
            ("", False),
        ):
            with self.subTest(text=text[:48]):
                self.chain_calls = []
                self._engine(text)
                spec = {
                    "output_pdf": self.p("attempt.pdf"),
                    "audit_json": self.p("attempt.audit.json"),
                    "allow_decouple_axes": False,
                    "tick_size_pt": 8.0,
                }
                res = fp._orchestrator_run_attempt(
                    spec, self.cfg, cell_w=300.0, cell_h=150.0
                )
                self.assertFalse(res["engine_ok"])
                self.assertEqual(res["engine_output"], text)
                self.assertEqual(res["aspect_refusal"], expected)


class OrchestratorPanelOverflowField(ReflowOrchestratorLadder):
    """The panel-level `overflow_pt` must describe the FINAL attempt."""

    def test_a_successful_rung_clears_an_earlier_overflow(self) -> None:
        layout_path, spec_path = self._plan_and_spec()

        def handler(spec, cfg, cell_w, cell_h):
            rung = float(spec.get("tick_size_pt"))
            overflow = {"left": 0.9107} if rung > 7.0 else {}
            _write_attempt_artefacts(spec, anisotropy=0.0)
            return _result(
                engine_ok=True,
                gate_committed=True,
                pdf=str(spec["output_pdf"]),
                gated_pdf=fp._reflow_gate_target(str(spec["output_pdf"])),
                audit_json=str(spec["audit_json"]),
                overflow=overflow,
                anisotropy=0.0,
            )

        self._stub(handler)
        rc = _run_orchestrator(self, layout_path, [spec_path])
        self.assertEqual(rc, 0, _orch_report(self))
        entry = _orch_report(self)["panels"][0]
        self.assertEqual(entry["status"], "OK")
        self.assertEqual(entry["tick_size_pt"], 7.0)
        self.assertEqual(entry["overflow_pt"], {})
        # The per-rung numbers are still reported.
        self.assertEqual(entry["ladder"][0]["overflow_pt"], {"left": 0.9107})
        self.assertEqual(entry["ladder"][1]["overflow_pt"], {})


class OrchestratorDuplicatePanels(_Tmp):
    """Both duplicate guards must be REACHABLE, and both must block."""

    def setUp(self) -> None:
        super().setUp()
        self._orig_attempt = fp._orchestrator_run_attempt

    def tearDown(self) -> None:
        fp._orchestrator_run_attempt = self._orig_attempt
        super().tearDown()

    def _ok_stub(self) -> None:
        def handler(spec, cfg, cell_w, cell_h):
            _write_attempt_artefacts(spec, anisotropy=0.0)
            return _result(
                engine_ok=True,
                gate_committed=True,
                pdf=str(spec["output_pdf"]),
                gated_pdf=fp._reflow_gate_target(str(spec["output_pdf"])),
                audit_json=str(spec["audit_json"]),
                anisotropy=0.0,
            )

        fp._orchestrator_run_attempt = handler

    def _write_spec(self, name: str, **fields) -> str:
        spec = {
            "spec_version": 1,
            "source_page": 0,
            "source_cell_td": [0.0, 0.0, 200.0, 100.0],
            "prune_rects_td": [],
            "scratch_root": self.root,
            "font_regular_ttf": r"C:\Windows\Fonts\arial.ttf",
            "font_bold_ttf": r"C:\Windows\Fonts\arialbd.ttf",
        }
        spec.update(fields)
        path = self.p(name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh)
        return path

    def _layout_path(self, panels) -> str:
        path = self.p("plan.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(_orch_layout(panels), fh)
        return path

    def test_two_panels_sharing_a_basename_are_refused(self) -> None:
        """The `--out-dir` overwrite must be reported, not swallowed by the
        spec guard (two same-basename panels always resolve to one spec)."""
        d1 = os.path.join(self.root, "a")
        d2 = os.path.join(self.root, "b")
        os.makedirs(d1, exist_ok=True)
        os.makedirs(d2, exist_ok=True)
        p1 = write_rect_page(
            os.path.join(d1, "panel.pdf"), (300.0, 150.0), [(10.0, 10.0, 290.0, 140.0)]
        )
        p2 = write_rect_page(
            os.path.join(d2, "panel.pdf"), (300.0, 150.0), [(10.0, 10.0, 290.0, 140.0)]
        )
        spec_path = self._write_spec(
            "spec.json",
            source_pdf=p1,
            output_pdf=self.p("panel.reflow.pdf"),
            audit_json=self.p("panel.reflow.json"),
        )
        layout_path = self._layout_path([
            {"index": 0, "pdf": p1, "w_pt": 300.0, "h_pt": 150.0},
            {"index": 1, "pdf": p2, "w_pt": 300.0, "h_pt": 150.0},
        ])
        self._ok_stub()
        rc = _run_orchestrator(self, layout_path, [spec_path])
        self.assertEqual(rc, 2)
        report = _orch_report(self)
        self.assertEqual(report["status"], "BLOCKED")
        dupes = [e for e in report["errors"] if "Duplicate panel basename" in e]
        self.assertEqual(len(dupes), 1, report["errors"])
        self.assertIn("share the basename", dupes[0])
        self.assertIn("--out-dir", dupes[0])
        self.assertEqual(report["panels"][0]["status"], "OK")
        self.assertEqual(report["panels"][1]["status"], "FAILED")

    def test_two_panels_resolving_to_one_spec_are_refused(self) -> None:
        """Different basenames, ONE spec: the spec guard must still fire."""
        p1 = write_rect_page(self.p("P1.pdf"), (300.0, 150.0), [(10.0, 10.0, 290.0, 140.0)])
        p2 = write_rect_page(
            self.p("P1.audit.pdf"), (300.0, 150.0), [(10.0, 10.0, 290.0, 140.0)]
        )
        spec_out = os.path.join(self.root, "spec_out")
        os.makedirs(spec_out, exist_ok=True)
        spec_path = self._write_spec(
            "spec.json",
            source_pdf=p1,
            output_pdf=os.path.join(spec_out, "P1.pdf"),
            audit_json=os.path.join(spec_out, "P1.audit.json"),
        )
        layout_path = self._layout_path([
            {"index": 0, "pdf": p1, "w_pt": 300.0, "h_pt": 150.0},
            {"index": 1, "pdf": p2, "w_pt": 300.0, "h_pt": 150.0},
        ])
        self._ok_stub()
        rc = _run_orchestrator(self, layout_path, [spec_path])
        self.assertEqual(rc, 2)
        report = _orch_report(self)
        dupes = [e for e in report["errors"] if "Duplicate panel basename" in e]
        self.assertEqual(len(dupes), 1, report["errors"])
        self.assertIn("both resolve to the reflow spec", dupes[0])
        self.assertEqual(report["panels"][0]["status"], "OK")
        self.assertEqual(report["panels"][1]["status"], "FAILED")


class DefaultPlanLayoutIsUnchanged(_Tmp):
    """The DEFAULT `plan-layout` output is pinned (golden)."""

    def test_the_default_plan_layout_matches_the_golden_payload(self) -> None:
        a = write_rect_page(self.p("panel_a.pdf"), (200.0, 100.0), [(10.0, 10.0, 190.0, 90.0)])
        b = write_rect_page(self.p("panel_b.pdf"), (120.0, 160.0), [(10.0, 10.0, 110.0, 150.0)])
        c = write_rect_page(self.p("panel_c.pdf"), (240.0, 90.0), [(10.0, 10.0, 230.0, 80.0)])
        res = fp.run_plan_layout(
            self.cfg,
            layout_mode="main",
            panel_specs=[f"{a}:type=plot", f"{b}:type=diagram", f"{c}:type=plot"],
            page_size_pt=(600.0, 400.0),
            margin_pt=36.0,
        )
        text = json.dumps(res, indent=1, sort_keys=True, default=str)
        text = text.replace(json.dumps(self.root)[1:-1], "<ROOT>").replace(self.root, "<ROOT>")
        self.assertEqual(text, _DEFAULT_PLAN_LAYOUT_GOLDEN)


if __name__ == "__main__":
    unittest.main(verbosity=2)
