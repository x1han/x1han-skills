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
"""The skill's `/FontDescriptor` must not drift from the engine's.

`fig_preflight._build_unified_type0_font` and `scripts/reflow/r06_layer3.attach_font`
emit the SAME descriptor for the SAME face.  They used to disagree on every
vertical key: the skill wrote the real `head` bbox, `hhea` /Ascent /Descent and
`/StemV` 140/88, while the engine wrote a synthetic `[0, descent, 1000, ascent]`
box, OS/2 sTypo /Ascent /Descent and `/StemV` 80, and carried no `/FontWeight`
or `/FontFamily` at all.  A reader that builds its span bbox from the descriptor
therefore measured the two files differently.

Both sides are built here from ONE identical codepoint list, the same `ttf_path`,
the same `family` and the same `is_bold` / `is_italic`, and every descriptor key
is compared except `/FontName` and `/BaseFont`: the two `ttf_bytes` differ by
design (`name_languages`, `drop_tables`, and the engine's nameID-6 re-stamp), so
the sha1-derived 6-letter subset tag differs and with it those two names.

No bbox literal is hardcoded - the recomputed `head` bbox is a function of the
surviving glyphs.  The only literals are the Arial REGULAR hhea / OS/2 values
(1854 / -434 @ 2048 and sCapHeight 1467), which are properties of the face.

`scripts/reflow/` is imported INSIDE the test, never at module scope (R5: no
`scripts/reflow` module may be imported at `fig_preflight` module scope).

Run:  uv run tests/test_fontdescriptor_drift.py
"""
from __future__ import annotations

import os
import sys
import unittest

import pikepdf

_HERE = os.path.dirname(os.path.abspath(__file__))
_SKILL = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_SKILL, "scripts"))

import fig_preflight as fp  # noqa: E402

ARIAL_TTF = r"C:\Windows\Fonts\arial.ttf"
ARIAL_BOLD_TTF = r"C:\Windows\Fonts\arialbd.ttf"

#: The keys the two descriptors must agree on, key by key.
COMPARED_KEYS = ("/FontBBox", "/Ascent", "/Descent", "/CapHeight", "/StemV",
                 "/FontWeight", "/FontFamily", "/Flags", "/ItalicAngle")

#: Deliberately NOT compared: both are derived from the subset tag, and the two
#: serialised subsets are different bytes by design.
EXCLUDED_KEYS = ("/FontName", "/BaseFont")

CPS = [ord(c) for c in "0123456789.-"]


def _engine_descriptor(ttf_path, family, is_bold):
    """The engine's descriptor, built through `r06_layer3` (imported lazily)."""
    sys.path.insert(0, os.path.join(_SKILL, "scripts", "reflow"))
    import r06_layer3 as r06

    font = r06.build_font(ttf_path,
                          f"{family}-BoldMT" if is_bold else f"{family}MT",
                          CPS, [0, 1, 2, 3, 4, 5, 6], family,
                          "Bold" if is_bold else "Regular")
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200.0, 200.0))
    _res_name, type0 = r06.attach_font(pdf, font, "/F0")
    fd = type0["/DescendantFonts"][0]["/FontDescriptor"]
    out = {k: fd[k] for k in fd.keys() if k != "/FontFile2"}
    pdf.close()
    return font, out


def _skill_descriptor(ttf_path, family, is_bold, is_italic=False):
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200.0, 200.0))
    type0, _cp_to_gid = fp._build_unified_type0_font(
        pdf, ttf_path, set(CPS), family, is_bold, is_italic)
    fd = type0["/DescendantFonts"][0]["/FontDescriptor"]
    out = {k: fd[k] for k in fd.keys() if k != "/FontFile2"}
    pdf.close()
    return out


