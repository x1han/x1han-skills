"""Regression tests for the fast route. All PDFs are local synthetic fixtures."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import cairo
import pikepdf as pk
import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fig_preflight as fp
import figure_workflow as fw
import unpack_plate as up


class TestWorkflow(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.panel = self.root/"a.pdf"
        self.spec = self.root/"sheet.spec.json"
        self.out = self.root/"release"
        self.pdf = self.out/"sheet.pdf"
        self.job = (self.spec, self.out, False, 100, True)
        self.source()
        self.cfg = dict(layout_mode="supp", page_size_pt=[240,160], margin_pt=20,
                        panels=[dict(pdf="a.pdf", x_pt=20, y_pt=25, w_pt=200, h_pt=101, panel_id="A")])
        fw.report(self.spec, self.cfg)

    def source(self, pages=1, title="WT"):
        with self.panel.open("wb") as stream:
            surf = cairo.PDFSurface(stream, 200, 100)
            c = cairo.Context(surf)
            for number in range(pages):
                c.select_font_face("Arial")
                c.set_font_size(7)
                c.set_line_width(.5)
                c.move_to(15, 15)
                c.line_to(15, 75)
                c.line_to(180, 75)
                c.stroke()
                for x,y,t in [(30,24,title), (20,86,"100"), (150,86,"200")]:
                    c.move_to(x,y)
                    c.show_text(t)
                c.show_page()
            surf.finish()

    def test_draft_and_panel_cache(self):
        layout = fw.localize(self.spec)
        preview = fw.Preview()
        self.assertEqual(preview.draw(layout)[1], ["A"])
        self.assertEqual(preview.draw(layout)[1], [])
        self.source(title="KO")
        self.assertEqual(preview.draw(layout)[1], ["A"])
        self.assertEqual(fw.build((self.spec,self.out,True,100,False))["state"], "DRAFT")
        self.assertFalse(self.pdf.exists())

    def test_verified_reuse_changes_and_rollback(self):
        result = fw.build(self.job)
        self.assertEqual(result["state"], "COMMITTED", result)
        manifest = fw.read(self.pdf.with_suffix(".layout.json"))
        self.assertEqual(fw.digest(self.pdf), manifest["pdf_sha256"])
        cell = manifest["panels"][0]
        self.assertEqual(cell["scale_x"],cell["scale_y"])
        self.assertEqual(cell["panel_id"],"A")
        again = fw.build(self.job)
        self.assertEqual(again["state"],"UNCHANGED",again)
        before = self.pdf.read_bytes()
        self.cfg["required_text"]=["unexpected string"]
        fw.report(self.spec,self.cfg)
        failed = fw.build(self.job)
        self.assertEqual(failed["state"],"BLOCKED",failed)
        self.assertIn("Missing required text",str(failed))
        self.assertEqual(before,self.pdf.read_bytes())
        self.cfg.pop("required_text")
        fw.report(self.spec,self.cfg)
        self.pdf.write_bytes(before+b"\n")
        self.assertEqual(fw.build(self.job)["state"],"COMMITTED")
        self.source(title="KO")
        self.assertEqual(fw.build(self.job)["state"],"COMMITTED")
        with fitz.open(self.pdf) as doc:
            self.assertIn("KO", doc[0].get_text())
        self.assertEqual(up.unpack(self.pdf,self.root/"parts")["state"],"RECIPE")

    def test_unassigned_layer_preserved(self):
        self.cfg["labels"] = [dict(text="Statistic", x_pt=20, y_pt=142, size_pt=7, bold=False)]
        fw.report(self.spec,self.cfg)
        self.assertEqual(fw.build(self.job)["state"],"COMMITTED")
        folder = self.root/"layers"
        self.assertEqual(up.unpack(self.pdf,folder)["state"],"REVIEW_PAGE_LAYER")
        self.assertFalse((folder/"recovered.spec.json").exists())
        with fitz.open(folder/"page-layer.pdf") as doc:
            self.assertIn("Statistic", doc[0].get_text())
            self.assertNotIn("WT", doc[0].get_text())

    def test_png_and_multipage(self):
        with self.assertRaises(FileNotFoundError):
            fp.run_verify(str(self.panel),fp.load_profile(None),png_path=str(self.root/"absent.png"))
        self.source(pages=2)
        result=fw.build(self.job)
        self.assertEqual(result["state"],"BLOCKED")
        self.assertIn("one panel page",str(result))
        self.assertFalse(self.pdf.exists())

    def test_alias_and_collisions(self):
        with self.assertRaises(ValueError):
            fp._distinct_targets([self.panel],[self.panel])
        with self.assertRaises(ValueError):
            fw.precheck([self.spec,self.spec],self.out)

    def test_plan_cannot_replace_source(self):
        self.cfg["panels"][0]["pdf"]=str(self.panel)
        fw.report(self.spec,self.cfg)
        before=fw.digest(self.panel)
        with self.assertRaisesRegex(ValueError,"Conflicting"):
            fp.run_plan_layout(fp.load_profile(None),spec_path=str(self.spec),layout_out=str(self.panel))
        self.assertEqual(before,fw.digest(self.panel))

    def test_diagram_default_is_uniform(self):
        self.cfg["panels"][0]["panel_type"]="diagram"
        fw.report(self.spec,self.cfg)
        res=fw.build(self.job)
        self.assertEqual(res["state"],"COMMITTED",res)
        cell=fw.read(self.pdf.with_suffix(".layout.json"))["panels"][0]
        self.assertEqual(cell["scale_x"],cell["scale_y"])

    def test_hard_link_alias(self):
        alias=self.root/"duplicate.pdf"
        try:
            os.link(self.panel,alias)
        except PermissionError as exc:
            self.skipTest(f"Hard links disabled in this environment: {exc}")
        with self.assertRaises(ValueError):
            fw.check_outputs([self.panel],[alias])
        with self.assertRaises(ValueError):
            fp._distinct_targets([self.panel],[alias])

    def test_no_json_left_ahead_of_pdf(self):
        staged=self.root/"staged.pdf"
        staged.write_bytes(b"new")
        before=self.panel.read_bytes()
        real_replace=os.replace
        def fail(src,dst):
            if Path(dst)==self.panel:
                raise PermissionError("cannot replace PDF")
            return real_replace(src,dst)
        old=self.spec.read_bytes()
        extra=self.root/"absent.json"
        with patch.object(fp.os,"replace",side_effect=fail), self.assertRaises(PermissionError):
            fp._publish_plate(str(staged),str(self.panel),{str(self.spec):{},str(extra):{}},False)
        self.assertEqual(self.panel.read_bytes(),before)
        self.assertEqual(self.spec.read_bytes(),old)
        self.assertFalse(extra.exists())

    def test_words_are_exact(self):
        self.source(title="WTAP")
        with self.assertRaisesRegex(ValueError,"required word"):
            fw.validate_plate(self.panel,{"panels":[], "required_words":["WT"]})
        fw.validate_plate(self.panel,{"panels":[], "required_words":["WTAP"]})

    def test_timer_validates_reviewed_outputs(self):
        from argparse import Namespace
        t=self.root/"trial.json"
        fw.timer(Namespace(cmd="start",output=t,received_at=None))
        self.assertEqual(fw.build(self.job)["state"],"COMMITTED")
        args=Namespace(cmd="finish",trial=t,recipes=[self.spec],out_dir=self.out,reviewed=True)
        trial=fw.timer(args)
        self.assertGreaterEqual(trial["elapsed_to_review_s"],0)
        self.assertEqual(trial["outputs"][0]["sha256"],fw.digest(self.pdf))
        with self.assertRaises(FileExistsError):
            fw.timer(args)
        self.source(title="KO")
        with self.assertRaisesRegex(ValueError,"Revalidate"):
            fw.timer(args)

    def test_paired_axes(self):
        contract=dict(panels=[dict(panel_id=i,x_pt=0,y_pt=y,w_pt=200,h_pt=100)
                              for i,y in [("A",0),("B",100)]],
                      shared_x=[dict(ids=["A","B"],ticks=["100","200"])])
        with fitz.open(self.panel) as src:
            for dx in (0,1):
                with fitz.open() as dst:
                    page=dst.new_page(width=210,height=200)
                    page.show_pdf_page(fitz.Rect(0,0,200,100),src)
                    page.show_pdf_page(fitz.Rect(dx,100,200+dx,200),src)
                    dst.save(self.root/"ticks.pdf")
                if dx:
                    with self.assertRaisesRegex(ValueError,"Misaligned"):
                        fw.validate_plate(self.root/"ticks.pdf",contract)
                else:
                    self.assertEqual(len(fw.validate_plate(self.root/"ticks.pdf",contract)),2)

    def test_numeric_rows_need_real_bars(self):
        axis=(10,10,100,100)
        bars=[dict(bbox=(10,y,45,y+6),is_fill=True,kind="vector") for y in (20,40,60)]
        spans=[dict(bbox=(110,y,130,y+6),txt="2.5e-3") for y in (20,40,60)]
        self.assertTrue(fp._row_matched_statistics(spans,bars,axis))
        self.assertFalse(fp._row_matched_statistics(spans,bars[:2],axis))
        spans[-1]["txt"]="group"
        self.assertFalse(fp._row_matched_statistics(spans,bars,axis))

    def test_parity_counts_combined_paint_and_repeated_form(self):
        with pk.new() as doc:
            page=doc.add_blank_page()
            form=doc.make_stream(b"0 0 4 5 re B BT (x) Tj ET")
            form.Subtype=pk.Name.Form
            form.BBox=pk.Array([0,0,100,100])
            form.Resources=pk.Dictionary()
            page.Resources=pk.Dictionary(XObject=pk.Dictionary(F=form))
            page.Contents=doc.make_stream(b"/F Do /F Do 0 0 4 5 re f")
            self.assertEqual(fp._clip_parity_counts(page),dict(total_paint_ops=3,text_show_ops=2))

if __name__=="__main__":
    unittest.main()
