# /// script
# requires-python = ">=3.11"
# dependencies = ["pikepdf>=10.0", "PyMuPDF>=1.24", "fonttools>=4.50", "pyyaml>=6.0", "numpy>=1.26", "pillow>=10.0", "pycairo>=1.25"]
# ///
"""Reusable figure recipes. Drafts are PNGs only. Every changed release gets a full compose gate."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time

A4 = [210*72/25.4, 297*72/25.4]
ROOT = Path(__file__).resolve().parent
def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))

def digest(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()

def key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()

def store(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".writing.")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)

def report(path, obj):
    store(path, json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False).encode())

def output_base(spec):
    return Path(spec).name.removesuffix(".json").removesuffix(".spec").removesuffix(".layout")

def localize(spec):
    cfg = read(spec)
    cfg.setdefault("page_size_pt", A4)
    cfg.setdefault("margin_pt", 15*72/25.4)
    cfg.setdefault("layout_mode", "main")
    if not cfg.get("panels"):
        raise ValueError("Empty recipe")
    for name in ("required_words","required_text"):
        values=cfg.get(name,[])
        if not isinstance(values,list) or not all(isinstance(v,str) and v.strip() for v in values):
            raise ValueError(f"{name} requires a list of nonempty strings")
    for i, rec in enumerate(cfg["panels"]):
        if isinstance(rec, str):
            rec = cfg["panels"][i] = {"pdf": rec}
        path = (Path(spec).resolve().parent / rec["pdf"]).resolve(strict=True)
        rec["pdf"] = str(path)
        rec.setdefault("panel_id", str(i+1))
        if rec.get("clip_td") is not None:
            raise ValueError("Use the audited legacy crop route for clip_td")
    for field in ("preserve_text","label_rows"):
        if not isinstance(cfg.get(field,[]),list):
            raise ValueError(f"{field} must be a list")
    for rule in cfg.get("preserve_text",[]):
        rule["source_pdf"]=str((Path(spec).resolve().parent/rule["source_pdf"]).resolve(strict=True))
    if len({str(p["panel_id"]) for p in cfg["panels"]}) != len(cfg["panels"]):
        raise ValueError("Duplicate panel_id")
    if any(p.get("crop_td") is not None or p.get("trimmed") for p in cfg["panels"]) or cfg.get("trim_outer_whitespace"):
        raise ValueError("Use the audited compose route for trimmed inputs")
    if cfg.get("reflow_aware"):
        raise ValueError("Pass the realised compose spec after reflow-layout")
    return cfg

def explicit(cfg):
    fields = ("x_pt","y_pt","w_pt","h_pt")
    states = [sum(rec.get(k) is not None for k in fields) for rec in cfg["panels"]]
    if all(i == 0 for i in states):
        return False
    if not all(i == 4 for i in states):
        raise ValueError("Provide x_pt, y_pt, w_pt and h_pt on all panels, or omit all for planning")
    return True

def check_frames(data):
    pw, ph = data["page_size_pt"]
    if not all(math.isfinite(x) and 0 < x <= 14400 for x in (pw,ph)):
        raise ValueError("Invalid canvas")
    prev = []
    for rec in data["panels"]:
        n = rec.get("panel_id")
        a,b,w,h = (float(rec[k]) for k in ("x_pt","y_pt","w_pt","h_pt"))
        if not all(map(math.isfinite,(a,b,w,h))) or min(w,h)<=0 or min(a,b,pw-a-w,ph-b-h)<-.01:
            raise ValueError(f"Outside page or invalid size in panel {n}")
        for i,x,y,r,s in prev:
            if min(a+w,r)-max(a,x)>.05 and min(b+h,s)-max(b,y)>.05:
                raise ValueError(f"Overlapping panel cells {i} and {n}")
        prev.append((n,a,b,a+w,b+h))

def realise(data, scratch):
    fixed = explicit(data)
    if fixed:
        layout = data
    else:
        import fig_preflight as fp
        raw = scratch/"recipe.json"
        report(raw, data)
        layout = fp.run_plan_layout(fp.load_profile(None), spec_path=str(raw),
                    trim_outer_whitespace=data.get("trim_outer_whitespace",False),
                    col_gap_mm=data.get("col_gap_mm"), row_gap_mm=data.get("row_gap_mm"))
        if layout.get("status") != "FEASIBLE":
            raise ValueError(layout.get("bottlenecks") or layout.get("error"))
        # Keep space for an external page heading before the first row.
        top = max([0.] + [float(lb["y_pt"])+10 for lb in data.get("labels",[])
                           if float(lb["y_pt"]) <= data["margin_pt"]+5])
        shift = max(0.,top - min(p["y_pt"] for p in layout["panels"]))
        if shift:
            for panel in layout["panels"]:
                panel["y_pt"] += shift
                for k in ("rect_td",):
                    if k in panel:
                        panel[k][1]+=shift
                        panel[k][3]+=shift
            for row in layout["rows"]:
                row["rect_td"][1]+=shift
                row["rect_td"][3]+=shift
        for name in ("shared_x","required_text","required_words","review","annotations","label_rows","preserve_text"):
            if name in data:
                layout[name] = data[name]
    if any(p.get("crop_td") is not None or p.get("trimmed") for p in layout["panels"]) or layout.get("trim_outer_whitespace"):
        raise ValueError("This 1:1 recipe uses final panel pages. Use the original compose CLI for trimmed panels.")
    check_frames(layout)
    return layout

def review_notes(cfg):
    rv = cfg.get("review", {})
    return [name for name in ("audience","message","medium","caption","comparison","colour")
            if not rv.get(name)]

def discover(path):
    """Readable compact source inventory. No conversion of graphics to synthetic data."""
    import pymupdf as fitz
    pages = []
    with fitz.open(path) as doc:
        for page in doc:
            text = [s for b in page.get_text("dict",flags=fitz.TEXTFLAGS_TEXT)["blocks"]
                    for ln in b.get("lines",[]) for s in ln["spans"] if s["text"].strip()]
            drawings = page.get_cdrawings()
            lines = sorted({tuple(round(n,2) for n in coords)
                            for d in drawings for item in d["items"] if item[0]=="l"
                            for coords in [item[1]+item[2]]
                            if abs(coords[1]-coords[3])<.05 and abs(coords[0]-coords[2])>=24})
            pages.append({"size_pt": list(page.rect), "vectors":len(drawings),
                          "images":len(page.get_image_info()),"text_runs":len(text),
                          "sizes":sorted({round(s["size"],2) for s in text}),
                          "headings":[[s["text"],*[round(n,2) for n in s["origin"]]]
                                      for s in text if (s["flags"]&16) and s["size"]>=7][:60],
                          "horizontal_candidates_pt":lines[:100]})
    return {"pdf":str(Path(path).resolve()),"sha256":digest(path),"pages":pages}

class Preview:
    """In-memory, bounded, per-panel RGB cache. The release pipeline never reads it."""
    def __init__(self, dpi=120, limit=64000000):
        from collections import OrderedDict
        if not 36 <= dpi <= 300:
            raise ValueError("Use a draft resolution from 36 to 300 dpi")
        self.scale = dpi/72
        self.images = OrderedDict()
        self.limit = limit
        self.used = 0

    def draw(self, data):
        from PIL import Image
        import pymupdf as fitz
        import cairo
        check_frames(data)
        m = self.scale
        size = tuple(round(m*t) for t in data["page_size_pt"])
        if size[0]*size[1] > 50000000:
            raise ValueError("Reduce preview DPI for this sheet")
        sheet = Image.new("RGB", size, "white")
        labels = list(data.get("labels",[])) + list(data.get("annotations",[]))
        misses = []
        for rec in data["panels"]:
            source = Path(rec["pdf"]).read_bytes()
            x,y,w,h = (rec[k] for k in ("x_pt","y_pt","w_pt","h_pt"))
            ident = (hashlib.sha256(source).digest(), w, h)
            if ident not in self.images:
                with fitz.open(stream=source, filetype="pdf") as doc:
                    if len(doc)!=1:
                        raise ValueError("Extract a single panel page first")
                    page = doc[0]
                    sx,sy = w/page.rect.width,h/page.rect.height
                    if abs(sx-sy)>0.02*max(sx,sy):
                        raise ValueError(f"Aspect mismatch in {rec['pdf']}. Reflow the source.")
                    s = m*min(sx,sy)
                    pix = page.get_pixmap(matrix=fitz.Matrix(s,s),alpha=False,annots=False)
                    img = Image.frombytes("RGB", (pix.width,pix.height),pix.samples)
                    misses.append(rec.get("panel_id"))
                add = 3*img.width*img.height
                while self.images and self.used+add>self.limit:
                    _, old = self.images.popitem(last=False)
                    self.used -= 3*old.width*old.height
                if add<=self.limit:
                    self.images[ident] = img
                    self.used += add
            else:
                img = self.images[ident]
                self.images.move_to_end(ident)
            sheet.paste(img,(round(m*(x+w/2)-img.width/2), round(m*(y+h/2)-img.height/2)))
            if rec.get("label"):
                labels.append(dict(text=rec["label"], x_pt=rec.get("label_x_pt",x+2),
                                 y_pt=rec.get("label_y_pt",y+10),size_pt=rec.get("label_size_pt",12),
                                 bold=rec.get("label_bold",True)))
        if labels:
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32,*size)
            c = cairo.Context(surface)
            c.scale(m,m)
            for lab in labels:
                c.select_font_face(lab.get("family","Arial"), cairo.FONT_SLANT_ITALIC if lab.get("italic") else 0,
                                   cairo.FONT_WEIGHT_BOLD if lab.get("bold",True) else 0)
                c.set_font_size(lab.get("size_pt",12))
                c.set_source_rgb(*lab.get("color_rgb",[0,0,0]))
                c.move_to(lab["x_pt"],lab["y_pt"])
                c.show_text(str(lab["text"]))
            surface.flush()
            if sys.byteorder == "little":
                overlay = Image.frombuffer("RGBa",size,surface.get_data(),"raw","BGRa",0,1).convert("RGBA")
            else:
                buf = io.BytesIO()
                surface.write_to_png(buf)
                overlay = Image.open(io.BytesIO(buf.getvalue())).convert("RGBA")
            sheet.paste(overlay,mask=overlay.getchannel("A"))
        return sheet, misses

def proof_content(path,cfg,*,panel_pages=False):
    if not cfg.get("preserve_text") and not cfg.get("label_rows"):
        return []
    import pymupdf as fitz
    from first_pass import check_content
    if not panel_pages:
        with fitz.open(path) as doc:
            return check_content(doc[0],cfg)
    # Do not spend a full composition pass on a missing source line or cramped ticks.
    # This fast branch is only for checks on panel-native text, without an external overlay.
    lookup={str(item["panel_id"]):item for item in cfg["panels"]}
    findings=[]
    problems=[]
    for name in sorted({str(rule["panel_id"]) for field in ("preserve_text","label_rows")
                        for rule in cfg.get(field,[]) if rule.get("native",False)}):
        panel=lookup[name]
        with fitz.open(panel["pdf"]) as doc:
            pg=doc[0]
            local={"panels":[dict(panel_id=name,x_pt=0,y_pt=0,w_pt=pg.rect.width,h_pt=pg.rect.height)]}
            scale=min(panel["w_pt"]/pg.rect.width,panel["h_pt"]/pg.rect.height)
            for key in ("label_rows","preserve_text"):
                local[key]=[dict(r) for r in cfg.get(key,[]) if str(r["panel_id"])==name and r.get("native",False)]
            for row in local["label_rows"]:
                row["min_gap_pt"]=float(row.get("min_gap_pt",1.5))/scale
            try:
                findings.extend(check_content(pg,local))
            except ValueError as exc:
                problems.append(str(exc))
    if problems:
        raise ValueError(" | ".join(problems))
    return findings


def validate_plate(path, cfg):
    """Optional ground-truth contract. Only compare supplied anchors, never infer biological identity."""
    import pymupdf as fitz
    with fitz.open(path) as doc:
        p = doc[0]
        raw = p.get_text("text")
        for text in cfg.get("required_text",[]):
            if not text or str(text) not in raw:
                raise ValueError(f"Missing required text {text!r}")
        if cfg.get("required_words"):
            words={w[4] for w in p.get_text("words")}
            for word in cfg["required_words"]:
                if str(word) not in words:
                    raise ValueError(f"Missing required word {word!r}")
        frames = {str(t["panel_id"]):t for t in cfg["panels"]}
        matches = []
        if cfg.get("shared_x"):
            lines = [item[1]+item[2] for d in p.get_cdrawings() if d.get("type") in ("s","fs")
                     for item in d["items"] if item[0]=="l" and abs(item[1][1]-item[2][1])<.02]
            for group in cfg["shared_x"]:
                if len(group.get("ids",[]))<2 or len(set(group["ids"]))<2:
                    raise ValueError("shared_x needs distinct panel IDs")
                ticks = group.get("ticks",[])
                if len(ticks)<2 or len(set(ticks))!=len(ticks):
                    raise ValueError("Give at least two distinct tick strings per shared axis")
                for name in group["ids"]:
                    r=frames[str(name)]
                    x,y,w,h = (r[k] for k in ("x_pt","y_pt","w_pt","h_pt"))
                    cell=fitz.Rect(x,y,x+w,y+h)
                    base=[(min(a,b),max(a,b),v) for a,v,b,_ in lines
                          if (a,v) in cell and (b,v) in cell and abs(a-b)>w*.35]
                    if not base:
                        raise ValueError(f"Cannot locate horizontal axis in {name}")
                    left,right,level=max(base,key=lambda e:(round(e[1]-e[0],1),e[2]))
                    positions=[]
                    words=p.get_text("words",clip=cell)
                    for label in ticks:
                        found=[(a+b)/2 for a,t,b,u,v,*_ in words if v==str(label) and level-1<=t<=level+20]
                        if len(found)!=1:
                            raise ValueError(f"Expected exactly one {label} below baseline in {name}")
                        positions.append(found[0])
                    if not all(a<b for a,b in zip(positions,positions[1:])):
                        raise ValueError(f"Tick order differs in {name}")
                    coords=[left,right,*positions]
                    if name==group["ids"][0]:
                        anchor=coords
                    diff=max(abs(a-b) for a,b in zip(anchor,coords))
                    if diff>.10:
                        raise ValueError(f"Misaligned x axes in {name}, deviation {diff:.3f} pt")
                    matches.append(dict(panel=name,measured_pt=coords,max_delta_pt=diff))
        return matches


def signature(spec, data):
    # This is an incremental local-build receipt, never an authority for arbitrary PDFs.
    # Hash contents (including reflow audits). Do not infer freshness from wall-clock times.
    src = {str(spec):digest(spec)}
    # Track interpreter environment without importing optional native dependencies on a cache hit.
    for entry in sys.path:
        if entry and Path(entry).is_dir():
            for module in ("pymupdf", "pikepdf", "cairo", "fontTools", "numpy", "PIL", "yaml"):
                init = Path(entry, module, "__init__.py")
                if init.is_file():
                    src[str(init)] = digest(init)
    for rule in data.get("preserve_text",[]):
        src[rule["source_pdf"]]=digest(rule["source_pdf"])
    for rec in data["panels"]:
        file = Path(rec["pdf"])
        src[str(file)] = digest(file)
        for audit in file.parent.glob("*.reflow.json"):
            src[str(audit)] = digest(audit)
    for path in [*ROOT.rglob("*.py"), ROOT.parent/"references"/"style_profile.yaml"]:
        src[str(path)] = digest(path)
    return key([sys.executable, sys.version, src, data])

def targets(path, out_dir):
    out = Path(out_dir).resolve()
    stem = output_base(path)
    if not stem or stem in (".",".."):
        raise ValueError("Choose a named recipe")
    return [out/(stem+s) for s in (".pdf",".layout.json",".result.json",".draft.png")]

def precheck(paths, out_dir):
    all_paths = [Path(x).resolve() for x in paths]
    for p in paths:
        cfg=localize(p)
        all_paths.extend(Path(k["pdf"]) for k in cfg["panels"])
        all_paths.extend(Path(k["source_pdf"]) for k in cfg.get("preserve_text",[]))
    check_outputs(all_paths, [o for p in paths for o in targets(p, out_dir)])

def check_outputs(sources, outputs):
    known = set()
    inodes = set()
    for index,p in enumerate(list(sources)+list(outputs)):
        path = Path(p).resolve()
        stat = path.stat() if path.exists() else None
        inode = (stat.st_dev, stat.st_ino) if stat and stat.st_ino else None
        if index >= len(sources) and (path in known or (inode and inode in inodes)):
            raise ValueError(f"Conflicting output {p}")
        known.add(path)
        if inode:
            inodes.add(inode)



def matches_release(token, pdf, layout, record):
    checks=record.get("checklist") if isinstance(record,dict) else None
    return (isinstance(checks,list) and len(checks)==9
            and all(isinstance(item,dict) and item.get("id")==i and item.get("status")=="PASS"
                    for i,item in enumerate(checks,1))
            and record.get("state")=="COMMITTED" and record.get("signature")==token
            and record.get("warnings")==[] and record.get("errors")==[]
            and record.get("outputs")==[digest(pdf),digest(layout)])

def timer(ns):
    from datetime import datetime, timezone
    now=datetime.now(timezone.utc)
    if ns.cmd=="start":
        if ns.output.suffix.lower()!=".json":
            raise ValueError("Choose a fresh JSON file for the trial")
        start=datetime.fromisoformat(ns.received_at) if ns.received_at else now
        if start.utcoffset() is None or start>now:
            raise ValueError("Use the actual receipt timestamp with UTC offset")
        data=dict(kind="sfp.delivery.v1",basis="receipt" if ns.received_at else "first_timer_call",
                  start=start.isoformat(),timer_invoked=now.isoformat())
        ns.output.parent.mkdir(parents=True,exist_ok=True)
        with ns.output.open("x",encoding="utf8") as handle:
            json.dump(data,handle,indent=2)
        return data
    precheck(ns.recipes,ns.out_dir)
    trial=read(ns.trial)
    if trial.get("kind")!="sfp.delivery.v1" or trial.get("end"):
        raise ValueError("Expected an open delivery trial")
    start=datetime.fromisoformat(trial["start"])
    checked=[]
    for name in ns.recipes:
        path=Path(name).resolve()
        pdf,layout,receipt,_=targets(path,ns.out_dir)
        data=localize(path)
        info=read(receipt)
        if not matches_release(signature(path,data),pdf,layout,info):
            raise ValueError(f"Revalidate changed outputs or resolve warnings for {path}")
        checked.append(dict(file=str(pdf),sha256=digest(pdf),review_missing=review_notes(data)))
    end=datetime.now(timezone.utc)
    if start>end:
        raise ValueError("Check clock settings")
    trial.update(end=end.isoformat(),elapsed_to_review_s=(end-start).total_seconds(),
                 reviewed_by_caller=True,outputs=checked)
    # Preserve the original timer. The completion record must never replace a source or result.
    dest=ns.trial.with_suffix(".finished.json")
    with dest.open("x",encoding="utf8") as stream:
        json.dump(trial,stream,indent=2,ensure_ascii=False)
    return trial

def build(args):
    spec, directory, draft, dpi, reuse = args
    start = time.perf_counter()
    spec = Path(spec).resolve()
    dst,layout,receipt,png = targets(spec,directory)
    try:
        data = localize(spec)
        previous = None
        if not draft:
            token = signature(spec,data)
            if reuse and all(q.is_file() for q in (dst,layout,receipt)):
                try:
                    previous = read(receipt)
                except (ValueError,OSError):
                    pass
                if matches_release(token,dst,layout,previous):
                    return dict(state="UNCHANGED", path=str(dst),new_checks=False,
                                seconds=time.perf_counter()-start)
        dst.parent.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=dst.parent,prefix=".plate-job-") as work:
            scratch = Path(work)
            actual = realise(data,scratch)
            todo = review_notes(actual)
            proof_content(None,actual,panel_pages=True)
            if draft:
                image, changed = Preview(dpi).draw(actual)
                buf = io.BytesIO()
                image.save(buf,format="PNG",compress_level=1)
                store(png, buf.getvalue())
                return dict(state="DRAFT", path=str(png), review_missing=todo,
                            seconds=time.perf_counter()-start)
            import fig_preflight as fp
            cfg = fp.load_profile(None)
            job = scratch/"job.json"
            report(job,actual)
            if signature(spec,localize(spec)) != token:
                raise ValueError("Recipe or inputs changed before composition")
            checked = {}
            def contracts(path):
                checked["shared_x"] = validate_plate(path,actual)
                checked["content"] = proof_content(path,actual)
                if signature(spec,localize(spec)) != token:
                    raise ValueError("Inputs changed during build. Retry from the new version.")
            before = time.perf_counter()
            result = fp.run_compose(str(dst),cfg,spec_path=str(job),strict_fixed_style=True,
                                    trim_outer_whitespace=False,validate_staged=contracts)
            if not result["committed"]:
                return dict(state="BLOCKED",spec=str(spec),errors=result["errors"],
                            warnings=result["warnings"], seconds=time.perf_counter()-start)
            record=dict(state="COMMITTED", signature=token, outputs=[digest(dst),digest(layout)],
                        errors=result["errors"],warnings=result["warnings"],
                        checklist=result["checklist"], review_missing=todo,
                        checks=checked, compose_seconds=time.perf_counter()-before,
                        seconds=time.perf_counter()-start)
            try:
                report(receipt,record)
            except OSError as e:
                record["warnings"].append("Receipt save failed. No reuse: "+str(e))
            return dict(state="COMMITTED",path=str(dst), seconds=record["seconds"],
                        warnings=record["warnings"],review_missing=todo)
    except Exception as exc:
        return dict(state="BLOCKED",spec=str(spec),errors=[str(exc)],seconds=time.perf_counter()-start)

def main(argv=None):
    cli=argparse.ArgumentParser(description=__doc__)
    sub=cli.add_subparsers(dest="cmd",required=True)
    q=sub.add_parser("start",help="Start a delivery timing trial")
    q.add_argument("-o","--output",type=Path,required=True)
    q.add_argument("--received-at",help="Actual ISO 8601 task timestamp including timezone")
    q=sub.add_parser("finish",help="Record time through caller review of strict workflow outputs")
    q.add_argument("trial",type=Path)
    q.add_argument("recipes",nargs="+")
    q.add_argument("--out-dir",required=True)
    q.add_argument("--reviewed",action="store_true",required=True,
                   help="Caller has checked the proof visually and against the source")
    for cmd in ("init","probe"):
        q=sub.add_parser(cmd)
        q.add_argument("pdf",nargs="+")
        q.add_argument("-o","--output",required=True,type=Path)
        if cmd=="init":
            q.add_argument("--heading",help="Optional printed page heading for a new recipe")
            q.add_argument("--mode",choices=["main","supp"],default="main")
            q.add_argument("--gap-mm",type=float,default=3.5)
    for cmd in ("draft","publish"):
        q=sub.add_parser(cmd)
        q.add_argument("recipes",nargs="+")
        q.add_argument("--out-dir",required=True)
        q.add_argument("--jobs",type=int,choices=range(1,5),default=1)
        if cmd=="draft":
            q.add_argument("--dpi",type=int,default=120)
        else:
            q.add_argument("--reuse",action="store_true",help="Local unchanged artifact reuse. No fresh verification on a hit.")
    ns=cli.parse_args(argv)
    try:
        if ns.cmd in ("start","finish"):
            print(json.dumps(timer(ns),ensure_ascii=False,indent=2))
            return 0
        if ns.cmd in ("init","probe"):
            if ns.output.suffix.lower()!=".json" or ns.output.exists():
                raise ValueError("Specify a new .json path")
            sources=[str(Path(x).resolve(strict=True)) for x in ns.pdf]
            if ns.cmd=="probe":
                payload=[discover(x) for x in sources]
            else:
                if not math.isfinite(ns.gap_mm) or ns.gap_mm<0:
                    raise ValueError("Use a finite, nonnegative panel gap")
                payload=dict(layout_mode=ns.mode,page_size_pt=A4,margin_pt=15*72/25.4,
                             col_gap_mm=ns.gap_mm,row_gap_mm=ns.gap_mm,
                             panels=[dict(pdf=path,panel_id=str(i+1)) for i,path in enumerate(sources)],
                             review=dict(audience="",message="",medium="print",caption="",comparison="",colour=""))
                if ns.heading:
                    payload["labels"]=[dict(text=ns.heading,x_pt=payload["margin_pt"],y_pt=40,size_pt=12,bold=True)]
            report(ns.output,payload)
            print(ns.output)
            return 0
        precheck(ns.recipes,ns.out_dir)
        tasks=[(x,ns.out_dir,ns.cmd=="draft",getattr(ns,"dpi",120),getattr(ns,"reuse",False)) for x in ns.recipes]
        if ns.jobs==1 or len(tasks)==1:
            results=list(map(build,tasks))
        else:
            from concurrent.futures import ProcessPoolExecutor
            with ProcessPoolExecutor(min(len(tasks),ns.jobs)) as pool:
                results=list(pool.map(build,tasks))
        print(json.dumps(results,ensure_ascii=False,indent=2))
        return 1 if any(x["state"]=="BLOCKED" for x in results) else 0
    except Exception as exc:
        print(f"BLOCKED: {exc}",file=sys.stderr)
        return 2

if __name__=="__main__":
    sys.exit(main())

