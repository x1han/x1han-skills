# /// script
# requires-python = ">=3.11"
# dependencies = ["pikepdf>=10.0", "PyMuPDF>=1.24"]
# ///
"""Recover standalone panel pages of a prior CompPanel plate, preserving its page layer separately."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import tempfile

import pikepdf as pk
import pymupdf as fitz

def inspect_part(path):
    with fitz.open(path) as doc:
        page = doc[0]
        text = [{"text":s["text"],"xy":list(s["origin"]),"direction":list(line["dir"]),
                 "size":s["size"],"font":s["font"],"rgb":f'{s["color"]:06x}'}
                for block in page.get_text("dict",flags=fitz.TEXTFLAGS_TEXT,clip=fitz.INFINITE_RECT())["blocks"]
                for line in block.get("lines",[]) for s in line["spans"] if s["text"].strip()]
        return {"text":text,"paths":len(page.get_cdrawings()),"images":len(page.get_image_info())}

def unpack(pdf, target, mode="main"):
    """Return a lossless workbench, never a flattened crop of adjacent panels."""
    pdf, target = Path(pdf).resolve(), Path(target).resolve()
    if target.exists():
        raise FileExistsError(f"Choose a new folder: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".panels-") as work:
        tmp = Path(work)/"work"
        tmp.mkdir()
        src_data = pdf.read_bytes()
        import io
        with pk.open(io.BytesIO(src_data)) as src:
            if len(src.pages)!=1:
                raise ValueError("Select a single page first")
            page=src.pages[0]
            x0,y0,pw,ph=map(float,page.mediabox)
            if (x0 or y0 or int(page.obj.get("/Rotate",0)) or float(page.obj.get("/UserUnit",1))!=1
                    or list(page.cropbox)!=list(page.mediabox) or page.obj.get("/Annots")
                    or "/OCProperties" in src.Root):
                raise ValueError("Unsupported page transform, annotations or optional layers")
            xos=page.resources.get("/XObject",{})
            ops=pk.parse_content_stream(page)
            parts=[]
            i=0
            while i+3<len(ops) and [str(k.operator) for k in ops[i:i+4]]==["q","cm","Do","Q"]:
                name=str(ops[i+2].operands[0])
                if not re.fullmatch(r"/CompPanel_[0-9]+",name):
                    break
                a,b,c,d,tx,ty=map(float,ops[i+1].operands)
                obj=xos[name]
                l,bot,r,t=map(float,obj.BBox)
                fm=list(obj.get("/Matrix",[1,0,0,1,0,0]))
                if (a<=0 or a!=d or b or c or l or bot or fm!=[1,0,0,1,0,0]
                        or obj.get("/Subtype")!="/Form" or "/Resources" not in obj or "/OC" in obj):
                    raise ValueError(f"Unsupported panel transform or resources {name}")
                dest=tmp/(name[1:]+".pdf")
                if dest.exists():
                    raise ValueError("Repeated placement needs explicit ownership")
                with pk.new() as doc:
                    p=doc.add_blank_page(page_size=(r,t))
                    imported=doc.copy_foreign(obj)
                    p.obj["/Resources"]=imported.Resources
                    if "/Group" in imported:
                        p.obj["/Group"]=imported.Group
                    p.obj["/Contents"]=doc.make_stream(imported.read_bytes())
                    doc.remove_unreferenced_resources()
                    doc.save(dest,deterministic_id=True)
                parts.append({"pdf":dest.name,"panel_id":name[1:],"x_pt":tx,"y_pt":ph-ty-t*a,
                              "w_pt":a*r,"h_pt":a*t,"content":inspect_part(dest)})
                i+=4
            if not parts or any(str(op.operator)=="Do" for op in ops[i:]):
                raise ValueError("No complete separable CompPanel placement list. Use source or audited reflow.")
            if len(parts)!=len(xos):
                raise ValueError("Unassigned Form resources on the page")
            page.obj["/Contents"]=src.make_stream(pk.unparse_content_stream(ops[i:]))
            page.obj["/Resources"]=pk.Dictionary(page.resources)
            del page.obj["/Resources"]["/XObject"]
            if "/PieceInfo" in page.obj:
                del page.obj["/PieceInfo"]
            for k in ("/PieceInfo","/Metadata"):
                if k in src.Root:
                    del src.Root[k]
            src.remove_unreferenced_resources()
            layer=tmp/"page-layer.pdf"
            src.save(layer,deterministic_id=True)
            overlay=inspect_part(layer)
        info={"source":str(pdf),"sha256":hashlib.sha256(src_data).hexdigest(),
              "page_size_pt":[pw,ph],"parts":parts,"page_layer":overlay}
        # A ready-to-compose recipe is safe only for a simple heading or empty overlay.
        captions=overlay["text"]
        simple=(not overlay["paths"] and not overlay["images"] and len(captions)<=1
                and all(re.fullmatch(r"(Supplementary )?Figure\s+\w+",s["text"])
                        and s["direction"]==[1,0] and s["font"] in ("ArialMT","Arial-BoldMT")
                        and s["xy"][1]<min(item["y_pt"] for item in parts) for s in captions))
        info["state"]="RECIPE" if simple else "REVIEW_PAGE_LAYER"
        if simple:
            spec={"layout_mode":mode, "page_size_pt":[pw,ph], "margin_pt":min(p["x_pt"] for p in parts),
                  "panels":[{k:v for k,v in p.items() if k!="content"} for p in parts],
                  "labels":[{"text":s["text"],"x_pt":s["xy"][0],"y_pt":s["xy"][1],"size_pt":s["size"],
                             "bold":"Bold" in s["font"],"color_rgb":[v/255 for v in bytes.fromhex(s["rgb"])]}
                            for s in captions]}
            (tmp/"recovered.spec.json").write_text(json.dumps(spec,indent=2,ensure_ascii=False),encoding="utf8")
        (tmp/"inventory.json").write_text(json.dumps(info,indent=2,ensure_ascii=False),encoding="utf8")
        tmp.rename(target)
    return {"folder":str(target),"panels":len(parts),"page_text_runs":len(captions),"state":info["state"]}

if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("pdf")
    cli.add_argument("-o","--out-dir",required=True)
    cli.add_argument("--mode",choices=["main","supp"],default="main")
    args=cli.parse_args()
    print(json.dumps(unpack(args.pdf,args.out_dir,args.mode),ensure_ascii=False))

