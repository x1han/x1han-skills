# /// script
# requires-python = ">=3.11"
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""Regression tests for the vendored reflow-panel engine (`scripts/reflow/`).

Migrated verbatim from the prototype's `tests/test_engine_gates.py` (50 tests,
layer gates) and `tests/test_extract_gates.py` (60 tests, extraction gates and
the read-only source-shape probe).  The only changes are the `SCRIPTS` path --
now the vendored `scripts/reflow/` -- and the removal of every project-specific
fixture, so this file ships with the skill.

Every fixture is synthetic and written into a temp dir, so no figure, no project
path and no system font is required.

Run:  uv run tests/test_reflow_engine.py
"""
from __future__ import annotations

import contextlib
import io
import json
import math
import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_SKILL = os.path.dirname(_HERE)
#: The VENDORED engine directory, not the prototype's `scripts/`.
SCRIPTS = os.path.join(_SKILL, "scripts", "reflow")
sys.path.insert(0, SCRIPTS)

import pikepdf  # noqa: E402

import r00_spec as r00  # noqa: E402
import r00b_probe as r00b  # noqa: E402
import r01_extract as r01  # noqa: E402
import r03_affine as r03  # noqa: E402
import r04_layer1 as r04  # noqa: E402
import r05_layer2 as r05  # noqa: E402
import r06_layer3 as r06  # noqa: E402
import r07_emit as r07  # noqa: E402
import r08_audit as r08  # noqa: E402

#: test that needs the whole spec is testing the build, not the gate.
SPEC = {
    "stroke_policy": "role-tier",
    "stroke_tiers": [0.25, 0.5, 0.75, 1.0],
    "stroke_breakpoints": [[0.375, 0.25], [0.625, 0.5], [0.875, 0.75], [2.50, 1.0]],
    "stroke_role_tiers": {"data": 1.0, "axes": 0.5, "ticks": 0.5, "error": 0.5,
                          "grid": 0.25, "minor": 0.25, "marker_stroke": 0.5},
    "stroke_role_overrides": [],
    "accept_stroke_retier": True,
    "source_frame_td": [0.0, 0.0, 100.0, 100.0],
    "target_frame_td": [0.0, 0.0, 100.0, 100.0],
    "contrast_backdrop_grey": 1.0,
    "drop_gridlines": False,
    "marker_inline": True,
    "marker_scale": 1.0,
    "aspect_lock": True,
    "allow_decouple_axes": False,
    "aspect_tolerance": 0.02,
    "data_aspect": "free",
}


def mk_path(idx=0, role="L1_DATA", paint="S", lw=0.5, ctm=(1, 0, 0, 1, 0, 0),
            ctor=("m", "l"), pts=((10, 10), (60, 60)), stroke=("G", (0.0,)),
            gs=None):
    # `GState` is a frozen dataclass, so every field has to be set here.
    gstate = r01.GState(ctm=ctm, lw=lw, stroke=stroke, gs=gs)
    ctor_ops = ((ctor[0], (pts[0],)), (ctor[1], (pts[1],)))
    rect = (min(p[0] for p in pts), min(p[1] for p in pts),
            max(p[0] for p in pts), max(p[1] for p in pts))
    return r01.PathPrim(idx=idx, ctor_ops=ctor_ops, pts=pts, rect=rect,
                        paint=paint, gstate=gstate, role=role)


def mk_marker(form_matrix=None, ctm=(1, 0, 0, 1, 0, 0), form_ops=None, lw=0.5):
    if form_ops is None:
        form_ops = (("m", ((0, 0),)), ("l", ((1, 1),)), ("S", ()))
    return r01.MarkerPrim(
        idx=0, name="/M0", form_bbox=(0, 0, 1, 1), form_matrix=form_matrix,
        form_ops=form_ops, anchor=(10, 10),
        gstate=r01.GState(ctm=ctm, lw=lw), role="L2_MARKER")


def mk_page(paths=(), markers=()):
    events = [("path", p) for p in paths] + [("do", m) for m in markers]
    return r01.Page(src_path="synthetic", page_index=0, mediabox=(0, 0, 200, 200),
                    page_w=200.0, page_h=200.0, events=events, paths=list(paths),
                    markers=list(markers), text_blocks=[], fonts={}, extgstates={},
                    xobject_subtypes={}, n_ops=len(events), inline_images=0)


class E1ReOperand(unittest.TestCase):
    """`re` is stored as four corner points, not as the (x, y, w, h) operand."""

    def test_four_point_re_becomes_xywh(self):
        self.assertEqual(r05._re_xywh(((0, 0), (4, 0), (4, 2), (0, 2)), "test"),
                         (0.0, 0.0, 4.0, 2.0))

    def test_xywh_operand_passes_through(self):
        self.assertEqual(r05._re_xywh((0, 0, 4, 2), "test"), (0.0, 0.0, 4.0, 2.0))

    def test_non_rectangle_is_layer2_error(self):
        with self.assertRaises(r05.Layer2Error):
            r05._re_xywh(((0, 0), (4, 0)), "test")

    def test_skewed_quad_is_layer2_error(self):
        with self.assertRaises(r05.Layer2Error):
            r05._re_xywh(((0, 0), (4, 0), (4, 2), (1, 2)), "test")


class E2CtmScale(unittest.TestCase):
    """T06: a non-unit CTM scale is FOLDED, not refused and not applied twice.

    `r01_extract` folds the paint-time CTM scale into `gstate.lw` / `gstate.dash`,
    so a primitive painted under a scaled CTM arrives here already in DEVICE
    space.  The old E2 refusal is gone; what must survive is the guarantee that
    the engine never multiplies that device width by the paint-time CTM again -
    only the REFLOW affine is still outstanding.
    """

    #: a reflow that compresses x only, so a scale factor is observable.
    AFF = {"sx": 0.5, "sy": 1.0, "tx": 0.0, "ty": 0.0}

    def test_refusal_entry_point_is_gone(self):
        self.assertFalse(hasattr(r04, "assert_unit_ctm_scale"))

    def test_scaled_path_is_folded_not_refused(self):
        # A CTM scale of 2 that r01 already folded into lw=1.0.
        tbl = r04.stroke_table([mk_path(ctm=(2, 0, 0, 2, 0, 0), lw=1.0)],
                               SPEC, self.AFF)
        row = tbl["rows"][0]
        # The device width is reported AS DELIVERED - not doubled, not halved.
        self.assertEqual(row["source_width_pt"], 1.0)
        # Exactly ONE scale is applied, and it is the reflow affine.
        self.assertAlmostEqual(row["effective_after_scale_pt"], 0.5, places=6)

    def test_scaled_marker_is_folded_not_refused(self):
        tbl = r04.stroke_table([mk_marker(ctm=(1, 0, 0, 2, 0, 0), lw=1.0)],
                               SPEC, self.AFF)
        row = tbl["rows"][0]
        self.assertEqual(row["source_width_pt"], 1.0)
        self.assertEqual(row["emitted_width_pt"], 0.5)   # marker_stroke tier

    def test_effective_width_applies_the_reflow_scale_once(self):
        self.assertAlmostEqual(
            r04.effective_width(1.0, "scale-quantize", self.AFF), 0.5, places=12)
        self.assertEqual(r04.effective_width(1.0, "keep-quantize", self.AFF), 1.0)
        self.assertEqual(r04.effective_width(1.0, "role-tier", self.AFF), 1.0)


class E7TopRightAnchors(unittest.TestCase):
    """`find_anchor` used to return None for top and right."""

    FRAME = [0.0, 0.0, 100.0, 100.0]
    X_TICKS = [{"index": 0, "on": (50.0, 100.0), "off": (50.0, 103.0)}]
    Y_TICKS = [{"index": 0, "on": (0.0, 50.0), "off": (-3.0, 50.0)}]

    def test_top_anchor(self):
        a = r06.find_anchor({"bbox_td": [45.0, 103.0, 55.0, 111.0],
                             "baseline_td": 110.0},
                            "top", self.FRAME, self.X_TICKS, self.Y_TICKS, 12.0, 0.02)
        self.assertIsInstance(a, dict)
        self.assertEqual(a["anchor_y_kind"], "top_spine")
        self.assertEqual(a["anchor_y_src"], 0.0)
        self.assertEqual(a["align"], "center")

    def test_right_anchor(self):
        a = r06.find_anchor({"bbox_td": [103.0, 45.0, 111.0, 55.0],
                             "baseline_td": 50.0},
                            "right", self.FRAME, self.X_TICKS, self.Y_TICKS, 12.0, 0.02)
        self.assertIsInstance(a, dict)
        self.assertEqual(a["anchor_kind"], "right_spine")
        self.assertEqual(a["anchor_x_src"], 100.0)
        self.assertEqual(a["align"], "left")

    def test_out_of_reach_still_returns_none(self):
        self.assertIsNone(r06.find_anchor(
            {"bbox_td": [400.0, 400.0, 410.0, 410.0], "baseline_td": 405.0},
            "top", self.FRAME, self.X_TICKS, self.Y_TICKS, 12.0, 0.02))


class E8MissingLineWidth(unittest.TestCase):
    """A path with no `w` must raise EmitError, not a bare TypeError."""

    def _emit(self, p):
        return r07.build_emission(mk_page(paths=[p]), SPEC, r03.compute_affine(SPEC),
                                  {"cell_prims": [p]}, {},
                                  {"dropped": [], "x_ticks": [], "inert_rules": []},
                                  {"records": []}, 200.0, 0.0)

    def test_emit_raises_emit_error(self):
        with self.assertRaises(r07.EmitError):
            self._emit(mk_path(lw=None))

    def test_positive_control_emits(self):
        em = self._emit(mk_path(lw=0.5))
        self.assertTrue(em["lines"])
        self.assertEqual(em["log"][0]["emitted_width_pt"], 1.0)

    def test_marker_without_width_raises_emit_error(self):
        m = mk_marker(lw=None)
        page = mk_page(markers=[m])
        with self.assertRaises(r07.EmitError):
            r07.build_emission(page, SPEC, r03.compute_affine(SPEC),
                               {"cell_prims": [m]}, {},
                               {"dropped": [], "x_ticks": [], "inert_rules": []},
                               {"records": []}, 200.0, 0.0)

    def test_stroke_table_raises_layer1_error(self):
        with self.assertRaises(r04.Layer1Error):
            r04.stroke_table([mk_path(lw=None)], SPEC, r03.compute_affine(SPEC))


class E9ExtGState(unittest.TestCase):
    """A foreign object from the source PDF must never be assigned verbatim."""

    def test_refuses_unknown_key(self):
        with pikepdf.new() as pdf:
            bad = pikepdf.Dictionary()
            bad["/Type"] = pikepdf.Name("/ExtGState")
            bad["/CA"] = 0.35
            bad["/Foo"] = 1.0
            with self.assertRaises(r07.EmitError):
                r07._rebuild_extgstate(pdf, bad, "/GS0")

    def test_stream_goes_through_copy_foreign(self):
        with pikepdf.new() as pdf:
            src = pikepdf.new()
            ok = pikepdf.Dictionary()
            ok["/Type"] = pikepdf.Name("/ExtGState")
            ok["/CA"] = 0.35
            ok["/SMask"] = src.make_stream(b"0 g")
            d = r07._rebuild_extgstate(pdf, ok, "/GS1")
            self.assertIn("/SMask", d)
            src.close()

    def test_plain_python_value_types_are_rebuilt_as_pdf_types(self):
        """P1-3: `str(v)` used to turn these into PDF STRINGS."""
        with pikepdf.new() as pdf:
            plain = {
                "/Type": r01.FormName("/ExtGState"),
                "/AIS": True,
                "/D": [3, 2],
                "/BM": r01.FormName("/Normal"),
                "/CA": 0.35,
                "/OPM": 1,
            }
            d = r07._rebuild_extgstate(pdf, plain, "/GS0")
            self.assertIsInstance(d["/AIS"], bool)
            self.assertIs(d["/AIS"], True)
            self.assertIsInstance(d["/D"], pikepdf.Array)
            self.assertEqual([int(v) for v in d["/D"]], [3, 2])
            self.assertIsInstance(d["/BM"], pikepdf.Name)
            self.assertEqual(str(d["/BM"]), "/Normal")
            self.assertEqual(float(d["/CA"]), 0.35)
            # `/OPM` is an INTEGER in the spec; `float()` would write "1.0".
            self.assertIsInstance(d["/OPM"], int)
            self.assertEqual(int(d["/OPM"]), 1)


class T12FormExtGState(unittest.TestCase):
    """P1-2 / P1-3: a form-local ExtGState that re-declares a page resource is
    DEDUPED (the page's own object is used), and its value TYPES survive into
    the written output.

    Before the fix the emitter refused the identical re-declaration and the
    probe refused the only other case (a name absent from the page
    dictionary), so `r05.form_extgstates` / `r07.form_gs` could never fire.
    """

    AFF = {"sx": 1.0, "sy": 1.0, "tx": 0.0, "ty": 0.0}
    FORM_BODY = b"/GS0 gs 0 0 m 1 1 l S"

    def _gs(self, ca=0.35):
        d = pikepdf.Dictionary()
        d["/Type"] = pikepdf.Name("/ExtGState")
        d["/AIS"] = True
        d["/D"] = pikepdf.Array([3, 2])
        d["/BM"] = pikepdf.Name("/Normal")
        d["/CA"] = ca
        return d

    def _source(self, path, form_ca=0.35):
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(200.0, 200.0))
        page_gs = pikepdf.Dictionary()
        page_gs["/GS0"] = self._gs()
        fres = pikepdf.Dictionary()
        fgs = pikepdf.Dictionary()
        fgs["/GS0"] = self._gs(ca=form_ca)
        fres["/ExtGState"] = fgs
        d = pikepdf.Dictionary()
        d["/Type"] = pikepdf.Name("/XObject")
        d["/Subtype"] = pikepdf.Name("/Form")
        d["/BBox"] = pikepdf.Array([0, 0, 10, 10])
        d["/Resources"] = fres
        xd = pikepdf.Dictionary()
        xd["/Fm0"] = pdf.make_stream(self.FORM_BODY, d)
        res = pikepdf.Dictionary()
        res["/XObject"] = xd
        res["/ExtGState"] = page_gs
        page.obj["/Resources"] = res
        page.obj["/Contents"] = pdf.make_stream(
            b"q 0.5 w 1 0 0 1 10 10 cm /Fm0 Do Q")
        pdf.save(path)
        pdf.close()
        return path

    def _emission(self, path):
        page = r01.extract_page(path, 0)
        spec = dict(SPEC)
        spec.update({
            "source_frame_td": [0.0, 0.0, 100.0, 100.0],
            "target_frame_td": [0.0, 0.0, 100.0, 100.0],
            "marker_inline": True,
            "marker_scale": 1.0,
            "drop_gridlines": False,
            "contrast_backdrop_grey": 1.0,
            "out_page": "cell",
            "source_cell_td": [0.0, 0.0, 100.0, 100.0],
            "delivered_page_size_pt": [200.0, 200.0],
        })
        cls = {"cell_prims": list(page.markers)}
        for m in page.markers:
            m.role = "L2_MARKER"
        em = r07.build_emission(
            page, spec, self.AFF, cls, {}, {"dropped": [], "inert_rules": []},
            {"records": []}, 200.0, 0.0)
        return page, spec, em

    def test_identical_redeclaration_is_deduped_not_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._source(os.path.join(tmp, "src.pdf"))
            page, spec, em = self._emission(src)
            # The name is resolved from the PAGE resources, so it must NOT be
            # carried as a form-local resource.
            self.assertEqual(em["form_gs"], {})
            self.assertIn("/GS0", em["used_gs"])

    def test_differing_redeclaration_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._source(os.path.join(tmp, "src.pdf"), form_ca=0.9)
            with self.assertRaises(r07.EmitError) as cm:
                self._emission(src)
            self.assertIn("DIFFERENT value", str(cm.exception))

    def test_types_round_trip_into_the_output_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._source(os.path.join(tmp, "src.pdf"))
            page, spec, em = self._emission(src)
            out_path = os.path.join(tmp, "out.pdf")
            rect = r07.output_rect(spec, self.AFF)
            r07.write_pdf(out_path, page, spec, em, {"records": [], "fonts": {}},
                          rect)
            with pikepdf.open(out_path) as out:
                gs = out.pages[0].obj["/Resources"]["/ExtGState"]["/GS0"]
                self.assertIsInstance(gs["/AIS"], bool)
                self.assertIs(gs["/AIS"], True)
                self.assertIsInstance(gs["/D"], pikepdf.Array)
                self.assertEqual([int(v) for v in gs["/D"]], [3, 2])
                self.assertIsInstance(gs["/BM"], pikepdf.Name)
                self.assertEqual(str(gs["/BM"]), "/Normal")


class T12StrokedSemantics(unittest.TestCase):
    """P1-7: r04 and r05 must agree on whether a marker is stroked.

    r04 used to scan BACKWARDS and keep only the LAST paint op, while r05 (and
    the emitter) use "ANY subpath strokes".  For a Form painted `[S, f]` the
    emitter required a line width and emitted a dash, but the primitive never
    entered `stroke_table` - so the `--accept-stroke-retier` table the author
    must approve was missing a primitive that IS emitted with a re-tiered
    width, and v02 check 3 could desynchronise.
    """

    AFF = {"sx": 1.0, "sy": 1.0, "tx": 0.0, "ty": 0.0}

    def _marker(self, paints):
        ops = []
        for i, p in enumerate(paints):
            ops.append(("m", ((0.0 + i, 0.0),)))
            ops.append(("l", ((1.0 + i, 1.0),)))
            ops.append((p, ()))
        return mk_marker(form_ops=tuple(ops))

    def test_stroke_then_fill_is_stroked_in_both_layers(self):
        m = self._marker(["S", "f"])
        em = r05.marker_emission(m, self.AFF, 200.0, 200.0, 0.0, SPEC)
        self.assertTrue(em["stroked"])
        tbl = r04.stroke_table([m], SPEC, self.AFF)
        self.assertEqual(tbl["total_stroked_primitives"], 1)

    def test_fill_then_stroke_is_stroked_in_both_layers(self):
        m = self._marker(["f", "S"])
        em = r05.marker_emission(m, self.AFF, 200.0, 200.0, 0.0, SPEC)
        self.assertTrue(em["stroked"])
        tbl = r04.stroke_table([m], SPEC, self.AFF)
        self.assertEqual(tbl["total_stroked_primitives"], 1)

    def test_fill_only_is_not_stroked_in_both_layers(self):
        m = self._marker(["f", "f"])
        em = r05.marker_emission(m, self.AFF, 200.0, 200.0, 0.0, SPEC)
        self.assertFalse(em["stroked"])
        tbl = r04.stroke_table([m], SPEC, self.AFF)
        self.assertEqual(tbl["total_stroked_primitives"], 0)

    def test_v02_agrees_with_the_engine(self):
        import v02_stroke_audit as v02
        for paints in (["S", "f"], ["f", "S"], ["f", "f"], ["B"]):
            m = self._marker(paints)
            engine = r05.marker_emission(m, self.AFF, 200.0, 200.0, 0.0, SPEC)["stroked"]
            verifier = any(op in v02.STROKE_PAINTS for op in v02._form_paints(m))
            self.assertEqual(engine, verifier, f"paints={paints}")

    def test_r04_and_r05_agree_for_every_paint_combination(self):
        for paints in (["S"], ["f"], ["S", "f"], ["f", "S"], ["B", "f"],
                       ["f", "B*"], ["f", "f"], ["S", "S"]):
            m = self._marker(paints)
            r05_says = r05.marker_emission(m, self.AFF, 200.0, 200.0, 0.0, SPEC)["stroked"]
            r04_says = any(op in r04.STROKE_PAINTS for op in r04._marker_paints(m))
            self.assertEqual(r04_says, r05_says, f"paints={paints}")


class E10FormMatrix(unittest.TestCase):
    """A non-identity Form /Matrix is refused; an explicit identity is a no-op."""

    def test_refuses_scaled_matrix(self):
        with self.assertRaises(r05.Layer2Error):
            r05.form_points(mk_marker(form_matrix=(2, 0, 0, 2, 0, 0)))

    def test_allows_identity_matrix(self):
        self.assertEqual(r05.form_points(mk_marker(form_matrix=(1, 0, 0, 1, 0, 0))),
                         [(0, 0), (1, 1)])

    def test_allows_no_matrix(self):
        self.assertEqual(r05.form_points(mk_marker(form_matrix=None)),
                         [(0, 0), (1, 1)])

    def test_empty_form_ops_is_layer2_error_not_value_error(self):
        m = mk_marker(form_ops=(("S", ()),))
        with self.assertRaises(r05.Layer2Error):
            r05.marker_emission(m, r03.compute_affine(SPEC), 200.0, 200.0, 0.0, SPEC)


class A2AspectGates(unittest.TestCase):
    """D1/D2/D3 must gate on anisotropy ALONE, never on `locked and aniso`."""

    ANISO = {"source_frame_td": [0.0, 0.0, 100.0, 100.0],
             "target_frame_td": [0.0, 0.0, 100.0, 50.0]}
    ISO = {"source_frame_td": [0.0, 0.0, 100.0, 100.0],
           "target_frame_td": [0.0, 0.0, 100.0, 100.0]}

    def setUp(self):
        self.diag = mk_path(idx=7, pts=((10, 10), (60, 60)))
        self.page = mk_page(paths=[self.diag])

    def _gates(self, frames, locked, decouple):
        s = dict(SPEC)
        s.update(frames)
        s["aspect_lock"] = locked
        s["allow_decouple_axes"] = decouple
        return r03.run_gates(s, r03.compute_affine(s), self.page, [self.diag])

    def test_anisotropic_refuses_even_when_unlocked(self):
        # The regression this pins: `locked and aniso > tol` would skip D1 here.
        with self.assertRaises(r03.GateError):
            self._gates(self.ANISO, False, False)

    def test_anisotropic_refuses_even_with_decouple_flag(self):
        with self.assertRaises(r03.GateError):
            self._gates(self.ANISO, True, True)

    def test_isotropic_passes_so_font_recast_can_run(self):
        rep = self._gates(self.ISO, True, False)
        self.assertEqual(rep["aspect_gate"], "passed")

    def test_anisotropic_without_detector_hit_still_refuses_when_locked(self):
        p = mk_path(pts=((10, 10), (60, 10)))  # horizontal, not a diagonal
        s = dict(SPEC)
        s.update(self.ANISO)
        with self.assertRaises(r03.GateError):
            r03.run_gates(s, r03.compute_affine(s), mk_page(paths=[p]), [p])

    def test_anisotropic_without_detector_hit_passes_when_unlocked(self):
        p = mk_path(pts=((10, 10), (60, 10)))
        s = dict(SPEC)
        s.update(self.ANISO)
        s["aspect_lock"] = False
        rep = r03.run_gates(s, r03.compute_affine(s), mk_page(paths=[p]), [p])
        self.assertEqual(rep["aspect_gate"], "passed")


class GridlineFloor(unittest.TestCase):
    """The 12 % floor darkens ink in the SOURCE colour space.

    T08: alpha is raised ONLY in the regime where no ink can reach the floor at
    all (`0 < alpha < 0.12`); there ink goes to 0 and alpha goes to
    `FLOOR / backdrop`, as one decision.  At `alpha >= 0.12` the alpha is
    data-faithful and is never touched.

    T09: a PURE-K CMYK colour carries no hue, so it is emitted as DeviceGray.
    """

    def test_grey_darkens(self):
        self.assertEqual(r07._colour_op_line(("G", [0.8666666667]), 0.657142857),
                         "0.657142857 G")

    def test_rgb_keeps_its_operator_and_hue(self):
        dark = r07._colour_op_line(("RG", [0.55, 0.75, 0.95]), 0.30)
        self.assertTrue(dark.endswith(" RG"), dark)
        vals = [float(x) for x in dark.split()[:3]]
        # component ratios survive; only the overall level drops
        self.assertAlmostEqual(vals[0] / vals[2], 0.55 / 0.95, places=6)
        self.assertAlmostEqual(vals[1] / vals[2], 0.75 / 0.95, places=6)
        self.assertAlmostEqual(0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2],
                               0.30, places=6)

    def test_cmyk_raises_only_k(self):
        # T09: C = M = Y = 0 carries no hue, so DeviceGray is the exact
        # equivalent and the CMYK operator must not reach the stream.
        self.assertEqual(r07._colour_op_line(("K", [0.0, 0.0, 0.0, 0.2]), 0.30),
                         "0.3 G")
        self.assertEqual(r07._colour_op_line(("K", [0.0, 0.0, 0.0, 0.2])),
                         "0.8 G")
        self.assertEqual(r07._colour_op_line(("k", [0.0, 0.0, 0.0, 0.2])),
                         "0.8 g")
        # Any C/M/Y component keeps the CMYK operator, and only K rises.
        self.assertEqual(r07._colour_op_line(("K", [0.1, 0.0, 0.0, 0.2])),
                         "0.1 0 0 0.2 K")

    def test_verbatim_round_trip(self):
        self.assertEqual(r07._colour_op_line(("RG", [0.55, 0.75, 0.95])),
                         "0.55 0.75 0.95 RG")

    def test_unknown_operator_is_none(self):
        self.assertIsNone(r07._colour_op_line(("scn", [0.5]), 0.3))

    def _floor(self, alpha):
        prim = mk_path(idx=7, role="L1_GRID", stroke=("G", (0.8666666667,)),
                       gs="/A3")
        page = mk_page(paths=[prim])
        page.extgstates = {"/A3": {"/CA": alpha}}
        return r07._grid_floor_ink(prim, page, 1.0)

    def _floor_full(self, alpha, backdrop=1.0):
        prim = mk_path(idx=7, role="L1_GRID", stroke=("G", (0.8666666667,)),
                       gs="/A3")
        page = mk_page(paths=[prim])
        page.extgstates = {"/A3": {"/CA": alpha}}
        return r07._grid_floor(prim, page, backdrop)

    def test_alpha_035_darkens_to_the_floor(self):
        src, emit = self._floor(0.35)
        self.assertAlmostEqual(src, 0.8666666667, places=9)
        self.assertAlmostEqual(emit, 1.0 - 0.12 / 0.35, places=9)

    def test_alpha_below_floor_is_met_by_black_ink_and_a_raised_alpha(self):
        # T08: below the floor NO ink reaches it, not even pure black, so the
        # ink goes to 0 AND the alpha goes to FLOOR/backdrop - one decision.
        for alpha in (0.11, 0.05):
            r = self._floor_full(alpha)
            self.assertEqual(r["emitted_ink"], 0.0)
            self.assertAlmostEqual(r["emitted_alpha"], 0.12, places=12)
            self.assertTrue(r["alpha_raised"])
            # A grey gridline has no hue to lose.
            self.assertFalse(r["hue_lost"])
            # Ink alone could not have reached the floor at the source alpha.
            self.assertLess(alpha * 1.0, r07.MIN_GRID_EFFECTIVE_CONTRAST)
            # The joint decision lands exactly on the floor.
            self.assertAlmostEqual(
                r["emitted_alpha"] * (1.0 - r["emitted_ink"]),
                r07.MIN_GRID_EFFECTIVE_CONTRAST, places=12)
        # When the backdrop itself is below the floor, alpha' would exceed 1.0
        # and the floor is unreachable at ANY ink - refuse rather than clamp.
        with self.assertRaises(r07.EmitError):
            self._floor_full(0.05, backdrop=0.10)

    def test_alpha_zero_is_skipped(self):
        src, emit = self._floor(0.0)
        self.assertEqual(src, emit)

    def test_already_above_floor_is_untouched(self):
        prim = mk_path(idx=7, role="L1_GRID", stroke=("G", (0.5,)))
        src, emit = r07._grid_floor_ink(prim, mk_page(paths=[prim]), 1.0)
        self.assertEqual(src, emit)


class SpecValidation(unittest.TestCase):
    """A4 arithmetic, boolean typing and the renamed-key hint.

    The fixtures use throwaway paths rather than the project spec, so the tests
    do not depend on a figure or a system font being installed.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = self._tmp.name
        for name in ("src.pdf", "arial.ttf", "arialbd.ttf"):
            with open(os.path.join(root, name), "wb") as fh:
                fh.write(b"%PDF-1.7\n")
        self.base = {
            "source_pdf": os.path.join(root, "src.pdf"),
            "source_page": 0,
            "source_frame_td": [0.0, 0.0, 100.0, 100.0],
            "target_frame_td": [0.0, 0.0, 100.0, 100.0],
            "source_cell_td": [0.0, 0.0, 100.0, 100.0],
            "prune_rects_td": [],
            "output_pdf": os.path.join(root, "out.pdf"),
            "scratch_root": root,
            "font_regular_ttf": os.path.join(root, "arial.ttf"),
            "font_bold_ttf": os.path.join(root, "arialbd.ttf"),
        }

    def tearDown(self):
        self._tmp.cleanup()

    def _build(self, mutate=None):
        d = dict(self.base)
        if mutate:
            mutate(d)
        return r00.build_spec(d)

    def test_minimal_spec_validates(self):
        self._build()

    def test_a4_rejects_the_multiplication_form(self):
        # `10 * 10**-1 == 1.0`, which is NOT what "10^-1" denotes.
        def mut(d):
            d["superscript_rules"] = [{"base_text": "10", "script_text": "\u22121",
                                       "emit": "1.0", "reason": "x"}]
        with self.assertRaises(r00.SpecError):
            self._build(mut)

    def test_a4_accepts_exponentiation(self):
        def mut(d):
            d["superscript_rules"] = [{"base_text": "10", "script_text": "\u22122",
                                       "emit": "0.01", "reason": "x"}]
        self._build(mut)

    def test_a4_rejects_non_numeric(self):
        def mut(d):
            d["superscript_rules"] = [{"base_text": "10", "script_text": "x",
                                       "emit": "0.1", "reason": "x"}]
        with self.assertRaises(r00.SpecError):
            self._build(mut)

    def test_quoted_false_is_rejected(self):
        def mut(d):
            d["drop_gridlines"] = "false"
        with self.assertRaises(r00.SpecError) as cm:
            self._build(mut)
        self.assertIn("JSON boolean", str(cm.exception))

    def test_renamed_key_carries_a_hint(self):
        def mut(d):
            d["decouple_axes_scale"] = True
        with self.assertRaises(r00.SpecError) as cm:
            self._build(mut)
        self.assertIn("allow_decouple_axes", str(cm.exception))

    def test_unknown_key_without_a_rename_is_plain(self):
        def mut(d):
            d["no_such_field"] = 1
        with self.assertRaises(r00.SpecError) as cm:
            self._build(mut)
        self.assertNotIn("renamed", str(cm.exception))

    def test_output_outside_scratch_root_is_refused(self):
        def mut(d):
            d["output_pdf"] = os.path.join(self._tmp.name, "..", "escape.pdf")
        with self.assertRaises(r00.SpecError):
            self._build(mut)

    def test_a_full_spec_shape_still_validates(self):
        """A spec carrying every optional block must keep validating.

        The fixture is SYNTHETIC: throwaway temp paths and throwaway geometry,
        so the test names no figure and no machine path.
        """
        def mut(d):
            d["spec_version"] = r00.SPEC_VERSION
            d["_comment"] = "synthetic fixture"
            d["prune_rects_td"] = [{"name": "title_column",
                                    "rect": [0.0, 10.0, 20.0, 50.0],
                                    "reason": "the panel carries its own title"}]
            d["superscript_rules"] = [{"base_text": "10", "script_text": "\u22121",
                                       "emit": "0.1", "reason": "decimals at 8 pt"}]
            d["stroke_role_overrides"] = [
                {"match": {"role": "L1_DATA", "source_width_pt": [1.1, 1.7]},
                 "width_pt": 0.75, "reason": "secondary curve band"}]
            d["delivered_reference_labels"] = [
                {"source_text": "10\u22122", "side": "left",
                 "delivered_right_edge_td": 45.588,
                 "delivered_gap_to_left_spine_pt": 3.1341,
                 "reason": "measured read-only from the reference panel"}]
            d["out_page"] = "cell"
            d["delivered_page_size_pt"] = [595.276, 841.890]

        spec = self._build(mut)
        self.assertEqual(spec["spec_version"], r00.SPEC_VERSION)
        self.assertEqual(spec["stroke_role_overrides"][0]["width_pt"], 0.75)
        self.assertEqual(spec["out_page"], "cell")

    def test_spec_version_is_a_build_spec_field_too(self):
        """T13: `spec_version` is a first-class field, not `load_spec` metadata.

        `build_spec` accepts it, validates it against `SPEC_VERSION` and KEEPS
        it in the merged spec, so a caller that assembles a spec dict in code
        declares a version exactly as a spec file does.  An explicit JSON
        `null` is treated as "not declared".
        """
        d = dict(self.base)
        d["spec_version"] = r00.SPEC_VERSION
        spec = r00.build_spec(d)
        self.assertEqual(spec["spec_version"], r00.SPEC_VERSION)

        path = os.path.join(self._tmp.name, "versioned.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(d, fh)
        self.assertEqual(r00.load_spec(path)["spec_version"], r00.SPEC_VERSION)

        d_null = dict(self.base)
        d_null["spec_version"] = None
        self.assertEqual(r00.build_spec(d_null)["spec_version"], r00.SPEC_VERSION)

        d_bad = dict(self.base)
        d_bad["spec_version"] = 99
        with self.assertRaises(r00.SpecError):
            r00.build_spec(d_bad)

    def test_wrong_spec_version_is_refused(self):
        root = self._tmp.name
        path = os.path.join(root, "spec.json")
        d = dict(self.base)
        d["spec_version"] = 99
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(d, fh)
        with self.assertRaises(r00.SpecError):
            r00.load_spec(path)

    # ------------------------------------------------ prune_rects_td names
    # `r06_layer3` stamps the exemption report with `hit["name"]`, and
    # `plan_text` catches only `Layer3Error`, so a missing name escapes `main`
    # as a bare KeyError.  These pin the early SpecError instead.
    def test_prune_rect_without_name_is_a_spec_error(self):
        def mut(d):
            d["prune_rects_td"] = [{"rect": [0.0, 10.0, 20.0, 50.0],
                                    "reason": "the panel carries its own title"}]
        with self.assertRaises(r00.SpecError) as cm:
            self._build(mut)
        self.assertIn("needs a 'name'", str(cm.exception))

    def test_prune_rect_with_blank_name_is_a_spec_error(self):
        for blank in ("", "   "):
            with self.subTest(name=blank):
                def mut(d):
                    d["prune_rects_td"] = [
                        {"name": blank,
                         "rect": [0.0, 10.0, 20.0, 50.0],
                         "reason": "the panel carries its own title"}]
                with self.assertRaises(r00.SpecError) as cm:
                    self._build(mut)
                self.assertIn("empty name", str(cm.exception))

    def test_duplicate_prune_rect_names_are_a_spec_error(self):
        def mut(d):
            d["prune_rects_td"] = [
                {"name": "title_column", "rect": [0.0, 10.0, 20.0, 50.0],
                 "reason": "the panel carries its own title"},
                {"name": "title_column", "rect": [30.0, 10.0, 40.0, 50.0],
                 "reason": "a second rect that would be indistinguishable"}]
        with self.assertRaises(r00.SpecError) as cm:
            self._build(mut)
        self.assertIn("duplicates the name", str(cm.exception))


class V7SubsetTag(unittest.TestCase):
    """The tag must be six uppercase LETTERS, not a hex digest."""

    def test_tag_is_six_uppercase_letters(self):
        for payload in (b"", b"a", b"\x00" * 64, b"font-bytes" * 17):
            tag = r06.subset_tag(payload)
            self.assertEqual(len(tag), 6)
            self.assertTrue(tag.isalpha(), tag)
            self.assertTrue(tag.isupper(), tag)

    def test_tag_is_stable_for_identical_bytes(self):
        self.assertEqual(r06.subset_tag(b"same"), r06.subset_tag(b"same"))

    def test_tag_differs_for_different_bytes(self):
        self.assertNotEqual(r06.subset_tag(b"a"), r06.subset_tag(b"b"))


ARIAL_TTF = r"C:\Windows\Fonts\arial.ttf"


@unittest.skipUnless(os.path.isfile(ARIAL_TTF), "needs the system Arial face")
class BuiltFontReproducibility(unittest.TestCase):
    """P1-4: the built subset must be byte-reproducible.

    `TTFont(ttf_path)` defaults to `recalcTimestamp=True`, so every `f.save()`
    stamped `head.modified` with the CURRENT second.  The tag feeds `/BaseFont`,
    so the output PDF and the audit font inventory changed once per wall-clock
    second, and `test_reflow_junction.py`'s byte-identity assertions only held
    because the runs happened to land in the same second.
    """

    CPS = [ord(c) for c in "0123456789.-"]

    def _build(self):
        return r06.build_font(ARIAL_TTF, "ArialMT", self.CPS, [0, 1, 2, 3, 4, 5, 6],
                              "Arial", "Regular")

    def test_two_builds_across_a_second_boundary_are_byte_identical(self):
        import time
        a = self._build()
        time.sleep(1.6)                       # cross a wall-clock second
        b = self._build()
        self.assertEqual(a.ttf_bytes, b.ttf_bytes)
        self.assertEqual(a.sub_name, b.sub_name)

    def test_head_modified_is_pinned(self):
        import time
        from fontTools.ttLib import TTFont
        a = self._build()
        time.sleep(1.6)
        b = self._build()
        fa = TTFont(io.BytesIO(a.ttf_bytes), recalcTimestamp=False)
        fb = TTFont(io.BytesIO(b.ttf_bytes), recalcTimestamp=False)
        self.assertEqual(fa["head"].modified, fb["head"].modified)
        fa.close()
        fb.close()


class OverrideMirror(unittest.TestCase):
    """T15: the engine and the verifier must derive the same override outcome.

    `v02_stroke_audit._policy_width` deliberately RE-IMPLEMENTS the stroke
    policy instead of importing `r04_layer1.retier` - the verifier has to be
    able to fail independently of the engine.  That only buys independence if
    the two stay in sync, so this feeds the SAME (override, primitive) matrix to
    both and asserts they agree on every cell.
    """

    AFF = {"sx": 0.6, "sy": 1.0, "tx": 0.0, "ty": 0.0}

    def _prims(self):
        minor = mk_path(idx=3, role="L2_TICK", lw=0.8)
        minor.subrole = "minor"
        return [
            mk_path(idx=0, role="L1_DATA", lw=1.3),
            mk_path(idx=1, role="L1_DATA", lw=0.6),
            mk_path(idx=2, role="L1_GRID", lw=0.5, stroke=("G", (0.8,))),
            minor,
            mk_marker(lw=0.8),
        ]

    def _overrides(self):
        return [
            [],
            # legacy `role` form, no `match` object
            [{"role": "L1_DATA", "width_pt": 0.75, "reason": "legacy role form"}],
            [{"match": {"role": "L1_DATA", "source_width_pt": [1.1, 1.7]},
              "width_pt": 0.75, "reason": "secondary curve band"}],
            [{"match": {"role": "L2_TICK", "subrole": "minor"},
              "width_pt": 0.25, "reason": "subrole band"}],
            [{"match": {"stroke_grey": [0.7, 0.9]}, "width_pt": 0.5,
              "reason": "light grey band"}],
            [{"match": {"name": "/M0"}, "width_pt": 1.0, "reason": "marker form"}],
            [{"match": {"paint": "S"}, "width_pt": 0.25, "reason": "paint op"}],
            # first match in list order wins
            [{"match": {"role": "L1_DATA", "source_width_pt": [1.1, 1.7]},
              "width_pt": 0.75, "reason": "first"},
             {"match": {"role": "L1_DATA"}, "width_pt": 0.25, "reason": "second"}],
            # a match nothing satisfies must fall through to the policy
            [{"match": {"role": "NO_SUCH_ROLE"}, "width_pt": 0.25, "reason": "miss"}],
        ]

    def test_engine_and_verifier_agree_on_every_cell(self):
        import v02_stroke_audit as v02

        prims = self._prims()
        for ovs in self._overrides():
            spec = dict(SPEC)
            spec["stroke_role_overrides"] = ovs
            for prim in prims:
                w_src = float(prim.gstate.lw)
                engine = r04.retier(prim, w_src, spec, self.AFF)
                verifier = v02._policy_width(prim, w_src, spec, self.AFF)
                self.assertEqual(
                    engine, verifier,
                    f"override={ovs!r} "
                    f"prim={type(prim).__name__}#{prim.idx} "
                    f"role={getattr(prim, 'role', None)} "
                    f"subrole={getattr(prim, 'subrole', None)}: "
                    f"engine={engine!r} verifier={verifier!r}")





# --------------------------------------------------------------- PDF fixtures
def _font() -> pikepdf.Dictionary:
    d = pikepdf.Dictionary()
    d["/Type"] = pikepdf.Name("/Font")
    d["/Subtype"] = pikepdf.Name("/Type1")
    d["/BaseFont"] = pikepdf.Name("/Helvetica")
    d["/Encoding"] = pikepdf.Name("/WinAnsiEncoding")
    d["/FirstChar"] = 0
    d["/LastChar"] = 255
    d["/Widths"] = pikepdf.Array([500] * 256)
    return d


def _gs(**kw) -> pikepdf.Dictionary:
    d = pikepdf.Dictionary()
    d["/Type"] = pikepdf.Name("/ExtGState")
    for k, v in kw.items():
        d["/" + k] = v
    return d


def write_pdf(path, content, *, fonts=True, extgstates=None, forms=(),
              mediabox=(200.0, 200.0)):
    """Write a one-page synthetic PDF.

    `forms` is a sequence of `(name, stream_bytes, resources_or_None)`.
    """
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=mediabox)
    res = pikepdf.Dictionary()
    if fonts:
        fd = pikepdf.Dictionary()
        fd["/F1"] = _font()
        res["/Font"] = fd
    if extgstates:
        gd = pikepdf.Dictionary()
        for k, v in extgstates.items():
            gd[k] = v
        res["/ExtGState"] = gd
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


class _Fixture(unittest.TestCase):
    """Base class giving each test its own temp dir."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def path(self, name="src.pdf"):
        return os.path.join(self.root, name)

    def build(self, content, **kw):
        return write_pdf(self.path(), content, **kw)

    def extract(self, content, **kw):
        return r01.extract_page(self.build(content, **kw), 0)

    def probe(self, content, **kw):
        return r00b.probe(self.build(content, **kw), 0)

    def codes(self, rep, severity=None):
        return sorted({f["code"] for f in rep["findings"]
                       if severity is None or f["severity"] == severity})


# ------------------------------------------------------------------------ T01
class T01FormOperands(_Fixture):
    """A Form carrying `d` (Array), `ri` / `gs` (Name) must extract."""

    BODY = (b"q 1 0 0 1 0 0 cm 0.5 w [3 1] 0 d /GS0 gs "
            b"/Perceptual ri 0 0 1 1 re f Q")

    def test_array_and_name_operands_extract(self):
        pg = self.extract(b"/Fm0 Do", forms=[("/Fm0", self.BODY, None)])
        self.assertEqual(len(pg.markers), 1)
        ops = {op: a for op, a in pg.markers[0].form_ops}
        self.assertIn("d", ops)
        self.assertIsInstance(ops["d"][0], list)
        self.assertEqual(ops["d"][0], [3.0, 1.0])
        self.assertEqual(ops["d"][1], 0.0)
        self.assertEqual(ops["gs"], ("/GS0",))
        self.assertEqual(ops["ri"], ("/Perceptual",))

    def test_array_operand_is_plain_data_not_a_live_pikepdf_object(self):
        # The IR outlives `pdf.close()`; a live pikepdf object there is a
        # dangling qpdf handle (observed as an intermittent SIGSEGV).
        pg = self.extract(b"/Fm0 Do", forms=[("/Fm0", self.BODY, None)])
        for _op, a in pg.markers[0].form_ops:
            for v in a:
                self.assertNotIsInstance(v, pikepdf.Object)
                self.assertNotIsInstance(v, pikepdf.Array)

    def test_numeric_operands_still_become_floats(self):
        pg = self.extract(b"/Fm0 Do", forms=[("/Fm0", self.BODY, None)])
        ops = {op: a for op, a in pg.markers[0].form_ops}
        self.assertEqual(ops["w"], (0.5,))
        self.assertIsInstance(ops["w"][0], float)

    def test_unconvertible_operand_raises_extract_error_not_type_error(self):
        with self.assertRaises(r01.ExtractError):
            self.extract(b"/Fm0 Do",
                         forms=[("/Fm0", b"0 0 1 1 re f (abc) Tj", None)])

    def test_non_numeric_ctor_operand_raises_extract_error(self):
        with self.assertRaises(r01.ExtractError):
            self.extract(b"/Fm0 Do",
                         forms=[("/Fm0", b"/Nm 0 1 1 re f", None)])


# ------------------------------------------------------------------------ T02
class T02TextStateAcrossBT(_Fixture):
    """Text state persists across BT/ET; only a fontless document is refused."""

    def test_block_without_tf_inherits_the_earlier_font(self):
        pg = self.extract(b"BT /F1 12 Tf 10 10 Td (A) Tj ET "
                          b"BT 10 30 Td (B) Tj ET")
        self.assertEqual(len(pg.text_blocks), 2)
        self.assertEqual(len(pg.text_blocks[0].runs), 1)
        self.assertEqual(len(pg.text_blocks[1].runs), 1)
        self.assertEqual(pg.text_blocks[1].runs[0].text, "B")
        self.assertEqual(pg.text_blocks[1].runs[0].size, 12.0)
        # T02: fonts_used is recorded at EVERY show op, not only at Tf.
        self.assertEqual(pg.text_blocks[1].fonts_used, ["/F1"])

    def test_font_set_inside_a_popped_q_is_gone(self):
        # q/Q saves and restores the text state (MuPDF renders nothing for a
        # show op whose only Tf was inside a popped q), so the font must not
        # leak out of the frame.
        with self.assertRaises(r01.ExtractError):
            self.extract(b"q BT /F1 9 Tf 10 10 Td (A) Tj ET Q "
                         b"BT 10 30 Td (B) Tj ET")

    def test_font_set_in_an_enclosing_frame_survives(self):
        pg = self.extract(b"q BT /F1 9 Tf 10 10 Td (A) Tj ET "
                          b"BT 10 30 Td (B) Tj ET Q")
        self.assertEqual(pg.text_blocks[1].runs[0].size, 9.0)

    def test_show_op_with_no_font_anywhere_raises_extract_error(self):
        with self.assertRaises(r01.ExtractError):
            self.extract(b"BT 10 10 Td (A) Tj ET")

    def test_show_op_with_an_unknown_font_raises_extract_error(self):
        with self.assertRaises(r01.ExtractError):
            self.extract(b"BT /F9 12 Tf 10 10 Td (A) Tj ET")

    def test_probe_does_not_report_text_state_across_bt(self):
        rep = self.probe(b"BT /F1 12 Tf 10 10 Td (A) Tj ET "
                         b"BT 10 30 Td (B) Tj ET")
        self.assertNotIn("TEXT_STATE_ACROSS_BT", self.codes(rep))
        self.assertTrue(rep["supported"])


# ------------------------------------------------------------------------ T03
class T03DeviceFontSize(_Fixture):
    """`TextRun.size` / `.advance` / `.rise` are device-space."""

    def test_tm_scale_gives_the_device_size(self):
        pg = self.extract(b"BT /F1 1 Tf 12 0 0 12 10 10 Tm (A) Tj ET")
        self.assertAlmostEqual(pg.text_blocks[0].runs[0].size, 12.0, places=9)

    def test_rotated_tm_gives_the_device_size(self):
        pg = self.extract(b"BT /F1 1 Tf 0 8 -8 0 10 10 Tm (A) Tj ET")
        run = pg.text_blocks[0].runs[0]
        self.assertAlmostEqual(run.size, 8.0, places=9)
        self.assertAlmostEqual(run.direction[0], 0.0, places=9)
        self.assertAlmostEqual(run.direction[1], 1.0, places=9)

    def test_ctm_scale_is_folded_into_the_size(self):
        pg = self.extract(b"q 2 0 0 2 0 0 cm "
                          b"BT /F1 6 Tf 10 10 Td (A) Tj ET Q")
        self.assertAlmostEqual(pg.text_blocks[0].runs[0].size, 12.0, places=9)

    def test_advance_is_scaled_into_device_space(self):
        pg = self.extract(b"BT /F1 1 Tf 12 0 0 12 10 10 Tm (A) Tj ET")
        run = pg.text_blocks[0].runs[0]
        # one glyph at the source font's default width (1000/1000) with tfs=1,
        # scaled into device space by the 12x Tm
        self.assertAlmostEqual(run.advance, 12.0, places=9)

    def test_sheared_text_matrix_raises_extract_error(self):
        with self.assertRaises(r01.ExtractError):
            self.extract(b"BT /F1 12 Tf 1 0 0.5 1 10 10 Tm (A) Tj ET")

    def test_anisotropic_text_matrix_raises_extract_error(self):
        with self.assertRaises(r01.ExtractError):
            self.extract(b"BT /F1 12 Tf 2 0 0 1 10 10 Tm (A) Tj ET")

    def test_horizontally_scaled_text_is_not_refused(self):
        # `Tz` is the horizontal-scaling operator; th != 1 must NOT be refused.
        pg = self.extract(b"BT /F1 12 Tf 50 Tz 10 10 Td (A) Tj ET")
        self.assertAlmostEqual(pg.text_blocks[0].runs[0].size, 12.0, places=9)

    def test_the_isotropy_gate_is_on_m_not_on_the_trm(self):
        # The TRM's x vector is proportional to tfs*th and its y vector to tfs,
        # so a horizontally scaled TRM is anisotropic while m is a similarity.
        m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        self.assertTrue(r01.is_similarity(m))
        trm = r01.concat((12.0 * 0.5, 0.0, 0.0, 12.0, 0.0, 0.0), m)
        self.assertNotAlmostEqual(math.hypot(trm[0], trm[1]),
                                  math.hypot(trm[2], trm[3]), places=6)
        self.assertTrue(r01.is_similarity(m))

    def test_similarity_predicate(self):
        self.assertTrue(r01.is_similarity((1, 0, 0, 1, 0, 0)))
        self.assertTrue(r01.is_similarity((2, 0, 0, 2, 5, 5)))
        self.assertTrue(r01.is_similarity((0, 1, -1, 0, 0, 0)))
        self.assertFalse(r01.is_similarity((2, 0, 0, 1, 0, 0)))
        self.assertFalse(r01.is_similarity((1, 0, 0.5, 1, 0, 0)))


# ------------------------------------------------------------------------ T04
class T04ClipPending(_Fixture):
    """A `W` that is never followed by a paint op before `Q` must not leak."""

    def test_w_before_q_does_not_leak_onto_the_next_path(self):
        pg = self.extract(b"q W Q 0 0 10 10 re S")
        self.assertEqual(len(pg.paths), 1)
        self.assertIsNone(pg.paths[0].clip_op)

    def test_a_consumed_clip_is_still_recorded(self):
        pg = self.extract(b"0 0 10 10 re W n 0 0 5 5 re S")
        self.assertEqual(pg.paths[0].clip_op, "W")
        self.assertIsNone(pg.paths[1].clip_op)

    def test_a_clip_inside_a_q_does_not_escape_it(self):
        pg = self.extract(b"q 0 0 10 10 re W n Q 0 0 5 5 re S")
        self.assertEqual(pg.paths[0].clip_op, "W")
        self.assertIsNone(pg.paths[1].clip_op)


# ------------------------------------------------------------------------ T06
class T06PaintTimeCtmFold(_Fixture):
    """`lw` and `dash` are folded by the CTM in effect AT PAINT TIME."""

    def test_scale_doubles_lw_and_dash(self):
        pg = self.extract(b"q 2 0 0 2 0 0 cm 0.5 w [3 1] 0 d "
                          b"0 0 10 10 re S Q")
        gs = pg.paths[0].gstate
        self.assertAlmostEqual(gs.lw, 1.0, places=12)
        self.assertEqual(gs.dash[0], [6.0, 2.0])
        self.assertAlmostEqual(gs.dash[1], 0.0, places=12)

    def test_rotation_leaves_lw_and_dash_unchanged(self):
        pg = self.extract(b"q 0 1 -1 0 0 0 cm 0.5 w [3 1] 2 d "
                          b"0 0 10 10 re S Q")
        gs = pg.paths[0].gstate
        self.assertEqual(gs.lw, 0.5)
        self.assertEqual(gs.dash, ([3.0, 1.0], 2.0))

    def test_identity_ctm_leaves_lw_bit_identical(self):
        pg = self.extract(b"q 1 0 0 1 7 9 cm 0.469 w 0 0 10 10 re S Q")
        self.assertEqual(pg.paths[0].gstate.lw, 0.469)

    def test_fold_uses_the_paint_time_ctm_not_the_w_ctm(self):
        # `w` runs BEFORE the `cm`; the width is still scaled by the paint CTM.
        pg = self.extract(b"0.5 w 2 0 0 2 0 0 cm 0 0 10 10 re S")
        self.assertAlmostEqual(pg.paths[0].gstate.lw, 1.0, places=12)

    def test_sheared_ctm_raises_extract_error(self):
        with self.assertRaises(r01.ExtractError):
            self.extract(b"q 1 0 0.5 1 0 0 cm 0.5 w 0 0 10 10 re S Q")

    def test_anisotropic_ctm_raises_extract_error(self):
        with self.assertRaises(r01.ExtractError):
            self.extract(b"q 2 0 0 1 0 0 cm 0.5 w 0 0 10 10 re S Q")

    def test_marker_gstate_is_folded_too(self):
        # The marker's gstate is the PAGE state at `Do` time, so the `w` that
        # must be folded is the page's, not the Form's.
        body = b"0 0 1 1 re f"
        pg = self.extract(b"q 2 0 0 2 0 0 cm 0.5 w /Fm0 Do Q",
                          forms=[("/Fm0", body, None)])
        self.assertAlmostEqual(pg.markers[0].gstate.lw, 1.0, places=12)

    def test_marker_under_a_sheared_ctm_raises_extract_error(self):
        with self.assertRaises(r01.ExtractError):
            self.extract(b"q 1 0 0.5 1 0 0 cm /Fm0 Do Q",
                         forms=[("/Fm0", b"0 0 1 1 re f", None)])


# ------------------------------------------------------------------------ T05
class T05FormResources(_Fixture):
    """`MarkerPrim.form_resources` carries the Form's own /Resources."""

    def test_none_when_the_form_has_no_resources(self):
        pg = self.extract(b"/Fm0 Do",
                          forms=[("/Fm0", b"0 0 1 1 re f", None)])
        self.assertIsNone(pg.markers[0].form_resources)

    def test_extgstate_and_font_are_captured(self):
        fres = pikepdf.Dictionary()
        gd = pikepdf.Dictionary()
        gd["/GSX"] = _gs(CA=0.5, ca=0.5)
        fres["/ExtGState"] = gd
        fd = pikepdf.Dictionary()
        fd["/F9"] = _font()
        fres["/Font"] = fd
        pg = self.extract(b"/Fm0 Do",
                          forms=[("/Fm0", b"0 0 1 1 re f", fres)])
        res = pg.markers[0].form_resources
        self.assertIn("/ExtGState", res)
        self.assertIn("/GSX", res["/ExtGState"])
        # TYPES survive, they are not stringified: a real number, not "0.5".
        self.assertEqual(res["/ExtGState"]["/GSX"]["/CA"], 0.5)
        self.assertNotIsInstance(res["/ExtGState"]["/GSX"]["/CA"], str)
        self.assertIn("/Font", res)
        self.assertEqual(res["/Font"]["/F9"]["/BaseFont"], "/Helvetica")

    def test_form_resources_is_plain_data(self):
        fres = pikepdf.Dictionary()
        gd = pikepdf.Dictionary()
        gd["/GSX"] = _gs(CA=0.5)
        fres["/ExtGState"] = gd
        pg = self.extract(b"/Fm0 Do",
                          forms=[("/Fm0", b"0 0 1 1 re f", fres)])
        for k, v in pg.markers[0].form_resources.items():
            self.assertIsInstance(k, str)
            self.assertIsInstance(v, dict)
            for kk, vv in v.items():
                self.assertIsInstance(kk, str)
                self.assertIsInstance(vv, dict)
                for k3, v3 in vv.items():
                    # Plain Python ONLY - no live pikepdf object may survive
                    # `pdf.close()` - but the PDF TYPE is preserved.
                    self.assertNotIsInstance(v3, pikepdf.Object)
                    self.assertIsInstance(v3, (str, bool, int, float, list, dict))

    def test_extgstate_value_types_survive(self):
        """bool / Name / Array must not be flattened to `str(v)`."""
        gd = pikepdf.Dictionary()
        gs = pikepdf.Dictionary()
        gs["/Type"] = pikepdf.Name("/ExtGState")
        gs["/AIS"] = True
        gs["/D"] = pikepdf.Array([3, 2])
        gs["/BM"] = pikepdf.Name("/Normal")
        gs["/CA"] = 0.35
        gs["/OPM"] = 1
        gd["/GSX"] = gs
        fres = pikepdf.Dictionary()
        fres["/ExtGState"] = gd
        pg = self.extract(b"/Fm0 Do",
                          forms=[("/Fm0", b"0 0 1 1 re f", fres)])
        d = pg.markers[0].form_resources["/ExtGState"]["/GSX"]
        self.assertIs(d["/AIS"], True)
        self.assertEqual(d["/D"], [3, 2])
        self.assertIsInstance(d["/D"], list)
        self.assertIsInstance(d["/BM"], r01.FormName)
        self.assertEqual(d["/BM"], "/Normal")
        self.assertEqual(d["/CA"], 0.35)
        self.assertIsInstance(d["/CA"], float)
        self.assertEqual(d["/OPM"], 1)
        self.assertIsInstance(d["/OPM"], int)

    def test_a_stream_valued_resource_entry_is_refused(self):
        # A stream cannot be carried into the plain-Python IR (a soft-mask
        # transparency group, for instance), so it is refused rather than
        # stringified into a PDF /String.  The PDF is built inline because the
        # stream has to belong to the document that is saved.
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(200.0, 200.0))
        inner = pikepdf.Dictionary()
        inner["/G"] = pdf.make_stream(b"q Q")
        gs = pikepdf.Dictionary()
        gs["/Type"] = pikepdf.Name("/ExtGState")
        gs["/SMask"] = inner
        gd = pikepdf.Dictionary()
        gd["/GSX"] = gs
        fres = pikepdf.Dictionary()
        fres["/ExtGState"] = gd
        d = pikepdf.Dictionary()
        d["/Type"] = pikepdf.Name("/XObject")
        d["/Subtype"] = pikepdf.Name("/Form")
        d["/BBox"] = pikepdf.Array([0, 0, 10, 10])
        d["/Resources"] = fres
        xd = pikepdf.Dictionary()
        xd["/Fm0"] = pdf.make_stream(b"0 0 1 1 re f", d)
        res = pikepdf.Dictionary()
        res["/XObject"] = xd
        page.obj["/Resources"] = res
        page.obj["/Contents"] = pdf.make_stream(b"/Fm0 Do")
        p = self.path()
        pdf.save(p)
        pdf.close()
        with self.assertRaises(r01.ExtractError):
            r01.extract_page(p, 0)


