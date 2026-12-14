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
"""Zero-origin normalisation: annotation and destination guard.

`tests/test_fig_preflight.py` is FROZEN and the other four skill suites have
ZERO references to `zero_origin` / `PAGE_BOX_ORIGIN_TOL` /
`_normalize_page_boxes_to_zero_origin`, so the annotation guard added to the
zero-origin normaliser gets its own suite here.

Every case builds a synthetic PDF whose /MediaBox origin is NON-ZERO (the
normaliser's pre-pass only translates when the origin actually moves) and
drives `fp._translate_page_annotations` directly, except for the byte-identity
case, which goes through `fp._normalize_page_boxes_to_zero_origin`, and the
document-level cases, which drive `fp._translate_document_destinations` or the
real `fp.run_sanitize` / `fp.run_crop_prune` entry points.

Run:  uv run tests/test_zero_origin_annotations.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

import pikepdf
import pymupdf

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "scripts")))

import fig_preflight as fp  # noqa: E402


#: The measured P1-1 case.  A Link whose /Rect sits at (3.28, 115.47)-
#: (103.28, 155.47) on a page whose box origin is (-16.715847, 651.773820).
#: After normalisation the box is [0, 0, W, H] and the rect is translated by
#: the same delta, so it MUST land off-page again in the other direction -
#: what matters is that it moves by exactly the delta, i.e. it stays glued to
#: the artwork.
P1_1_MEDIABOX = (-16.715847, 651.773820, 278.0, 815.0)
P1_1_RECT = (3.28, 115.47, 103.28, 155.47)


def _new_pdf(n_pages=1, mediabox=(0.0, 0.0, 200.0, 200.0)):
    pdf = pikepdf.new()
    for _ in range(n_pages):
        page = pdf.add_blank_page(page_size=(abs(mediabox[2] - mediabox[0]),
                                            abs(mediabox[3] - mediabox[1])))
        page.obj["/MediaBox"] = pikepdf.Array([float(v) for v in mediabox])
    return pdf


def _add_link(pdf, page_idx, rect, extra=None):
    annot = pikepdf.Dictionary({
        "/Type": pikepdf.Name("/Annot"),
        "/Subtype": pikepdf.Name("/Link"),
        "/Rect": pikepdf.Array([float(v) for v in rect]),
        "/Border": pikepdf.Array([0, 0, 0]),
        # every key below is OUTSIDE the geometry allow-list and must never
        # cause a refusal
        "/Contents": pikepdf.String("a link"),
        "/T": pikepdf.String("title"),
        "/NM": pikepdf.String("nm-1"),
        "/F": 4,
    })
    if extra:
        annot.update(extra)
    pdf.pages[page_idx].obj["/Annots"] = pikepdf.Array([
        pdf.make_indirect(annot)])
    return annot


def _annot(pdf, page_idx, idx=0):
    return pdf.pages[page_idx].obj["/Annots"][idx]


def _add_outline(pdf, dest):
    """A one-item `/Outlines` tree whose item carries `dest`."""
    item = pdf.make_indirect(pikepdf.Dictionary({
        "/Title": pikepdf.String("chapter"),
        "/Dest": dest,
    }))
    outlines = pdf.make_indirect(pikepdf.Dictionary({
        "/Type": pikepdf.Name("/Outlines"),
        "/First": item,
        "/Last": item,
        "/Count": 1,
    }))
    item["/Parent"] = outlines
    pdf.Root["/Outlines"] = outlines
    return item


def _add_dests_tree(pdf, entries):
    """A `/Names` `/Dests` name tree with a `/Kids` level over a `/Names` leaf.

    `entries` is a list of `(key, value)` pairs.  The two-level shape exercises
    BOTH halves of the name-tree walk.
    """
    flat = []
    for key, val in entries:
        flat.append(pikepdf.String(key))
        flat.append(val)
    leaf = pdf.make_indirect(pikepdf.Dictionary({
        "/Names": pikepdf.Array(flat),
    }))
    top = pdf.make_indirect(pikepdf.Dictionary({
        "/Kids": pikepdf.Array([leaf]),
    }))
    pdf.Root["/Names"] = pdf.make_indirect(pikepdf.Dictionary({
        "/Dests": top,
    }))
    return top


def _page_map(pdf):
    return {tuple(pdf.pages[i].obj.objgen): i for i in range(len(pdf.pages))}


class ZeroOriginAnnotationGuard(unittest.TestCase):
    """The annotation / destination guard of the zero-origin normaliser."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    # ------------------------------------------------------------- geometry
    def test_link_rect_moves_by_exactly_the_box_delta(self):
        """The measured P1-1 case: off-page before, translated by the delta."""
        pdf = _new_pdf(mediabox=P1_1_MEDIABOX)
        _add_link(pdf, 0, P1_1_RECT)
        seen = {}
        self.assertEqual(
            fp._translate_page_annotations(pdf, 0, 0.0, 0.0, seen)["annots_refused"],
            [])
        dx = -min(P1_1_MEDIABOX[0], P1_1_MEDIABOX[2])
        dy = -min(P1_1_MEDIABOX[1], P1_1_MEDIABOX[3])
        info = fp._translate_page_annotations(pdf, 0, dx, dy, seen)
        self.assertEqual(info["annots_refused"], [])
        self.assertGreater(info["annots_translated"], 0)
        got = [float(v) for v in _annot(pdf, 0)["/Rect"]]
        # P2-7: the axis is the POSITION, not a value lookup - `P1_1_RECT.index`
        # returns the FIRST index of a repeated value, so a rect with two equal
        # entries would silently pick the wrong axis.
        for i, (a, b) in enumerate(zip(got, P1_1_RECT)):
            self.assertAlmostEqual(a, b + (dx if i % 2 == 0 else dy), places=9)
        pdf.close()

    def test_geometry_keys_are_translated_and_others_left_alone(self):
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        annot = _add_link(pdf, 0, (0.0, 0.0, 10.0, 10.0), {
            "/QuadPoints": pikepdf.Array([1.0, 2.0, 3.0, 4.0,
                                          5.0, 6.0, 7.0, 8.0]),
            "/Vertices": pikepdf.Array([9.0, 10.0]),
            "/InkList": pikepdf.Array([pikepdf.Array([11.0, 12.0])]),
            "/CL": pikepdf.Array([13.0, 14.0]),
            "/L": pikepdf.Array([15.0, 16.0]),
            "/RD": pikepdf.Array([1.0, 2.0, 3.0, 4.0]),
        })
        seen = {}
        fp._translate_page_annotations(pdf, 0, 0.0, 0.0, seen)
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        a = _annot(pdf, 0)
        self.assertEqual([float(v) for v in a["/Rect"]], [10.0, 20.0, 20.0, 30.0])
        self.assertEqual([float(v) for v in a["/QuadPoints"]],
                         [11.0, 22.0, 13.0, 24.0, 15.0, 26.0, 17.0, 28.0])
        self.assertEqual([float(v) for v in a["/Vertices"]], [19.0, 30.0])
        self.assertEqual([float(v) for v in a["/InkList"][0]], [21.0, 32.0])
        self.assertEqual([float(v) for v in a["/CL"]], [23.0, 34.0])
        self.assertEqual([float(v) for v in a["/L"]], [25.0, 36.0])
        # /RD is a rectangle DIFFERENCE (PDF 32000-1 Table 164) and is
        # invariant under translation - it must NOT move.
        self.assertEqual([float(v) for v in a["/RD"]], [1.0, 2.0, 3.0, 4.0])
        # non-geometry keys survive untouched
        self.assertEqual(str(a["/Contents"]), "a link")
        self.assertEqual(str(a["/T"]), "title")
        self.assertEqual(str(a["/NM"]), "nm-1")
        self.assertEqual(int(a["/F"]), 4)
        pdf.close()

    # --------------------------------------------------------- destinations
    def test_goto_same_page_destination_is_translated(self):
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        page_ref = pdf.pages[0].obj
        dest = pikepdf.Array([page_ref, pikepdf.Name("/XYZ"),
                              30.0, 40.0, 0.0])
        _add_link(pdf, 0, (0.0, 0.0, 10.0, 10.0), {
            "/A": pikepdf.Dictionary({
                "/S": pikepdf.Name("/GoTo"),
                "/D": dest,
            })})
        seen = {}
        fp._translate_page_annotations(pdf, 0, 0.0, 0.0, seen)
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        d = _annot(pdf, 0)["/A"]["/D"]
        self.assertAlmostEqual(float(d[2]), 40.0, places=9)     # left + dx
        self.assertAlmostEqual(float(d[3]), 60.0, places=9)     # top + dy
        self.assertAlmostEqual(float(d[4]), 0.0, places=9)      # zoom untouched
        pdf.close()

    def test_goto_cross_page_destination_is_refused(self):
        pdf = _new_pdf(n_pages=2, mediabox=(-10.0, -20.0, 190.0, 180.0))
        dest = pikepdf.Array([pdf.pages[1].obj, pikepdf.Name("/XYZ"),
                              30.0, 40.0, 0.0])
        _add_link(pdf, 0, (0.0, 0.0, 10.0, 10.0), {
            "/A": pikepdf.Dictionary({
                "/S": pikepdf.Name("/GoTo"),
                "/D": dest,
            })})
        seen = {}
        info = fp._translate_page_annotations(pdf, 0, 0.0, 0.0, seen)
        self.assertTrue(info["annots_refused"])
        self.assertIn("not the page being normalised", info["annots_refused"][0])
        pdf.close()

    def test_named_destination_is_allowed(self):
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        _add_link(pdf, 0, (0.0, 0.0, 10.0, 10.0),
                  {"/Dest": pikepdf.Name("/chapter1")})
        seen = {}
        fp._translate_page_annotations(pdf, 0, 0.0, 0.0, seen)
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        self.assertEqual(str(_annot(pdf, 0)["/Dest"]), "/chapter1")
        pdf.close()

    def test_string_destination_is_allowed(self):
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        _add_link(pdf, 0, (0.0, 0.0, 10.0, 10.0),
                  {"/Dest": pikepdf.String("named-dest")})
        seen = {}
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        pdf.close()

    def test_gotor_is_allowed_and_untranslated(self):
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        _add_link(pdf, 0, (0.0, 0.0, 10.0, 10.0), {
            "/A": pikepdf.Dictionary({
                "/S": pikepdf.Name("/GoToR"),
                "/F": pikepdf.String("other.pdf"),
                "/D": pikepdf.Array([0, pikepdf.Name("/XYZ"), 30.0, 40.0, 0.0]),
            })})
        seen = {}
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        d = _annot(pdf, 0)["/A"]["/D"]
        # the REMOTE file's space: must be untouched
        self.assertAlmostEqual(float(d[2]), 30.0, places=9)
        self.assertAlmostEqual(float(d[3]), 40.0, places=9)
        pdf.close()

    def test_uri_action_is_allowed(self):
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        _add_link(pdf, 0, (0.0, 0.0, 10.0, 10.0), {
            "/A": pikepdf.Dictionary({
                "/S": pikepdf.Name("/URI"),
                "/URI": pikepdf.String("https://example.invalid/"),
            })})
        seen = {}
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        pdf.close()

    def test_undefined_action_subtype_is_refused(self):
        for sub in ("/Launch", "/JavaScript", "/Named", "/GoToE",
                    "/SubmitForm", "/ResetForm", "/Thread", "/Sound",
                    "/Movie", "/Screen", "/Rendition", "/Trans",
                    "/SetOCGState", "/Hide"):
            with self.subTest(subtype=sub):
                pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
                _add_link(pdf, 0, (0.0, 0.0, 10.0, 10.0), {
                    "/A": pikepdf.Dictionary({"/S": pikepdf.Name(sub)})})
                seen = {}
                info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
                self.assertTrue(info["annots_refused"], sub)
                self.assertIn("not one of the modelled", info["annots_refused"][0])
                pdf.close()

    def test_explicit_dest_array_is_translated_on_the_same_page(self):
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        dest = pikepdf.Array([pdf.pages[0].obj, pikepdf.Name("/FitR"),
                              1.0, 2.0, 3.0, 4.0])
        _add_link(pdf, 0, (0.0, 0.0, 10.0, 10.0), {"/Dest": dest})
        seen = {}
        fp._translate_page_annotations(pdf, 0, 0.0, 0.0, seen)
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        d = _annot(pdf, 0)["/Dest"]
        self.assertAlmostEqual(float(d[2]), 11.0, places=9)
        self.assertAlmostEqual(float(d[3]), 22.0, places=9)
        self.assertAlmostEqual(float(d[4]), 13.0, places=9)
        self.assertAlmostEqual(float(d[5]), 24.0, places=9)
        pdf.close()

    # --------------------------------------------------------------- shared
    def _shared_annotation_fixture(self, page1_mediabox=None):
        """One annotation object referenced by BOTH pages' /Annots."""
        pdf = _new_pdf(n_pages=2, mediabox=(-10.0, -20.0, 190.0, 180.0))
        if page1_mediabox is not None:
            pdf.pages[1].obj["/MediaBox"] = pikepdf.Array(
                [float(v) for v in page1_mediabox])
        shared = pdf.make_indirect(pikepdf.Dictionary({
            "/Type": pikepdf.Name("/Annot"),
            "/Subtype": pikepdf.Name("/Link"),
            "/Rect": pikepdf.Array([0.0, 0.0, 10.0, 10.0]),
        }))
        pdf.pages[0].obj["/Annots"] = pikepdf.Array([shared])
        pdf.pages[1].obj["/Annots"] = pikepdf.Array([shared])
        return pdf

    def test_shared_annotation_across_pages_with_identical_origins_is_refused(self):
        """The refusal is UNCONDITIONAL: it does not compute the two pages' box
        origins, so it also fires when they happen to be identical.  Kept as its
        own case so the behaviour is not mistaken for an origins comparison."""
        pdf = self._shared_annotation_fixture()
        seen = {}
        a0 = fp._translate_page_annotations(pdf, 0, 0.0, 0.0, seen)
        self.assertEqual(a0["annots_refused"], [])
        a1 = fp._translate_page_annotations(pdf, 1, 0.0, 0.0, seen)
        self.assertTrue(a1["annots_refused"])
        self.assertIn("shared with page", a1["annots_refused"][0])
        pdf.close()

    def test_shared_annotation_across_pages_with_different_origins_is_refused(self):
        """The case the refusal message actually describes: page 0's origin is
        (-10, -20) and page 1's is (-30, -40), so the shared /Rect cannot be
        translated consistently by both pages' deltas."""
        pdf = self._shared_annotation_fixture((-30.0, -40.0, 170.0, 160.0))
        seen = {}
        a0 = fp._translate_page_annotations(pdf, 0, 0.0, 0.0, seen)
        self.assertEqual(a0["annots_refused"], [])
        a1 = fp._translate_page_annotations(pdf, 1, 0.0, 0.0, seen)
        self.assertTrue(a1["annots_refused"])
        self.assertIn("shared with page", a1["annots_refused"][0])
        self.assertIn("different box origins", a1["annots_refused"][0])
        pdf.close()

    def test_inherited_annots_are_resolved(self):
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        annot = pdf.make_indirect(pikepdf.Dictionary({
            "/Type": pikepdf.Name("/Annot"),
            "/Subtype": pikepdf.Name("/Link"),
            "/Rect": pikepdf.Array([0.0, 0.0, 10.0, 10.0]),
        }))
        # put /Annots on the page-tree ROOT so the page inherits it
        pdf.Root["/Pages"]["/Annots"] = pikepdf.Array([annot])
        seen = {}
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        self.assertEqual([float(v) for v in annot["/Rect"]],
                         [10.0, 20.0, 20.0, 30.0])
        pdf.close()

    def test_indirect_annots_array_is_resolved(self):
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        annot = pdf.make_indirect(pikepdf.Dictionary({
            "/Type": pikepdf.Name("/Annot"),
            "/Subtype": pikepdf.Name("/Link"),
            "/Rect": pikepdf.Array([0.0, 0.0, 10.0, 10.0]),
        }))
        pdf.pages[0].obj["/Annots"] = pdf.make_indirect(pikepdf.Array([annot]))
        seen = {}
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        self.assertEqual([float(v) for v in annot["/Rect"]],
                         [10.0, 20.0, 20.0, 30.0])
        pdf.close()

    # ------------------------------------------------------- outlines / OA
    def test_outline_dest_is_translated(self):
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        item = pdf.make_indirect(pikepdf.Dictionary({
            "/Title": pikepdf.String("chapter"),
            "/Dest": pikepdf.Array([pdf.pages[0].obj, pikepdf.Name("/FitH"),
                                    50.0]),
        }))
        outlines = pdf.make_indirect(pikepdf.Dictionary({
            "/Type": pikepdf.Name("/Outlines"),
            "/First": item,
            "/Last": item,
            "/Count": 1,
        }))
        item["/Parent"] = outlines
        pdf.Root["/Outlines"] = outlines
        seen = {}
        fp._translate_page_annotations(pdf, 0, 0.0, 0.0, seen)
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        self.assertAlmostEqual(float(item["/Dest"][2]), 70.0, places=9)
        pdf.close()

    def test_open_action_is_translated(self):
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        pdf.Root["/OpenAction"] = pikepdf.Array(
            [pdf.pages[0].obj, pikepdf.Name("/XYZ"), 30.0, 40.0, 0.0])
        seen = {}
        fp._translate_page_annotations(pdf, 0, 0.0, 0.0, seen)
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        d = pdf.Root["/OpenAction"]
        self.assertAlmostEqual(float(d[2]), 40.0, places=9)
        self.assertAlmostEqual(float(d[3]), 60.0, places=9)
        pdf.close()

    # ------------------------------------------- document-level, multi-page
    def test_two_page_bookmark_to_page_zero_is_accepted(self):
        """P1-1: a document-level destination belongs to the page it TARGETS.

        Both pages move, so the per-page single-page rule would refuse the
        bookmark on the pass over page 1.  `run_sanitize` resolves the target
        page instead and translates by THAT page's delta.
        """
        src = os.path.join(self.tmp, "src.pdf")
        dst = os.path.join(self.tmp, "dst.pdf")
        pdf = _new_pdf(n_pages=2, mediabox=(-10.0, -20.0, 190.0, 180.0))
        _add_outline(pdf, pikepdf.Array([pdf.pages[0].obj, pikepdf.Name("/XYZ"),
                                        30.0, 40.0, 0.0]))
        pdf.save(src)
        pdf.close()
        fp.run_sanitize(src, dst, fp.load_profile(None))
        with pikepdf.open(dst) as out:
            d = out.Root["/Outlines"]["/First"]["/Dest"]
            self.assertAlmostEqual(float(d[2]), 40.0, places=9)   # + page 0 dx
            self.assertAlmostEqual(float(d[3]), 60.0, places=9)   # + page 0 dy
            self.assertAlmostEqual(float(d[4]), 0.0, places=9)    # zoom untouched
            for pg in out.pages:
                mb = [float(v) for v in pg.obj["/MediaBox"]]
                self.assertAlmostEqual(mb[0], 0.0, places=9)
                self.assertAlmostEqual(mb[1], 0.0, places=9)

    def test_two_page_open_action_to_page_zero_is_accepted(self):
        src = os.path.join(self.tmp, "src.pdf")
        dst = os.path.join(self.tmp, "dst.pdf")
        pdf = _new_pdf(n_pages=2, mediabox=(-10.0, -20.0, 190.0, 180.0))
        pdf.Root["/OpenAction"] = pikepdf.Array(
            [pdf.pages[0].obj, pikepdf.Name("/XYZ"), 30.0, 40.0, 0.0])
        pdf.save(src)
        pdf.close()
        fp.run_sanitize(src, dst, fp.load_profile(None))
        with pikepdf.open(dst) as out:
            d = out.Root["/OpenAction"]
            self.assertAlmostEqual(float(d[2]), 40.0, places=9)
            self.assertAlmostEqual(float(d[3]), 60.0, places=9)
            self.assertAlmostEqual(float(d[4]), 0.0, places=9)

    def test_bookmark_to_page_one_is_still_refused_in_crop_prune(self):
        """`run_crop_prune` is single-page: a destination to page >= 1 stays a
        refusal, because that entry point only ever normalises page 0."""
        src = os.path.join(self.tmp, "src.pdf")
        dst = os.path.join(self.tmp, "dst.pdf")
        pdf = _new_pdf(n_pages=2, mediabox=(-10.0, -20.0, 190.0, 180.0))
        _add_outline(pdf, pikepdf.Array([pdf.pages[1].obj, pikepdf.Name("/XYZ"),
                                        30.0, 40.0, 0.0]))
        pdf.save(src)
        pdf.close()
        with self.assertRaises(RuntimeError) as cm:
            fp.run_crop_prune(src, (10.0, 10.0, 150.0, 150.0), dst, "probe",
                              fp.load_profile(None))
        self.assertIn("not the page being normalised", str(cm.exception))

    def test_named_destination_resolving_to_an_explicit_array_is_translated(self):
        """D1: a name is refused ONLY when it resolves to an explicit array, and
        then it goes through the ordinary target-page rule."""
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        arr = pdf.make_indirect(pikepdf.Array(
            [pdf.pages[0].obj, pikepdf.Name("/XYZ"), 30.0, 40.0, 0.0]))
        _add_dests_tree(pdf, [("chapter1", arr)])
        _add_outline(pdf, pikepdf.Name("/chapter1"))
        translated = [0]
        refused = fp._translate_document_destinations(
            pdf, _page_map(pdf), {0: (10.0, 20.0)}, translated, True)
        self.assertEqual(refused, [])
        self.assertGreater(translated[0], 0)
        self.assertAlmostEqual(float(arr[2]), 40.0, places=9)
        self.assertAlmostEqual(float(arr[3]), 60.0, places=9)
        self.assertAlmostEqual(float(arr[4]), 0.0, places=9)
        pdf.close()

        # the page-level path shares the same resolver
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        arr = pdf.make_indirect(pikepdf.Array(
            [pdf.pages[0].obj, pikepdf.Name("/XYZ"), 30.0, 40.0, 0.0]))
        _add_dests_tree(pdf, [("chapter1", arr)])
        _add_link(pdf, 0, (0.0, 0.0, 10.0, 10.0),
                  {"/Dest": pikepdf.Name("/chapter1")})
        seen = {}
        info = fp._translate_page_annotations(pdf, 0, 10.0, 20.0, seen)
        self.assertEqual(info["annots_refused"], [])
        self.assertAlmostEqual(float(arr[2]), 40.0, places=9)
        self.assertAlmostEqual(float(arr[3]), 60.0, places=9)
        pdf.close()

    def test_named_destination_that_does_not_resolve_is_allowed(self):
        for label, with_tree in (("other name in the tree", True),
                                 ("no /Names tree at all", False)):
            with self.subTest(case=label):
                pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
                if with_tree:
                    _add_dests_tree(pdf, [(
                        "other", pikepdf.Array([pdf.pages[0].obj,
                                               pikepdf.Name("/XYZ"),
                                               30.0, 40.0, 0.0]))])
                _add_outline(pdf, pikepdf.Name("/chapter1"))
                translated = [0]
                refused = fp._translate_document_destinations(
                    pdf, _page_map(pdf), {0: (10.0, 20.0)}, translated, True)
                self.assertEqual(refused, [])
                self.assertEqual(translated[0], 0)
                pdf.close()

    def test_named_destination_resolving_to_fit_is_allowed(self):
        for label, bare in (("array whose fit type is /Fit", False),
                            ("a bare /Fit value", True)):
            with self.subTest(case=label):
                pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
                value = (pikepdf.Name("/Fit") if bare else
                         pikepdf.Array([pdf.pages[0].obj, pikepdf.Name("/Fit")]))
                _add_dests_tree(pdf, [("chapter1", value)])
                _add_outline(pdf, pikepdf.Name("/chapter1"))
                refused = fp._translate_document_destinations(
                    pdf, _page_map(pdf), {0: (10.0, 20.0)}, [0], True)
                self.assertEqual(refused, [])
                pdf.close()

    # --------------------------------------------------------- no-op / parity
    def test_already_zero_origin_page_is_left_byte_identical(self):
        pdf = _new_pdf(mediabox=(0.0, 0.0, 200.0, 200.0))
        annot = _add_link(pdf, 0, (5.0, 5.0, 25.0, 25.0), {
            "/QuadPoints": pikepdf.Array([1.0, 2.0, 3.0, 4.0,
                                          5.0, 6.0, 7.0, 8.0]),
        })
        before = pikepdf.Array([float(v) for v in annot["/Rect"]])
        before_q = [float(v) for v in annot["/QuadPoints"]]
        seen = {}
        info = fp._translate_page_annotations(pdf, 0, 0.0, 0.0, seen)
        self.assertEqual(info["annots_translated"], 0)
        self.assertEqual(info["annots_refused"], [])
        self.assertEqual([float(v) for v in annot["/Rect"]],
                         [float(v) for v in before])
        self.assertEqual([float(v) for v in annot["/QuadPoints"]], before_q)
        # and the normaliser itself must be a strict no-op
        ninfo = fp._normalize_page_boxes_to_zero_origin(pdf, 0)
        self.assertFalse(ninfo["normalized"])
        self.assertEqual([float(v) for v in annot["/Rect"]],
                         [float(v) for v in before])
        pdf.close()

    def test_render_parity_on_an_annotated_page(self):
        """PyMuPDF's `get_pixmap` defaults to `annots=True`.

        Without this, Step 5 has no test that would fail if the translation
        were wrong: the annotation must render at the SAME DEVICE POSITION
        before and after normalisation.

        PyMuPDF expresses `page.rect` and `annot.rect` RELATIVE TO THE MEDIABOX
        ORIGIN, so a correct translation leaves `annot.rect` unchanged while the
        box origin moves - and the rendered pixmap must be byte-identical.
        """
        src = os.path.join(self.tmp, "src.pdf")
        pdf = _new_pdf(mediabox=(-10.0, -20.0, 190.0, 180.0))
        # a visible annotation: a filled Square, so the pixel comparison has
        # real ink to compare
        sq = pdf.make_indirect(pikepdf.Dictionary({
            "/Type": pikepdf.Name("/Annot"),
            "/Subtype": pikepdf.Name("/Square"),
            "/Rect": pikepdf.Array([40.0, 60.0, 120.0, 140.0]),
            "/IC": pikepdf.Array([1.0, 0.0, 0.0]),
            "/F": 4,
            "/P": pdf.pages[0].obj,
        }))
        pdf.pages[0].obj["/Annots"] = pikepdf.Array([sq])
        pdf.save(src)
        pdf.close()

        doc_a = pymupdf.open(src)
        # hold the PAGE reference: `doc[0].first_annot` lets the temporary page
        # be collected and leaves the annotation unbound (a segfault, not an
        # exception).
        pg_a = doc_a[0]
        rect_a = pg_a.first_annot.rect
        pm_a = pg_a.get_pixmap(dpi=150, alpha=False)
        doc_a.close()

        dst = os.path.join(self.tmp, "dst.pdf")
        with pikepdf.open(src) as p2:
            mb = [float(v) for v in p2.pages[0].obj["/MediaBox"]]
            dx = -min(mb[0], mb[2])
            dy = -min(mb[1], mb[3])
            seen = {}
            fp._translate_page_annotations(p2, 0, 0.0, 0.0, seen)
            info = fp._translate_page_annotations(p2, 0, dx, dy, seen)
            self.assertEqual(info["annots_refused"], [])
            self.assertGreater(info["annots_translated"], 0)
            fp._normalize_page_boxes_to_zero_origin(p2, 0)
            p2.save(dst)

        doc_b = pymupdf.open(dst)
        pg_b = doc_b[0]
        rect_b = pg_b.first_annot.rect
        pm_b = pg_b.get_pixmap(dpi=150, alpha=False)
        doc_b.close()

        # same device position
        self.assertAlmostEqual(rect_b.x0, rect_a.x0, places=3)
        self.assertAlmostEqual(rect_b.y0, rect_a.y0, places=3)
        self.assertAlmostEqual(rect_b.x1, rect_a.x1, places=3)
        self.assertAlmostEqual(rect_b.y1, rect_a.y1, places=3)

        # and the rendered pixels are identical
        self.assertEqual(pm_a.width, pm_b.width)
        self.assertEqual(pm_a.height, pm_b.height)
        self.assertEqual(pm_a.samples, pm_b.samples)

        # the fixture must actually carry ink, or the parity proves nothing
        self.assertNotEqual(len(set(pm_a.samples)), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
