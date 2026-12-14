# /// script
# requires-python = ">=3.11"
# dependencies = ["pikepdf>=10.0"]
# ///
"""Deterministic `cm` gate (author ruling 2-A).

The frozen zone's "zero `cm`" wording was scoped by D8 to REFLOW PANEL OUTPUTS.
`compose` legitimately emits ONE placement `cm` per panel, and that placement is
always a similarity because a `plot` panel refuses non-uniform scale.  The gate
is therefore two assertions, not one:

  * a reflow panel output carries ZERO `cm` operators;
  * every `cm` in a composed plate is a similarity (b == c == 0, |a| == |d|, a != 0).

Nothing here relaxes the SOURCE-shape probe: `FORM_INTERNAL_CM` stays a BLOCK,
because the engine loses a Form's internal translation whether or not that `cm`
is a similarity.  This gate is about EMITTED artefacts only.

`|a| == |d|` rather than `a == d` because pycairo writes its label layer through
a y-axis flip (`1 0 0 -1 0 <page_h> cm`); a mirror is an equal-ratio, shear-free
transform and deforms nothing.  Anisotropy (`2 0 0 1`), shear (`1 .2 0 1`) and
degeneracy (`a == 0`) are still rejected.

Point `SFP_CM_GATE_MANIFEST` at a JSON file
`{"reflow_outputs": [paths], "composed": [paths]}` to run the gate against real
artefacts; without it those two tests skip and the synthetic ones still run.

Run:  uv run tests/test_cm_similarity_gate.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

import pikepdf

_SIM_TOL = 1e-9


def _is_similarity(cm) -> bool:
    a, b, c, d = (float(v) for v in cm[:4])
    return (abs(b) <= _SIM_TOL and abs(c) <= _SIM_TOL
            and abs(abs(a) - abs(d)) <= _SIM_TOL and abs(a) > 0)


def _cm_operators(pdf_path: str):
    """Every `cm` operand vector in the file, page streams AND nested Forms."""
    out = []
    with pikepdf.open(pdf_path) as pdf:
        seen = set()

        def walk_stream(obj, where):
            try:
                items = pikepdf.parse_content_stream(obj)
            except Exception:
                return
            for operands, operator in items:
                if str(operator) == "cm":
                    out.append((where, [float(v) for v in operands]))

        def walk_resources(res, where):
            if res is None:
                return
            xobjs = res.get("/XObject", None)
            if xobjs is None:
                return
            for name, xo in xobjs.items():
                try:
                    key = (str(xo.objgen),)
                except Exception:
                    key = (name,)
                if key in seen:
                    continue
                seen.add(key)
                if str(xo.get("/Subtype", "")) != "/Form":
                    continue
                walk_stream(xo, f"{where}{name}")
                walk_resources(xo.get("/Resources", None), f"{where}{name}.")

        for idx, page in enumerate(pdf.pages):
            walk_stream(page, f"p{idx}:")
            walk_resources(page.obj.get("/Resources", None), f"p{idx}:")
    return out


def _write_ops(path: str, content: bytes) -> str:
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(200.0, 200.0))
    page.obj["/Contents"] = pdf.make_stream(content)
    pdf.save(path)
    pdf.close()
    return path


class SyntheticCm(unittest.TestCase):
    """The checker itself: a non-similarity `cm` must be visible to it."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cm_gate_")
        self.root = self._tmp.name

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_non_similarity_cm_is_flagged(self) -> None:
        p = _write_ops(os.path.join(self.root, "aniso.pdf"),
                       b"q 2 0 0 1 0 0 cm Q")
        cms = _cm_operators(p)
        self.assertEqual(len(cms), 1)
        self.assertFalse(_is_similarity(cms[0][1]))

    def test_similarity_cm_passes(self) -> None:
        p = _write_ops(os.path.join(self.root, "iso.pdf"),
                       b"q 0.5 0 0 0.5 10 20 cm Q")
        cms = _cm_operators(p)
        self.assertEqual(len(cms), 1)
        self.assertTrue(_is_similarity(cms[0][1]))

    def test_sheared_cm_is_flagged(self) -> None:
        p = _write_ops(os.path.join(self.root, "shear.pdf"),
                       b"q 1 0.2 0 1 0 0 cm Q")
        cms = _cm_operators(p)
        self.assertEqual(len(cms), 1)
        self.assertFalse(_is_similarity(cms[0][1]))

    def test_y_flip_is_accepted(self) -> None:
        """pycairo's label layer arrives as `1 0 0 -1 0 <page_h> cm`; a mirror is shear-free."""
        p = _write_ops(os.path.join(self.root, "flip.pdf"),
                       b"q 1 0 0 -1 0 841.89 cm Q")
        cms = _cm_operators(p)
        self.assertEqual(len(cms), 1)
        self.assertTrue(_is_similarity(cms[0][1]))

    def test_mirrored_anisotropic_cm_is_flagged(self) -> None:
        """Accepting a mirror must not accept anisotropy behind it."""
        p = _write_ops(os.path.join(self.root, "flip_aniso.pdf"),
                       b"q 2 0 0 -1 0 0 cm Q")
        cms = _cm_operators(p)
        self.assertEqual(len(cms), 1)
        self.assertFalse(_is_similarity(cms[0][1]))

    def test_degenerate_cm_is_flagged(self) -> None:
        p = _write_ops(os.path.join(self.root, "zero.pdf"),
                       b"q 0 0 0 0 0 0 cm Q")
        cms = _cm_operators(p)
        self.assertEqual(len(cms), 1)
        self.assertFalse(_is_similarity(cms[0][1]))

    def test_cm_inside_a_form_is_collected(self) -> None:
        path = os.path.join(self.root, "form.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(200.0, 200.0))
        form = pikepdf.Dictionary()
        form["/Type"] = pikepdf.Name("/XObject")
        form["/Subtype"] = pikepdf.Name("/Form")
        form["/BBox"] = pikepdf.Array([0, 0, 10, 10])
        xo = pdf.make_stream(b"q 2 0 0 1 0 0 cm Q", form)
        res = pikepdf.Dictionary()
        res["/XObject"] = pikepdf.Dictionary({"/Fm0": xo})
        page.obj["/Resources"] = res
        page.obj["/Contents"] = pdf.make_stream(b"q /Fm0 Do Q")
        pdf.save(path)
        pdf.close()
        cms = _cm_operators(path)
        self.assertEqual(len(cms), 1)
        self.assertFalse(_is_similarity(cms[0][1]))


class ArtefactGate(unittest.TestCase):
    """The gate against real artefacts, driven by SFP_CM_GATE_MANIFEST."""

    def setUp(self) -> None:
        self.manifest = os.environ.get("SFP_CM_GATE_MANIFEST")

    def test_reflow_outputs_carry_zero_cm(self) -> None:
        if not self.manifest:
            self.skipTest("SFP_CM_GATE_MANIFEST not set")
        with open(self.manifest, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        paths = data.get("reflow_outputs", [])
        self.assertTrue(paths, "manifest lists no reflow outputs")
        for p in paths:
            cms = _cm_operators(p)
            self.assertEqual(cms, [], f"{p} carries {len(cms)} cm operator(s)")

    def test_composed_plates_carry_only_similarity_cm(self) -> None:
        if not self.manifest:
            self.skipTest("SFP_CM_GATE_MANIFEST not set")
        with open(self.manifest, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        paths = data.get("composed", [])
        self.assertTrue(paths, "manifest lists no composed plates")
        for p in paths:
            for where, cm in _cm_operators(p):
                self.assertTrue(_is_similarity(cm),
                                f"{p} {where} has a non-similarity cm {cm}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