# ---------------------------------------------------------------------- probe
class ProbeCleanSource(_Fixture):
    """A source inside the engine's supported class must pass with exit 0."""

    CLEAN = (b"q 0.5 w 0 0 10 10 re S Q "
             b"BT /F1 12 Tf 10 10 Td (A) Tj ET")

    def test_clean_source_is_supported(self):
        rep = self.probe(self.CLEAN)
        self.assertTrue(rep["supported"], rep)
        self.assertEqual(self.codes(rep, "block"), [])

    def test_clean_source_exits_zero(self):
        self.build(self.CLEAN)
        with contextlib.redirect_stdout(io.StringIO()):
            rc = r00b.main([self.path(), "0"])
        self.assertEqual(rc, 0)

    def test_counts_are_reported(self):
        rep = self.probe(self.CLEAN)
        c = rep["counts"]
        self.assertEqual(c["paths"], 1)
        self.assertEqual(c["text_blocks"], 1)
        self.assertEqual(c["fonts"], 1)
        self.assertEqual(c["mediabox"], [0.0, 0.0, 200.0, 200.0])
        self.assertIn("SOURCE_COUNTS", self.codes(rep, "info"))

    def test_sa_is_whitelisted(self):
        rep = self.probe(self.CLEAN, extgstates={"/GS0": _gs(SA=True, CA=1.0)})
        self.assertNotIn("UNSUPPORTED_EXTGSTATE_KEY", self.codes(rep))
        self.assertTrue(rep["supported"], rep)


