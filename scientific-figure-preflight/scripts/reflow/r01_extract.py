# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""r01_extract.py - parse a source page content stream into an ordered primitive IR.

The IR is device-space and ordered.  Every op of the source stream becomes one
event so that the emitter can walk the stream once and rewrite each op in place
(PLAN 1.2: "Layer 1/2/3 selects the transform, never the emission order").

Fails closed on: inline image, unparsable stream, unbalanced q/Q, a Do of an
XObject that is neither /Form nor /Image, a path that is never painted.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

import pikepdf

IDENT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

PAINT_OPS = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"}
CTOR_OPS = {"m", "l", "c", "v", "y", "h", "re"}
GSTATE_OPS = {"w", "d", "gs", "j", "J", "M", "ri", "i", "g", "G", "rg", "RG",
              "k", "K", "cs", "CS", "sc", "SC", "scn", "SCN", "sh", "BDC", "BMC",
              "EMC", "MP", "DP", "BX", "EX", "Tc", "Tw", "Tz", "TL", "Ts", "Tr"}


class ExtractError(Exception):
    """Fail-closed extraction error."""


# --------------------------------------------------------------------- matrices
def concat(a, b):
    """Return M with apply(M, p) == apply(b, apply(a, p)).

    `a` is the inner (applied first) matrix, `b` the outer one.  PDF `cm`
    therefore becomes ``ctm = concat(new_cm, ctm)``.
    """
    a0, a1, a2, a3, a4, a5 = a
    b0, b1, b2, b3, b4, b5 = b
    return (b0 * a0 + b2 * a1, b1 * a0 + b3 * a1,
            b0 * a2 + b2 * a3, b1 * a2 + b3 * a3,
            b0 * a4 + b2 * a5 + b4, b1 * a4 + b3 * a5 + b5)


def apply(m, x, y):
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def translate(tx, ty):
    return (1.0, 0.0, 0.0, 1.0, float(tx), float(ty))


#: Tolerance on the two similarity predicates below.  A similarity is a
#: rotation + uniform scale + translation: equal column norms and orthogonal
#: columns.  Anything else (anisotropic scale, shear) cannot be folded into a
#: single device-space length, so it is refused rather than approximated.
SIMILARITY_TOL = 1e-9


def is_similarity(m) -> bool:
    """True when `m` is a rotation + uniform scale + translation (no shear).

    The predicate is deliberately evaluated on the matrix BEFORE any text
    scaling step: the text rendering matrix's x vector is proportional to
    ``tfs * th`` and its y vector to ``tfs``, so a horizontally scaled text
    (``th != 1``) is anisotropic in the TRM while its underlying matrix is a
    perfect similarity.  Testing the TRM would refuse legal PDF.
    """
    a, b, c, d = m[0], m[1], m[2], m[3]
    if abs(math.hypot(a, b) - math.hypot(c, d)) > SIMILARITY_TOL:
        return False
    return abs(a * c + b * d) <= SIMILARITY_TOL


