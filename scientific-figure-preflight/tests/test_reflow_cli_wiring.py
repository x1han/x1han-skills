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
"""Wiring tests for the `reflow-panel` subcommand and the reflow route.

These cover the host-CLI side of the v2.0 merge -- the parts that live in
`scripts/fig_preflight.py` rather than in the vendored engine:

* the pass-through flags of `reflow-panel` stay in lock-step with
  `r00_spec.add_cli_arguments` (including the ORDER of the two actions that
  share the `merge_superscripts` dest);
* the vendored engine is imported LAZILY, so a missing or broken
  `scripts/reflow/` cannot change `fig_preflight`'s import surface;
* the read-only source-shape probe really does refuse before anything is built;
* the route detector is read-only and its payload shape is exactly the four
  documented keys;
* `--route reflow-panel` without `--reflow-spec` is refused, because the engine
  needs caller-supplied frame rectangles this CLI cannot derive.

Run:  uv run tests/test_reflow_cli_wiring.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_SKILL = os.path.dirname(_HERE)
_SCRIPTS = os.path.join(_SKILL, "scripts")
sys.path.insert(0, _SCRIPTS)

import pikepdf  # noqa: E402

import fig_preflight as fp  # noqa: E402

ARIAL_TTF = r"C:\Windows\Fonts\arial.ttf"
ARIALBD_TTF = r"C:\Windows\Fonts\arialbd.ttf"


def _font(basefont: str) -> pikepdf.Dictionary:
    d = pikepdf.Dictionary()
    d["/Type"] = pikepdf.Name("/Font")
    d["/Subtype"] = pikepdf.Name("/Type1")
    d["/BaseFont"] = pikepdf.Name(basefont)
    d["/Encoding"] = pikepdf.Name("/WinAnsiEncoding")
    d["/FirstChar"] = 0
    d["/LastChar"] = 255
    d["/Widths"] = pikepdf.Array([500] * 256)
    return d


def write_pdf(path: str, content: bytes, *, basefont: str = "/Helvetica",
              forms=()) -> str:
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(200.0, 200.0))
    res = pikepdf.Dictionary()
    res["/Font"] = pikepdf.Dictionary({"/F1": _font(basefont)})
    if forms:
        xd = pikepdf.Dictionary()
        for name, body, fres in forms:
            d = pikepdf.Dictionary()
            d["/Type"] = pikepdf.Name("/XObject")
            d["/Subtype"] = pikepdf.Name("/Form")
            d["/BBox"] = pikepdf.Array([0, 0, 10, 10])
            if fres is not None:
                d["/Resources"] = fres
            xd[name] = pdf.make_stream(body, d)
        res["/XObject"] = xd
    page.obj["/Resources"] = res
    page.obj["/Contents"] = pdf.make_stream(content)
    pdf.save(path)
    pdf.close()
    return path


class _Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="rf_wiring_")
        self.root = self._tmp.name
        self.scratch = os.path.join(self.root, "scratch")
        os.makedirs(self.scratch, exist_ok=True)
        self.cfg = fp.load_profile(None)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def p(self, name: str) -> str:
        return os.path.join(self.root, name)


class PassThroughFlagParity(_Tmp):
    """`reflow-panel` must expose exactly the engine's own pass-through flags."""

    def _engine_parser(self):
        import argparse
        p = argparse.ArgumentParser(add_help=False)
        sys.path.insert(0, os.path.join(_SCRIPTS, "reflow"))
        import r00_spec as r00
        r00.add_cli_arguments(p)
        return p

    def _subparser(self):
        p = fp.build_parser()
        return next(
            a for a in p._subparsers._group_actions[0].choices.items()
            if a[0] == "reflow-panel"
        )[1]

    def test_dest_sets_match(self) -> None:
        eng = self._engine_parser()
        sub = self._subparser()
        eng_dests = [a.dest for a in eng._actions if a.dest != "help"]
        sub_dests = [a.dest for a in sub._actions if a.dest != "help"]
        # `-o/--output` (engine dest `output_pdf`) is re-declared as
        # `-o/--out-pdf` (tool dest `out_pdf`) so `--output` can keep its
        # tool-wide meaning (the JSON report path).
        self.assertIn("output_pdf", eng_dests)
        self.assertNotIn("output_pdf", sub_dests)
        self.assertIn("out_pdf", sub_dests)
        expected = [d for d in eng_dests if d not in ("spec", "output_pdf", "audit_json")]
        actual = [d for d in sub_dests if d in set(expected)]
        self.assertEqual(actual, expected)

    def test_option_strings_match(self) -> None:
        eng = self._engine_parser()
        sub = self._subparser()
        eng_opts = {
            o for a in eng._actions for o in a.option_strings
        } - {"-o", "--output", "--spec", "--audit-json", "-h", "--help"}
        sub_opts = {
            o for a in sub._actions for o in a.option_strings
        } - {"-o", "--out-pdf", "--spec", "--audit-json", "--output", "-h", "--help",
             "--scratch-root", "--layout-mode", "--layout-manifest", "--profile",
             # Minimal-spec inputs (ruling 3-A): host-only, read only when
             # `--spec` is absent, so they are deliberately not engine flags.
             "--source-pdf", "--source-page", "--font-regular-ttf",
             "--font-bold-ttf", "--target-w-pt", "--target-h-pt"}
        self.assertEqual(sub_opts, eng_opts)

    def test_merge_superscripts_default_is_none(self) -> None:
        """argparse resolves a shared dest's default from the FIRST action that
        declares it.  If `--no-merge-superscripts` came first, the engine would
        see `merge_superscripts=True` as a CLI override and silently override
        the spec."""
        sub = self._subparser()
        ns = sub.parse_args(["--spec", "x.json", "--output", "r.json"])
        self.assertIsNone(ns.merge_superscripts)
        self.assertIsNone(ns.aspect_lock)
        self.assertIsNone(ns.dry_run)
        self.assertEqual(fp._reflow_overrides(ns), {})

    def test_overrides_carry_only_supplied_flags(self) -> None:
        sub = self._subparser()
        ns = sub.parse_args([
            "--spec", "x.json", "--output", "r.json",
            "-o", self.p("out.pdf"), "--audit-json", self.p("a.json"),
            "--scratch-root", self.scratch,
            "--accept-stroke-retier", "--no-aspect-lock", "--marker-scale", "1.25",
        ])
        ov = fp._reflow_overrides(ns)
        self.assertEqual(ov["accept_stroke_retier"], True)
        self.assertEqual(ov["aspect_lock"], False)
        self.assertEqual(ov["marker_scale"], 1.25)
        self.assertEqual(os.path.normcase(ov["output_pdf"]), os.path.normcase(self.p("out.pdf")))
        self.assertEqual(os.path.normcase(ov["scratch_root"]), os.path.normcase(self.scratch))
        self.assertNotIn("spec", ov)
        self.assertNotIn("dry_run", ov)