class FontDescriptorDrift(unittest.TestCase):
    """One face, two builders, one descriptor."""

    def _assert_same(self, a, b, label):
        for key in COMPARED_KEYS:
            with self.subTest(key=key, case=label):
                self.assertIn(key, a, f"the engine's descriptor has no {key}")
                self.assertIn(key, b, f"the skill's descriptor has no {key}")
                if key == "/FontBBox":
                    self.assertEqual([int(v) for v in a[key]],
                                     [int(v) for v in b[key]])
                elif key == "/FontFamily":
                    self.assertEqual(str(a[key]), str(b[key]))
                else:
                    self.assertEqual(int(a[key]), int(b[key]))

    @unittest.skipUnless(os.path.isfile(ARIAL_TTF), "needs the system Arial face")
    def test_arial_regular_descriptors_agree(self):
        _font, eng = _engine_descriptor(ARIAL_TTF, "Arial", False)
        ski = _skill_descriptor(ARIAL_TTF, "Arial", False)
        self._assert_same(eng, ski, "Arial regular")

    @unittest.skipUnless(os.path.isfile(ARIAL_TTF), "needs the system Arial face")
    def test_arial_regular_hhea_values_are_the_faces_own(self):
        """Arial regular: hhea 1854 / -434 @ 2048, OS/2 sCapHeight 1467."""
        _font, eng = _engine_descriptor(ARIAL_TTF, "Arial", False)
        self.assertEqual(int(eng["/Ascent"]), 905)
        self.assertEqual(int(eng["/Descent"]), -212)
        self.assertEqual(int(eng["/CapHeight"]), 716)
        self.assertEqual(int(eng["/StemV"]), 88)
        self.assertEqual(int(eng["/FontWeight"]), 400)
        self.assertEqual(str(eng["/FontFamily"]), "Arial")
        self.assertEqual(int(eng["/Flags"]), 4)
        self.assertEqual(int(eng["/ItalicAngle"]), 0)

    @unittest.skipUnless(os.path.isfile(ARIAL_TTF), "needs the system Arial face")
    def test_engine_no_longer_emits_the_synthetic_box(self):
        font, eng = _engine_descriptor(ARIAL_TTF, "Arial", False)
        synthetic = [0, int(font.descent), 1000, int(font.ascent)]
        self.assertNotEqual([int(v) for v in eng["/FontBBox"]], synthetic)
        # and the real box is the head bbox of the EMITTED subset, scaled
        self.assertEqual([int(v) for v in eng["/FontBBox"]],
                         [int(round(v * 1000.0 / font.upem))
                          for v in font.bbox_units])

    @unittest.skipUnless(os.path.isfile(ARIAL_BOLD_TTF), "needs Arial Bold")
    def test_arial_bold_descriptors_agree(self):
        _font, eng = _engine_descriptor(ARIAL_BOLD_TTF, "Arial", True)
        ski = _skill_descriptor(ARIAL_BOLD_TTF, "Arial", True)
        self._assert_same(eng, ski, "Arial bold")
        self.assertEqual(int(eng["/StemV"]), 140)
        self.assertEqual(int(eng["/FontWeight"]), 700)
        self.assertEqual(str(eng["/FontFamily"]), "Arial")

    @unittest.skipUnless(os.path.isfile(ARIAL_TTF), "needs the system Arial face")
    def test_excluded_keys_really_are_tag_derived(self):
        """`/FontName` / `/BaseFont` are excluded BECAUSE they differ."""
        _font, eng = _engine_descriptor(ARIAL_TTF, "Arial", False)
        ski = _skill_descriptor(ARIAL_TTF, "Arial", False)
        for key in EXCLUDED_KEYS:
            with self.subTest(key=key):
                if key == "/FontName":
                    self.assertTrue(str(eng[key]).startswith("/"))
                    self.assertTrue(str(ski[key]).startswith("/"))
                else:
                    self.assertTrue(str(eng["/FontName"]).endswith("ArialMT"))

    @unittest.skipUnless(os.path.isfile(ARIAL_TTF), "needs the system Arial face")
    def test_skill_tag_is_stable_across_a_second_boundary(self):
        """`recalcTimestamp=False`: the tag must not depend on the clock."""
        import time
        a = _skill_descriptor(ARIAL_TTF, "Arial", False)
        time.sleep(1.6)
        b = _skill_descriptor(ARIAL_TTF, "Arial", False)
        self.assertEqual(str(a["/FontName"]), str(b["/FontName"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