class ProbeBlockingConditions(_Fixture):
    """Each blocking condition must be reported with its own code."""

    def test_form_internal_cm(self):
        rep = self.probe(b"/Fm0 Do",
                         forms=[("/Fm0", b"q 1 0 0 1 5 5 cm 0 0 1 1 re f Q", None)])
        self.assertIn("FORM_INTERNAL_CM", self.codes(rep, "block"))
        self.assertFalse(rep["supported"])

    def test_identity_internal_cm_is_not_reported(self):
        rep = self.probe(b"/Fm0 Do",
                         forms=[("/Fm0", b"q 1 0 0 1 0 0 cm 0 0 1 1 re f Q", None)])
        self.assertNotIn("FORM_INTERNAL_CM", self.codes(rep))

    def test_multi_label_bt_direction_change(self):
        rep = self.probe(b"BT /F1 12 Tf 1 0 0 1 10 10 Tm (A) Tj "
                         b"0 1 -1 0 10 10 Tm (B) Tj ET")
        self.assertIn("MULTI_LABEL_BT", self.codes(rep, "block"))

    def test_multi_label_bt_backward_jump_on_one_baseline(self):
        rep = self.probe(b"BT /F1 12 Tf 1 0 0 1 50 10 Tm (A) Tj "
                         b"1 0 0 1 10 10 Tm (B) Tj ET")
        self.assertIn("MULTI_LABEL_BT", self.codes(rep, "block"))

    def test_single_label_block_is_not_reported(self):
        rep = self.probe(b"BT /F1 12 Tf 10 10 Td (A) Tj 20 10 Td (B) Tj ET")
        self.assertNotIn("MULTI_LABEL_BT", self.codes(rep))

    def test_superscript_raise_is_not_a_second_label(self):
        rep = self.probe(b"BT /F1 12 Tf 10 10 Td (A) Tj 20 13 Td (B) Tj ET")
        self.assertNotIn("MULTI_LABEL_BT", self.codes(rep))

    def test_multi_label_bt_run_cap(self):
        body = b"BT /F1 12 Tf " + b"".join(
            b"%d 10 Td (A) Tj " % (10 + 3 * i) for i in range(12)) + b"ET"
        rep = r00b.probe(self.build(body), 0, max_runs_per_bt=5)
        self.assertIn("MULTI_LABEL_BT", self.codes(rep, "block"))

    def test_text_state_across_bt(self):
        rep = self.probe(b"BT 10 10 Td (A) Tj ET")
        self.assertIn("TEXT_STATE_ACROSS_BT", self.codes(rep, "block"))

    def test_form_local_resources(self):
        fres = pikepdf.Dictionary()
        gd = pikepdf.Dictionary()
        gd["/GSX"] = _gs(CA=0.25)
        fres["/ExtGState"] = gd
        rep = self.probe(b"/Fm0 Do",
                         forms=[("/Fm0", b"0 0 1 1 re f", fres)])
        self.assertIn("FORM_LOCAL_RESOURCES", self.codes(rep, "block"))

    def test_form_local_resources_identical_to_the_page_is_not_reported(self):
        fres = pikepdf.Dictionary()
        gd = pikepdf.Dictionary()
        gd["/GS0"] = _gs(CA=0.25, ca=1.0)
        fres["/ExtGState"] = gd
        rep = self.probe(b"/Fm0 Do",
                         extgstates={"/GS0": _gs(CA=0.25, ca=1.0)},
                         forms=[("/Fm0", b"0 0 1 1 re f", fres)])
        self.assertNotIn("FORM_LOCAL_RESOURCES", self.codes(rep))

    def test_unsupported_extgstate_key(self):
        rep = self.probe(b"q 0.5 w 0 0 10 10 re S Q",
                         extgstates={"/GS0": _gs(Foo=1.0)})
        self.assertIn("UNSUPPORTED_EXTGSTATE_KEY", self.codes(rep, "block"))

    def test_non_similarity_ctm_on_a_path(self):
        rep = self.probe(b"q 1 0 0.5 1 0 0 cm 0 0 10 10 re S Q")
        self.assertIn("NON_SIMILARITY_CTM", self.codes(rep, "block"))

    def test_non_similarity_ctm_on_text(self):
        rep = self.probe(b"BT /F1 12 Tf 1 0 0.5 1 10 10 Tm (A) Tj ET")
        self.assertIn("NON_SIMILARITY_CTM", self.codes(rep, "block"))

    def test_unsupported_paint(self):
        rep = self.probe(b"q /Sh0 sh Q")
        self.assertIn("UNSUPPORTED_PAINT", self.codes(rep, "block"))

    def test_unknown_operator_is_unsupported_paint(self):
        rep = self.probe(b"q 0.5 w 0 0 10 10 re S zz Q")
        self.assertIn("UNSUPPORTED_PAINT", self.codes(rep, "block"))

    def test_inline_image(self):
        rep = self.probe(b"q BI /W 1 /H 1 /BPC 8 /CS /DeviceGray ID \x00 EI Q")
        self.assertIn("INLINE_IMAGE", self.codes(rep, "block"))

    def test_unsupported_source_exits_two(self):
        self.build(b"q /Sh0 sh Q")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = r00b.main([self.path(), "0"])
        self.assertEqual(rc, 2)

    def test_findings_carry_a_count_and_examples(self):
        rep = self.probe(b"/Fm0 Do",
                         forms=[("/Fm0", b"q 1 0 0 1 5 5 cm 0 0 1 1 re f Q", None)])
        f = [x for x in rep["findings"] if x["code"] == "FORM_INTERNAL_CM"][0]
        self.assertEqual(f["severity"], "block")
        self.assertEqual(f["count"], 1)
        self.assertEqual(f["examples"], ["/Fm0"])
        self.assertTrue(f["detail"])


