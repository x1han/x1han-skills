"""Regression cases from handoff failures. No project data required."""
import os
import sys
import io
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import pikepdf as pk
import pymupdf as fitz

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import first_pass as intake
import fig_preflight as fp
import figure_workflow as workflow

class IntakeTest(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.pdf=self.root/"input.pdf"

    def test_crowded_and_spaced(self):
        names=["AA-1","AA-2","BB-3","BB-4"]
        with fitz.open() as doc:
            pg=doc.new_page(width=200,height=140)
            for y,gap in ((25,.40),(70,3.5)):
                x=10
                for name in names:
                    pg.insert_text((x,y), name, fontsize=7)
                    x+=fitz.get_text_length(name,fontsize=7)+gap
            tight,spaced=list(intake.sample_rows(pg))
            self.assertAlmostEqual(tight["min_gap_pt"],.4,places=2)
            self.assertAlmostEqual(spaced["min_gap_pt"],3.5,places=2)
            with self.assertRaises(ValueError):
                intake.measured_row(pg,(0,0,200,140),names)
            config=dict(panels=[dict(panel_id="C",x_pt=0,y_pt=0,w_pt=200,h_pt=50)],
                        label_rows=[dict(panel_id="C",labels=names)])
            with self.assertRaisesRegex(ValueError,"Gap"):
                intake.check_content(pg,config)
            config["panels"][0]["y_pt"]=50
            self.assertEqual(len(intake.check_content(pg,config)),1)
            doc.save(self.pdf)
        self.assertEqual(len(fp._inspect_typography_and_layout(str(self.pdf),fp.load_profile(None))["tight_sample_rows"]),1)

    def test_scoped_text(self):
        with fitz.open() as doc:
            p=doc.new_page(width=200,height=120)
            p.insert_text((10,20),"median +0.12",fontsize=7)
            doc.save(self.pdf)
        with fitz.open() as doc:
            pg=doc.new_page(width=200,height=120)
            pg.insert_text((10,20),"Median +0.12",fontsize=7)
            pg.insert_text((10,80),"median +0.12",fontsize=7)
            cfg=dict(panels=[dict(x_pt=0,y_pt=0,w_pt=200,h_pt=60,panel_id="F")],
                     preserve_text=[dict(panel_id="F",source_pdf=self.pdf,source_rect_td=[0,0,200,60])])
            with self.assertRaisesRegex(ValueError,"changed literal"):
                intake.check_content(pg,cfg)
            cfg["panels"][0]["y_pt"]=60
            self.assertEqual(intake.check_content(pg,cfg)[0]["lines"],["median +0.12"])
            cfg["preserve_text"][0]["lines"]=["Not in the source"]
            with self.assertRaisesRegex(ValueError,"declared source"):
                intake.check_content(pg,cfg)

    def test_cairo_ticks_and_graphics_state(self):
        def make(split):
            with pk.new() as doc:
                pg=doc.add_blank_page(page_size=(200,150))
                labels=[dict(text=str(2*i),x_pt=20+i*20,y_pt=70,size_pt=7,bold=False) for i in range(5)]
                with patch.object(fp,"_split_cairo_tick_rows",split):
                    ops=fp._render_cairo_labels_into_page(doc,pg,200,150,labels)
                stream=pk.unparse_content_stream(ops)
                self.assertTrue(stream.startswith(b"q\n") and stream.endswith(b"\nQ"))
                pg.Contents=doc.make_stream(stream)
                stats=fp._stream_ast_diagnostics(doc,0,cfg=fp.load_profile(None))
                b=io.BytesIO()
                doc.save(b)
            with fitz.open(stream=b.getvalue(),filetype="pdf") as doc:
                return stats,doc[0].get_text("words"),doc[0].get_pixmap(dpi=300).samples
        raw,words,_=make(lambda ops,fonts:ops)
        new,after,_=make(fp._split_cairo_tick_rows)
        self.assertEqual(new["tj_micro_kern_count"],0)
        self.assertEqual([v[4] for v in words],[v[4] for v in after])
        self.assertEqual(len(after),5)
        for x,y in zip(words,after):
            self.assertLess(abs(x[0]-y[0]),.02)
            self.assertLess(abs(x[1]-y[1]),.02)
        self.assertGreaterEqual(raw["tj_array_count"],raw["tj_micro_kern_count"])

    def test_real_placement_not_guessed(self):
        with pk.new() as doc:
            pg=doc.add_blank_page(page_size=(260,160))
            res=pk.Dictionary()
            for n in (1,2):
                x=doc.make_stream(b"1 1 60 20 re f")
                x.Subtype=pk.Name.Form
                x.BBox=pk.Array([0,0,100,80])
                x.Resources=pk.Dictionary()
                res[f"/CompPanel_{n}"]=x
            pg.Resources=pk.Dictionary(XObject=res)
            src=b"q 1 0 0 1 20 40 cm /CompPanel_1 Do Q q 1 0 0 1 140 40 cm /CompPanel_2 Do Q"
            boxes=[dict(is_panel_label=True,txt=t,bbox=(x,47,x+10,57)) for t,x in [("A",23),("B",144)]]
            for k,(content,expected) in enumerate(((src,True),(src+b" 0 0 1 1 re f",False),
                                                    (src.replace(b"140",b"80"),False),
                                                    (src.replace(b"1 20",b"2 20"),False))):
                pg.Contents=doc.make_stream(content)
                file=self.root/f"shape{k}.pdf"
                doc.save(file)
                cells=fp._native_cells(file,0,260,160,boxes)
                self.assertEqual(bool(cells),expected)
                if cells:
                    self.assertEqual(cells[1]["rect_td"],(140,40,240,120))
                    self.assertIsNone(fp._native_cells(file,0,260,160,boxes[:1]))

    def test_intake_uses_engine(self):
        with pk.new() as doc:
            pg=doc.add_blank_page(page_size=(300,180))
            pg.Contents=doc.make_stream(b"40 80 m 220 80 l S")
            doc.save(self.pdf)
        req=[dict(id="A",source_cell_td=[0,0,150,180],width_pt=100),
             dict(id="B",source_cell_td=[150,0,300,180])]
        result=intake.reflow_sources(self.pdf,0,req)
        self.assertEqual(result["regions"][0]["target_h_pt"],120)
        self.assertEqual(result["shared"][0]["owners"],["A","B"])
        self.assertEqual(len(result["regions"][0]["crossing_paths"]),1)
        self.assertEqual(result["tolerance_pt"],.02)

if __name__=="__main__":
    unittest.main()