class LazyImport(_Tmp):
    """Nothing may import the vendored engine at `fig_preflight` import time."""

    def test_no_engine_module_is_imported_by_importing_the_cli(self) -> None:
        # Discovery imports unrelated test modules too. Test the standalone entry point in a fresh process.
        import subprocess
        probe = ("import sys, json; sys.path.insert(0, sys.argv[1]); import fig_preflight; "
                 "print(json.dumps([m for m in sys.modules if m == 'reflow' or "
                 "m.startswith(('r0','v0','vcommon','reflow.'))]))")
        leaked = json.loads(subprocess.check_output(
            [sys.executable, "-c", probe, os.path.dirname(fp.__file__)], text=True))
        self.assertEqual(leaked, [], f"engine modules imported eagerly: {leaked}")

    def test_package_dir_points_at_the_vendored_engine(self) -> None:
        self.assertEqual(
            os.path.normcase(fp._reflow_package_dir()),
            os.path.normcase(os.path.join(_SCRIPTS, "reflow")),
        )

    def test_missing_package_raises_a_typed_refusal_not_an_import_error(self) -> None:
        orig = fp._reflow_package_dir
        fp._reflow_package_dir = lambda: os.path.join(self.root, "nope")
        try:
            with self.assertRaises(fp.ReflowEngineUnavailable) as ctx:
                fp._load_reflow_engine()
            self.assertIn("vendored reflow engine not found", str(ctx.exception))
        finally:
            fp._reflow_package_dir = orig

    def test_parser_still_builds_without_the_engine(self) -> None:
        orig = fp._reflow_package_dir
        fp._reflow_package_dir = lambda: os.path.join(self.root, "nope")
        try:
            self.assertIsNotNone(fp.build_parser())
        finally:
            fp._reflow_package_dir = orig