# ------------------------------------------------------------------- font data
def _num(v):
    """Return float(v) if v is a PDF number, else None."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_w_array(w, default_w: float) -> dict[int, float]:
    """Parse a PDF /W array into {cid: width_in_1000ths}."""
    widths: dict[int, float] = {}
    if w is None:
        return widths
    i = 0
    n = len(w)
    while i < n:
        c = int(w[i])
        i += 1
        nxt = w[i]
        if _num(nxt) is None:          # array form: c [w1 w2 ...]
            for k, wv in enumerate(nxt):
                widths[c + k] = float(wv)
            i += 1
        else:
            c_last = int(nxt)
            i += 1
            wv = float(w[i])
            i += 1
            for cid in range(c, c_last + 1):
                widths[cid] = wv
    return widths


_BFCHAR = re.compile(rb"beginbfchar(.*?)endbfchar", re.S)
_BFRANGE = re.compile(rb"beginbfrange(.*?)endbfrange", re.S)
_TOKEN = re.compile(rb"<([0-9A-Fa-f\s]*)>|\[|\]|(\S+)")


def _hex_to_unicode(h: bytes) -> str:
    h = re.sub(rb"\s", b"", h)
    if len(h) % 2:
        h = h + b"0"
    raw = bytes.fromhex(h.decode("ascii"))
    if len(raw) % 2 == 0:
        try:
            return raw.decode("utf-16-be")
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def _tokenize(body: bytes):
    """Yield ('hex', bytes) / ('[', ) / (']', ) / ('word', bytes)."""
    for m in _TOKEN.finditer(body):
        if m.group(1) is not None:
            yield ("hex", m.group(1))
        elif m.group(0) == b"[":
            yield ("[", b"")
        elif m.group(0) == b"]":
            yield ("]", b"")
        else:
            yield ("word", m.group(2))


def parse_tounicode(stream_bytes: bytes) -> dict[int, str]:
    """Parse a /ToUnicode CMap into {cid: unicode_string}.

    Handles both ``<src> <dst>`` (bfchar) and the two bfrange forms
    ``<lo> <hi> <dst>`` and ``<lo> <hi> [<d1> <d2> ...]``.
    """
    out: dict[int, str] = {}
    for body in _BFCHAR.findall(stream_bytes):
        toks = [t for t in _tokenize(body) if t[0] == "hex"]
        for i in range(0, len(toks) - 1, 2):
            out[int(re.sub(rb"\s", b"", toks[i][1]), 16)] = _hex_to_unicode(toks[i + 1][1])
    for body in _BFRANGE.findall(stream_bytes):
        toks = list(_tokenize(body))
        i = 0
        while i + 2 < len(toks):
            if toks[i][0] != "hex" or toks[i + 1][0] != "hex":
                i += 1
                continue
            lo = int(re.sub(rb"\s", b"", toks[i][1]), 16)
            hi = int(re.sub(rb"\s", b"", toks[i + 1][1]), 16)
            i += 2
            if i >= len(toks):
                break
            if toks[i][0] == "hex":
                base = _hex_to_unicode(toks[i][1])
                if len(base) == 1:
                    for k in range(hi - lo + 1):
                        out[lo + k] = chr(ord(base) + k)
                else:
                    out[lo] = base
                i += 1
            elif toks[i][0] == "[":
                i += 1
                k = 0
                while i < len(toks) and toks[i][0] != "]":
                    if toks[i][0] == "hex":
                        out[lo + k] = _hex_to_unicode(toks[i][1])
                        k += 1
                    i += 1
                i += 1
            else:
                i += 1
    return out


@dataclass
class SourceFont:
    res: str
    basefont: str
    subtype: str
    encoding: str
    tounicode: dict[int, str]
    widths: dict[int, float]
    default_width: float
    ascent: float
    descent: float
    capheight: float
    is_two_byte: bool


def _read_source_fonts(fonts_res) -> dict[str, SourceFont]:
    out: dict[str, SourceFont] = {}
    for name, fobj in fonts_res.items():
        subtype = str(fobj.get("/Subtype", ""))
        enc = str(fobj.get("/Encoding", ""))
        two_byte = subtype == "/Type0"
        tounicode: dict[int, str] = {}
        if "/ToUnicode" in fobj:
            tounicode = parse_tounicode(bytes(fobj["/ToUnicode"].read_bytes()))
        widths: dict[int, float] = {}
        dw = 1000.0
        ascent = descent = capheight = 0.0
        desc_font = None
        if subtype == "/Type0":
            df = fobj.get("/DescendantFonts")
            if df is not None and len(df):
                desc_font = df[0]
        else:
            desc_font = fobj
        if desc_font is not None:
            if "/DW" in desc_font:
                dw = float(desc_font["/DW"])
            if "/W" in desc_font:
                widths = parse_w_array(desc_font["/W"], dw)
            fd = desc_font.get("/FontDescriptor")
            if fd is not None:
                ascent = float(fd.get("/Ascent", 0) or 0)
                descent = float(fd.get("/Descent", 0) or 0)
                capheight = float(fd.get("/CapHeight", 0) or 0)
        out[str(name)] = SourceFont(
            res=str(name), basefont=str(fobj.get("/BaseFont", "")),
            subtype=subtype, encoding=enc, tounicode=tounicode,
            widths=widths, default_width=dw,
            ascent=ascent, descent=descent, capheight=capheight,
            is_two_byte=two_byte,
        )
    return out


def decode_codes(font: SourceFont, raw: bytes) -> str:
    """Decode a show-op string into Unicode using the source /ToUnicode."""
    chars: list[str] = []
    if font.is_two_byte:
        for i in range(0, len(raw) - 1, 2):
            cid = (raw[i] << 8) | raw[i + 1]
            chars.append(font.tounicode.get(cid, "\ufffd"))
    else:
        for b in raw:
            chars.append(font.tounicode.get(b, chr(b)))
    return "".join(chars)


def code_cids(font: SourceFont, raw: bytes) -> list[int]:
    if font.is_two_byte:
        return [(raw[i] << 8) | raw[i + 1] for i in range(0, len(raw) - 1, 2)]
    return list(raw)


# ------------------------------------------------------------------------- IR
@dataclass(frozen=True)
class GState:
    ctm: tuple = IDENT
    lw: float | None = None
    fill: tuple | None = None
    stroke: tuple | None = None
    dash: tuple | None = None
    gs: str | None = None
    clip: tuple | None = None
    join: int | None = None
    cap: int | None = None
    miter: float | None = None


@dataclass
class PathPrim:
    idx: int
    ctor_ops: tuple                      # ((op, ((x,y),...)), ...) device PDF coords
    pts: tuple                           # flat device PDF coords
    rect: tuple                          # device PDF bbox (x0,y0,x1,y1)
    paint: str
    gstate: GState
    clip_op: str | None = None
    role: str = "UNCLASSIFIED"
    subrole: str | None = None          # e.g. "major" / "minor" for ticks
    second_rule: str | None = None      # first non-winning rule that also matched

    @property
    def n_pts(self) -> int:
        return len(self.pts)

    def rect_td(self, page_h: float):
        x0, y0, x1, y1 = self.rect
        return (x0, page_h - y1, x1, page_h - y0)

    def pts_td(self, page_h: float):
        return [(x, page_h - y) for (x, y) in self.pts]


@dataclass
class MarkerPrim:
    idx: int
    name: str
    form_bbox: tuple | None
    form_matrix: tuple | None
    form_ops: tuple                      # ((op, ((x,y),...)), ...) FORM space
    anchor: tuple                        # device PDF coords
    gstate: GState
    role: str = "UNCLASSIFIED"
    #: T05: the Form XObject's OWN /Resources, reduced to plain Python so it
    #: survives `pdf.close()`.  ``None`` when the Form carries no /Resources.
    #: Shape: ``{"/ExtGState": {name: {key: str(value)}},
    #:          "/Font": {name: {"/BaseFont": ..., "/Subtype": ..., "/Encoding": ...}}}``
    #: with only the subdictionaries that are actually present.
    form_resources: dict | None = None


@dataclass
class TextRun:
    text: str
    font_res: str
    font_base: str
    size: float
    origin: tuple                        # device PDF coords
    direction: tuple                     # unit vector, device PDF coords
    advance: float                       # device-space advance length
    cids: tuple
    rise: float = 0.0


@dataclass
class TextBlock:
    idx: int
    runs: list = field(default_factory=list)
    gstate: GState = field(default_factory=GState)
    fonts_used: list = field(default_factory=list)
    role: str = "UNCLASSIFIED"
    anchor: tuple | None = None
    align: str = "origin"
    pad_pt: float = 0.0
    side: str | None = None

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.runs)

    @property
    def first_origin(self) -> tuple | None:
        return self.runs[0].origin if self.runs else None

    def bbox(self, fonts: dict[str, SourceFont]):
        """Device PDF bbox from run origins, advances and font ascent/descent."""
        xs, ys = [], []
        for r in self.runs:
            f = fonts.get(r.font_res)
            asc = (f.ascent / 1000.0 if f and f.ascent else 0.75) * r.size
            desc = (abs(f.descent) / 1000.0 if f and f.descent else 0.25) * r.size
            ox, oy = r.origin
            dx, dy = r.direction
            ex, ey = ox + dx * r.advance, oy + dy * r.advance
            # perpendicular (up) vector for the ascent/descent extent
            px, py = -dy, dx
            for (bx, by) in ((ox, oy), (ex, ey)):
                xs.append(bx + px * asc)
                xs.append(bx - px * desc)
                ys.append(by + py * asc)
                ys.append(by - py * desc)
        if not xs:
            return None
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass
class Page:
    src_path: str
    page_index: int
    mediabox: tuple
    page_w: float
    page_h: float
    events: list
    paths: list
    markers: list
    text_blocks: list
    fonts: dict
    extgstates: dict
    xobject_subtypes: dict
    n_ops: int
    inline_images: int
    #: PDF y value that maps to top-down y = 0.  Equals the MediaBox top unless
    #: the caller declares that the content is expressed in a larger page space
    #: (the reflow output writes delivered-page coordinates into a MediaBox that
    #: is a window onto the delivered page).
    y_flip: float = 0.0

    def td(self, p):
        return (p[0], self.y_flip - p[1])

    def pdf(self, p):
        return (p[0], self.y_flip - p[1])


# ------------------------------------------------------------------- extraction
def _form_operand(v):
    """Convert ONE Form-content-stream operand for the IR (T01).

    Numbers become ``float``; a ``Name`` becomes its ``str``; an ``Array`` (or
    ``Dictionary``) is kept as a PLAIN PYTHON list / dict with the same
    element-wise conversion.  The eager
    ``[float(v) for v in inst.operands]`` this replaces raised a bare
    ``TypeError`` for a Form carrying ``d`` (Array), ``ri`` (Name) or ``gs``
    (Name), which escaped ``reflow_panel.py``'s ``except ExtractError`` as
    exit 3.  Every other operand type is a conversion failure and is reported
    as ``ExtractError`` - never as a bare ``TypeError``.

    An Array is copied rather than handed over as the live pikepdf object:
    `extract_page` closes the Pdf before returning, and a pikepdf object that
    outlives its Pdf is a dangling qpdf handle (observed as an intermittent
    SIGSEGV in the consumer).  The IR must be plain data.
    """
    try:
        return float(v)
    except (TypeError, ValueError):
        pass
    if isinstance(v, pikepdf.Name):
        return str(v)
    if isinstance(v, pikepdf.Array):
        return [_form_operand(x) for x in v]
    if isinstance(v, pikepdf.Dictionary):
        return {str(k): _form_operand(x) for k, x in v.items()}
    raise ExtractError(
        f"Form XObject operand {v!r} of type {type(v).__name__} is neither a "
        f"number, a Name nor an Array; the engine cannot carry it into the IR - "
        f"refusing")


#: Font keys captured in `MarkerPrim.form_resources`.  Deliberately a small
#: scalar set: `/Widths` and `/W` are large arrays that would bloat the IR.
_FORM_FONT_KEYS = ("/Type", "/Subtype", "/BaseFont", "/Encoding")


def _ctor_num(a: list, i: int, op: str) -> float:
    """Operand `i` of a Form path-construction op, as a float.

    A construction op whose operand is not a number is malformed; it must not
    reach the IR as a Name/Array and must not raise a bare TypeError later.
    """
    if i >= len(a):
        raise ExtractError(f"Form XObject path op {op!r} has {len(a)} operand(s); "
                           f"at least {i + 1} are required")
    v = a[i]
    if not isinstance(v, float):
        raise ExtractError(f"Form XObject path op {op!r} operand {i} is {v!r} "
                           f"({type(v).__name__}), not a number - refusing")
    return v


class FormName(str):
    """Plain-Python stand-in for a `pikepdf.Name` carried in the IR.

    The IR outlives the open pikepdf document, so a live Name cannot be kept.
    A bare `str(value)` would lose the TYPE, and the emitter would then write a
    `/String` where the PDF spec requires a `/Name` (`/BM`, `/RI`, `/SMask`...).
    This `str` subclass still compares and serialises like the old string, but
    the emitter can tell it apart and rebuild a real Name.
    """

    __slots__ = ()


def _plain_resource_value(v, where: str):
    """One PDF object -> plain Python, WITHOUT losing its PDF type.

    bool -> bool, Name -> `FormName`, number -> int/float, Array -> list,
    Dictionary -> dict, String -> str.  `str(v)` for everything (the old
    behaviour) turned `true` into `"True"` and `[3 2]` into
    `"pikepdf.Array([ 3, 2 ])"`, both of which the emitter then wrote as PDF
    STRINGS - a silent spec violation for `/AIS`, `/D`, `/OP`, `/op`, `/OPM`
    and `/SMask`.

    A stream cannot be carried in plain Python and cannot be copied across
    documents from here, so it is refused rather than stringified.
    """
    if isinstance(v, bool):
        return v
    if isinstance(v, pikepdf.Stream):
        raise ExtractError(
            f"{where}: a stream-valued resource entry cannot be carried into the "
            f"IR (a soft-mask transparency group, for instance); refusing")
    if isinstance(v, pikepdf.Name):
        return FormName(str(v))
    if isinstance(v, pikepdf.String):
        return str(v)
    if isinstance(v, pikepdf.Array):
        return [_plain_resource_value(x, where) for x in v]
    if isinstance(v, pikepdf.Dictionary):
        return {str(k): _plain_resource_value(x, where) for k, x in v.items()}
    if isinstance(v, int):
        return int(v)
    if isinstance(v, float):
        return v
    try:
        # pikepdf returns `decimal.Decimal` for PDF reals.
        return float(v)
    except (TypeError, ValueError):
        return str(v)


def _form_resources(xo) -> dict | None:
    """T05: the Form XObject's own /Resources as plain Python, or None.

    Plain Python (not pikepdf objects) because `extract_page` returns the IR
    after `pdf.close()`, at which point a live pikepdf object is unusable.
    Value TYPES survive (see `_plain_resource_value`); only the objects are
    replaced.
    """
    try:
        res = xo.get("/Resources")
    except Exception as e:                       # pragma: no cover - defensive
        raise ExtractError(f"Form XObject /Resources is unreadable: {e}")
    if res is None:
        return None
    out: dict = {}
    gs = res.get("/ExtGState")
    if gs is not None:
        out["/ExtGState"] = {
            str(k): {str(kk): _plain_resource_value(vv, f"Form /ExtGState {k} {kk}")
                     for kk, vv in v.items()}
            for k, v in gs.items()}
    fonts = res.get("/Font")
    if fonts is not None:
        sub: dict = {}
        for k, v in fonts.items():
            entry = {kk: _plain_resource_value(v.get(kk), f"Form /Font {k} {kk}")
                     for kk in _FORM_FONT_KEYS if kk in v}
            sub[str(k)] = entry
        out["/Font"] = sub
    return out


def _form_path_ops(xo) -> tuple:
    ops = []
    for inst in pikepdf.parse_content_stream(xo):
        if isinstance(inst, pikepdf.ContentStreamInlineImage):
            raise ExtractError("inline image inside a Form XObject")
        op = str(inst.operator)
        try:
            a = [_form_operand(v) for v in inst.operands] if inst.operands else []
        except ExtractError:
            raise
        except Exception as e:
            raise ExtractError(
                f"Form XObject operand conversion failed on op {op!r}: {e}") from e
        if op in ("m", "l"):
            ops.append((op, ((_ctor_num(a, 0, op), _ctor_num(a, 1, op)),)))
        elif op == "c":
            ops.append((op, ((_ctor_num(a, 0, op), _ctor_num(a, 1, op)),
                             (_ctor_num(a, 2, op), _ctor_num(a, 3, op)),
                             (_ctor_num(a, 4, op), _ctor_num(a, 5, op)))))
        elif op in ("v", "y"):
            ops.append((op, ((_ctor_num(a, 0, op), _ctor_num(a, 1, op)),
                             (_ctor_num(a, 2, op), _ctor_num(a, 3, op)))))
        elif op == "re":
            x, y, w, h = (_ctor_num(a, i, op) for i in range(4))
            ops.append(("re", ((x, y), (x + w, y), (x + w, y + h), (x, y + h))))
        elif op == "h":
            ops.append(("h", ()))
        else:
            # non-constructor op (j, J, M, w, d, gs, ri, paint, ...): keep the
            # operands, converted per-op (float / str for Name / plain list for
            # Array).
            ops.append((op, tuple(a)))
    return tuple(ops)


def _ctor_points(op: str, a: list[float]):
    if op == "re":
        x, y, w, h = a
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    if op in ("m", "l"):
        return [(a[0], a[1])]
    if op == "c":
        return [(a[0], a[1]), (a[2], a[3]), (a[4], a[5])]
    if op == "v":
        return [(a[2], a[3])]
    if op == "y":
        return [(a[2], a[3])]
    return []


def extract_page(src_path: str, page_index: int, y_flip: float | None = None) -> Page:
    pdf = pikepdf.open(src_path)
    try:
        page = pdf.pages[page_index]
        mb = [float(v) for v in page.obj["/MediaBox"]]
        page_w, page_h = mb[2] - mb[0], mb[3] - mb[1]
        res = page.obj.get("/Resources", pikepdf.Dictionary())
        xobjs = res.get("/XObject", pikepdf.Dictionary())
        fonts_res = res.get("/Font", pikepdf.Dictionary())
        gss = res.get("/ExtGState", pikepdf.Dictionary())
        fonts = _read_source_fonts(fonts_res)

        xobject_subtypes = {str(k): str(v.get("/Subtype", "?")) for k, v in xobjs.items()}
        # Same plain-Python, type-preserving conversion the Form /Resources use,
        # so a page ExtGState and a form-local re-declaration of the same name
        # can be compared for equality without a string-vs-number mismatch.
        extgstates = {
            str(k): {str(kk): _plain_resource_value(vv, f"page /ExtGState {k} {kk}")
                     for kk, vv in v.items()}
            for k, v in gss.items()}
        form_ops_cache: dict[str, tuple] = {}
        form_res_cache: dict[str, dict | None] = {}

        events: list = []
        paths: list = []
        markers: list = []
        text_blocks: list = []

        # T02/T04: the graphics-state stack dict now also carries the text state
        # (`font`, `tfs`, `th`, `tz`, `tl`, `trise`) and the pending clip
        # operator (`clip_pending`).  `q` copies the whole dict and `Q` pops it,
        # so a `W` that is never followed by a paint op before a `Q` cannot leak
        # its clip onto the next path painted outside that `q`, and a block that
        # relies on text state persisting across `BT`/`ET` (legal PDF) no longer
        # raises "show op before any Tf in a BT block".
        stack: list[dict] = [{"ctm": IDENT, "lw": None, "fill": None, "stroke": None,
                              "dash": None, "gs": None, "clip": None, "join": None,
                              "cap": None, "miter": None,
                              "clip_pending": None,
                              "font": None, "tfs": 1.0, "th": 1.0, "tz": 1.0,
                              "tl": 0.0, "trise": 0.0}]
        depth = 0
        ctor_ops: list = []
        ctor_pts: list = []
        in_text = False
        cur_block: TextBlock | None = None
        n_ops = 0
        n_inline = 0

        # The text matrix and the text line matrix are NOT graphics state: they
        # are reset by `BT` and are never saved by `q`.
        tlm = IDENT
        tm = IDENT

        def gstate() -> GState:
            s = stack[-1]
            return GState(ctm=s["ctm"], lw=s["lw"], fill=s["fill"], stroke=s["stroke"],
                          dash=s["dash"], gs=s["gs"], clip=s["clip"], join=s["join"],
                          cap=s["cap"], miter=s["miter"])

        def paint_gstate(kind: str, idx: int, name: str | None = None) -> GState:
            """T06: `GState` as recorded on a painted primitive.

            `lw` and `dash` are graphics state transformed by the CTM IN EFFECT
            AT PAINT TIME, so the fold belongs here (inside `flush_path` / at
            `Do`) and not at the `w` / `d` operators: a `w ... cm ... S`
            sequence is scaled by the paint-time CTM, not by the CTM in force
            when `w` ran.

            A non-similarity CTM has no single scale factor, so it is refused
            rather than approximated.  A pure rotation gives scale exactly 1.0
            and leaves `lw` / `dash` bit-for-bit unchanged.
            """
            s = stack[-1]
            ctm = s["ctm"]
            if not is_similarity(ctm):
                raise ExtractError(
                    f"{kind} {idx}{' ' + name if name else ''} is painted under a "
                    f"non-similarity CTM {tuple(round(v, 9) for v in ctm)}; the "
                    f"device-space line width and dash pattern have no single scale "
                    f"factor - refusing")
            scale = math.hypot(ctm[0], ctm[1])
            lw = s["lw"]
            dash = s["dash"]
            if scale != 1.0:
                if lw is not None:
                    lw = float(lw) * scale
                if dash is not None:
                    dash = ([float(v) * scale for v in dash[0]],
                            float(dash[1]) * scale)
            return GState(ctm=ctm, lw=lw, fill=s["fill"], stroke=s["stroke"],
                          dash=dash, gs=s["gs"], clip=s["clip"], join=s["join"],
                          cap=s["cap"], miter=s["miter"])

        def text_state_frame() -> dict | None:
            """Topmost stack frame that has a font, or None (T02).

            The frame is used as a whole so that `tfs` always travels with the
            `font` it was set with.
            """
            for fr in reversed(stack):
                if fr["font"] is not None:
                    return fr
            return None

        def flush_path(paint: str):
            nonlocal ctor_ops, ctor_pts
            if not ctor_pts:
                raise ExtractError(f"paint op {paint!r} with no current path")
            xs = [p[0] for p in ctor_pts]
            ys = [p[1] for p in ctor_pts]
            s = stack[-1]
            pending = s["clip_pending"]
            prim = PathPrim(
                idx=len(paths), ctor_ops=tuple(ctor_ops), pts=tuple(ctor_pts),
                rect=(min(xs), min(ys), max(xs), max(ys)), paint=paint,
                gstate=paint_gstate("path", len(paths)), clip_op=pending,
            )
            paths.append(prim)
            events.append(("path", prim))
            if pending is not None:
                s["clip"] = prim.rect
                s["clip_pending"] = None
            ctor_ops, ctor_pts = [], []

        for inst in pikepdf.parse_content_stream(page.obj):
            if isinstance(inst, pikepdf.ContentStreamInlineImage):
                n_inline += 1
                raise ExtractError("inline image in the source content stream (unsupported)")
            op = str(inst.operator)
            operands = list(inst.operands)
            n_ops += 1
            st = stack[-1]

            if op == "q":
                depth += 1
                stack.append(dict(st))
                events.append(("q", depth))
                continue
            if op == "Q":
                if len(stack) <= 1:
                    raise ExtractError("unbalanced Q (stack underflow)")
                if ctor_pts:
                    flush_path("n")
                stack.pop()
                depth -= 1
                events.append(("Q", depth))
                continue
            if op == "cm":
                m = tuple(float(v) for v in operands)
                st["ctm"] = concat(m, st["ctm"])
                events.append(("cm", m))
                continue
            if op == "w":
                st["lw"] = float(operands[0])
                events.append(("gstate", ("w", [float(operands[0])])))
                continue
            if op == "d":
                st["dash"] = ([float(v) for v in operands[0]], float(operands[1]))
                events.append(("gstate", ("d", [[float(v) for v in operands[0]],
                                                float(operands[1])])))
                continue
            if op == "gs":
                st["gs"] = str(operands[0])
                events.append(("gstate", ("gs", [str(operands[0])])))
                continue
            if op == "j":
                st["join"] = int(operands[0])
                events.append(("gstate", ("j", [int(operands[0])])))
                continue
            if op == "J":
                st["cap"] = int(operands[0])
                events.append(("gstate", ("J", [int(operands[0])])))
                continue
            if op == "M":
                st["miter"] = float(operands[0])
                events.append(("gstate", ("M", [float(operands[0])])))
                continue
            if op in ("g", "rg", "k", "sc", "scn", "cs"):
                vals = [float(v) for v in operands] if operands and \
                    all(_num(v) is not None for v in operands) else None
                st["fill"] = (op, vals) if vals is not None else (op, [str(v) for v in operands])
                events.append(("gstate", (op, list(operands))))
                continue
            if op in ("G", "RG", "K", "SC", "SCN", "CS"):
                vals = [float(v) for v in operands] if operands and \
                    all(_num(v) is not None for v in operands) else None
                st["stroke"] = (op, vals) if vals is not None else (op, [str(v) for v in operands])
                events.append(("gstate", (op, list(operands))))
                continue
            if op in ("W", "W*"):
                # T04: the pending clip lives on the stack frame, so a `Q` before
                # the following paint op discards it instead of leaking it onto
                # the next path painted outside that `q`.
                st["clip_pending"] = op
                continue
            if op in CTOR_OPS:
                if op == "h":
                    ctor_ops.append(("h", ()))
                    continue
                a = [float(v) for v in operands]
                pts = _ctor_points(op, a)
                ctm = st["ctm"]
                dev = tuple(apply(ctm, px, py) for (px, py) in pts)
                ctor_ops.append((op, dev))
                ctor_pts.extend(dev)
                continue
            if op in PAINT_OPS:
                flush_path(op)
                continue
            if op == "Do":
                nm = str(operands[0])
                xo = xobjs.get(nm)
                if xo is None:
                    raise ExtractError(f"Do of unknown XObject {nm}")
                sub = str(xo.get("/Subtype", "?"))
                if sub not in ("/Form", "/Image"):
                    raise ExtractError(f"Do of XObject {nm} with unsupported /Subtype {sub}")
                if sub == "/Form" and nm not in form_ops_cache:
                    form_ops_cache[nm] = _form_path_ops(xo)
                if sub == "/Form" and nm not in form_res_cache:
                    form_res_cache[nm] = _form_resources(xo)
                ctm = st["ctm"]
                prim = MarkerPrim(
                    idx=len(markers), name=nm,
                    form_bbox=tuple(float(v) for v in xo["/BBox"]) if "/BBox" in xo else None,
                    form_matrix=tuple(float(v) for v in xo["/Matrix"]) if "/Matrix" in xo else None,
                    form_ops=form_ops_cache.get(nm, ()),
                    anchor=apply(ctm, 0.0, 0.0),
                    gstate=paint_gstate("marker", len(markers), nm),
                    form_resources=form_res_cache.get(nm),
                )
                markers.append(prim)
                events.append(("do", prim))
                continue
            if op == "BT":
                if ctor_pts:
                    flush_path("n")
                in_text = True
                # T02: `BT` resets ONLY the text matrix / text line matrix.  The
                # text state (font, size, horizontal scale, leading, rise) lives
                # on the graphics-state stack and legitimately persists across
                # BT/ET, so it is NOT cleared here.
                tlm = IDENT
                tm = IDENT
                cur_block = TextBlock(idx=len(text_blocks), gstate=gstate())
                continue
            if op == "ET":
                if not in_text or cur_block is None:
                    raise ExtractError("ET outside a BT block")
                in_text = False
                text_blocks.append(cur_block)
                events.append(("text", cur_block))
                cur_block = None
                continue
            if in_text:
                if op == "Tf":
                    st["font"] = str(operands[0])
                    st["tfs"] = float(operands[1])
                    if st["font"] not in cur_block.fonts_used:
                        cur_block.fonts_used.append(st["font"])
                    continue
                if op == "Td":
                    tlm = concat(translate(float(operands[0]), float(operands[1])), tlm)
                    tm = tlm
                    continue
                if op == "TD":
                    st["tl"] = -float(operands[1])
                    tlm = concat(translate(float(operands[0]), float(operands[1])), tlm)
                    tm = tlm
                    continue
                if op == "Tm":
                    tlm = tuple(float(v) for v in operands)
                    tm = tlm
                    continue
                if op == "T*":
                    tlm = concat(translate(0.0, -st["tl"]), tlm)
                    tm = tlm
                    continue
                if op == "TL":
                    st["tl"] = float(operands[0])
                    continue
                if op == "Tc":
                    continue
                if op == "Tw":
                    continue
                if op == "Tz":
                    st["tz"] = float(operands[0]) / 100.0
                    continue
                if op == "Ts":
                    st["trise"] = float(operands[0])
                    continue
                if op == "Tr":
                    continue
                if op in ("Tj", "TJ", "'", '"'):
                    tfr = text_state_frame()
                    if tfr is None:
                        raise ExtractError(
                            f"show op {op!r} in BT block {cur_block.idx} with no font "
                            f"in scope: no Tf has been executed in this block, in any "
                            f"enclosing graphics state, or earlier in the stream - "
                            f"refusing")
                    cur_font_res = tfr["font"]
                    tfs = tfr["tfs"]
                    th = tfr["th"]
                    tz = tfr["tz"]
                    tl = tfr["tl"]
                    trise = tfr["trise"]
                    # T02: the effective font is recorded at EVERY show op, not
                    # only at `Tf`; `r06_layer3` reads `fonts_used` for the
                    # bold/oblique detection and a block can legitimately show
                    # with a font set in an earlier block.
                    if cur_font_res not in cur_block.fonts_used:
                        cur_block.fonts_used.append(cur_font_res)
                    if cur_font_res not in fonts:
                        raise ExtractError(
                            f"BT block {cur_block.idx} shows with font {cur_font_res} "
                            f"which is not in the page /Font resources - refusing")
                    font = fonts[cur_font_res]
                    ctm = st["ctm"]
                    # T03: the isotropy test is on m = concat(tm, ctm), i.e. the
                    # matrix BEFORE the text-scaling step.  The TRM's x vector is
                    # proportional to tfs*th and its y vector to tfs, so a
                    # horizontally scaled text is anisotropic in the TRM while m
                    # is a perfect similarity; testing the TRM would refuse legal
                    # PDF.
                    m = concat(tm, ctm)
                    if not is_similarity(m):
                        raise ExtractError(
                            f"BT block {cur_block.idx}: the text matrix composed with "
                            f"the CTM is not a similarity "
                            f"{tuple(round(v, 9) for v in m)}; the device-space font "
                            f"size and advance have no single scale factor - refusing")
                    scale = (tfs * th, 0.0, 0.0, tfs, 0.0, trise)
                    trm = concat(scale, m)
                    ox, oy = apply(trm, 0.0, 0.0)
                    ex, ey = apply(trm, 1.0, 0.0)
                    dl = ((ex - ox) ** 2 + (ey - oy) ** 2) ** 0.5
                    direction = ((ex - ox) / dl, (ey - oy) / dl) if dl > 1e-12 else (1.0, 0.0)
                    # T03: the device-space scale of the text matrix composed with
                    # the CTM.  `dev_scale` is the device length of m applied to
                    # the unit x vector, so `tfs * th * dev_scale` IS the device
                    # font size (the same quantity as `dl`, but taken from the
                    # matrix entries instead of from a subtraction of two large
                    # device coordinates, which would lose ~1e-13 and change the
                    # emitted bytes).
                    dev_scale = math.hypot(m[0], m[1])
                    dev_size = tfs * th * dev_scale

                    pieces: list[tuple[bytes, float]] = []   # (raw_codes, kern_adjust)
                    if op == "Tj":
                        pieces.append((bytes(operands[0]), 0.0))
                    elif op == "TJ":
                        for item in operands[0]:
                            if isinstance(item, (pikepdf.String, bytes, bytearray)):
                                pieces.append((bytes(item), 0.0))
                            else:
                                pieces.append((b"", float(item)))
                    elif op == "'":
                        tlm = concat(translate(0.0, -tl), tlm)
                        tm = tlm
                        pieces.append((bytes(operands[0]), 0.0))
                    else:  # '"'
                        tlm = concat(translate(0.0, -tl), tlm)
                        tm = tlm
                        pieces.append((bytes(operands[2]), 0.0))

                    total_adv = 0.0
                    text_parts: list[str] = []
                    cids: list[int] = []
                    for raw, kern in pieces:
                        if raw:
                            dec = decode_codes(font, raw)
                            text_parts.append(dec)
                            cc = code_cids(font, raw)
                            cids.extend(cc)
                            wsum = sum(font.widths.get(c, font.default_width) for c in cc)
                            adv = (wsum / 1000.0) * tfs * th * tz
                            total_adv += adv
                            tm = concat(translate(adv, 0.0), tm)
                        if kern:
                            adj = -(kern / 1000.0) * tfs * th * tz
                            total_adv += adj
                            tm = concat(translate(adj, 0.0), tm)

                    cur_block.runs.append(TextRun(
                        text="".join(text_parts), font_res=cur_font_res,
                        font_base=font.basefont, size=dev_size, origin=(ox, oy),
                        direction=direction, advance=total_adv * dev_scale,
                        cids=tuple(cids), rise=trise * dev_scale,
                    ))
                    continue
                continue

            # anything else (marked content, sh, ...) is carried through verbatim
            events.append(("gstate", (op, list(operands))))

        if len(stack) != 1:
            raise ExtractError(f"unbalanced q/Q at end of stream (depth {len(stack) - 1})")
        if ctor_pts:
            raise ExtractError("path left unpainted at end of stream")
        if in_text:
            raise ExtractError("BT without ET at end of stream")

        return Page(
            src_path=src_path, page_index=page_index, mediabox=tuple(mb),
            page_w=page_w, page_h=page_h, events=events, paths=paths,
            markers=markers, text_blocks=text_blocks, fonts=fonts,
            extgstates=extgstates, xobject_subtypes=xobject_subtypes,
            n_ops=n_ops, inline_images=n_inline,
            y_flip=(mb[3] if y_flip is None else float(y_flip)),
        )
    finally:
        pdf.close()


def _main() -> int:
    import json
    import sys
    if len(sys.argv) < 2:
        print("usage: r01_extract.py <src.pdf> [page_index]", file=sys.stderr)
        return 2
    src = sys.argv[1]
    idx = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    pg = extract_page(src, idx)
    print(f"page {pg.page_w:.3f} x {pg.page_h:.3f}  ops={pg.n_ops}  "
          f"paths={len(pg.paths)}  markers={len(pg.markers)}  text_blocks={len(pg.text_blocks)}")
    print("fonts:")
    for k, f in pg.fonts.items():
        print(f"  {k}: {f.basefont} {f.subtype} {f.encoding} "
              f"tounicode={len(f.tounicode)} widths={len(f.widths)} "
              f"asc={f.ascent} desc={f.descent} cap={f.capheight} 2byte={f.is_two_byte}")
    print("extgstates:")
    for k, v in pg.extgstates.items():
        print(f"  {k}: {v}")
    print("xobject subtypes:", {k: v for k, v in list(pg.xobject_subtypes.items())[:4]}, "...")
    print("event kinds:", sorted({e[0] for e in pg.events}))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