class ProbeUnmodelledTextState(_Fixture):
    """`Tc` / `Tw` / `Tr` are in `MODELLED_OPS` but the extractor DISCARDS
    all three, so a source using them is silently mis-laid-out.  The probe must
    refuse it."""

    def test_non_zero_tc_is_refused(self):
        rep = self.probe(b"BT /F1 12 Tf 2 Tc 10 10 Td (A) Tj ET")
        self.assertIn("UNMODELLED_TEXT_STATE", self.codes(rep, "block"))
        self.assertFalse(rep["supported"])

    def test_non_zero_tw_is_refused(self):
        rep = self.probe(b"BT /F1 12 Tf 3 Tw 10 10 Td (A B) Tj ET")
        self.assertIn("UNMODELLED_TEXT_STATE", self.codes(rep, "block"))

    def test_invisible_text_mode_is_refused(self):
        rep = self.probe(b"BT /F1 12 Tf 3 Tr 10 10 Td (A) Tj ET")
        self.assertIn("UNMODELLED_TEXT_STATE", self.codes(rep, "block"))

    def test_the_default_values_are_not_reported(self):
        for body in (b"BT /F1 12 Tf 0 Tc 10 10 Td (A) Tj ET",
                     b"BT /F1 12 Tf 0 Tw 10 10 Td (A) Tj ET",
                     b"BT /F1 12 Tf 0 Tr 10 10 Td (A) Tj ET",
                     b"BT /F1 12 Tf 10 10 Td (A) Tj ET"):
            rep = self.probe(body)
            self.assertNotIn("UNMODELLED_TEXT_STATE", self.codes(rep), body)

    def test_the_finding_names_the_operator_and_value(self):
        rep = self.probe(b"BT /F1 12 Tf 2 Tc 10 10 Td (A) Tj ET")
        f = [x for x in rep["findings"]
             if x["code"] == "UNMODELLED_TEXT_STATE"][0]
        self.assertEqual(f["severity"], "block")
        self.assertIn("Tc", f["detail"])
        self.assertEqual(f["examples"], ["Tc 2.0"])


class ProbeFormUnmodelledOps(_Fixture):
    """`r05_layer2.form_subpaths` has no `else` branch, so an operator it does
    not model is silently DROPPED from the emitted marker with a SUPPORTED
    verdict.  The probe must refuse any such Form."""

    def test_q_q_inside_a_form_is_refused(self):
        rep = self.probe(b"/Fm0 Do",
                         forms=[("/Fm0", b"3 w q 0 0 m 1 1 l S Q "
                                        b"0.5 w 0 0 m 1 1 l S", None)])
        self.assertIn("FORM_UNMODELLED_OPS", self.codes(rep, "block"))
        self.assertFalse(rep["supported"])

    def test_a_clip_inside_a_form_is_refused(self):
        rep = self.probe(b"/Fm0 Do",
                         forms=[("/Fm0", b"0 0 1 1 re W n 0 0 m 1 1 l S", None)])
        self.assertIn("FORM_UNMODELLED_OPS", self.codes(rep, "block"))

    def test_a_nested_do_inside_a_form_is_refused(self):
        rep = self.probe(b"/Fm0 Do",
                         forms=[("/Fm0", b"0 0 m 1 1 l S /Fm1 Do", None),
                                ("/Fm1", b"0 0 m 1 1 l S", None)])
        self.assertIn("FORM_UNMODELLED_OPS", self.codes(rep, "block"))

    def test_text_inside_a_form_is_refused(self):
        rep = self.probe(b"/Fm0 Do",
                         forms=[("/Fm0", b"BT /F1 12 Tf (A) Tj ET "
                                        b"0 0 m 1 1 l S", None)])
        self.assertIn("FORM_UNMODELLED_OPS", self.codes(rep, "block"))

    def test_a_fully_modelled_form_is_not_reported(self):
        body = (b"0.5 w [3 1] 0 d /GS0 gs 1 j 1 J 10 M "
                b"0 0 0 rg 0 0 0 RG "
                b"0 0 m 1 1 l h S 0 0 m 1 1 l f")
        rep = self.probe(b"/Fm0 Do", forms=[("/Fm0", body, None)])
        self.assertNotIn("FORM_UNMODELLED_OPS", self.codes(rep))

    def test_the_finding_names_the_dropped_operators(self):
        rep = self.probe(b"/Fm0 Do",
                         forms=[("/Fm0", b"q 0 0 m 1 1 l S Q", None)])
        f = [x for x in rep["findings"]
             if x["code"] == "FORM_UNMODELLED_OPS"][0]
        self.assertEqual(f["severity"], "block")
        self.assertIn("q", f["detail"])


class ProbeStackedLabels(_Fixture):
    """Two labels stacked vertically in one BT block used to pass the probe and
    both got the SAME anchor.  The new branch must catch them without
    mis-flagging a superscript or a combining accent."""

    def test_two_labels_stacked_vertically_are_refused(self):
        rep = self.probe(b"BT /F1 12 Tf 1 0 0 1 10 10 Tm (A) Tj "
                         b"1 0 0 1 10 25 Tm (B) Tj ET")
        self.assertIn("MULTI_LABEL_BT", self.codes(rep, "block"))
        self.assertFalse(rep["supported"])

    def test_a_superscript_is_still_one_label(self):
        rep = self.probe(b"BT /F1 12 Tf 1 0 0 1 10 10 Tm (A) Tj "
                         b"1 0 0 1 20 13 Tm (B) Tj ET")
        self.assertNotIn("MULTI_LABEL_BT", self.codes(rep))

    def test_a_combining_accent_is_still_one_label(self):
        # the accent restarts (`dax < 0` when the base glyph resumes) but its
        # excursion is a fraction of the glyph size, not a line height
        rep = self.probe(b"BT /F1 12 Tf 1 0 0 1 10 10 Tm (A) Tj "
                         b"1 0 0 1 12 13 Tm (B) Tj "
                         b"1 0 0 1 10 10 Tm (C) Tj ET")
        self.assertNotIn("MULTI_LABEL_BT", self.codes(rep))

    def test_a_stacked_label_below_is_refused(self):
        rep = self.probe(b"BT /F1 12 Tf 1 0 0 1 10 40 Tm (A) Tj "
                         b"1 0 0 1 10 10 Tm (B) Tj ET")
        self.assertIn("MULTI_LABEL_BT", self.codes(rep, "block"))


