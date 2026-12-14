# /// script
# requires-python = ">=3.11"
# dependencies = ["pikepdf>=10.0", "PyMuPDF>=1.24"]
# ///
"""Read-only intake for new source sheets. Optional recipe checks run again on the published geometry."""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import time

import pymupdf as fitz


def digest(path):
    with open(path,"rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def valid_rect(values):
    if len(values)!=4 or not all(math.isfinite(t) for t in values):
        raise ValueError("Expected four finite coordinates in points")
    rect=fitz.Rect(values)
    if rect.is_empty:
        raise ValueError("Empty rectangle")
    return rect


def runs(page, rect=None):
    """Centre-based selection retains the entire printed line, including punctuation."""
    box=valid_rect(rect) if rect is not None else page.rect
    for block in page.get_text("dict",flags=fitz.TEXTFLAGS_TEXT)["blocks"]:
        for line in block.get("lines",[]):
            x,y,u,v=line["bbox"]
            if ((x+u)/2,(y+v)/2) not in box:
                continue
            label="".join(span["text"] for span in line["spans"])
            if label.strip():
                yield dict(text=label,box=line["bbox"],direction=line["dir"])


def glyph_rows(page,cell=None):
    """Use individual glyph advances, even if an exporter merged six labels in one TJ."""
    box=valid_rect(cell) if cell is not None else page.rect
    groups=defaultdict(list)
    for span in page.get_texttrace():
        if span["type"] not in (0,1) or span["opacity"]<=0 or span["dir"][0]<.999:
            continue
        for cp,_,origin,b in span["chars"]:
            if ((b[0]+b[2])/2,(b[1]+b[3])/2) in box:
                groups[round(origin[1]*4)/4].append((origin[0],b[2],chr(cp)))
    for y,chars in sorted(groups.items()):
        chars.sort(key=lambda item:item[0])
        yield y,chars,"".join(t[2] for t in chars)


def geometry(y, chars, matches):
    bounds=[(chars[m.start()][0], chars[m.end()-1][1]) for m in matches]
    gaps=[b[0]-a[1] for a,b in zip(bounds,bounds[1:])]
    return dict(baseline_pt=y,labels=[m.group() for m in matches],
                x_centres_pt=[(x+u)/2 for x,u in bounds],gaps_pt=gaps,min_gap_pt=min(gaps))


def sample_rows(page):
    # Advisory only. Generic row contracts use the actual expected strings instead.
    pattern=re.compile(r"[A-Za-z]{1,12}[-_]\d{1,4}")
    for y,chars,text in glyph_rows(page):
        # Non-sample categories to the left may share this baseline, e.g. WT, KO.
        # A real word break before the prefix is not necessarily encoded as a space.
        starts=[0]+[i for i in range(1,len(chars)) if chars[i][0]-chars[i-1][1]>1.5]
        found=[m for start,end in zip(starts,starts[1:]+[len(chars)])
               for m in pattern.finditer(text,start,end)]
        if len(found)>=3:
            # Do not compare across the page gutter or to a separate plot.
            parts=[[]]
            for m in found:
                if parts[-1] and chars[m.start()][0]-chars[parts[-1][-1].end()-1][1]>30:
                    parts.append([])
                parts[-1].append(m)
            for seq in parts:
                if len(seq)>=3:
                    yield geometry(y,chars,seq)


def measured_row(page, box, labels):
    if not isinstance(labels,list) or len(labels)<2 or not all(isinstance(t,str) and t.strip() for t in labels):
        raise ValueError("Give the printed label sequence")
    found=[]
    # Match a complete ordered sequence on one baseline even when the glyphs touch.
    pattern=re.compile(r"\s*".join("("+re.escape(s)+")" for s in labels))
    for y,chars,text in glyph_rows(page,box):
        for m in pattern.finditer(text):
            bounds=[(chars[m.start(i)][0],chars[m.end(i)-1][1]) for i in range(1,len(labels)+1)]
            gaps=[b[0]-a[1] for a,b in zip(bounds,bounds[1:])]
            found.append(dict(baseline_pt=y,labels=labels,x_centres_pt=[(a+b)/2 for a,b in bounds],
                              gaps_pt=gaps,min_gap_pt=min(gaps)))
    if len(found)!=1:
        raise ValueError(f"Expected exactly one horizontal row {labels}, found {len(found)}")
    return found[0]


def check_content(page,cfg):
    """Literal scoped text and row contracts are opt-in. No automatic paraphrasing."""
    cells={str(x["panel_id"]):x for x in cfg["panels"]}
    errors=[]
    evidence=[]
    @lru_cache(None)
    def origin(path,index,region):
        with fitz.open(path) as doc:
            if not 0<=index<len(doc):
                raise ValueError("Invalid source page index")
            return [r["text"] for r in runs(doc[index],region)]
    for field in ("preserve_text","label_rows"):
        for row in cfg.get(field,[]):
            name=str(row["panel_id"])
            p=cells[name]
            x,y,w,h=(p[n] for n in ("x_pt","y_pt","w_pt","h_pt"))
            box=(x,y,x+w,y+h)
            try:
                if field=="preserve_text":
                    src=origin(row["source_pdf"],row.get("page",0),tuple(row["source_rect_td"]))
                    selected=row.get("lines",src)
                    if not isinstance(selected,list) or not selected or not all(isinstance(v,str) and v.strip() for v in selected):
                        raise ValueError("Empty or invalid source selection")
                    absent=Counter(selected)-Counter(src)
                    if absent:
                        raise ValueError(f"Not in the declared source region {dict(absent)}")
                    actual=[r["text"] for r in runs(page,box)]
                    missing=Counter(selected)-Counter(actual)
                    if missing:
                        raise ValueError(f"Missing or changed literal lines {dict(missing)}")
                    evidence.append(dict(panel=name,lines=selected,source_sha256=digest(row["source_pdf"])))
                else:
                    measured=measured_row(page,box,row["labels"])
                    floor=float(row.get("min_gap_pt",1.5))
                    if not math.isfinite(floor) or floor<0 or measured["min_gap_pt"]<floor:
                        raise ValueError(f"Gap {measured['min_gap_pt']:.3f} pt below {floor} pt at y={measured['baseline_pt']}")
                    if row.get("aligned_with"):
                        other=measured_row(page,box,row["aligned_with"])
                        delta=max(abs(a-b) for a,b in zip(measured["x_centres_pt"],other["x_centres_pt"],strict=True))
                        if delta>.25 or abs(measured["baseline_pt"]-other["baseline_pt"])<.5:
                            raise ValueError(f"Check column alignment or duplicate row, max deviation {delta:.3f} pt")
                        measured["max_column_delta_pt"]=delta
                    evidence.append(dict(panel=name,**measured))
            except (ValueError,KeyError) as exc:
                errors.append(f"{field} {name}: {exc}")
    if errors:
        raise ValueError(" | ".join(errors))
    return evidence


def reflow_sources(path,index,regions):
    """Use the engine's own classification and tolerance, once per source page."""
    root=str(Path(__file__).resolve().parent/"reflow")
    if root not in sys.path:
        sys.path.insert(0,root)
    import r00_spec as spec
    import r01_extract as extract
    import r02_classify as classify
    try:
        page=extract.extract_page(str(path),index)
    except (extract.ExtractError,ValueError,NotImplementedError) as exc:
        return dict(state="REVIEW_SOURCE",reason=str(exc))
    owners=defaultdict(list)
    results=[]
    for req in regions:
        name=req["id"]
        cell=valid_rect(req["source_cell_td"])
        frame=valid_rect(req.get("source_frame_td",cell))
        if not cell.contains(frame):
            raise ValueError(f"{name} frame outside cell")
        conf={**spec.DEFAULTS,"source_cell_td":list(cell),"source_frame_td":list(frame)}
        ctx=classify.Ctx(page,conf)
        tol=ctx.tol
        expanded=cell+(-tol,-tol,tol,tol)
        labels=[]
        cross=[]
        for kind,obj in page.events:
            if kind not in ("path","do","text"):
                continue
            inside=classify.in_cell(obj,ctx)
            if inside:
                owners[kind,obj.idx].append(name)
            if kind=="path" and inside:
                rect=obj.rect_td(page.page_h)
                if rect and (rect[0]<expanded.x0 or rect[1]<expanded.y0 or
                             rect[2]>expanded.x1 or rect[3]>expanded.y1):
                    cross.append(obj.idx)
            if kind!="text" or obj.first_origin is None:
                continue
            box=obj.bbox(page.fonts)
            if box is None:
                continue
            rect=fitz.Rect(box[0],page.page_h-box[3],box[2],page.page_h-box[1])
            if not inside and not expanded.intersects(rect):
                continue
            labels.append(dict(bt=obj.idx,text=obj.text,box=list(rect),selected=inside,
                               crosses=not expanded.contains(rect),rotated=any(abs(r.direction[1])>.001 for r in obj.runs)))
        sizing={}
        if "width_pt" in req:
            w=float(req["width_pt"])
            if not math.isfinite(w) or w<=0:
                raise ValueError("Invalid target width")
            scale=w/cell.width
            sizing=dict(target_w_pt=w,target_h_pt=cell.height*scale,
                        frame_in_cell_pt=[(frame[0]-cell[0])*scale,(frame[1]-cell[1])*scale,
                                          (frame[2]-cell[0])*scale,(frame[3]-cell[1])*scale])
        results.append(dict(id=name,labels=labels,crossing_paths=cross,**sizing))
    return dict(state="INVENTORY",tolerance_pt=tol,regions=results,
                shared=[dict(kind=k,idx=i,owners=v) for (k,i),v in owners.items() if len(v)>1])


def scan(path, regions):
    path=Path(path).resolve()
    start=time.perf_counter()
    pages=[]
    with fitz.open(path) as doc:
        for pg in doc:
            lines=list(runs(pg))
            samples=list(sample_rows(pg))
            sheet=dict(index=pg.number,box=list(pg.rect),line_count=len(lines),
                       images=len(pg.get_image_info()),lines=lines,sample_rows=samples,
                       rotated=[t["text"] for t in lines if abs(t["direction"][1])>.001],
                       tight_rows=[r for r in samples if r["min_gap_pt"]<1.5])
            ids=[x for x in regions if x.get("page",0)==pg.number]
            if ids:
                sheet["ownership"]=reflow_sources(path,pg.number,ids)
            pages.append(sheet)
        if any(type(r.get("page",0))!=int or not 0<=r.get("page",0)<len(doc) for r in regions):
            raise ValueError(f"Invalid page selection for {path.name}")
    return dict(source=str(path),sha256=digest(path),pages=pages,seconds=time.perf_counter()-start)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf",nargs="*")
    parser.add_argument("--cells",type=Path,help="JSON list with id, source_pdf and source_cell_td per region")
    parser.add_argument("-o","--output",required=True,type=Path)
    args=parser.parse_args(argv)
    start=time.perf_counter()
    sources={Path(p).resolve():[] for p in args.pdf}
    ids=set()
    if args.cells:
        for row in json.loads(args.cells.read_text("utf-8-sig")):
            if not row.get("id") or row["id"] in ids:
                raise ValueError("Give each region a unique id")
            ids.add(row["id"])
            p=(args.cells.resolve().parent/row["source_pdf"]).resolve()
            sources.setdefault(p,[]).append(row)
    if not sources or args.output.suffix.lower()!=".json" or args.output.exists():
        raise ValueError("Provide sources and a new JSON output path")
    result=[scan(src,regions) for src,regions in sources.items()]
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open("x",encoding="utf8") as stream:
        json.dump(result,stream,ensure_ascii=False,indent=2)
    for report in result:
        for pg in report["pages"]:
            own=pg.get("ownership",{})
            print(Path(report["source"]).name,pg["index"],"lines",pg["line_count"],
                  "tight",len(pg["tight_rows"]),"rotation",len(pg["rotated"]),
                  own.get("state",""),"shared",len(own.get("shared",[])))
    print("Inventory only. Elapsed seconds",round(time.perf_counter()-start,3))

if __name__=="__main__":
    main()