class SafetyGate(_Tmp):
    """The probe must refuse an unsupported source BEFORE anything is built."""

    def _spec(self, source_pdf: str, out_name: str = "out.pdf") -> str:
        spec = {
            "spec_version": 1,
            "source_pdf": source_pdf,
            "source_page": 0,
            "source_frame_td": [10.0, 10.0, 100.0, 100.0],
            "target_frame_td": [10.0, 10.0, 100.0, 100.0],
            "source_cell_td": [10.0, 10.0, 100.0, 100.0],
            "prune_rects_td": [],
            "output_pdf": os.path.join(self.scratch, out_name),
            "scratch_root": self.scratch,
            "font_regular_ttf": ARIAL_TTF,
            "font_bold_ttf": ARIALBD_TTF,
        }
        path = self.p(f"spec_{out_name}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh, indent=2)
        return path

    def test_unsupported_source_is_refused_and_nothing_is_written(self) -> None:
        src = write_pdf(
            self.p("unsupported.pdf"), b"/Fm0 Do",
            forms=[("/Fm0", b"q 1 0 0 1 5 5 cm 0 0 1 1 re f Q", None)],
        )
        spec_path = self._spec(src)
        rep_path = self.p("rep.json")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = fp.main(["reflow-panel", "--spec", spec_path, "--output", rep_path])
        self.assertNotEqual(rc, 0)
        self.assertFalse(os.path.exists(os.path.join(self.scratch, "out.pdf")))
        with open(rep_path, "r", encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertEqual(rep["gate_decision"], "BLOCKED")
        self.assertFalse(rep["committed"])
        self.assertIsNotNone(rep["probe"])
        self.assertFalse(rep["probe"]["supported"])
        codes = {f["code"] for f in rep["probe"]["findings"] if f["severity"] == "block"}
        self.assertIn("FORM_INTERNAL_CM", codes)
        self.assertIn("REFUSED", rep["error"])

    def test_output_outside_scratch_root_is_refused(self) -> None:
        src = write_pdf(self.p("ok.pdf"), b"q 0.5 w 0 0 10 10 re S Q")
        spec_path = self._spec(src)
        # Move the declared output outside the scratch root.
        with open(spec_path, "r", encoding="utf-8") as fh:
            spec = json.load(fh)
        spec["output_pdf"] = self.p("escape.pdf")
        with open(spec_path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh, indent=2)
        rep_path = self.p("rep_escape.json")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = fp.main(["reflow-panel", "--spec", spec_path, "--output", rep_path])
        self.assertNotEqual(rc, 0)
        self.assertFalse(os.path.exists(self.p("escape.pdf")))
        with open(rep_path, "r", encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertIn("output_pdf must live under scratch_root", rep["error"])


class RouteDetector(_Tmp):
    """Read-only detector: recommendation only, payload shape pinned."""

    def test_payload_shape(self) -> None:
        r = fp._route_payload(True, False, "because", None)
        self.assertEqual(sorted(r.keys()), ["reason", "recommended", "spec", "taken"])
        self.assertIs(r["recommended"], True)
        self.assertIs(r["taken"], False)
        self.assertEqual(r["reason"], "because")
        self.assertIsNone(r["spec"])

    def test_nonuniform_scale_uses_the_compose_metric(self) -> None:
        # compose refuses on abs(sx - sy) / max(|sx|, |sy|) > 0.02
        self.assertFalse(fp._panel_needs_nonuniform_scale(
            {"scale_x": 1.0, "scale_y": 1.0}, 0.02))
        self.assertFalse(fp._panel_needs_nonuniform_scale(
            {"scale_x": 1.0, "scale_y": 1.015}, 0.02))
        self.assertTrue(fp._panel_needs_nonuniform_scale(
            {"scale_x": 1.0, "scale_y": 1.05}, 0.02))
        # plan-layout places isotropically, so its payload can never trip this.
        self.assertFalse(fp._panel_needs_nonuniform_scale(
            {"scale": 0.5, "w_pt": 50.0, "h_pt": 25.0}, 0.02))
        self.assertFalse(fp._panel_needs_nonuniform_scale({}, 0.02))

    def test_forbidden_fallback_font_recommends_the_route(self) -> None:
        pdf = write_pdf(self.p("dejavu.pdf"), b"BT /F1 12 Tf 10 10 Td (A) Tj ET",
                        basefont="/DejaVuSans")
        rec, reason = fp._detect_reflow_route(self.cfg, [{"pdf": pdf}])
        self.assertTrue(rec)
        self.assertIn("DejaVu", reason)

    def test_whitelisted_font_does_not_recommend_the_route(self) -> None:
        pdf = write_pdf(self.p("arial.pdf"), b"BT /F1 12 Tf 10 10 Td (A) Tj ET",
                        basefont="/ArialMT")
        rec, reason = fp._detect_reflow_route(self.cfg, [{"pdf": pdf}])
        self.assertFalse(rec)
        self.assertEqual(reason, "no reflow trigger detected")

    def test_detector_never_mutates_the_pdf(self) -> None:
        pdf = write_pdf(self.p("readonly.pdf"), b"BT /F1 12 Tf 10 10 Td (A) Tj ET",
                        basefont="/DejaVuSans")
        with open(pdf, "rb") as fh:
            before = fh.read()
        fp._detect_reflow_route(self.cfg, [{"pdf": pdf}])
        with open(pdf, "rb") as fh:
            self.assertEqual(fh.read(), before)


class RouteRefusal(_Tmp):
    """`--route reflow-panel` without a spec must refuse, never guess."""

    def test_gate_route_without_spec_is_refused(self) -> None:
        pdf = write_pdf(self.p("gate_in.pdf"), b"q 0.5 w 0 0 10 10 re S Q")
        out = self.p("gate_out.pdf")
        rep_path = self.p("gate_rep.json")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = fp.main(["gate", pdf, "-o", out, "--route", "reflow-panel",
                          "--output", rep_path])
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(out))
        with open(rep_path, "r", encoding="utf-8") as fh:
            rep = json.load(fh)
        self.assertEqual(rep["gate_decision"], "BLOCKED")
        self.assertFalse(rep["route"]["taken"])
        self.assertIsNone(rep["route"]["spec"])
        self.assertIn("--reflow-spec", rep["route"]["reason"])


# --------------------------------------------------------------- happy path
#: The synthetic panel's frame, in TOP-DOWN page points.
_PANEL_W = _PANEL_H = 240.0
_FRAME = (60.0, 60.0, 180.0, 180.0)
_X_TICKS = (70.0, 90.0, 110.0, 130.0, 150.0, 170.0)
_Y_TICKS = (70.0, 90.0, 110.0, 130.0, 150.0, 170.0)


def write_panel_pdf(path: str) -> str:
    """A tiny four-spine panel the read-only probe reports SUPPORTED.

    Everything is expressed as raw content-stream ops: four spines, six
    bottom-spine x-ticks, six left-spine y-ticks, one strictly-interior data
    polyline and one BT block per tick label.  No `cm`, no ExtGState, no Form,
    no `Tc`/`Tw`/`Tr`, no `q`/`Q` inside a Form -- i.e. inside the declared
    source class.
    """
    fx0, fy0, fx1, fy1 = _FRAME

    def ty(v):                       # top-down -> PDF y
        return _PANEL_H - v

    ops = [b"0.5 w 0 0 0 RG 0 0 0 rg"]
    for (x0, y0, x1, y1) in ((fx0, fy0, fx1, fy0), (fx0, fy1, fx1, fy1),
                             (fx0, fy0, fx0, fy1), (fx1, fy0, fx1, fy1)):
        ops.append(f"{x0} {ty(y0)} m {x1} {ty(y1)} l S".encode())
    for x in _X_TICKS:
        ops.append(f"{x} {ty(fy1)} m {x} {ty(fy1 + 3.0)} l S".encode())
    for y in _Y_TICKS:
        ops.append(f"{fx0} {ty(y)} m {fx0 - 3.0} {ty(y)} l S".encode())
    ops.append(f"{70.0} {ty(150.0)} m {110.0} {ty(90.0)} l "
               f"{170.0} {ty(130.0)} l S".encode())
    for x in _X_TICKS:
        ops.append(b"BT /F1 8 Tf " +
                   f"{x - 4.0} {ty(fy1 + 12.0)} Td (0.0) Tj ET".encode())
    for y in _Y_TICKS:
        ops.append(b"BT /F1 8 Tf " +
                   f"{fx0 - 30.0} {ty(y + 3.0)} Td (0.0) Tj ET".encode())

    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(_PANEL_W, _PANEL_H))
    res = pikepdf.Dictionary()
    res["/Font"] = pikepdf.Dictionary({"/F1": _font("/ArialMT")})
    page.obj["/Resources"] = res
    page.obj["/Contents"] = pdf.make_stream(b"\n".join(ops))
    pdf.save(path)
    pdf.close()
    return path


def panel_spec(src: str, scratch: str) -> dict:
    fx0, fy0, fx1, fy1 = _FRAME
    return {
        "spec_version": 1,
        "source_pdf": src,
        "source_page": 0,
        "source_frame_td": [fx0, fy0, fx1, fy1],
        "target_frame_td": [fx0, fy0, fx1, fy1],
        "source_cell_td": [0.0, 0.0, _PANEL_W, _PANEL_H],
        "prune_rects_td": [],
        "output_pdf": os.path.join(scratch, "panel_reflow.pdf"),
        "scratch_root": scratch,
        "font_regular_ttf": ARIAL_TTF,
        "font_bold_ttf": ARIALBD_TTF,
        "audit_json": os.path.join(scratch, "panel_reflow.pdf.reflow.json"),
        "aspect_lock": False,
        "allow_decouple_axes": True,
        "accept_stroke_retier": True,
        "marker_inline": True,
        "merge_superscripts": False,
        "drop_gridlines": False,
        "dry_run": False,
        "out_page": "cell",
        "delivered_page_size_pt": [_PANEL_W, _PANEL_H],
        "tick_size_pt": 8.0,
        "script_size_pt": 6.0,
        "max_text_segments": 4,
        "superscript_rules": [],
    }


@unittest.skipUnless(os.path.isfile(ARIAL_TTF) and os.path.isfile(ARIALBD_TTF),
                     "the panel fixture needs the system Arial faces")
class ReflowPanelHappyPath(_Tmp):
    """The `reflow-panel` subcommand must actually COMMIT on a supported panel.

    Every other test in this file covers a refusal.  The one end-to-end success
    test used to live in `tests/test_reflow_junction.py`, which skips unless
    `REFLOW_JUNCTION_SPEC` is set, so a default run never built a panel through
    the subcommand at all.
    """

    def _run(self) -> dict:
        src = write_panel_pdf(self.p("panel_src.pdf"))
        spec_path = self.p("spec.json")
        with open(spec_path, "w", encoding="utf-8") as fh:
            json.dump(panel_spec(src, self.scratch), fh, indent=1)
        rep_path = self.p("rep.json")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = fp.main(["reflow-panel", "--spec", spec_path, "--output", rep_path])
        self.assertEqual(rc, 0, "reflow-panel must commit on a supported panel")
        with open(rep_path, "r", encoding="utf-8") as fh:
            return json.load(fh)

    def test_supported_panel_commits(self) -> None:
        rep = self._run()
        self.assertEqual(rep["subcommand"], "reflow-panel")
        self.assertEqual(rep["status"], "PASS")
        self.assertEqual(rep["gate_decision"], "COMMITTED")
        self.assertTrue(rep["committed"])
        self.assertEqual(rep["reflow"]["error_count"], 0)
        self.assertIsNone(rep["error"])

    def test_the_probe_ran_and_found_nothing_blocking(self) -> None:
        rep = self._run()
        self.assertTrue(rep["probe"]["supported"])
        blocking = [f for f in rep["probe"]["findings"]
                    if f["severity"] == "block"]
        self.assertEqual(blocking, [])
        self.assertEqual(rep["probe"]["counts"]["text_blocks"], 12)
        self.assertEqual(rep["probe"]["counts"]["paths"], 17)

    def test_both_artefacts_are_written_under_the_scratch_root(self) -> None:
        rep = self._run()
        self.assertTrue(os.path.isfile(rep["reflow"]["output_pdf"]))
        self.assertTrue(os.path.isfile(rep["reflow"]["gated_pdf"]))
        self.assertTrue(os.path.isfile(rep["reflow"]["audit_json"]))
        for key in ("output_pdf", "gated_pdf", "audit_json"):
            p = os.path.normcase(os.path.abspath(rep["reflow"][key]))
            root = os.path.normcase(os.path.abspath(self.scratch))
            self.assertTrue(p.startswith(root + os.sep), f"{key} escaped: {p}")


class Tier2FrameDerivation(_Tmp):
    """Tier 2: containment + tick stubs on two NON-OPPOSITE edges, fail-closed.

    The two refusal messages are asserted separately on purpose: on the measured
    corpus the real failure mode is ZERO candidates, and a caller told
    "ambiguous" while facing an empty candidate list cannot act on it.
    """

    def test_derives_the_frame_of_a_spine_panel(self) -> None:
        pdf = write_panel_pdf(self.p("panel.pdf"))
        frame, rep = fp._derive_source_frame_td(pdf, 0, [0.0, 0.0, _PANEL_W, _PANEL_H])
        self.assertEqual(rep["structural_count"], 1)
        for got, want in zip(frame, _FRAME):
            self.assertLessEqual(abs(got - want), 0.01)

    def test_zero_candidates_is_its_own_refusal(self) -> None:
        pdf = write_pdf(self.p("noticks.pdf"), b"0.5 w 0 0 100 100 re S")
        with self.assertRaises(fp.ReflowRefusal) as ctx:
            fp._derive_source_frame_td(pdf, 0, [0.0, 0.0, 200.0, 200.0])
        self.assertIn("(0 candidates)", str(ctx.exception))

    def _two_panels(self) -> str:
        path = self.p("two.pdf")
        width, height = 480.0, 240.0

        def ty(v: float) -> float:
            return height - v

        ops = [b"0.5 w 0 0 0 RG 0 0 0 rg"]
        for ox in (0.0, 240.0):
            fx0, fy0, fx1, fy1 = (ox + 60.0, 60.0, ox + 180.0, 180.0)
            for (x0, y0, x1, y1) in ((fx0, fy0, fx1, fy0), (fx0, fy1, fx1, fy1),
                                     (fx0, fy0, fx0, fy1), (fx1, fy0, fx1, fy1)):
                ops.append(f"{x0} {ty(y0)} m {x1} {ty(y1)} l S".encode())
            for x in (70.0, 90.0, 110.0, 130.0, 150.0, 170.0):
                ops.append(f"{ox + x} {ty(fy1)} m {ox + x} {ty(fy1 + 3.0)} l S".encode())
            for y in (70.0, 90.0, 110.0, 130.0, 150.0, 170.0):
                ops.append(f"{fx0} {ty(y)} m {fx0 - 3.0} {ty(y)} l S".encode())

        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(width, height))
        page.obj["/Contents"] = pdf.make_stream(b"\n".join(ops))
        pdf.save(path)
        pdf.close()
        return path

    def test_two_candidates_is_its_own_refusal(self) -> None:
        pdf = self._two_panels()
        with self.assertRaises(fp.ReflowRefusal) as ctx:
            fp._derive_source_frame_td(pdf, 0, [0.0, 0.0, 480.0, 240.0])
        self.assertIn("(2 candidates)", str(ctx.exception))