class ProbeReadOnly(_Fixture):
    """The probe must never write to the source."""

    def test_source_bytes_and_mtime_are_unchanged(self):
        src = self.build(b"q 0.5 w 0 0 10 10 re S Q")
        with open(src, "rb") as fh:
            before_bytes = fh.read()
        before_mtime = os.stat(src).st_mtime_ns
        before_size = os.stat(src).st_size
        rep = r00b.probe(src, 0)
        self.assertTrue(rep["supported"])
        with open(src, "rb") as fh:
            after_bytes = fh.read()
        self.assertEqual(before_bytes, after_bytes)
        self.assertEqual(before_mtime, os.stat(src).st_mtime_ns)
        self.assertEqual(before_size, os.stat(src).st_size)

    def test_json_output_writes_only_the_named_file(self):
        src = self.build(b"q 0.5 w 0 0 10 10 re S Q")
        before = sorted(os.listdir(self.root))
        out = os.path.join(self.root, "probe.json")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = r00b.main([src, "0", "--json", out])
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(os.listdir(self.root)), sorted(before + ["probe.json"]))
        with open(out, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertIn("supported", data)
        self.assertIn("findings", data)

    def test_the_probe_imports_no_emission_layer(self):
        with open(os.path.join(SCRIPTS, "r00b_probe.py"), encoding="utf-8") as fh:
            src = fh.read()
        for mod in ("r04_layer1", "r05_layer2", "r06_layer3", "r07_emit", "r08_audit"):
            self.assertNotIn(f"import {mod}", src)
            self.assertNotIn(f"from {mod}", src)

    def test_the_probe_holds_no_project_constant(self):
        """The shipped probe must carry no caller-specific figure or path constant.

        The assertion is unchanged; only the token list is built from fragments
        so that this shipped test file does not itself embed the very strings it
        forbids -- a test that names a caller's figure is the same leak, one
        directory up.
        """
        forbidden = (
            "fig" + ".S6",
            "Fig" + "4B",
            "Tele" + "scope",
            "Desk" + "top",
            "fig4" + "_rebuild",
        )
        with open(os.path.join(SCRIPTS, "r00b_probe.py"), encoding="utf-8") as fh:
            src = fh.read()
        for token in forbidden:
            self.assertNotIn(token, src)


class ProbeFractionAndTz(_Fixture):
    """`UNSUPPORTED_MATHTEXT_FRACTION` re-label and the `TEXT_STATE_TZ` refusal.

    The fraction re-label's base predicate is IDENTICAL to the stacked-label
    branch, so it is a strict subset of `MULTI_LABEL_BT` - which already yields
    a BLOCK - and `supported` is `not any(severity == BLOCK)`.  It is therefore
    BLOCK itself, naming the pair for what it is, and enabling it can never
    newly refuse a source.  While either threshold is unset the finding is
    SKIPPED with a recorded reason.
    """

    #: A value that is wide enough to admit the fixtures below once set.
    MAX_EM = 3.0
    SIZE_TOL_EM = 0.5

    def _set_constants(self, max_em=MAX_EM, size_tol=SIZE_TOL_EM):
        old = (r00b.FRACTION_MAX_EM, r00b.FRACTION_SIZE_TOL_EM)
        r00b.FRACTION_MAX_EM = max_em
        r00b.FRACTION_SIZE_TOL_EM = size_tol
        self.addCleanup(setattr, r00b, "FRACTION_MAX_EM", old[0])
        self.addCleanup(setattr, r00b, "FRACTION_SIZE_TOL_EM", old[1])

    @staticmethod
    def _block(*runs):
        """A `_walk_page`-shaped block: `{"runs": [((ox,oy),(dx,dy),size)]}`."""
        return {"runs": list(runs)}

    @staticmethod
    def _run(ox, oy, size=12.0, dx=1.0, dy=0.0):
        return ((ox, oy), (dx, dy), size)

    def _corpus(self):
        """Every stacked-label shape the existing branch already catches."""
        return [
            # two labels stacked vertically
            self._block(self._run(10, 10), self._run(10, 25)),
            # a stacked label BELOW
            self._block(self._run(10, 40), self._run(10, 10)),
            # a superscript: continues forward, NOT a stacked label
            self._block(self._run(10, 10), self._run(20, 13)),
            # a combining accent: restarts, small excursion
            self._block(self._run(10, 10), self._run(12, 13),
                        self._run(10, 10)),
            # an origin jumping back on the SAME baseline
            self._block(self._run(40, 10), self._run(10, 10)),
            # a writing-direction change
            self._block(self._run(10, 10), self._run(10, 10, dx=0.0, dy=1.0)),
            # a candidate fraction pair: same size, small perpendicular
            self._block(self._run(10, 10), self._run(10, 17)),
            # a single run
            self._block(self._run(10, 10)),
        ]

    # ------------------------------------------------------------- fraction
    def test_fraction_finding_is_a_subset_of_multi_label_bt(self):
        self._set_constants()
        blocks = self._corpus()
        frac = r00b._fraction_groups(blocks, r00b.DEFAULT_MAX_RUNS_PER_BT)
        multi = r00b._multi_label_blocks(blocks, r00b.DEFAULT_MAX_RUNS_PER_BT)
        frac_idx = {i for i, _n, _k, _m in frac}
        multi_idx = {i for i, _n, _w in multi}
        self.assertTrue(frac_idx, "the fixture must produce at least one pair")
        self.assertLessEqual(frac_idx, multi_idx,
                             "every fraction block must also be a stacked-label "
                             "block: the base predicate is identical and every "
                             "extra conjunct only narrows it")

    def test_fraction_finding_is_block_severity_and_cannot_change_the_verdict(self):
        body = b"BT /F1 12 Tf 1 0 0 1 10 10 Tm (A) Tj 1 0 0 1 10 17 Tm (B) Tj ET"
        # With the constants explicitly UNSET the finding is skipped, with a
        # recorded reason.  The module default is now SET, so the off case has
        # to be forced rather than assumed from the module state.
        self._set_constants(max_em=None, size_tol=None)
        rep_off = self.probe(body)
        self.assertIn("UNSUPPORTED_MATHTEXT_FRACTION_SKIPPED",
                      self.codes(rep_off, "info"))
        self.assertNotIn("UNSUPPORTED_MATHTEXT_FRACTION", self.codes(rep_off))
        # With them set it appears, at BLOCK severity.
        self._set_constants()
        rep_on = self.probe(body)
        codes_on = {f["code"]: f["severity"] for f in rep_on["findings"]}
        self.assertIn("UNSUPPORTED_MATHTEXT_FRACTION", codes_on)
        self.assertEqual(codes_on["UNSUPPORTED_MATHTEXT_FRACTION"], "block")
        # Promoting it to BLOCK cannot change the verdict: the base predicate is
        # identical to the stacked-label branch, so this fixture already yields
        # `MULTI_LABEL_BT` (a BLOCK) with the constants unset.
        self.assertEqual(rep_on["supported"], rep_off["supported"])

    def test_fraction_finding_uses_the_probe_recorded_size(self):
        # The base predicate's floor is
        # `max(BASELINE_TOL_PT, STACKED_LABEL_MIN_EM * runs[j][2])`, so the
        # SAME geometry classifies differently depending on the size the PROBE
        # recorded for the later run.  |dpy| = 4.0 pt:
        #   size 12 -> floor 6.0 -> 4.0 > 6.0 is False -> not a pair
        #   size 2  -> floor 1.0 -> 4.0 > 1.0 is True  -> a pair
        self._set_constants()
        big = self._block(self._run(10, 10, size=12.0),
                          self._run(10, 14, size=12.0))
        small = self._block(self._run(10, 10, size=2.0),
                            self._run(10, 14, size=2.0))
        self.assertEqual(r00b._fraction_groups([big], 200), [])
        self.assertEqual(len(r00b._fraction_groups([small], 200)), 1)
        # and the recorded size really is `tfs * ln`, so a scaled CTM changes it
        page = self.build(b"q 2 0 0 2 0 0 cm BT /F1 12 Tf 1 0 0 1 5 5 Tm "
                          b"(A) Tj ET Q")
        import pikepdf as _pk
        with _pk.open(page) as p:
            walk = r00b._walk_page(p.pages[0].obj, 200)
        sizes = [r[2] for b in walk["blocks"] for r in b["runs"]]
        self.assertEqual(len(sizes), 1)
        self.assertAlmostEqual(sizes[0], 24.0, places=6)   # tfs 12 * ln 2

    # ------------------------------------------------------------------ Tz
    def test_tz_not_100_is_reported(self):
        rep = self.probe(b"BT /F1 12 Tf 80 Tz 10 10 Td (A) Tj ET")
        self.assertIn("TEXT_STATE_TZ", self.codes(rep, "block"))
        self.assertFalse(rep["supported"])

    def test_tz_100_is_not_reported(self):
        for body in (b"BT /F1 12 Tf 100 Tz 10 10 Td (A) Tj ET",
                     b"BT /F1 12 Tf 10 10 Td (A) Tj ET"):
            rep = self.probe(body)
            self.assertNotIn("TEXT_STATE_TZ", self.codes(rep), body)


class ProbeImportIsolation(_Fixture):
    """`r00b_probe` must not pull in the emission layers."""

    def test_probe_imports_no_emission_layer_in_a_fresh_interpreter(self):
        # This module imports `reflow_panel`, which pulls r04..r08 into
        # `sys.modules` of THIS process, so an in-process assertion proves
        # nothing.  It has to be a fresh interpreter.
        import subprocess
        code = (
            "import sys; sys.path.insert(0, %r); "
            "import r00b_probe; "
            "print(','.join(sorted(m for m in sys.modules "
            "if m.split('_')[0] in ('r04','r05','r06','r07','r08'))))"
            % SCRIPTS)
        out = subprocess.run([sys.executable, "-c", code],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "",
                         f"r00b_probe pulled in emission modules: "
                         f"{out.stdout.strip()}")


# --------------------------------------------------------------- T10 segments
#: The Layer-3 fields `plan_text` reads.  `edge_proximity_pt` is tiny so a label
#: in the middle of the frame is `interior` and may legitimately find no anchor.
T10_SPEC = {
    "source_frame_td": [0.0, 0.0, 100.0, 100.0],
    "geom_tolerance_pt": 0.02,
    "anchor_search_pt": 12.0,
    "edge_proximity_pt": 1.0,
    "prune_match": "bbox",
    "prune_rects_td": [],
    "tick_size_pt": 8.0,
    "script_size_pt": 6.0,
    "max_text_segments": 4,
    "superscript_rules": [],
    "merge_superscripts": False,
}


def mk_text_block(idx=0, segs=()):
    """A `TextBlock` with one run per `(text, size)` segment.

    Each run starts where the previous one ended; an ODD-indexed run (a script)
    is raised 2.0 pt above its base, which is the geometry `plan_text` turns
    into `raise_em`.  `page_h` is 200 in `mk_page`, so PDF y = 150 is top-down
    y = 50 -- comfortably `interior` for a 100x100 frame.
    """
    runs = []
    x = 40.0
    for i, (txt, size) in enumerate(segs):
        adv = 4.0 * len(txt) * (float(size) / 8.0)
        runs.append(r01.TextRun(
            text=txt, font_res="/F1", font_base="ArialMT", size=float(size),
            origin=(x, 152.0 if i % 2 else 150.0),
            direction=(1.0, 0.0), advance=adv, cids=()))
        x += adv
    return r01.TextBlock(idx=idx, runs=runs, gstate=r01.GState(),
                         fonts_used=["/F1"])


class T10TextSegments(unittest.TestCase):
    """T10: N-segment text groups are consumed as consecutive (base, script)
    PAIRS, and a trailing ODD segment is a STANDALONE base.

    The semantics are deliberately NOT a nested chain (base > script > script):
    the emitted run model has no representation for a script that is itself a
    base, and the common odd-count label shape is a second base ("H2O",
    "10-3 M"), not a doubly-raised exponent.  These tests pin the pairing, the
    standalone trailing base, and the consequence for `inert_rules`.
    """

    AFF = {"sx": 1.0, "sy": 1.0, "tx": 0.0, "ty": 0.0}

    def _plan(self, segs, **over):
        spec = dict(T10_SPEC)
        spec.update(over)
        tb = mk_text_block(segs=segs)
        page = mk_page()
        page.text_blocks = [tb]
        return r06.plan_text(page, spec, self.AFF, [tb], 200.0)

    def test_three_segments_emit_base_script_base(self):
        plan = self._plan([("H", 8.0), ("2", 5.0), ("O", 8.0)])
        runs = plan["plans"][0]["emitted_runs"]
        self.assertEqual([(r["text"], r["role"], r["size"]) for r in runs],
                         [("H", "base", 8.0), ("2", "script", 6.0),
                          ("O", "base", 8.0)])
        # The trailing odd segment carries NO raise and NO origin.
        self.assertNotIn("raise_pt", runs[2])
        self.assertNotIn("raise_em", runs[2])
        # The script is raised by the source raise scaled to tick size.
        self.assertGreater(runs[1]["raise_pt"], 0.0)

    def test_four_segments_emit_two_pairs(self):
        plan = self._plan([("H", 8.0), ("2", 5.0), ("O", 8.0), ("3", 5.0)])
        runs = plan["plans"][0]["emitted_runs"]
        self.assertEqual([(r["text"], r["role"]) for r in runs],
                         [("H", "base"), ("2", "script"),
                          ("O", "base"), ("3", "script")])

    def test_non_first_pair_rule_of_a_four_segment_group_is_live(self):
        # ("O", "3") is the SECOND pair; it IS formed, so its rule is not inert.
        rule = {"base_text": "O", "script_text": "3", "emit": "O3",
                "reason": "declared"}
        plan = self._plan([("H", 8.0), ("2", 5.0), ("O", 8.0), ("3", 5.0)],
                          superscript_rules=[rule])
        self.assertEqual(plan["inert_rules"], [])

    def test_straddling_rule_of_a_three_segment_group_is_inert(self):
        # ("2", "O") straddles the standalone trailing base, so no pair is ever
        # formed for it and the rule genuinely is NOT in force: `inert_rules`
        # must report it rather than let the author believe it applies.
        rule = {"base_text": "2", "script_text": "O", "emit": "2O",
                "reason": "declared"}
        plan = self._plan([("H", 8.0), ("2", 5.0), ("O", 8.0)],
                          superscript_rules=[rule])
        self.assertEqual([r["base_text"] for r in plan["inert_rules"]], ["2"])

    def test_first_pair_rule_of_a_three_segment_group_is_live(self):
        rule = {"base_text": "H", "script_text": "2", "emit": "H2",
                "reason": "declared"}
        plan = self._plan([("H", 8.0), ("2", 5.0), ("O", 8.0)],
                          superscript_rules=[rule], merge_superscripts=True)
        self.assertEqual(plan["inert_rules"], [])
        runs = plan["plans"][0]["emitted_runs"]
        self.assertEqual([(r["text"], r["role"]) for r in runs],
                         [("H2", "merged"), ("O", "base")])

    def test_max_text_segments_is_a_hard_error(self):
        five = [("a", 8.0), ("b", 5.0), ("c", 8.0), ("d", 5.0), ("e", 8.0)]
        with self.assertRaises(r06.Layer3Error) as cm:
            self._plan(five)
        self.assertIn("max_text_segments", str(cm.exception))
        # Raising the declared ceiling accepts the same group.
        plan = self._plan(five, max_text_segments=5)
        self.assertEqual(len(plan["plans"][0]["emitted_runs"]), 5)

    def test_base_not_larger_than_script_is_refused(self):
        with self.assertRaises(r06.Layer3Error):
            self._plan([("H", 5.0), ("2", 8.0)])

    def test_single_segment_is_one_base(self):
        plan = self._plan([("abc", 8.0)])
        runs = plan["plans"][0]["emitted_runs"]
        self.assertEqual([(r["text"], r["role"], r["size"]) for r in runs],
                         [("abc", "base", 8.0)])


class T11SideAwareTickSets(unittest.TestCase):
    """P1-8: a TOP-side label must search the TOP spine's tick set.

    `E7TopRightAnchors` calls `find_anchor` with a hand-built list, so nothing
    pinned the actual bug fix: `plan_text` picks `x_ticks_top` for a `top` label
    and `x_ticks_bottom` otherwise.  Without that, a top label could anchor to
    the x of a BOTTOM-spine tick.
    """

    FRAME = [0.0, 0.0, 100.0, 100.0]

    def _tick(self, idx, x, y_on_pdf, y_off_pdf):
        """A 2-point tick whose ON point sits on a spine (device PDF coords).

        With `page_h == 100` a top-down spine y of 0 is PDF y 100 (the top
        spine) and a top-down y of 100 is PDF y 0 (the bottom spine).
        """
        pts = ((x, y_on_pdf), (x, y_off_pdf))
        return r01.PathPrim(
            idx=idx, ctor_ops=(("m", (pts[0],)), ("l", (pts[1],))),
            pts=pts,
            rect=(min(p[0] for p in pts), min(p[1] for p in pts),
                  max(p[0] for p in pts), max(p[1] for p in pts)),
            paint="S",
            gstate=r01.GState(ctm=(1, 0, 0, 1, 0, 0), lw=0.5),
            role="L2_TICK", subrole="major")

    def _bottom_tick(self, idx, x):
        # on the bottom spine (top-down y = 100 -> PDF y = 0), pointing down
        return self._tick(idx, x, 0.0, -3.0)

    def _top_tick(self, idx, x):
        # on the top spine (top-down y = 0 -> PDF y = 100), pointing up
        return self._tick(idx, x, 100.0, 103.0)

    def test_tick_geometry_splits_by_spine(self):
        xb, xt, y = r06._tick_geometry(
            [self._bottom_tick(1, 20.0), self._top_tick(2, 80.0)],
            100.0, self.FRAME, 0.02)
        self.assertEqual([t["index"] for t in xb], [1])
        self.assertEqual([t["index"] for t in xt], [2])
        self.assertEqual(y, [])

    def _plan(self, tb, ticks):
        spec = dict(T10_SPEC)
        spec["anchor_search_pt"] = 100.0
        page = mk_page()
        page.page_h = 100.0
        page.text_blocks = [tb]
        return r06.plan_text(page, spec, {"sx": 1.0, "sy": 1.0, "tx": 0.0, "ty": 0.0},
                             list(ticks) + [tb], 100.0)

    def test_plan_text_gives_a_top_label_the_top_tick_set(self):
        # A top-side label centred at x = 80 must anchor to the TOP tick (x=80),
        # never to the bottom tick (x=20), even though both are within reach of
        # a 100 pt search.
        tb = r01.TextBlock(
            idx=0,
            runs=[r01.TextRun(text="A", font_res="/F1", font_base="ArialMT",
                              size=8.0, origin=(78.0, 108.0),
                              direction=(1.0, 0.0), advance=4.0, cids=())],
            gstate=r01.GState(), fonts_used=["/F1"])
        plan = self._plan(tb, [self._bottom_tick(1, 20.0), self._top_tick(2, 80.0)])
        self.assertEqual(plan["plans"][0]["side"], "top")
        self.assertEqual(plan["plans"][0]["group"]["anchor"]["anchor_index"], 2)

    def test_plan_text_gives_a_bottom_label_the_bottom_tick_set(self):
        tb = r01.TextBlock(
            idx=0,
            runs=[r01.TextRun(text="A", font_res="/F1", font_base="ArialMT",
                              size=8.0, origin=(18.0, -8.0),
                              direction=(1.0, 0.0), advance=4.0, cids=())],
            gstate=r01.GState(), fonts_used=["/F1"])
        plan = self._plan(tb, [self._bottom_tick(1, 20.0), self._top_tick(2, 80.0)])
        self.assertEqual(plan["plans"][0]["side"], "bottom")
        self.assertEqual(plan["plans"][0]["group"]["anchor"]["anchor_index"], 1)


class T11SideAwareDeliveredDelta(unittest.TestCase):
    """P1-8: the delivered delta must be side-aware, not left-only.

    `r00_spec.DELIVERED_SIDE_KEYS` declares four sides, and
    `r08_audit._side_geometry` measures each against its own spine, but nothing
    tested it: the project spec declares only `side: "left"`.
    """

    FRAME = [0.0, 0.0, 100.0, 100.0]

    def _record(self, side):
        # one record whose edge is 4 pt inside the relevant spine
        return {
            "bt_index": 0, "source_text": "A", "side": side,
            "emitted_text": "A", "origin_td": [40.0, 50.0],
            "total_width_pt": 10.0,
            "bbox_td": [40.0, 44.0, 50.0, 56.0],
        }

    def test_every_declared_side_has_a_key_pair(self):
        self.assertEqual(set(r00.DELIVERED_SIDE_KEYS), {"left", "right", "bottom", "top"})
        for keys in r00.DELIVERED_SIDE_KEYS.values():
            self.assertEqual(len(keys), 2)

    def test_side_geometry_measures_against_its_own_spine(self):
        left_edge, left_gap = r08._side_geometry("left", self._record("left"), self.FRAME)
        self.assertAlmostEqual(left_edge, 50.0, places=9)     # right edge
        self.assertAlmostEqual(left_gap, 0.0 - 50.0, places=9)  # fx0 - right

        right_edge, right_gap = r08._side_geometry("right", self._record("right"), self.FRAME)
        self.assertAlmostEqual(right_edge, 40.0, places=9)    # left edge
        self.assertAlmostEqual(right_gap, 40.0 - 100.0, places=9)

        bot_edge, bot_gap = r08._side_geometry("bottom", self._record("bottom"), self.FRAME)
        self.assertAlmostEqual(bot_edge, 44.0, places=9)      # bbox top
        self.assertAlmostEqual(bot_gap, 44.0 - 100.0, places=9)

        top_edge, top_gap = r08._side_geometry("top", self._record("top"), self.FRAME)
        self.assertAlmostEqual(top_edge, 56.0, places=9)      # bbox bottom
        self.assertAlmostEqual(top_gap, 0.0 - 56.0, places=9)

    def test_unknown_side_is_a_key_error(self):
        with self.assertRaises(KeyError):
            r08._side_geometry("diagonal", self._record("left"), self.FRAME)

    def test_delivered_delta_table_matches_a_top_side_reference(self):
        spec = {
            "target_frame_td": self.FRAME,
            "delivered_reference_labels": [{
                "source_text": "A", "side": "top",
                "delivered_bottom_edge_td": 54.0,
                "delivered_gap_to_top_spine_pt": -54.0,
                "reason": "measured",
            }],
        }
        tbl = r08.delivered_delta_table(spec, {"records": [self._record("top")]})
        self.assertEqual(tbl["n_declared"], 1)
        self.assertEqual(tbl["n_matched"], 1)
        row = tbl["rows"][0]
        self.assertTrue(row["matched"])
        self.assertAlmostEqual(row["prototype_edge_td"], 56.0, places=6)
        self.assertAlmostEqual(row["delta_edge_pt"], 2.0, places=6)
        # the legacy left-side aliases must NOT appear for a non-left side
        self.assertNotIn("delivered_right_edge_td", row)
        self.assertNotIn("delta_right_edge_pt", row)

    def test_delivered_delta_table_keeps_the_left_aliases(self):
        spec = {
            "target_frame_td": self.FRAME,
            "delivered_reference_labels": [{
                "source_text": "A", "side": "left",
                "delivered_right_edge_td": 48.0,
                "delivered_gap_to_left_spine_pt": -48.0,
                "reason": "measured",
            }],
        }
        row = r08.delivered_delta_table(
            spec, {"records": [self._record("left")]})["rows"][0]
        self.assertIn("delivered_right_edge_td", row)
        self.assertIn("prototype_right_edge_td", row)
        self.assertIn("delta_right_edge_pt", row)
        self.assertIn("delta_gap_to_left_spine_pt", row)


class T12MultiSubpathEmission(unittest.TestCase):
    """P1-8: `mk_marker`'s default `form_ops` is a single `S`, so
    `form_subpaths` was never exercised with TWO subpaths on the emission side.
    """

    AFF = {"sx": 1.0, "sy": 1.0, "tx": 0.0, "ty": 0.0}

    def _marker(self, form_ops):
        return r01.MarkerPrim(
            idx=0, name="/M0", form_bbox=(0, 0, 4, 4), form_matrix=None,
            form_ops=form_ops, anchor=(10, 10),
            gstate=r01.GState(ctm=(1, 0, 0, 1, 0, 0), lw=0.5), role="L2_MARKER")

    def _emission(self, form_ops):
        m = self._marker(form_ops)
        page = mk_page(markers=[m])
        spec = dict(SPEC)
        spec.update({"marker_inline": True, "marker_scale": 1.0,
                     "drop_gridlines": False, "contrast_backdrop_grey": 1.0})
        return r07.build_emission(
            page, spec, self.AFF, {"cell_prims": [m]}, {},
            {"dropped": [], "inert_rules": []}, {"records": []}, 200.0, 0.0)

    def test_two_subpaths_painted_differently_are_both_emitted(self):
        ops = (("m", ((0.0, 0.0),)), ("l", ((1.0, 1.0),)), ("S", ()),
               ("m", ((2.0, 0.0),)), ("l", ((3.0, 1.0),)), ("f", ()))
        em = self._emission(ops)
        joined = " ".join(em["lines"])
        self.assertIn(" S", joined)
        self.assertIn(" f", joined)

    def test_per_subpath_state_is_emitted_not_inherited(self):
        # the Form sets its own pen per subpath; both must reach the output
        ops = (("3", ()), ("w", (3.0,)), ("m", ((0.0, 0.0),)), ("l", ((1.0, 1.0),)),
               ("S", ()),
               ("w", (0.25,)), ("m", ((2.0, 0.0),)), ("l", ((3.0, 1.0),)), ("S", ()))
        em = self._emission(ops)
        widths = [ln for ln in em["lines"] if ln.endswith(" w")]
        self.assertIn("3 w", widths)
        self.assertIn("0.25 w", widths)

    def test_form_subpaths_records_the_state_of_each_subpath(self):
        m = self._marker((("w", (2.0,)), ("m", ((0.0, 0.0),)), ("l", ((1.0, 1.0),)),
                          ("S", ()),
                          ("w", (0.5,)), ("m", ((2.0, 0.0),)), ("l", ((3.0, 1.0),)),
                          ("f", ())))
        subs = r05.form_subpaths(m)
        self.assertEqual([s["paint"] for s in subs], ["S", "f"])
        self.assertEqual(subs[0]["state"]["lw"], 2.0)
        self.assertEqual(subs[1]["state"]["lw"], 0.5)

    def test_marker_emission_reports_both_paints(self):
        m = self._marker((("m", ((0.0, 0.0),)), ("l", ((1.0, 1.0),)), ("S", ()),
                          ("m", ((2.0, 0.0),)), ("l", ((3.0, 1.0),)), ("f", ())))
        e = r05.marker_emission(m, self.AFF, 200.0, 200.0, 0.0, SPEC)
        self.assertEqual(e["paints"], ["S", "f"])
        self.assertEqual(len(e["subpaths"]), 2)


class T07DashEmission(unittest.TestCase):
    """P1-8: `dash` was only tested on the extract side.  Nothing pinned that
    the SOURCE `d` is dropped and `[] 0 d` is emitted PER PRIMITIVE."""

    AFF = {"sx": 1.0, "sy": 1.0, "tx": 0.0, "ty": 0.0}

    def _page_with(self, prims):
        page = mk_page(paths=list(prims))
        # a source-level `d` in the stream, which must be dropped
        page.events = [("gstate", ("d", [[3.0, 1.0], 0.0]))] + list(page.events)
        return page

    def _emission(self, prims):
        page = self._page_with(prims)
        spec = dict(SPEC)
        spec.update({"drop_gridlines": False, "contrast_backdrop_grey": 1.0})
        return r07.build_emission(
            page, spec, self.AFF, {"cell_prims": list(prims)}, {},
            {"dropped": [], "inert_rules": []}, {"records": []}, 200.0, 0.0)

    def _path(self, idx, dash):
        gs = r01.GState(ctm=(1, 0, 0, 1, 0, 0), lw=0.5, dash=dash)
        return r01.PathPrim(
            idx=idx, ctor_ops=(("m", ((10.0, 10.0),)), ("l", ((60.0, 60.0),))),
            pts=((10.0, 10.0), (60.0, 60.0)),
            rect=(10.0, 10.0, 60.0, 60.0), paint="S", gstate=gs, role="L1_DATA")

    def test_the_source_d_operator_is_dropped(self):
        em = self._emission([self._path(0, None)])
        # only the PER-PRIMITIVE dash lines may carry a `d`
        dashes = [ln for ln in em["lines"] if ln.endswith(" d")]
        self.assertEqual(dashes, ["[] 0 d"])

    def test_a_dashless_primitive_emits_an_explicit_empty_dash(self):
        em = self._emission([self._path(0, None)])
        self.assertIn("[] 0 d", em["lines"])

    def test_each_primitive_gets_its_own_dash(self):
        a = self._path(0, ([3.0, 1.0], 0.0))
        b = self._path(1, None)
        em = self._emission([a, b])
        dashes = [ln for ln in em["lines"] if ln.endswith(" d")]
        self.assertEqual(dashes, ["[3 1] 0 d", "[] 0 d"])

    def test_dash_line_formats_the_array_and_phase(self):
        self.assertEqual(r07._dash_line(None), "[] 0 d")
        self.assertEqual(r07._dash_line(([], 0.0)), "[] 0 d")
        self.assertEqual(r07._dash_line(([3.0, 1.0], 0.0)), "[3 1] 0 d")


# ---------------------------------------------------------------------------
# S3.4 - per-family emission-frame assertions.
#
# There is NO single "the emission frame" to assert.  `build_emission` returns
# an op list + a log, while the MediaBox comes from `output_rect(spec, aff)`,
# which takes NO `origin_x` at all.  So each family is pinned separately, and
# the MediaBox is asserted against the SPEC, never against an emission.
# ---------------------------------------------------------------------------
class EmissionFrameFamilies(unittest.TestCase):
    """Every emitted coordinate is the `from_td(out_h, origin_x, ...)` image."""

    AFF = {"sx": 1.0, "sy": 1.0, "tx": 0.0, "ty": 0.0}
    OUT_H = 180.0
    ORIGIN_X = 16.715847

    # ------------------------------------------------------------- fixtures
    def _spec(self):
        s = dict(SPEC)
        s.update({
            "source_frame_td": [0.0, 0.0, 100.0, 100.0],
            "source_cell_td": [0.0, 0.0, 100.0, 100.0],
            "delivered_page_size_pt": [200.0, 200.0],
            "out_page": "cell",
            "marker_inline": True, "marker_scale": 1.0,
            "tick_length_policy": "source", "cap_length_policy": "source",
            "major_tick_length_pt": 3.0, "minor_tick_length_pt": 1.5,
            "geom_tolerance_pt": 0.02,
            "drop_gridlines": False, "contrast_backdrop_grey": 1.0,
        })
        return s

    @staticmethod
    def _l1():
        ops = (("m", ((10.0, 10.0),)), ("l", ((60.0, 40.0),)),
               ("c", ((70.0, 50.0), (80.0, 60.0), (90.0, 70.0))))
        pts = tuple(p for _op, ps in ops for p in ps)
        rect = (min(p[0] for p in pts), min(p[1] for p in pts),
                max(p[0] for p in pts), max(p[1] for p in pts))
        return r01.PathPrim(
            idx=0, ctor_ops=ops, pts=pts, rect=rect, paint="S",
            gstate=r01.GState(ctm=(1, 0, 0, 1, 0, 0), lw=0.5,
                              stroke=("G", (0.0,))),
            role="L1_DATA")

    @staticmethod
    def _cap():
        pts = ((40.0, 100.0), (40.0, 96.0))
        return r01.PathPrim(
            idx=1, ctor_ops=(("m", (pts[0],)), ("l", (pts[1],))), pts=pts,
            rect=(40.0, 96.0, 40.0, 100.0), paint="S",
            gstate=r01.GState(ctm=(1, 0, 0, 1, 0, 0), lw=0.5), role="L2_CAP")

    @staticmethod
    def _tick():
        # ON point on the frame's top-down y = 100 edge, pointing up.
        pts = ((20.0, 100.0), (20.0, 103.0))
        return r01.PathPrim(
            idx=2, ctor_ops=(("m", (pts[0],)), ("l", (pts[1],))), pts=pts,
            rect=(20.0, 100.0, 20.0, 103.0), paint="S",
            gstate=r01.GState(ctm=(1, 0, 0, 1, 0, 0), lw=0.5),
            role="L2_TICK", subrole="major")

    def _build(self, origin_x):
        p, c, t = self._l1(), self._cap(), self._tick()
        m = mk_marker()
        page = mk_page(paths=[p, c, t], markers=[m])
        em = r07.build_emission(
            page, self._spec(), self.AFF, {"cell_prims": [p, c, t, m]}, {},
            {"dropped": [], "x_ticks": [], "inert_rules": []},
            {"records": []}, self.OUT_H, origin_x)
        return em, page

    @staticmethod
    def _emitted_xs(em):
        """Every absolute x the emission log carries, all families."""
        out = []
        for row in em["log"]:
            if row["kind"] == "path" and row["role"] not in ("L2_CAP", "L2_TICK"):
                out += [p[0] for p in row["emitted_pts_pdf"]]
                continue
            d = row["detail"]
            ops = list(d["emitted_ctor_ops_pdf"])
            for sp in d.get("subpaths", []):
                ops += list(sp["emitted_ctor_ops_pdf"])
            for op, pts in ops:
                if op == "h":
                    continue
                if op == "re":
                    out.append(pts[0][0])
                else:
                    out += [p[0] for p in pts]
        return out

    # ------------------------------------------------------------------ L1
    def test_l1_emitted_vertices_are_the_from_td_image(self):
        em, page = self._build(self.ORIGIN_X)
        row = em["log"][0]
        self.assertEqual(row["kind"], "path")
        self.assertEqual(row["role"], "L1_DATA")
        self.assertEqual(row["emitted_ctor_ops"], ["m", "l", "c"])
        emitted = row["emitted_pts_pdf"]
        source_td = self._l1().pts_td(page.page_h)
        self.assertEqual(len(emitted), len(source_td))
        self.assertGreater(len(emitted), 0)
        for (x_pdf, y_pdf), td in zip(emitted, source_td):
            want = r04.from_td(self.OUT_H, self.ORIGIN_X,
                               r04.map_td(self.AFF, td))
            self.assertAlmostEqual(x_pdf, want[0], places=8)
            self.assertAlmostEqual(y_pdf, want[1], places=8)

    # ------------------------------------------------------------------ L2
    def test_l2_marker_cap_tick_are_the_from_td_image(self):
        spec = self._spec()
        page = mk_page(paths=[self._cap(), self._tick()], markers=[mk_marker()])
        src_h = page.page_h
        aff = self.AFF

        # marker: the ONLY absolute coordinate is the flattened anchor, and a
        # form point at (0, 0) flattens to exactly that anchor.
        m = mk_marker()
        e_m = r05.marker_emission(m, aff, src_h, self.OUT_H, self.ORIGIN_X, spec)
        want_anchor = r04.from_td(self.OUT_H, self.ORIGIN_X,
                                  r04.map_td(aff, r04.to_td(src_h, m.anchor)))
        m_pt = e_m["emitted_ctor_ops_pdf"][0][1][0]
        self.assertAlmostEqual(m_pt[0], want_anchor[0], places=8)
        self.assertAlmostEqual(m_pt[1], want_anchor[1], places=8)

        # cap: both endpoints are from_td images of their TD counterparts.
        e_c = r05.cap_emission(self._cap(), aff, src_h, self.OUT_H,
                               self.ORIGIN_X, spec)
        cx_t, cy_t = e_c["target_centre_td"]
        half = e_c["emitted_length_pt"] / 2.0
        a = e_c["emitted_ctor_ops_pdf"][0][1][0]
        b = e_c["emitted_ctor_ops_pdf"][1][1][0]
        for pt, td in ((a, (cx_t - half, cy_t)), (b, (cx_t + half, cy_t))):
            want = r04.from_td(self.OUT_H, self.ORIGIN_X, td)
            self.assertAlmostEqual(pt[0], want[0], places=5)
            self.assertAlmostEqual(pt[1], want[1], places=5)

        # tick: the ON-spine endpoint is the from_td image of its TD anchor.
        e_t = r05.tick_emission(self._tick(), aff, src_h, self.OUT_H,
                                self.ORIGIN_X, spec, spec["source_frame_td"])
        a = e_t["emitted_ctor_ops_pdf"][0][1][0]
        want = r04.from_td(self.OUT_H, self.ORIGIN_X,
                           tuple(e_t["target_on_spine_td"]))
        self.assertAlmostEqual(a[0], want[0], places=5)
        self.assertAlmostEqual(a[1], want[1], places=5)

    # ---------------------------------------------------------------- text
    def _text_plan(self):
        spec = dict(T10_SPEC)
        spec.update({
            "font_regular": "ArialMT", "font_bold": "Arial-BoldMT",
            "font_name_ids": [0, 1, 2, 3, 4, 5, 6],
            "font_regular_ttf": ARIAL_TTF, "font_bold_ttf": ARIAL_TTF,
            # no anchor, so the un-anchored origin branch is the one exercised
            "anchor_search_pt": 0.0,
        })
        page = mk_page()
        page.page_h = 100.0
        tb = r01.TextBlock(
            idx=0,
            runs=[r01.TextRun(text="A", font_res="/F1", font_base="ArialMT",
                              size=8.0, origin=(20.0, 50.0),
                              direction=(1.0, 0.0), advance=4.0, cids=())],
            gstate=r01.GState(), fonts_used=["/F1"])
        page.text_blocks = [tb]
        plan = r06.plan_text(page, spec, self.AFF, [tb], 100.0)
        return spec, page, plan

    @unittest.skipUnless(os.path.isfile(ARIAL_TTF), "needs the system Arial face")
    def test_text_origins_are_the_from_td_image(self):
        # Text arrives PRE-RESOLVED, so the frame is asserted at
        # `resolve_plans`, never at `build_emission`.
        spec, page, plan = self._text_plan()
        self.assertIsNone(plan["plans"][0]["group"]["anchor"])
        res = r06.resolve_plans(plan, page, spec, self.AFF, 100.0,
                                self.ORIGIN_X)
        rec = res["records"][0]
        # the TD origin is the affine image of the source TD origin
        want_td = r04.map_td(self.AFF, tuple(rec["source_origin_td"]))
        self.assertAlmostEqual(rec["origin_td"][0], want_td[0], places=5)
        self.assertAlmostEqual(rec["origin_td"][1], want_td[1], places=5)
        # and origin_pdf is the from_td image of that TD origin
        want = r04.from_td(100.0, self.ORIGIN_X, tuple(rec["origin_td"]))
        self.assertAlmostEqual(rec["origin_pdf"][0], want[0], places=5)
        self.assertAlmostEqual(rec["origin_pdf"][1], want[1], places=5)

    # ------------------------------------------------------------ MediaBox
    def test_mediabox_is_derived_from_the_spec_not_the_emission(self):
        # A SEPARATE assertion: `output_rect` takes NO origin_x, so no emission
        # can move the box.  w / h come from source_cell_td through the affine.
        import inspect
        spec = self._spec()
        spec["source_cell_td"] = [10.0, 20.0, 90.0, 120.0]
        aff = {"sx": 1.5, "sy": 0.8, "tx": 3.0, "ty": -4.0}
        rect = r07.output_rect(spec, aff)
        tx0 = aff["sx"] * 10.0 + aff["tx"]
        ty0 = aff["sy"] * 20.0 + aff["ty"]
        tx1 = aff["sx"] * 90.0 + aff["tx"]
        ty1 = aff["sy"] * 120.0 + aff["ty"]
        w = max(tx0, tx1) - min(tx0, tx1)
        h = max(ty0, ty1) - min(ty0, ty1)
        self.assertEqual(rect["mediabox"], [0.0, 0.0, w, h])
        self.assertEqual(rect["origin_x"], float(min(tx0, tx1)))
        self.assertEqual(rect["out_h"], float(max(ty0, ty1)))
        self.assertNotIn("origin_x",
                         inspect.signature(r07.output_rect).parameters)
        self.assertEqual(r07.output_rect(spec, aff), rect)

    # --------------------------------------------------- non-vacuous control
    @unittest.skipUnless(os.path.isfile(ARIAL_TTF), "needs the system Arial face")
    def test_nonzero_origin_x_changes_every_emitted_x(self):
        # This is what catches a call site that "passed 0.0": a required
        # positional cannot catch it, a measured delta can.
        em_a, _ = self._build(self.ORIGIN_X)
        em_b, _ = self._build(0.0)
        xa, xb = self._emitted_xs(em_a), self._emitted_xs(em_b)
        self.assertEqual(len(xa), len(xb))
        self.assertGreater(len(xa), 0)
        for a, b in zip(xa, xb):
            self.assertAlmostEqual(b - a, self.ORIGIN_X, places=5)

        spec, page, plan = self._text_plan()
        ra = r06.resolve_plans(plan, page, spec, self.AFF, 100.0,
                               self.ORIGIN_X)["records"][0]
        rb = r06.resolve_plans(plan, page, spec, self.AFF, 100.0,
                               0.0)["records"][0]
        self.assertAlmostEqual(rb["origin_pdf"][0] - ra["origin_pdf"][0],
                               self.ORIGIN_X, places=5)


# ---------------------------------------------------------------------------
# S3.3 - bidirectional direct-detector tests for D1 / D2 / D3.
# ---------------------------------------------------------------------------
import math as _d123_math


class D1D2D3DirectDetectors(unittest.TestCase):
    """Every detector is exercised DIRECTLY and again through `run_gates`.

    `tests/` had ZERO references to `detect_diagonal` / `detect_data_circle` /
    `detect_raster`, so the three safety gates were only ever covered
    indirectly: a tightened guard could silently swallow a real hit, or a
    loosened one could fire on a shape the author already accepted, and no test
    would notice.  Each case below therefore asserts BOTH the detector's own
    return value AND the `run_gates` outcome, under an ANISOTROPIC affine with
    `aspect_lock=False` so that only a DETECTOR can refuse.
    """

    ANISO = {"source_frame_td": [0.0, 0.0, 100.0, 100.0],
             "target_frame_td": [0.0, 0.0, 100.0, 50.0]}

    # ------------------------------------------------------------- fixtures
    @staticmethod
    def _prim(idx, ctor_ops, paint, role="L1_DATA", lw=0.5):
        pts = tuple(pt for _op, ps in ctor_ops for pt in ps)
        rect = (min(p[0] for p in pts), min(p[1] for p in pts),
                max(p[0] for p in pts), max(p[1] for p in pts))
        gstate = r01.GState(ctm=(1, 0, 0, 1, 0, 0), lw=lw, stroke=("G", (0.0,)))
        return r01.PathPrim(idx=idx, ctor_ops=tuple(ctor_ops), pts=pts,
                            rect=rect, paint=paint, gstate=gstate, role=role)

    @classmethod
    def _line(cls, a, b, paint="S", idx=0):
        return cls._prim(idx, (("m", (a,)), ("l", (b,))), paint)

    @classmethod
    def _poly(cls, corners, paint, idx=0):
        ops = [("m", (corners[0],))]
        ops += [("l", (c,)) for c in corners[1:]]
        return cls._prim(idx, tuple(ops), paint)

    @classmethod
    def _circle4(cls, cx=50.0, cy=50.0, r=20.0, paint="S", idx=0):
        """A circle drawn with FOUR cubic Beziers (the case min_curves=8 missed)."""
        k = 0.5522847498 * r
        p0, p1 = (cx + r, cy), (cx, cy + r)
        p2, p3 = (cx - r, cy), (cx, cy - r)
        ops = (
            ("m", (p0,)),
            ("c", ((cx + r, cy + k), (cx + k, cy + r), p1)),
            ("c", ((cx - k, cy + r), (cx - r, cy + k), p2)),
            ("c", ((cx - r, cy - k), (cx - k, cy - r), p3)),
            ("c", ((cx + k, cy - r), (cx + r, cy - k), p0)),
        )
        return cls._prim(idx, ops, paint)

    @classmethod
    def _circle8(cls, cx=50.0, cy=50.0, r=20.0, paint="S", idx=0):
        """A circle drawn with EIGHT cubic Beziers."""
        n = 8
        theta = 2.0 * _d123_math.pi / n
        k = 4.0 / 3.0 * _d123_math.tan(theta / 4.0) * r

        def pt(a):
            return (cx + r * _d123_math.cos(a), cy + r * _d123_math.sin(a))

        def tan(a):
            return (-_d123_math.sin(a), _d123_math.cos(a))

        ops = [("m", (pt(0.0),))]
        for i in range(n):
            a0, a1 = i * theta, (i + 1) * theta
            p0, p1 = pt(a0), pt(a1)
            t0, t1 = tan(a0), tan(a1)
            c1 = (p0[0] + k * t0[0], p0[1] + k * t0[1])
            c2 = (p1[0] - k * t1[0], p1[1] - k * t1[1])
            ops.append(("c", (c1, c2, p1)))
        return cls._prim(idx, tuple(ops), paint)

    @classmethod
    def _rounded_square(cls, side=40.0, r=5.0, cx=50.0, cy=50.0, paint="S",
                        idx=0):
        """A rounded rectangle: FOUR corner arcs and FOUR straight sides."""
        k = 0.5522847498 * r
        h = side / 2.0
        x0, y0, x1, y1 = cx - h, cy - h, cx + h, cy + h
        ops = [
            ("m", ((x0 + r, y0),)),
            ("l", ((x1 - r, y0),)),
            ("c", ((x1 - r + k, y0), (x1, y0 + r - k), (x1, y0 + r))),
            ("l", ((x1, y1 - r),)),
            ("c", ((x1, y1 - r + k), (x1 - r + k, y1), (x1 - r, y1))),
            ("l", ((x0 + r, y1),)),
            ("c", ((x0 + r - k, y1), (x0, y1 - r + k), (x0, y1 - r))),
            ("l", ((x0, y0 + r),)),
            ("c", ((x0, y0 + r - k), (x0 + r - k, y0), (x0 + r, y0))),
        ]
        return cls._prim(idx, tuple(ops), paint)

    @classmethod
    def _square_frame(cls, side=40.0, cx=50.0, cy=50.0, paint="S", idx=0):
        h = side / 2.0
        return cls._prim(idx, (
            ("m", ((cx - h, cy - h),)),
            ("l", ((cx + h, cy - h),)),
            ("l", ((cx + h, cy + h),)),
            ("l", ((cx - h, cy + h),)),
            ("h", ()),
        ), paint)

    @classmethod
    def _curved_45_control_leg(cls, idx=0):
        """A curve whose CONTROL leg sits at 45 degrees.

        `_segments` yields the control-polygon legs of `c` as if they were
        edges, so the old detector fired here; `_straight_edges` yields nothing
        at all, so the detector is silent.
        """
        return cls._prim(idx, (
            ("m", ((10.0, 10.0),)),
            ("c", ((30.0, 30.0), (50.0, 50.0), (60.0, 20.0))),
        ), "S")

    @staticmethod
    def _image_marker(name="/Im0"):
        return r01.MarkerPrim(
            idx=0, name=name, form_bbox=(0, 0, 1, 1), form_matrix=None,
            form_ops=(("S", ()),), anchor=(10, 10),
            gstate=r01.GState(ctm=(1, 0, 0, 1, 0, 0), lw=0.5),
            role="L2_MARKER")

    # -------------------------------------------------------------- drivers
    def _spec(self):
        s = dict(SPEC)
        s.update(self.ANISO)
        # aspect_lock OFF: an anisotropic reflow then passes the aspect gate, so
        # ONLY a detector can refuse.
        s["aspect_lock"] = False
        s["allow_decouple_axes"] = False
        return s

    def _page(self, prims=(), markers=(), xobject_subtypes=None):
        page = mk_page(paths=list(prims), markers=list(markers))
        if xobject_subtypes:
            page.xobject_subtypes = dict(xobject_subtypes)
        return page

    def _gates(self, prims=(), markers=(), xobject_subtypes=None):
        s = self._spec()
        page = self._page(prims, markers, xobject_subtypes)
        return r03.run_gates(s, r03.compute_affine(s), page,
                             list(prims) + list(markers))

    def _assert_d1(self, prim, expect_hit, why):
        direct = r03.detect_diagonal([prim], self._page([prim]))
        self.assertEqual(bool(direct), expect_hit,
                         f"direct detect_diagonal: {why} -> {direct}")
        if expect_hit:
            with self.assertRaises(r03.GateError) as cm:
                self._gates([prim])
            self.assertIn("D1", str(cm.exception), why)
        else:
            rep = self._gates([prim])
            self.assertEqual(rep["D1_diagonal_hits"], [], why)
            self.assertEqual(rep["aspect_gate"], "passed", why)

    def _assert_d2(self, prim, expect_hit, why):
        direct = r03.detect_data_circle([prim], self._page([prim]))
        self.assertEqual(bool(direct), expect_hit,
                         f"direct detect_data_circle: {why} -> {direct}")
        if expect_hit:
            with self.assertRaises(r03.GateError) as cm:
                self._gates([prim])
            self.assertIn("D2", str(cm.exception), why)
        else:
            rep = self._gates([prim])
            self.assertEqual(rep["D2_data_circle_hits"], [], why)
            self.assertEqual(rep["aspect_gate"], "passed", why)

    # ------------------------------------------------------------------ D1
    def test_d1_hit_stroked_45_degree_line(self):
        self._assert_d1(self._line((10.0, 10.0), (60.0, 60.0), "S"), True,
                        "a stroked 45-degree line of 70.7 pt must fire")

    def test_d1_hit_thin_filled_45_degree_line(self):
        # long 20 pt / short 1.5 pt, long axis at 45 degrees
        c = (50.0, 50.0)
        s = _d123_math.sqrt(0.5)
        u = (s, s)
        v = (-s, s)

        def corner(lu, lv):
            return (c[0] + lu * u[0] + lv * v[0], c[1] + lu * u[1] + lv * v[1])

        prim = self._poly([corner(-10.0, -0.75), corner(10.0, -0.75),
                           corner(10.0, 0.75), corner(-10.0, 0.75)], "f")
        self._assert_d1(prim, True,
                        "a thin FILLED 45-degree line (20 x 1.5 pt) must fire")

    def test_d1_miss_30_degree_line(self):
        a = _d123_math.radians(30.0)
        prim = self._line((10.0, 10.0),
                          (10.0 + 50.0 * _d123_math.cos(a),
                           10.0 + 50.0 * _d123_math.sin(a)), "S")
        self._assert_d1(prim, False, "a 30-degree line is not a 45/135 reference")

    def test_d1_miss_60_degree_line(self):
        a = _d123_math.radians(60.0)
        prim = self._line((10.0, 10.0),
                          (10.0 + 50.0 * _d123_math.cos(a),
                           10.0 + 50.0 * _d123_math.sin(a)), "S")
        self._assert_d1(prim, False, "a 60-degree line is not a 45/135 reference")

    def test_d1_miss_stroked_diamond_marker(self):
        # An L1_-role path shaped like a 45-degree-rotated diamond scatter
        # marker.  It is deliberately NOT a MarkerPrim: detect_diagonal skips
        # everything that is not a PathPrim with an L1_ role, so a marker
        # control could never fire and would prove nothing.
        d = 4.0
        prim = self._poly([(50.0, 50.0 + d), (50.0 + d, 50.0),
                           (50.0, 50.0 - d), (50.0 - d, 50.0)], "S")
        self._assert_d1(prim, False,
                        "a 5.66 pt diamond edge is below the 10 pt threshold")

    def test_d1_miss_filled_diamond_marker(self):
        d = 4.0
        prim = self._poly([(50.0, 50.0 + d), (50.0 + d, 50.0),
                           (50.0, 50.0 - d), (50.0 - d, 50.0)], "f")
        long_len, _short = r03._rect_long_short(
            r03._oriented_min_area_rect(list(prim.pts)))
        self.assertLess(long_len, 10.0,
                        "the stated reason must be the min_len_pt rejection")
        self._assert_d1(prim, False,
                        "long side 5.657 pt < min_len_pt 10.0 - rejected at "
                        "r03_affine.py:247 before the thin-polygon guards at "
                        ":249-251")

    def test_d1_miss_filled_diamond_marker_edge_12pt(self):
        # The same shape scaled so the long side CLEARS min_len_pt: the refusal
        # then has to come from the thin-polygon pre-filter alone.  Delete the
        # pre-filter and this becomes a 12.006 pt 45-degree HIT, so the test
        # fails - that is what keeps the pre-filter from being deleted silently.
        prim = self._poly([(50.0, 58.49), (58.49, 50.0),
                           (50.0, 41.51), (41.51, 50.0)], "f")
        long_len, short_len = r03._rect_long_short(
            r03._oriented_min_area_rect(list(prim.pts)))
        self.assertGreaterEqual(long_len, 10.0,
                                "long 12.006 >= 10.0 must pass min_len_pt")
        self.assertGreater(short_len, r03.THIN_MAX_SHORT_PT,
                           "short 12.006 > THIN_MAX_SHORT_PT 3.0 rejects")
        self._assert_d1(prim, False,
                        "long 12.006 >= 10.0 passes, short 12.006 > "
                        "THIN_MAX_SHORT_PT 3.0 rejects - the pre-filter is what "
                        "refuses it")

    def test_d1_miss_triangular_confidence_band(self):
        # A filled triangle whose hypotenuse IS at 45 degrees and is 141 pt
        # long - it would fire without the thin-polygon pre-filter.
        prim = self._poly([(10.0, 10.0), (110.0, 10.0), (10.0, 110.0)], "f")
        self._assert_d1(prim, False,
                        "a triangular band is not a thin polygon")

    def test_d1_miss_curved_path_with_a_45_degree_control_leg(self):
        self._assert_d1(self._curved_45_control_leg(), False,
                        "a Bezier control leg is not an edge")

    def test_d1_hit_re_then_45_degree_line(self):
        # Regression for the deleted `re` early return in `_straight_edges`:
        # that shortcut returned after the four `re` sides and silently dropped
        # every op after a LEADING `re`.  Measured before the fix: `re` + `m` +
        # `l` at 45 degrees, 70.7 pt, made detect_diagonal return [].
        re_corners = ((0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0))
        prim = self._prim(0, (("re", re_corners),
                              ("m", ((10.0, 10.0),)),
                              ("l", ((60.0, 60.0),))), "S")
        self._assert_d1(prim, True,
                        "ops after a leading `re` must still be walked: the "
                        "70.7 pt 45-degree line must fire")

    # ------------------------------------------------------------------ D2
    def test_d2_hit_four_cubic_bezier_circle(self):
        self._assert_d2(self._circle4(), True,
                        "a 4-curve circle is a data circle (min_curves 8 -> 4)")

    def test_d2_hit_eight_curve_circle(self):
        self._assert_d2(self._circle8(), True,
                        "an 8-curve circle is still a data circle")

    def test_d2_miss_rounded_rectangle_with_four_corner_arcs(self):
        self._assert_d2(self._rounded_square(side=40.0, r=5.0), False,
                        "a rounded rectangle has four 30 pt straight sides")

    def test_d2_miss_square_frame(self):
        self._assert_d2(self._square_frame(), False,
                        "a square frame has no curve at all")

    def test_d2_miss_rounder_than_0_323_rounded_square(self):
        # The reviewer finding: the old 0.25 x diagonal per-edge guard only
        # fires for r <= 0.323*S, so a rounder box slipped through and was
        # wrongly refused as a data circle.
        for r_frac in (0.35, 0.40, 0.45, 0.48):
            with self.subTest(r_over_S=r_frac):
                side = 40.0
                self._assert_d2(
                    self._rounded_square(side=side, r=r_frac * side), False,
                    f"a rounded square with r = {r_frac}*S is not a data circle")

    def test_d2_miss_rounded_square_at_r_over_s_0p485(self):
        # With STRAIGHT_EDGE_DIAGONAL_FRACTION == 0.02 the crossover is the
        # analytic r/S = (1 - 0.02*sqrt(2))/2 = 0.485858.  At 0.485 the longest
        # straight edge is 1.2 pt against a 0.02*diag threshold of 1.13137 pt,
        # so the path is still refused as a data circle.
        side = 40.0
        prim = self._rounded_square(side=side, r=0.485 * side)
        longest = max(_d123_math.hypot(b[0] - a[0], b[1] - a[1])
                      for a, b in r03._straight_edges(prim))
        self.assertAlmostEqual(longest, 1.2, places=9)
        bb = prim.rect_td(200.0)
        diag = _d123_math.hypot(bb[2] - bb[0], bb[3] - bb[1])
        self.assertGreater(longest, r03.STRAIGHT_EDGE_DIAGONAL_FRACTION * diag)
        self._assert_d2(prim, False,
                        "r/S 0.485 is below the 0.485858 crossover: refused")

    def test_d2_hit_rounded_square_at_r_over_s_0p486(self):
        # At 0.486 the longest straight edge is 1.12 pt, below the 1.13137 pt
        # threshold, so the path IS a data circle.  Lowering the constant to
        # 0.015 (threshold 0.8485 pt) turns this into a miss and fails the test.
        side = 40.0
        prim = self._rounded_square(side=side, r=0.486 * side)
        longest = max(_d123_math.hypot(b[0] - a[0], b[1] - a[1])
                      for a, b in r03._straight_edges(prim))
        self.assertAlmostEqual(longest, 1.12, places=9)
        bb = prim.rect_td(200.0)
        diag = _d123_math.hypot(bb[2] - bb[0], bb[3] - bb[1])
        self.assertLess(longest, r03.STRAIGHT_EDGE_DIAGONAL_FRACTION * diag)
        self._assert_d2(prim, True,
                        "r/S 0.486 is above the 0.485858 crossover: a hit")

    def test_d2_miss_circle_with_interior_diameter_line(self):
        # A circle plus a horizontal 40 pt line along its bottom edge.  The
        # aspect gate at r03_affine.py:308 runs BEFORE the straight-edge guard
        # at :315, and the bbox stays square, so the tail is what must refuse
        # it: 40 pt is far above the 1.1314 pt threshold, and at 0 degrees it
        # cannot fire D1.
        prim = self._circle4(cx=50.0, cy=50.0, r=20.0)
        ops = tuple(prim.ctor_ops) + (("m", ((30.0, 30.0),)),
                                      ("l", ((70.0, 30.0),)))
        prim = self._prim(0, ops, "S")
        self.assertEqual(prim.rect, (30.0, 30.0, 70.0, 70.0))
        bb = prim.rect_td(200.0)
        self.assertAlmostEqual((bb[2] - bb[0]) / (bb[3] - bb[1]), 1.0, places=9)
        longest = max(_d123_math.hypot(b[0] - a[0], b[1] - a[1])
                      for a, b in r03._straight_edges(prim))
        self.assertAlmostEqual(longest, 40.0, places=9)
        self._assert_d2(prim, False,
                        "a 40 pt interior line is far above the 1.1314 pt "
                        "straight-edge threshold: not a data circle")

    # ------------------------------------------------------------------ D3
    def test_d3_hit_image_xobject_in_cell(self):
        m = self._image_marker()
        page = self._page(markers=[m], xobject_subtypes={"/Im0": "/Image"})
        self.assertTrue(r03.detect_raster([m], page))
        with self.assertRaises(r03.GateError) as cm:
            self._gates(markers=[m], xobject_subtypes={"/Im0": "/Image"})
        self.assertIn("D3", str(cm.exception))

    def test_d3_miss_vector_only_cell(self):
        p = self._line((10.0, 10.0), (60.0, 10.0))
        page = self._page([p])
        self.assertEqual(r03.detect_raster([p], page), [])
        rep = self._gates([p])
        self.assertEqual(rep["D3_raster_hits"], [])
        self.assertEqual(rep["aspect_gate"], "passed")

    # --------------------------------------------------- _straight_edges
    def test_straight_edges_yields_the_implicit_fill_closing_edge(self):
        tri = self._poly([(0.0, 0.0), (20.0, 0.0), (0.0, 20.0)], "f")
        edges = list(r03._straight_edges(tri))
        self.assertEqual(len(edges), 3)
        self.assertIn(((0.0, 20.0), (0.0, 0.0)), edges)

    def test_straight_edges_ignores_bezier_control_legs(self):
        prim = self._curved_45_control_leg()
        self.assertEqual(list(r03._straight_edges(prim)), [])

    def test_segments_still_yields_control_legs_for_the_n4_report(self):
        # The two definitions are deliberately NOT unified: `_segments` is the
        # control-polygon walk the N4 apparent-slope report needs.
        prim = self._curved_45_control_leg()
        self.assertEqual(len(list(r03._segments(prim, self._page([prim])))), 3)

    def test_straight_edges_re_only_yields_four_edges(self):
        re_corners = ((0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0))
        for paint in ("S", "f"):
            with self.subTest(paint=paint):
                prim = self._prim(0, (("re", re_corners),), paint)
                self.assertEqual(len(list(r03._straight_edges(prim))), 4)

    def test_straight_edges_re_then_m_yields_four_edges(self):
        # No trailing yield: after the `m`, cur == start, so the fill-closing
        # edge at r03_affine.py:151-152 must NOT be emitted.
        re_corners = ((0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0))
        prim = self._prim(0, (("re", re_corners),
                              ("m", ((10.0, 10.0),))), "f")
        self.assertEqual(len(list(r03._straight_edges(prim))), 4,
                         "no trailing yield: after the `m`, cur == start")

    def test_straight_edges_re_then_m_then_l_filled_yields_six_edges(self):
        # 4 `re` sides + 1 `l` + 1 implicit fill-closing edge of the open
        # subpath at r03_affine.py:151-152 - correct PDF semantics for a fill.
        re_corners = ((0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0))
        prim = self._prim(0, (("re", re_corners),
                              ("m", ((10.0, 10.0),)),
                              ("l", ((60.0, 60.0),))), "f")
        edges = list(r03._straight_edges(prim))
        self.assertEqual(len(edges), 6)
        self.assertIn(((60.0, 60.0), (10.0, 10.0)), edges,
                      "the 6th edge is the implicit fill-closing edge of the "
                      "open subpath")


class ProbeRegionScoping(_Fixture):
    """Region + prune scoping of the region-DEPENDENT findings.

    `MULTI_LABEL_BT` and `UNSUPPORTED_MATHTEXT_FRACTION` are deliberately
    region-scoped;
    every other finding is region-independent.  The page fixture is 200x200, so
    a PDF y of 10 is a top-down y of 190 and a PDF y of 100 is a top-down
    y of 100.
    """

    #: two BT blocks, each holding a stacked label.  Block 0's anchor is at
    #: top-down (10, 190); block 1's is at (10, 100).
    BODY = (b"BT /F1 12 Tf 1 0 0 1 10 10 Tm (A) Tj 1 0 0 1 10 25 Tm (B) Tj ET "
            b"BT /F1 12 Tf 1 0 0 1 10 100 Tm (C) Tj 1 0 0 1 10 115 Tm (D) Tj ET")
    #: a cell that contains block 1's anchor and excludes block 0's.
    CELL = (0.0, 0.0, 50.0, 100.0)

    def test_cell_filter_does_not_mutate_walk_blocks(self):
        import copy
        src = self.build(self.BODY)
        with pikepdf.open(src) as pdf:
            walk = r00b._walk_page(pdf.pages[0].obj, 200)
        before = copy.deepcopy(walk["blocks"])
        kept, _n_in_cell, _exempt = r00b._scope_blocks(
            walk["blocks"], [0.0, 0.0, 200.0, 200.0], self.CELL, None)
        self.assertEqual(walk["blocks"], before,
                         "`walk['blocks']` must never be mutated")
        self.assertIsNot(kept, walk["blocks"])
        self.assertLess(len(kept), len(walk["blocks"]))

    def test_counts_text_blocks_unchanged_by_the_filter(self):
        src = self.build(self.BODY)
        rep_all = r00b.probe(src, 0)
        rep_cell = r00b.probe(src, 0, source_cell_td=self.CELL)
        # the whole-page counts must not move
        self.assertEqual(rep_all["counts"]["text_blocks"], 2)
        self.assertEqual(rep_cell["counts"]["text_blocks"], 2)
        self.assertEqual(rep_all["counts"]["max_runs_per_bt_block"],
                         rep_cell["counts"]["max_runs_per_bt_block"])
        # and the scoping is visible
        self.assertEqual(rep_all["counts"]["text_blocks_in_cell"], 2)
        self.assertEqual(rep_cell["counts"]["text_blocks_in_cell"], 1)
        self.assertEqual(rep_all["counts"]["text_blocks_pruned"], 0)

    def test_multi_label_bt_is_region_scoped(self):
        src = self.build(self.BODY)
        rep_all = r00b.probe(src, 0)
        self.assertIn("MULTI_LABEL_BT", self.codes(rep_all, "block"))
        n_all = [f for f in rep_all["findings"]
                 if f["code"] == "MULTI_LABEL_BT"][0]["count"]
        self.assertEqual(n_all, 2)

        rep_cell = r00b.probe(src, 0, source_cell_td=self.CELL)
        self.assertIn("MULTI_LABEL_BT", self.codes(rep_cell, "block"))
        n_cell = [f for f in rep_cell["findings"]
                  if f["code"] == "MULTI_LABEL_BT"][0]["count"]
        self.assertEqual(n_cell, 1,
                         "only the in-cell block may still be reported")

    def test_prune_rect_exempts_by_origin_and_reports_the_name(self):
        src = self.build(self.BODY)
        prune = [{"name": "title_column",
                  "rect": [0.0, 0.0, 50.0, 150.0],
                  "reason": "the panel carries its own title"}]
        rep = r00b.probe(src, 0, prune_rects_td=prune, prune_match="bbox")
        n = [f for f in rep["findings"]
             if f["code"] == "MULTI_LABEL_BT"][0]["count"]
        self.assertEqual(n, 1, "the pruned block must not be reported")
        self.assertEqual(rep["counts"]["text_blocks_pruned"], 1)
        ex = [f for f in rep["findings"] if f["code"] == "PRUNED_EXEMPT"]
        self.assertEqual(len(ex), 1)
        self.assertEqual(ex[0]["severity"], "info")
        self.assertEqual(ex[0]["count"], 1)
        # the report carries bt_index, run count, anchor and the rect's name
        self.assertIn("BT#1", ex[0]["examples"][0])
        self.assertIn("2 runs", ex[0]["examples"][0])
        self.assertIn("anchor_td [10.0, 100.0]", ex[0]["examples"][0])
        self.assertIn("title_column", ex[0]["examples"][0])
        # PRUNED_EXEMPT is INFO: it can never appear in the blocking set.  The
        # surviving (un-pruned) block still blocks on its own account.  The
        # fraction re-label is a STRICT SUBSET of `MULTI_LABEL_BT`, so since it
        # was promoted to BLOCK it may accompany it - but no OTHER blocking
        # code may appear.
        blocking = sorted({f["code"] for f in rep["findings"]
                           if f["severity"] == "block"})
        self.assertNotIn("PRUNED_EXEMPT", blocking)
        self.assertIn("MULTI_LABEL_BT", blocking)
        self.assertLessEqual(
            set(blocking),
            {"MULTI_LABEL_BT", "UNSUPPORTED_MATHTEXT_FRACTION"},
            f"unexpected blocking code in {blocking}")

    def test_probe_signature_is_backward_compatible(self):
        import inspect
        sig = inspect.signature(r00b.probe)
        for name in ("source_cell_td", "prune_rects_td", "prune_match"):
            p = sig.parameters[name]
            self.assertEqual(p.kind, inspect.Parameter.KEYWORD_ONLY, name)
            self.assertIsNot(p.default, inspect.Parameter.empty, name)
        # the positional 3-arg call the skill makes stays valid
        src = self.build(b"q 0.5 w 0 0 10 10 re S Q")
        self.assertTrue(r00b.probe(src, 0, 200)["supported"])
        # and the existing keyword call site still works
        src2 = self.build(b"BT /F1 12 Tf 10 10 Td (A) Tj ET")
        self.assertIn("supported", r00b.probe(src2, 0, max_runs_per_bt=5))


def _mini_ttf(path, cps):
    """A minimal TrueType face, so no system font is required.

    hhea and OS/2 deliberately DISAGREE, exactly as they do on a real face:
    `_font_ink_metrics` reads hhea from the embedded program while MuPDF reads
    the PDF /FontDescriptor, which `r06.attach_font` fills from OS/2 sTypo.
    """
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    fb = FontBuilder(1000, isTTF=True)
    order = [".notdef"] + ["g%04X" % c for c in cps]
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({c: n for c, n in zip(cps, order[1:])})
    glyphs = {".notdef": TTGlyphPen(None).glyph()}
    for n in order[1:]:
        pen = TTGlyphPen(None)
        pen.moveTo((50, 0))
        pen.lineTo((450, 0))
        pen.lineTo((450, 700))
        pen.lineTo((50, 700))
        pen.closePath()
        glyphs[n] = pen.glyph()
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({n: (600, 50) for n in order})
    fb.setupHorizontalHeader(ascent=905, descent=-212)
    fb.setupNameTable({"familyName": "AnchorFace", "styleName": "Regular"})
    fb.setupOS2(sTypoAscender=728, sTypoDescender=-210,
                usWinAscent=905, usWinDescent=212)
    fb.setupPost()
    fb.save(path)
    return path


class FontDescriptorAlignment(unittest.TestCase):
    """P1-2: the PDF /FontDescriptor must carry the EMITTED face's own metrics.

    `_mini_ttf` deliberately makes hhea and OS/2 DISAGREE (hhea 905 / -212,
    OS/2 sTypo 728 / -210 at 1000 upem), so the two conventions cannot be
    confused: the descriptor must carry hhea, while the engine's DIAGNOSTIC
    metrics keep reading OS/2 sTypo.
    """

    CPS = [ord(c) for c in "AB"]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.ttf = _mini_ttf(os.path.join(self.root, "face.ttf"), self.CPS)
        self.font = r06.build_font(self.ttf, "AnchorFaceMT", self.CPS,
                                   [0, 1, 2, 3, 4, 5, 6],
                                   "AnchorFace", "Regular")
        pdf = pikepdf.new()
        pdf.add_blank_page(page_size=(200.0, 200.0))
        _name, type0 = r06.attach_font(pdf, self.font, "/F0")
        self.fd = type0["/DescendantFonts"][0]["/FontDescriptor"]
        pdf.close()

    def tearDown(self):
        self._tmp.cleanup()

    def test_fontdescriptor_bbox_is_the_real_head_bbox(self):
        got = [int(v) for v in self.fd["/FontBBox"]]
        want = [int(round(v * 1000.0 / self.font.upem))
                for v in self.font.bbox_units]
        self.assertEqual(got, want)
        # the synthetic `[0, descent, 1000, ascent]` box is gone
        self.assertNotEqual(got, [0, int(self.font.descent), 1000,
                                  int(self.font.ascent)])

    def test_fontdescriptor_ascent_descent_are_hhea_not_os2(self):
        self.assertEqual(int(self.fd["/Ascent"]), 905)
        self.assertEqual(int(self.fd["/Descent"]), -212)
        self.assertEqual(int(self.fd["/StemV"]), 88)
        self.assertEqual(int(self.fd["/FontWeight"]), 400)
        self.assertEqual(str(self.fd["/FontFamily"]), "AnchorFace")
        self.assertEqual(int(self.fd["/Flags"]), 4)
        self.assertEqual(int(self.fd["/ItalicAngle"]), 0)
        # the diagnostics still read the OS/2 sTypo values
        self.assertEqual(int(round(self.font.ascent)), 728)
        self.assertEqual(int(round(self.font.descent)), -210)


class V03LabelExternalAnchor(unittest.TestCase):
    """Phase 4: the labels are measured by a reader that shares no code with r01.

    A pure DISPLACEMENT of the emitted text moves r01 and PyMuPDF together, so
    this anchor cannot see it - the clearance / declared-pad check does.  What
    it catches is a file the two readers read DIFFERENTLY.
    """

    CPS = [ord(c) for c in "AB"]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _build(self, extra_ops=""):
        import v03_text_audit as v03
        import vcommon

        ttf = _mini_ttf(os.path.join(self.root, "face.ttf"), self.CPS)
        font = r06.build_font(ttf, "AnchorFaceMT", self.CPS, [0, 1, 2, 3, 4, 5, 6],
                              "AnchorFace", "Regular")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(200.0, 200.0))
        _name, fdict = r06.attach_font(pdf, font, "/F0")
        res = pikepdf.Dictionary()
        res["/Font"] = pikepdf.Dictionary({"/F0": fdict})
        page.obj["/Resources"] = res
        hexed = "".join(f"{font.gid(chr(c)):04X}" for c in self.CPS)
        body = f"BT\n/F0 10 Tf\n40 60 Td\n{extra_ops}<{hexed}> Tj\nET\n"
        page.obj["/Contents"] = pdf.make_stream(body.encode("latin1"))
        out = os.path.join(self.root, "emitted.pdf")
        pdf.save(out)
        pdf.close()
        audit = {
            "spec": {"delivered_page_size_pt": [200.0, 200.0],
                     "geom_tolerance_pt": 0.02,
                     "label_baseline_offset_tolerance_pt": 0.05},
            "output": {"out_h": 200.0, "delivered_origin_pt": [0.0, 0.0],
                       "rect_td": [0.0, 0.0, 200.0, 200.0]},
        }
        fonts = vcommon.font_objects(out)
        ir = vcommon.parse_output(out, audit)
        return v03, out, audit, ir, fonts

    def test_anchor_passes_on_a_correctly_emitted_label(self):
        v03, out, audit, ir, fonts = self._build()
        ok, detail, problems = v03._label_external_anchor(out, audit, ir, fonts)
        self.assertTrue(ok, problems)
        self.assertEqual(len(detail["labels"]), 1)
        self.assertEqual(detail["labels"][0]["text"], "AB")
        self.assertEqual(detail["unclaimed_pymupdf_lines"], [])

    def test_anchor_fails_when_the_two_readers_disagree_on_the_right_edge(self):
        # `Tc` is a text-state operator r01_extract deliberately ignores
        # (`r01_extract.py:874-875`) while a renderer applies it, so the label's
        # right edge moves for PyMuPDF and not for the engine's own box.
        v03, out, audit, ir, fonts = self._build(extra_ops="1 Tc\n")
        ok, _detail, problems = v03._label_external_anchor(out, audit, ir, fonts)
        self.assertFalse(ok)
        self.assertTrue(any("right edge" in p for p in problems), problems)

    def test_anchor_fails_when_the_engine_baseline_is_displaced(self):
        v03, out, audit, ir, fonts = self._build()

        class _Shifted:
            def __init__(self, page):
                self._p = page
                self.text_blocks = page.text_blocks
                self.y_flip = page.y_flip

            def td(self, p):
                x, y = self._p.td(p)
                return (x, y + 1.0)

        ok, _detail, problems = v03._label_external_anchor(
            out, audit, _Shifted(ir), fonts)
        self.assertFalse(ok)
        self.assertTrue(any("baseline" in p for p in problems), problems)

    def test_vertical_extent_is_deliberately_not_compared(self):
        import pymupdf

        import vcommon

        v03, out, audit, ir, fonts = self._build()
        ok, _detail, problems = v03._label_external_anchor(out, audit, ir, fonts)
        self.assertTrue(ok, problems)
        # Since `r06.attach_font` writes the hhea /Ascent /Descent into the
        # descriptor, MuPDF's vertical extent and the engine's now AGREE on
        # this face: MuPDF only rescales a descriptor whose ascent - descent is
        # BELOW 1 em, and hhea 905 / -212 at 1000 upem is 1.117 em.  With the
        # old OS/2 sTypo descriptor (728 / -210 = 0.938 em) MuPDF normalised it
        # to 1 em and the two conventions differed by ~1.77 pt at 10 pt.
        metrics = {res: v03._font_ink_metrics(rec)
                   for res, rec in fonts.items() if rec.get("fontfile2_bytes")}
        box, _ink = v03._block_extents(ir, ir.text_blocks[0], metrics)
        doc = pymupdf.open(out)
        try:
            bb = doc[0].get_text("rawdict")["blocks"][0]["lines"][0]["bbox"]
        finally:
            doc.close()
        mb = v03._page_boxes(out)[0][0]
        _x0, y0 = vcommon.pm_to_td(mb, audit["output"]["out_h"], bb[0], bb[1])
        _x1, y1 = vcommon.pm_to_td(mb, audit["output"]["out_h"], bb[2], bb[3])
        xtol = float(audit["spec"]["geom_tolerance_pt"])
        self.assertLessEqual(abs(y0 - box[1]), xtol)
        self.assertLessEqual(abs(y1 - box[3]), xtol)
        # The anchor is STILL a horizontal-edges + baseline-origin check, and
        # this is the active proof of it: rewriting ONLY the descriptor's
        # vertical metrics moves MuPDF's vertical edges by ~2 pt and must
        # leave the anchor green.
        mut = os.path.join(self.root, "vertical_only.pdf")
        with pikepdf.open(out) as p:
            fd = (p.pages[0].obj["/Resources"]["/Font"]["/F0"]
                  ["/DescendantFonts"][0]["/FontDescriptor"])
            fd["/Ascent"] = 500
            fd["/Descent"] = -100
            p.save(mut)
        fonts2 = vcommon.font_objects(mut)
        ir2 = vcommon.parse_output(mut, audit)
        ok2, _d2, problems2 = v03._label_external_anchor(mut, audit, ir2, fonts2)
        self.assertTrue(ok2, problems2)