class MinimalSpec(_Tmp):
    """Ruling 3-A: a standalone single-panel PDF needs no hand-written JSON."""

    def _ns(self, **kw):
        import types
        base = dict(source_pdf=None, source_page=0, scratch_root=None,
                    font_regular_ttf=None, font_bold_ttf=None,
                    target_w_pt=None, target_h_pt=None, out_pdf=None)
        base.update(kw)
        return types.SimpleNamespace(**base)

    def test_missing_flags_are_named_in_the_refusal(self) -> None:
        with self.assertRaises(fp.ReflowRefusal) as ctx:
            fp._minimal_reflow_spec(self._ns())
        msg = str(ctx.exception)
        self.assertIn("MINIMAL SPEC REFUSED", msg)
        for flag in ("--source-pdf", "--scratch-root", "--font-regular-ttf",
                     "--font-bold-ttf", "--target-w-pt", "--target-h-pt"):
            self.assertIn(flag, msg)

    def test_cell_is_the_page_box_and_no_frame_is_invented(self) -> None:
        pdf = write_pdf(self.p("plain.pdf"), b"q 0.5 w 0 0 10 10 re S Q")
        spec = fp._minimal_reflow_spec(self._ns(
            source_pdf=pdf, scratch_root=self.scratch,
            font_regular_ttf=ARIAL_TTF, font_bold_ttf=ARIALBD_TTF,
            target_w_pt=200.0, target_h_pt=100.0))
        self.assertEqual(spec["source_cell_td"], [0.0, 0.0, 200.0, 200.0])
        self.assertEqual(spec["prune_rects_td"], [])
        self.assertEqual(spec["out_page"], "cell")
        # The frame is NOT invented here: Tier 2 derives it in the chain.
        self.assertNotIn("source_frame_td", spec)
        self.assertEqual(spec["target_w_pt"], 200.0)

    def test_rotated_text_is_refused(self) -> None:
        pdf = write_pdf(self.p("rot.pdf"),
                        b"BT /F1 8 Tf 0 1 -1 0 100 100 Tm (A) Tj ET")
        with self.assertRaises(fp.ReflowRefusal) as ctx:
            fp._minimal_reflow_spec(self._ns(
                source_pdf=pdf, scratch_root=self.scratch,
                font_regular_ttf=ARIAL_TTF, font_bold_ttf=ARIALBD_TTF,
                target_w_pt=200.0, target_h_pt=100.0))
        self.assertIn("rotated text", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