class V01MarkerExternalAnchor(unittest.TestCase):
    """Phase 4: the markers are measured by PyMuPDF, not by r01."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _source(self):
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(200.0, 200.0))
        form = pdf.make_stream(b"0 0 4 4 re\nf\n")
        form["/Type"] = pikepdf.Name("/XObject")
        form["/Subtype"] = pikepdf.Name("/Form")
        form["/BBox"] = pikepdf.Array([0, 0, 4, 4])
        res = pikepdf.Dictionary()
        res["/XObject"] = pikepdf.Dictionary({"/M0": form})
        page.obj["/Resources"] = res
        page.obj["/Contents"] = pdf.make_stream(
            b"q\n1 0 0 1 50 60 cm\n/M0 Do\nQ\n")
        path = os.path.join(self.root, "source.pdf")
        pdf.save(path)
        pdf.close()
        return path

    def _emitted(self, x):
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(200.0, 200.0))
        page.obj["/Contents"] = pdf.make_stream(
            f"{x} 60 4 4 re\nf\n".encode("latin1"))
        path = os.path.join(self.root, "emitted.pdf")
        pdf.save(path)
        pdf.close()
        return path

    def _anchor(self, x):
        import v01_marker_integrity as v01
        import vcommon

        src = vcommon.parse(self._source(), 0)
        m = src.markers[0]
        a = src.td(m.anchor)
        src_by_anchor = {(round(a[0], 6), round(a[1], 6)): m}
        entries = [{"kind": "marker",
                    "detail": {"form": "/M0",
                               "source_anchor_td": [a[0], a[1]],
                               "target_anchor_td": [a[0], a[1]]}}]
        return v01._marker_pm_anchor(self._emitted(x), entries, src_by_anchor,
                                     200.0, 0.0, 0.02)

    def test_anchor_passes_on_a_correctly_emitted_marker(self):
        errs, missing = self._anchor(50.0)
        self.assertEqual(missing, [])
        self.assertEqual(len(errs), 1)
        self.assertLessEqual(errs[0], 0.02)

    def test_anchor_fails_when_the_marker_is_displaced_by_one_point(self):
        errs, missing = self._anchor(51.0)
        self.assertEqual(missing, [])
        self.assertGreater(errs[0], 0.02)


class ProbeMultiLabelWalkIsNotASharedIterator(unittest.TestCase):
    """P2-5: `_multi_label_blocks` and `_fraction_groups` stay two functions.

    A shared `_stacked_pairs` iterator that yielded only the STACKED pairs
    would silently delete the direction-change group increment and the
    backward-on-baseline branch from `MULTI_LABEL_BT` - i.e. it would weaken a
    BLOCK finding.  Both walks are therefore pinned here on a corpus that
    exercises all four shapes that differentiate them.
    """

    CAP = 3

    @staticmethod
    def _run(ox, oy, size=12.0, dx=1.0, dy=0.0):
        return ((ox, oy), (dx, dy), size)

    def _corpus(self):
        return [
            # 0. over the run cap: `MULTI_LABEL_BT` refuses the block outright,
            #    the fraction walk SKIPS it (`continue`) and reports nothing.
            {"runs": [self._run(10, 10), self._run(20, 10),
                      self._run(30, 10), self._run(40, 10)]},
            # 1. the writing direction changes
            {"runs": [self._run(10, 10),
                      self._run(10, 10, dx=0.0, dy=1.0)]},
            # 2. the origin jumps BACK on the same baseline
            {"runs": [self._run(40, 10), self._run(10, 10)]},
            # 3. a second label stacked vertically, 1.0 em away, same size
            {"runs": [self._run(10, 10), self._run(10, 22)]},
        ]

    def test_both_walks_pin_all_four_differentiating_shapes(self):
        blocks = self._corpus()
        self.assertEqual(
            r00b._multi_label_blocks(blocks, self.CAP),
            [(0, 4, "run cap"),
             (1, 2, "writing direction changes"),
             (2, 2, "origin jumps back on the same baseline"),
             (3, 2, "origin restarts off the baseline (stacked labels)")])
        # The fraction walk is a strict SUBSET: it never reports the over-cap
        # block, the direction change, or the backward-on-baseline jump (the
        # base predicate needs a perpendicular excursion), and it reports the
        # stacked pair only once the two measured constants are set.
        frac = r00b._fraction_groups(blocks, self.CAP)
        if r00b.FRACTION_MAX_EM is None or r00b.FRACTION_SIZE_TOL_EM is None:
            self.assertIsNone(frac)
        else:
            self.assertEqual(frac, [(3, 2, 1, 1.0)])


class TargetFrameDerivation(unittest.TestCase):
    """`target_frame_td` is explicit OR derived from the target cell size.

    The fixtures are synthetic - throwaway temp paths and throwaway geometry - so
    no figure and no machine path is named.  The last test is the anchor: it
    pins the proportional padding against a measured delivered frame.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = self._tmp.name
        for name in ("src.pdf", "arial.ttf", "arialbd.ttf"):
            with open(os.path.join(root, name), "wb") as fh:
                fh.write(b"%PDF-1.7\n")
        self.base = {
            "source_pdf": os.path.join(root, "src.pdf"),
            "source_page": 0,
            "source_frame_td": [20.0, 10.0, 80.0, 90.0],
            "source_cell_td": [0.0, 0.0, 100.0, 100.0],
            "prune_rects_td": [],
            "output_pdf": os.path.join(root, "out.pdf"),
            "scratch_root": root,
            "font_regular_ttf": os.path.join(root, "arial.ttf"),
            "font_bold_ttf": os.path.join(root, "arialbd.ttf"),
        }

    def tearDown(self):
        self._tmp.cleanup()

    def _build(self, mutate=None):
        d = dict(self.base)
        if mutate:
            mutate(d)
        return r00.build_spec(d)

    def test_explicit_frame_is_still_accepted(self):
        def mut(d):
            d["target_frame_td"] = [0.0, 0.0, 100.0, 100.0]
        spec = self._build(mut)
        self.assertEqual(spec["target_frame_td"], [0.0, 0.0, 100.0, 100.0])

    def test_neither_frame_nor_cell_size_is_refused(self):
        with self.assertRaises(r00.SpecError) as cm:
            self._build()
        self.assertIn("target_frame_td", str(cm.exception))
        self.assertIn("target_w_pt", str(cm.exception))

    def test_cell_size_derives_the_frame(self):
        def mut(d):
            d["target_w_pt"] = 200.0
            d["target_h_pt"] = 50.0
        spec = self._build(mut)
        self.assertEqual(spec["target_frame_td"], [40.0, 5.0, 160.0, 45.0])
        info = spec["_target_frame_derivation"]
        self.assertEqual(info["policy"], "source-proportional")
        self.assertEqual(info["target_cell_pt"], [200.0, 50.0])

    def test_derived_spec_revalidates_idempotently(self):
        """The host re-serialises the MERGED spec and runs the engine again."""
        def mut(d):
            d["target_w_pt"] = 200.0
            d["target_h_pt"] = 50.0
        spec = self._build(mut)
        again = r00.build_spec(dict(spec))
        self.assertEqual(again["target_frame_td"], spec["target_frame_td"])

    def test_frame_and_cell_size_must_agree(self):
        def mut(d):
            d["target_frame_td"] = [10.0, 5.0, 150.0, 45.0]
            d["target_w_pt"] = 200.0
            d["target_h_pt"] = 50.0
        with self.assertRaises(r00.SpecError):
            self._build(mut)

    def test_cell_size_is_refused_in_delivered_mode(self):
        def mut(d):
            d["out_page"] = "delivered"
            d["target_w_pt"] = 200.0
            d["target_h_pt"] = 50.0
        with self.assertRaises(r00.SpecError) as cm:
            self._build(mut)
        self.assertIn("out_page", str(cm.exception))

    def test_explicit_pad_policy_uses_the_declared_pads(self):
        def mut(d):
            d["target_w_pt"] = 200.0
            d["target_h_pt"] = 50.0
            d["target_pad_policy"] = "explicit"
            d["target_pad_td"] = [30.0, 5.0, 10.0, 15.0]
        spec = self._build(mut)
        self.assertEqual(spec["target_frame_td"], [30.0, 5.0, 190.0, 35.0])

    def test_pad_td_without_the_explicit_policy_is_refused(self):
        def mut(d):
            d["target_w_pt"] = 200.0
            d["target_h_pt"] = 50.0
            d["target_pad_td"] = [30.0, 5.0, 10.0, 15.0]
        with self.assertRaises(r00.SpecError):
            self._build(mut)

    def test_frame_outside_the_cell_is_refused(self):
        def mut(d):
            d["source_frame_td"] = [-5.0, 0.0, 80.0, 90.0]
            d["target_w_pt"] = 200.0
            d["target_h_pt"] = 50.0
        with self.assertRaises(r00.SpecError):
            self._build(mut)

    def test_degenerate_padding_is_refused(self):
        def mut(d):
            d["target_w_pt"] = 200.0
            d["target_h_pt"] = 50.0
            d["target_pad_policy"] = "explicit"
            d["target_pad_td"] = [120.0, 5.0, 120.0, 15.0]
        with self.assertRaises(r00.SpecError):
            self._build(mut)

    def test_proportional_padding_reproduces_a_measured_delivered_frame(self):
        """The anchor: proportional padding must land on the delivered frame.

        Source frame / source cell and the placed cell size are read-only
        measurements of one delivered supplementary panel; the expected frame is
        that panel's own frame expressed in its placed cell's LOCAL coordinates.
        The measured cell size is rounded to 3 decimals, so the tolerance is
        0.001 pt - that is the INPUT precision, not slack in the method.
        """
        def mut(d):
            d["source_frame_td"] = [107.424, 45.000, 422.863, 322.200]
            d["source_cell_td"] = [75.340, 45.000, 422.863, 349.503]
            d["target_w_pt"] = 258.901
            d["target_h_pt"] = 187.293
        spec = self._build(mut)
        expected = [23.902, 0.0, 258.901, 170.500]
        for got, want in zip(spec["target_frame_td"], expected):
            self.assertLessEqual(abs(got - want), 0.001)
        aff = r03.compute_affine(spec)
        self.assertAlmostEqual(aff["sx"], 0.744990, places=5)
        self.assertAlmostEqual(aff["sy"], 0.615079, places=5)


# ====================================================== D6 (italic) / S7c (mark)
def mk_synthetic_ttf(path, family="SynthTest", style="Regular"):
    """A minimal, THROWAWAY TrueType face, built with fontTools.

    The gate tests must not depend on a system font being installed, so the
    face is SYNTHESIZED here: two letter glyphs, a space and one combining
    mark - everything the D6 and S7c gates need.  Nothing here is
    project-specific: no figure, no machine path, no fixed geometry.
    """
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    order = [".notdef", "A", "B", "space", "circumflex"]
    widths = {".notdef": 600, "A": 600, "B": 600, "space": 300, "circumflex": 0}
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({0x41: "A", 0x42: "B", 0x20: "space", 0x302: "circumflex"})
    glyphs = {}
    for name in order:
        pen = TTGlyphPen(None)
        w = widths[name]
        if w:
            pen.moveTo((0, 0))
            pen.lineTo((0, 700))
            pen.lineTo((w, 700))
            pen.lineTo((w, 0))
            pen.closePath()
        glyphs[name] = pen.glyph()
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({g: (widths[g], 0) for g in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({
        "familyName": family, "styleName": style,
        "uniqueFontIdentifier": f"{family}-{style}",
        "fullName": f"{family} {style}", "psName": f"{family}-{style}"})
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800,
                usWinDescent=200, sCapHeight=700)
    fb.setupPost()
    fb.save(path)
    return path


def mk_source_font(res="/F1", basefont="/SynthTest-Oblique"):
    """A synthetic page /Font entry.  The engine reads only its BaseFont."""
    return r01.SourceFont(res=res, basefont=basefont, subtype="/Type0",
                          encoding="/Identity-H", tounicode={}, widths={},
                          default_width=1000.0, ascent=800.0, descent=-200.0,
                          capheight=700.0, is_two_byte=True)


class D6ItalicFace(unittest.TestCase):
    """D6: an oblique source face is emitted on a DECLARED italic face.

    The refusal is NOT removed - it is made CONDITIONAL.  A spec that
    declares no italic face still refuses an oblique source block; a spec
    that declares one carries the whole block on that face, with the skill's
    own `/ItalicAngle -12` and `/Flags 4` (bit 7 is NOT set).
    """

    AFF = {"sx": 1.0, "sy": 1.0, "tx": 0.0, "ty": 0.0}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.ttf = mk_synthetic_ttf(os.path.join(self.root, "synth.ttf"))
        self.bold_ttf = mk_synthetic_ttf(os.path.join(self.root, "synth_bold.ttf"),
                                        style="Bold")

    def tearDown(self):
        self._tmp.cleanup()

    def _spec(self, **over):
        spec = dict(T10_SPEC)
        spec.update({
            "font_regular": "SynthTest-Regular",
            "font_bold": "SynthTest-Bold",
            "font_regular_ttf": self.ttf,
            "font_bold_ttf": self.bold_ttf,
            "font_name_ids": [0, 1, 2, 3, 4, 5, 6],
        })
        spec.update(over)
        return spec

    def _plan(self, basefont="/SynthTest-Oblique", **over):
        tb = mk_text_block(segs=[("A", 8.0)])
        page = mk_page()
        page.fonts = {"/F1": mk_source_font(basefont=basefont)}
        page.text_blocks = [tb]
        spec = self._spec(**over)
        plan = r06.plan_text(page, spec, self.AFF, [tb], 200.0)
        return plan, page, spec

    def test_oblique_source_face_is_refused_without_a_declared_italic_face(self):
        plan, page, spec = self._plan()
        with self.assertRaises(r06.Layer3Error) as cm:
            r06.resolve_plans(plan, page, spec, self.AFF, 200.0, 0.0)
        self.assertIn("oblique", str(cm.exception))

    def test_a_declared_italic_face_carries_the_oblique_block(self):
        plan, page, spec = self._plan(font_italic="SynthTest-Italic",
                                      font_italic_ttf=self.ttf)
        res = r06.resolve_plans(plan, page, spec, self.AFF, 200.0, 0.0)
        self.assertEqual([r["font_ps_name"] for r in res["records"]],
                         ["SynthTest-Italic"])

    def test_a_bold_and_oblique_block_without_a_bold_italic_face_is_refused(self):
        plan, page, spec = self._plan(basefont="/SynthTest-BoldOblique",
                                      font_italic="SynthTest-Italic",
                                      font_italic_ttf=self.ttf)
        with self.assertRaises(r06.Layer3Error) as cm:
            r06.resolve_plans(plan, page, spec, self.AFF, 200.0, 0.0)
        self.assertIn("bold", str(cm.exception))

    def test_a_bold_and_oblique_block_with_a_bold_italic_face_is_carried(self):
        plan, page, spec = self._plan(basefont="/SynthTest-BoldOblique",
                                      font_italic="SynthTest-Italic",
                                      font_italic_ttf=self.ttf,
                                      font_bold_italic="SynthTest-BoldItalic",
                                      font_bold_italic_ttf=self.bold_ttf)
        res = r06.resolve_plans(plan, page, spec, self.AFF, 200.0, 0.0)
        self.assertEqual([r["font_ps_name"] for r in res["records"]],
                         ["SynthTest-BoldItalic"])

    def _descriptor(self, ps_name, style):
        font = r06.build_font(self.ttf, ps_name, [ord("A")],
                              [0, 1, 2, 3, 4, 5, 6], "SynthTest", style)
        pdf = pikepdf.new()
        _res, type0 = r06.attach_font(pdf, font, "/F1")
        return font, type0["/DescendantFonts"][0]["/FontDescriptor"]

    def test_the_italic_face_writes_italic_angle_minus_twelve(self):
        font, fd = self._descriptor("SynthTest-Italic", "Italic")
        self.assertTrue(font.is_italic)
        self.assertEqual(int(fd["/ItalicAngle"]), -12)

    def test_the_italic_face_keeps_flags_four(self):
        _font, fd = self._descriptor("SynthTest-Italic", "Italic")
        self.assertEqual(int(fd["/Flags"]), 4)
        # bit 7 (italic) is NOT set: the slant is declared by /ItalicAngle.
        self.assertEqual(int(fd["/Flags"]) & 128, 0)

    def test_the_regular_face_keeps_italic_angle_zero(self):
        font, fd = self._descriptor("SynthTest-Regular", "Regular")
        self.assertFalse(font.is_italic)
        self.assertEqual(int(fd["/ItalicAngle"]), 0)

    def test_the_italic_face_goes_through_the_same_descriptor_builder(self):
        # ONE /FontBBox path: the italic face carries the REAL `head` bbox of
        # its own emitted subset and the `hhea` metrics, exactly like the
        # regular face, and the canonical 6-letter subset tag.
        font, fd = self._descriptor("SynthTest-Italic", "Italic")
        want = [int(round(v * 1000.0 / font.upem)) for v in font.bbox_units]
        self.assertEqual([int(v) for v in fd["/FontBBox"]], want)
        self.assertEqual(int(fd["/Ascent"]),
                         int(round(font.hhea_ascent_units * 1000.0 / font.upem)))
        self.assertEqual(int(fd["/Descent"]),
                         int(round(font.hhea_descent_units * 1000.0 / font.upem)))
        tag = font.sub_name.split("+")[0]
        self.assertEqual(len(tag), 6)
        self.assertTrue(tag.isalpha() and tag.isupper(), tag)


class D6ItalicSpec(unittest.TestCase):
    """D6: the italic face is OPTIONAL and is declared as a PAIR.

    `font_italic` / `font_italic_ttf` default to None and are NOT required,
    so every spec that exists today still validates and still refuses an
    oblique source face.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = self._tmp.name
        for name in ("src.pdf", "synth.ttf", "synth_bold.ttf"):
            with open(os.path.join(root, name), "wb") as fh:
                fh.write(b"%PDF-1.7\n")
        self.root = root
        self.base = {
            "source_pdf": os.path.join(root, "src.pdf"),
            "source_page": 0,
            "source_frame_td": [0.0, 0.0, 100.0, 100.0],
            "target_frame_td": [0.0, 0.0, 100.0, 100.0],
            "source_cell_td": [0.0, 0.0, 100.0, 100.0],
            "prune_rects_td": [],
            "output_pdf": os.path.join(root, "out.pdf"),
            "scratch_root": root,
            "font_regular_ttf": os.path.join(root, "synth.ttf"),
            "font_bold_ttf": os.path.join(root, "synth_bold.ttf"),
        }

    def tearDown(self):
        self._tmp.cleanup()

    def _build(self, mutate=None):
        d = dict(self.base)
        if mutate:
            mutate(d)
        return r00.build_spec(d)

    def test_the_italic_face_defaults_to_none(self):
        for key in ("font_italic", "font_italic_ttf",
                    "font_bold_italic", "font_bold_italic_ttf"):
            self.assertIn(key, r00.DEFAULTS)
            self.assertIsNone(r00.DEFAULTS[key])

    def test_the_italic_face_is_not_required(self):
        self.assertNotIn("font_italic", r00.REQUIRED)
        self.assertNotIn("font_italic_ttf", r00.REQUIRED)

    def test_a_spec_without_the_italic_face_still_validates(self):
        spec = self._build()
        self.assertIsNone(spec["font_italic"])
        self.assertIsNone(spec["font_italic_ttf"])

    def test_a_declared_italic_face_validates(self):
        def mut(d):
            d["font_italic"] = "SynthTest-Italic"
            d["font_italic_ttf"] = os.path.join(self.root, "synth.ttf")
        spec = self._build(mut)
        self.assertEqual(spec["font_italic"], "SynthTest-Italic")

    def test_a_half_declared_italic_face_is_refused(self):
        def mut(d):
            d["font_italic_ttf"] = os.path.join(self.root, "synth.ttf")
        with self.assertRaises(r00.SpecError):
            self._build(mut)

    def test_a_half_declared_bold_italic_face_is_refused(self):
        def mut(d):
            d["font_bold_italic"] = "SynthTest-BoldItalic"
        with self.assertRaises(r00.SpecError):
            self._build(mut)

    def test_a_missing_italic_face_file_is_refused(self):
        def mut(d):
            d["font_italic"] = "SynthTest-Italic"
            d["font_italic_ttf"] = os.path.join(self.root, "absent.ttf")
        with self.assertRaises(r00.SpecError):
            self._build(mut)

    def test_a_relative_italic_face_file_is_refused(self):
        def mut(d):
            d["font_italic"] = "SynthTest-Italic"
            d["font_italic_ttf"] = "synth.ttf"
        with self.assertRaises(r00.SpecError):
            self._build(mut)


class S7cCombiningMark(unittest.TestCase):
    """S7c: a combining mark is an EXTRA EMITTED RUN inside the SAME segment.

    The mark must not be concatenated into the segment's emitted text - a
    combining mark inside a multi-character run is a defect the verifier
    refuses - and the SEGMENT COUNT must not change, so a block whose
    segments sit exactly on the declared cap is not pushed over it.
    """

    MARK = "\u0302"
    AFF = {"sx": 1.0, "sy": 1.0, "tx": 0.0, "ty": 0.0}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.ttf = mk_synthetic_ttf(os.path.join(self.root, "synth.ttf"))

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, text, size, origin):
        return r01.TextRun(text=text, font_res="/F1", font_base="SynthTest-Regular",
                           size=size, origin=origin, direction=(1.0, 0.0),
                           advance=0.0, cids=())

    def _plan(self, runs, **over):
        tb = r01.TextBlock(idx=0, runs=list(runs), gstate=r01.GState(),
                           fonts_used=["/F1"])
        page = mk_page()
        page.text_blocks = [tb]
        spec = dict(T10_SPEC)
        spec.update({
            "font_regular": "SynthTest-Regular",
            "font_bold": "SynthTest-Bold",
            "font_regular_ttf": self.ttf,
            "font_bold_ttf": self.ttf,
            "font_name_ids": [0, 1, 2, 3, 4, 5, 6],
        })
        spec.update(over)
        plan = r06.plan_text(page, spec, self.AFF, [tb], 200.0)
        return plan, page, spec

    def _marked_runs(self):
        # the base at the origin, the mark 6.0 pt along and 2.5 pt ABOVE it
        return [self._run("A", 8.0, (40.0, 150.0)),
                self._run(self.MARK, 8.0, (46.0, 152.5))]

    def _eight_segment_runs(self):
        """Eight segments (four base/script pairs) with a mark in the first."""
        runs = [self._run("A", 8.0, (40.0, 150.0)),
                self._run(self.MARK, 8.0, (46.0, 152.5))]
        x = 50.0
        for _ in range(3):
            runs.append(self._run("B", 6.0, (x, 152.0)))      # script
            x += 10.0
            runs.append(self._run("A", 8.0, (x, 150.0)))      # base
            x += 10.0
        runs.append(self._run("B", 6.0, (x, 152.0)))          # script
        return runs

    def test_the_mark_is_not_concatenated_into_the_segment_text(self):
        segs = r06._size_segments(self._marked_runs())
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0]["text"], "A" + self.MARK)
        self.assertEqual(segs[0]["base_text"], "A")
        self.assertEqual([p["kind"] for p in segs[0]["parts"]],
                         ["base", "mark"])

    def test_the_segment_count_does_not_change(self):
        segs = r06._size_segments(self._eight_segment_runs())
        self.assertEqual(len(segs), 8)

    def test_a_block_on_the_segment_cap_is_not_pushed_over_it(self):
        frame = [0.0, 0.0, 200.0, 200.0]
        plan, _page, _spec = self._plan(self._eight_segment_runs(),
                                        max_text_segments=8,
                                        source_frame_td=frame)
        self.assertEqual(len(plan["plans"]), 1)
        with self.assertRaises(r06.Layer3Error) as cm:
            self._plan(self._eight_segment_runs(), max_text_segments=7,
                       source_frame_td=frame)
        self.assertIn("max_text_segments", str(cm.exception))

    def test_the_mark_becomes_an_extra_emitted_run(self):
        plan, _page, _spec = self._plan(self._marked_runs())
        emitted = plan["plans"][0]["emitted_runs"]
        self.assertEqual([(r["text"], r["role"]) for r in emitted],
                         [("A", "base"), (self.MARK, "mark")])

    def test_the_emitted_text_concatenates_back_to_the_source_text(self):
        plan, _page, _spec = self._plan(self._marked_runs())
        emitted = plan["plans"][0]["emitted_runs"]
        self.assertEqual("".join(r["text"] for r in emitted), "A" + self.MARK)

    def test_the_mark_keeps_its_perpendicular_offset(self):
        plan, page, spec = self._plan(self._marked_runs())
        res = r06.resolve_plans(plan, page, spec, self.AFF, 200.0, 0.0)
        marks = [r for r in res["records"][0]["runs"] if r["role"] == "mark"]
        self.assertEqual(len(marks), 1)
        # PDF convention: a NEGATIVE dy is UP.
        self.assertAlmostEqual(marks[0]["dy_pt"], -2.5, places=6)

    def test_the_mark_carries_the_source_along_offset(self):
        plan, page, spec = self._plan(self._marked_runs())
        res = r06.resolve_plans(plan, page, spec, self.AFF, 200.0, 0.0)
        marks = [r for r in res["records"][0]["runs"] if r["role"] == "mark"]
        self.assertAlmostEqual(marks[0]["dx_pt"], 6.0, places=6)

    def test_the_mark_offset_is_scaled_to_the_emitted_size(self):
        # the emitted text is re-typeset at the declared size, so a source
        # offset in source units is scaled with it - the same convention the
        # script raise uses.
        plan, page, spec = self._plan(self._marked_runs(), tick_size_pt=6.0)
        res = r06.resolve_plans(plan, page, spec, self.AFF, 200.0, 0.0)
        marks = [r for r in res["records"][0]["runs"] if r["role"] == "mark"]
        self.assertAlmostEqual(marks[0]["dx_pt"], 6.0 * 6.0 / 8.0, places=6)
        self.assertAlmostEqual(marks[0]["dy_pt"], -2.5 * 6.0 / 8.0, places=6)

    def test_an_all_mark_segment_is_left_alone(self):
        segs = r06._size_segments([self._run(self.MARK, 8.0, (40.0, 150.0))])
        self.assertEqual(len(segs), 1)
        self.assertEqual([p["kind"] for p in segs[0]["parts"]], ["base"])
        self.assertEqual(segs[0]["base_text"], self.MARK)

    def test_a_mark_between_two_base_runs_keeps_the_source_order(self):
        runs = [self._run("A", 8.0, (40.0, 150.0)),
                self._run(self.MARK, 8.0, (46.0, 152.5)),
                self._run("B", 8.0, (52.0, 150.0))]
        segs = r06._size_segments(runs)
        self.assertEqual(len(segs), 1)
        self.assertEqual([p["kind"] for p in segs[0]["parts"]],
                         ["base", "mark", "base"])
        self.assertEqual(segs[0]["base_text"], "AB")
        self.assertEqual(segs[0]["text"], "A" + self.MARK + "B")


if __name__ == "__main__":
    unittest.main(verbosity=2)
