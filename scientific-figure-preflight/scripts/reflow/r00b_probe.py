# /// script
# dependencies = ["pikepdf>=9"]
# ///
"""r00b_probe.py - read-only source-shape probe for the reflow-panel engine.

The engine is merged as v2.0 for ONE source class (a matplotlib-style panel:
single-label BT blocks, unit-scale CTMs, Form XObjects that are pure
construction ops).  Everything outside that class must be REFUSED, not silently
mis-rendered.  This probe is that refusal.

It opens the PDF read-only, never writes to it, and never imports the emission
layers (r04..r08).  It reports one finding per condition, with a count and a few
example names so the caller can act on it.

Usage:
    uv run scripts/r00b_probe.py <src.pdf> <page_index> [--json <out.json>]
                                  [--max-runs-per-bt N]

Exit 0 = supported, exit 2 = unsupported.

Nothing in this file is project-specific: no path, no figure, no spec constant.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pikepdf  # noqa: E402

import r01_extract as r01  # noqa: E402

BLOCK = "block"
INFO = "info"

#: ExtGState keys the engine can carry through.  This mirrors
#: `r07_emit.EXTGSTATE_KEY_WHITELIST` exactly, `/SA` (PDF 1.3 stroke
#: adjustment) included - T19 added it to the emitter's whitelist, so the two
#: tables agree and this one no longer has to be a superset.
EXTGSTATE_KEY_WHITELIST = (
    "/Type", "/CA", "/ca", "/AIS", "/BM", "/SMask",
    "/LW", "/LC", "/LJ", "/ML", "/D", "/RI", "/OP", "/op", "/OPM",
    "/SA",
)

#: Declared engine capability ceiling: one BT block is ONE label, and a label is
#: at most a base plus a script, so a block far beyond this is not a single
#: label.  Overridable on the command line.
DEFAULT_MAX_RUNS_PER_BT = 200

#: A reposition that lands on the same baseline and jumps BACKWARD along it is
#: a second label starting over on that baseline.  Tolerance in device points.
BASELINE_TOL_PT = 0.5

#: A reposition that RESTARTS off the baseline is a second stacked label only
#: when it is at least this many ems away.  A combining accent (`Δ` + hat + `μ`)
#: restarts too, but its excursion is a fraction of the glyph size, while a
#: stacked label is at least half a line height away.
STACKED_LABEL_MIN_EM = 0.5

#: How many example names each finding carries.
N_EXAMPLES = 5

#: `UNSUPPORTED_MATHTEXT_FRACTION` thresholds.  The ceiling is the approved
#: `2.0 em`.  The D0 measurement gate (`work/measure_dpy_distribution.py`,
#: driven by this module's own `_walk_page`) measured the qualifying population
#: over the six sources as 2 pairs with max `|dpy| / size` =
#: 1.1890756302521006 in BOTH the probe population and the engine population
#: (the two maxima agree), so the approved ceiling leaves ~1.68x headroom above
#: the measured maximum.  While either constant is None the finding is SKIPPED
#: and an `UNSUPPORTED_MATHTEXT_FRACTION_SKIPPED` INFO records why.
#:
#: This value only NAMES pairs; it never changes a refusal.  On the probe side
#: the finding is a strict subset of `MULTI_LABEL_BT`, which already yields a
#: BLOCK.  On the engine side `r06_layer3` refuses EVERY stacked pair and uses
#: this constant only to choose between the two codes.
FRACTION_MAX_EM = 2.0

#: See `FRACTION_MAX_EM`.  Tolerance on the size ratio between the two runs of
#: a candidate fraction pair, in ems of the LATER run's recorded size.  The
#: measured pairs have identical sizes, so the conjunct is satisfied at 0 and
#: the measurement gives no evidence for any non-zero value.
FRACTION_SIZE_TOL_EM = 0.0

#: The engine's cell test uses `geom_tolerance_pt` (`r02_classify.Ctx.tol`).
#: The probe is not handed the spec, so it mirrors the engine's DEFAULT
#: (`r00_spec` declares `geom_tolerance_pt = 0.02`) here.
CELL_TOL_PT = 0.02

_PAINT_OPS = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"}
_CTOR_OPS = {"m", "l", "c", "v", "y", "h", "re"}

#: Every operator `r01_extract` models.  Anything else is carried through
#: verbatim and therefore not modelled.
MODELLED_OPS = frozenset(
    {"q", "Q", "cm", "W", "W*", "Do", "BT", "ET",
     "w", "d", "gs", "j", "J", "M",
     "g", "G", "rg", "RG", "k", "K", "sc", "SC", "scn", "SCN", "cs", "CS",
     "Tf", "Td", "TD", "Tm", "T*", "TL", "Tc", "Tw", "Tz", "Ts", "Tr",
     "Tj", "TJ", "'", '"',
     # carried through verbatim as graphics state / marked content
     "ri", "i", "BDC", "BMC", "EMC", "MP", "DP", "BX", "EX"}
    | _PAINT_OPS | _CTOR_OPS
)

#: Operators that ARE in the extractor's carried-through set but are paint
#: operators the engine does not model.
UNMODELLED_PAINT_OPS = frozenset({"sh"})

#: Every operator `r05_layer2.form_subpaths` actually models INSIDE a marker
#: Form.  A Form is flattened into per-subpath state, and anything outside this
#: set falls through `form_subpaths`' `for op, p in m.form_ops` loop with no
#: `else`, so it is silently DROPPED from the output with a SUPPORTED verdict.
#: `q`/`Q` are in the dropped set on purpose: `form_subpaths` tracks the
#: graphics state LINEARLY with no stack, so `3 w q S Q 0.5 w S` gives the
#: second subpath width 3 instead of 0.5, and the emitter writes ONE flat
#: `q ... Q` around the marker and cannot reproduce nested state scoping.
#: `W`/`W*` (clip) and `Do` (a nested XObject) are dropped for the same reason.
#: This table is a deliberate RE-IMPLEMENTATION of r05's dispatch, so a drift in
#: the engine can still fail this check.
FORM_MODELLED_OPS = frozenset(
    {"m", "l", "c", "v", "y", "re", "h",                      # ctor + close
     "w", "d", "gs", "j", "J", "M",                            # pen / state
     "g", "rg", "k", "sc", "scn", "cs",                        # fill colour
     "G", "RG", "K", "SC", "SCN", "CS"}                        # stroke colour
    | _PAINT_OPS
)

_SHOW_OPS = ("Tj", "TJ", "'", '"')


def _finding(code, severity, detail, count=0, examples=()):
    return {"code": code, "severity": severity, "detail": detail,
            "count": int(count), "examples": list(examples)[:N_EXAMPLES]}


def _is_identity(m) -> bool:
    return all(abs(float(m[i]) - v) <= 1e-9
               for i, v in enumerate((1.0, 0.0, 0.0, 1.0, 0.0, 0.0)))


def _plain_dict(d):
    """Page /ExtGState as plain Python, with value TYPES preserved.

    Uses the same conversion as `r01_extract`, so a page resource and a
    form-local re-declaration of the same name compare exactly (a `str()` of
    both sides would turn `/AIS true` into `"True"` on one side and `"true"`
    on the other).  A stream-valued entry cannot be carried; it becomes a
    placeholder rather than crashing the probe - a probe that crashes is not a
    refusal.
    """
    out = {}
    for k, v in d.items():
        try:
            out[str(k)] = {str(kk): r01._plain_resource_value(
                vv, f"page /ExtGState {k} {kk}") for kk, vv in v.items()}
        except Exception:
            out[str(k)] = {str(kk): "<unmodellable>" for kk in v}
    return out


def _same_extgstate(a, b) -> bool:
    """True when two plain-Python ExtGState maps carry the same definition.

    `/Type` is ignored: it is optional and cannot change what the state DOES,
    and a Form frequently omits it where the page resource carries it.
    """
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    return ({k: v for k, v in a.items() if k != "/Type"}
            == {k: v for k, v in b.items() if k != "/Type"})


# ------------------------------------------------------------------ page walk
def _walk_page(page_obj, max_runs_per_bt):
    """One read-only pass over the page content stream.

    Mirrors the extractor's state model (a q/Q stack carrying the CTM and the
    text state) so the probe's verdict and the extractor's behaviour cannot
    drift apart.  It never raises for a malformed stream: a probe that crashes
    is not a refusal.
    """
    stack = [{"ctm": r01.IDENT, "font": None, "tl": 0.0, "trise": 0.0,
              "tfs": 1.0, "tc": 0.0, "tw": 0.0, "tr": 0, "tz": 1.0}]
    in_bt = False
    tlm = r01.IDENT
    tm = r01.IDENT
    block = None
    blocks = []

    ctor_open = False
    n_paths = 0
    n_markers = 0
    n_inline = 0
    unsupported: dict[str, int] = {}
    non_similarity: list[tuple[str, int, tuple]] = []
    #: `Tc` / `Tw` / `Tr` the extractor DISCARDS: `r01_extract` `continue`s on
    #: all three, so the advance omits character and word spacing and `Tr 3`
    #: (invisible text) is emitted VISIBLE.  They are in `MODELLED_OPS`, so
    #: without this the probe would pass a source the engine mis-lays-out.
    unmodelled_text_state: list[tuple[str, float]] = []
    #: Every `Tz` operand that is not the default 100.  The probe's size is
    #: `tfs * ln` while the ENGINE's is `tfs * th * ln` (`r01_extract`), so with
    #: `Tz != 100` the probe's em-floor is computed from a size the engine
    #: disagrees with - in the UNDER-REFUSING direction.  The run tuple is NOT
    #: changed (no `th` is plumbed anywhere); this only records the hazard.
    #:
    #: COVERAGE: `tz_values` is collected from the PAGE STREAM ONLY - a `Tz`
    #: inside a Form is not seen here.  That is not a hole: a Form that carries
    #: text is refused outright by `FORM_UNMODELLED_OPS` before its text can be
    #: laid out, and all six measured sources carry zero `Tz` anywhere.
    tz_values: list[float] = []
    no_font_shows: list[tuple[int, str]] = []

    try:
        instructions = list(pikepdf.parse_content_stream(page_obj))
    except Exception as e:                                   # pragma: no cover
        return {"parse_error": str(e)}

    for inst in instructions:
        if isinstance(inst, pikepdf.ContentStreamInlineImage):
            n_inline += 1
            continue
        op = str(inst.operator)
        operands = list(inst.operands)

        if op not in MODELLED_OPS or op in UNMODELLED_PAINT_OPS:
            unsupported[op] = unsupported.get(op, 0) + 1

        st = stack[-1]

        if op == "q":
            stack.append(dict(st))
            continue
        if op == "Q":
            if len(stack) > 1:
                stack.pop()
            continue
        if op == "cm":
            try:
                m = tuple(float(v) for v in operands)
            except (TypeError, ValueError):
                unsupported["cm(non-numeric)"] = unsupported.get("cm(non-numeric)", 0) + 1
                continue
            st["ctm"] = r01.concat(m, st["ctm"])
            continue
        if op in _CTOR_OPS:
            ctor_open = True
            continue
        if op in _PAINT_OPS:
            if ctor_open:
                n_paths += 1
                ctor_open = False
                if not r01.is_similarity(st["ctm"]):
                    non_similarity.append(("path", n_paths - 1, st["ctm"]))
            continue
        if op == "Do":
            n_markers += 1
            if not r01.is_similarity(st["ctm"]):
                non_similarity.append(("marker", n_markers - 1, st["ctm"]))
            continue
        if op in ("Tc", "Tw", "Tr"):
            # `r01_extract` `continue`s on all three, so a non-zero `Tc`/`Tw`
            # never reaches the advance and `Tr 3` invisible text is emitted
            # VISIBLE.  All three are in `MODELLED_OPS`, so without this the
            # probe would pass a source the engine mis-lays-out.  The text
            # state lives in the q/Q stack, so recording it there keeps the
            # probe's model identical to the extractor's.
            try:
                val = float(operands[0]) if operands else 0.0
            except (TypeError, ValueError):
                val = 0.0
            if op == "Tr":
                val = int(val)
            st[op.lower()] = val
            if val != 0.0:
                unmodelled_text_state.append((op, val))
            continue
        if op == "Tz":
            # `Tz` IS in `MODELLED_OPS` and `r01_extract` folds it into the
            # device size as `tfs * th * ln`, but the PROBE's size is
            # `tfs * ln`.  With `Tz != 100` every size-relative floor in this
            # module is computed from a size the engine disagrees with, and the
            # disagreement is in the UNDER-REFUSING direction.  The run tuple
            # stays exactly `tfs * ln`; this branch only records the hazard.
            try:
                tz = float(operands[0]) if operands else 100.0
            except (TypeError, ValueError):
                tz = 100.0
            st["tz"] = tz
            if tz != 100.0:
                tz_values.append(tz)
            continue
        if op == "BT":
            in_bt = True
            tlm = r01.IDENT
            tm = r01.IDENT
            block = {"runs": []}
            continue
        if op == "ET":
            if in_bt and block is not None:
                blocks.append(block)
            in_bt = False
            block = None
            continue
        if not _in_text(in_bt, block):
            continue

        if op == "Tf":
            try:
                st["font"] = str(operands[0])
            except Exception:                                 # pragma: no cover
                pass
            try:
                st["tfs"] = float(operands[1])
            except Exception:                                 # pragma: no cover
                st["tfs"] = 1.0
            continue
        if op == "Td":
            tlm = r01.concat(r01.translate(float(operands[0]), float(operands[1])), tlm)
            tm = tlm
            continue
        if op == "TD":
            st["tl"] = -float(operands[1])
            tlm = r01.concat(r01.translate(float(operands[0]), float(operands[1])), tlm)
            tm = tlm
            continue
        if op == "Tm":
            tlm = tuple(float(v) for v in operands)
            tm = tlm
            continue
        if op == "T*":
            tlm = r01.concat(r01.translate(0.0, -st["tl"]), tlm)
            tm = tlm
            continue
        if op == "TL":
            st["tl"] = float(operands[0])
            continue
        if op == "Ts":
            st["trise"] = float(operands[0])
            continue
        if op in _SHOW_OPS:
            if op in ("'", '"'):
                tlm = r01.concat(r01.translate(0.0, -st["tl"]), tlm)
                tm = tlm
            font = None
            tfs = 1.0
            for fr in reversed(stack):
                if fr["font"] is not None:
                    font = fr["font"]
                    tfs = fr.get("tfs", 1.0)
                    break
            if font is None:
                no_font_shows.append((len(blocks), op))
                continue
            m = r01.concat(tm, st["ctm"])
            if not r01.is_similarity(m):
                non_similarity.append(("text", len(blocks), m))
                continue
            ox = m[2] * st["trise"] + m[4]
            oy = m[3] * st["trise"] + m[5]
            ln = math.hypot(m[0], m[1])
            if ln <= 1e-12:
                continue
            block["runs"].append(((ox, oy), (m[0] / ln, m[1] / ln), tfs * ln))
            continue

    return {
        "n_paths": n_paths,
        "n_markers": n_markers,
        "n_inline": n_inline,
        "unsupported": unsupported,
        "non_similarity": non_similarity,
        "no_font_shows": no_font_shows,
        "unmodelled_text_state": unmodelled_text_state,
        "tz_values": tz_values,
        "blocks": blocks,
        "max_runs_per_bt": max_runs_per_bt,
    }


def _in_text(in_bt, block) -> bool:
    """True when the current op is inside a BT block we are tracking."""
    return bool(in_bt) and block is not None


def _multi_label_blocks(blocks, max_runs_per_bt):
    """BT blocks that hold more than one label group.

    A label group is a maximal run of show ops that advance forward along ONE
    baseline.  A new group starts when
      * the writing direction changes, or
      * the origin jumps BACKWARD along the baseline while staying ON it
        (a second label restarting on the same baseline), or
      * the origin RESTARTS off the baseline - a second label stacked ABOVE or
        BELOW the first.  Two labels stacked vertically have `dax == 0` and a
        perpendicular offset of roughly one line height, so neither of the
        first two rules caught them and both labels were given the SAME anchor.
    and a block that exceeds the declared run cap is refused outright.

    Two guards keep a legitimate single label out of the stacked-label branch:
    `dax <= tol` (the reposition must RESTART, not continue) and a
    size-relative perpendicular floor.  A raised superscript CONTINUES forward
    from its base, so `10-2` is one group; a COMBINING ACCENT does restart
    (`dax < 0` when the base glyph resumes), but its perpendicular excursion is
    a fraction of the glyph size (`|Δ| hat μ` is 0.75 pt at 6.6 pt), whereas a
    stacked label is at least half a line height away.  The floor is therefore
    `max(BASELINE_TOL_PT, STACKED_LABEL_MIN_EM * device_size)` rather than a
    bare 0.5 pt.
    """
    out = []
    for i, b in enumerate(blocks):
        runs = b["runs"]
        if len(runs) > max_runs_per_bt:
            out.append((i, len(runs), "run cap"))
            continue
        if len(runs) < 2:
            continue
        (gx, gy), (ux, uy), _gsz = runs[0]
        groups = 1
        why = None
        for j in range(1, len(runs)):
            (ox, oy), (dx, dy), size = runs[j]
            (px, py), _pd, _ps = runs[j - 1]
            if abs(dx * ux + dy * uy) < 1.0 - 1e-6:
                groups += 1
                why = why or "writing direction changes"
                continue
            dax = (ox - px) * ux + (oy - py) * uy
            dpy = (ox - px) * (-uy) + (oy - py) * ux
            floor = max(BASELINE_TOL_PT, STACKED_LABEL_MIN_EM * float(size))
            if abs(dpy) > floor and dax <= BASELINE_TOL_PT:
                groups += 1
                why = why or "origin restarts off the baseline (stacked labels)"
                continue
            if dax < -BASELINE_TOL_PT and abs(dpy) <= BASELINE_TOL_PT:
                groups += 1
                why = why or "origin jumps back on the same baseline"
        if groups > 1:
            out.append((i, len(runs), why))
    return out


def _fraction_groups(blocks, max_runs_per_bt):
    """Candidate mathtext FRACTION pairs inside a BT block.

    The base predicate is EXACTLY the stacked-label branch of
    `_multi_label_blocks` - `abs(dpy) > floor and dax <= BASELINE_TOL_PT`, with
    `floor = max(BASELINE_TOL_PT, STACKED_LABEL_MIN_EM * float(runs[j][2]))`,
    using the probe's OWN recorded size `runs[j][2]` and a STRICT `>`.  On top
    of that it adds two fraction-specific conjuncts:

      * `abs(dpy) <= FRACTION_MAX_EM * runs[j][2]`  (a fraction is a SMALL
        perpendicular excursion, not a whole stacked line)
      * `abs(runs[j][2] - runs[j-1][2]) <= FRACTION_SIZE_TOL_EM * runs[j][2]`
        (a numerator and its bar share a size)

    and the direction guard is unchanged (it is already implied by the
    writing-direction branch at the top of the loop).  Every conjunct is
    ADDITIONAL and the base is identical, so the result is a STRICT SUBSET of
    the stacked-label branch.  The finding is BLOCK-severity, which cannot
    newly refuse a source either: `MULTI_LABEL_BT` already yields a BLOCK on
    every block this one can name, and `supported` is `not any(BLOCK)`.

    Returns None when `FRACTION_MAX_EM` / `FRACTION_SIZE_TOL_EM` are unset, so
    the caller can record a skip reason rather than emit a half-configured
    finding.
    """
    if FRACTION_MAX_EM is None or FRACTION_SIZE_TOL_EM is None:
        return None
    out = []
    for i, b in enumerate(blocks):
        runs = b["runs"]
        if len(runs) > max_runs_per_bt or len(runs) < 2:
            continue
        (gx, gy), (ux, uy), _gsz = runs[0]
        hits = []
        for j in range(1, len(runs)):
            (ox, oy), (dx, dy), size = runs[j]
            (px, py), _pd, psz = runs[j - 1]
            if abs(dx * ux + dy * uy) < 1.0 - 1e-6:
                continue                      # writing direction changed
            dax = (ox - px) * ux + (oy - py) * uy
            dpy = (ox - px) * (-uy) + (oy - py) * ux
            floor = max(BASELINE_TOL_PT, STACKED_LABEL_MIN_EM * float(size))
            # --- the base predicate, verbatim -----------------------------
            if not (abs(dpy) > floor and dax <= BASELINE_TOL_PT):
                continue
            # --- the fraction-specific conjuncts --------------------------
            if abs(dpy) > FRACTION_MAX_EM * float(size):
                continue
            if abs(float(size) - float(psz)) > FRACTION_SIZE_TOL_EM * float(size):
                continue
            hits.append(round(abs(dpy) / float(size), 6))
        if hits:
            out.append((i, len(runs), len(hits), max(hits)))
    return out


# ------------------------------------------------------------------ form scan
def _scan_forms(xobjs):
    """Per-Form facts: internal cm, inline images, unsupported ops, resources."""
    forms = []
    for name, xo in xobjs.items():
        if str(xo.get("/Subtype", "?")) != "/Form":
            continue
        rec = {"name": str(name), "non_identity_cm": False, "n_inline": 0,
               "unsupported": {}, "unmodelled": {}, "resources": None}
        try:
            instructions = list(pikepdf.parse_content_stream(xo))
        except Exception as e:                               # pragma: no cover
            rec["unsupported"]["<unparsable>"] = 1
            rec["parse_error"] = str(e)
            instructions = []
        for inst in instructions:
            if isinstance(inst, pikepdf.ContentStreamInlineImage):
                rec["n_inline"] += 1
                continue
            op = str(inst.operator)
            if op not in MODELLED_OPS or op in UNMODELLED_PAINT_OPS:
                rec["unsupported"][op] = rec["unsupported"].get(op, 0) + 1
            if op not in FORM_MODELLED_OPS:
                # `r05_layer2.form_subpaths` has no `else` branch, so an op that
                # is not in this table is silently DROPPED from the emitted
                # marker with a SUPPORTED verdict.
                rec["unmodelled"][op] = rec["unmodelled"].get(op, 0) + 1
            if op == "cm":
                try:
                    m = tuple(float(v) for v in inst.operands)
                except (TypeError, ValueError):
                    rec["non_identity_cm"] = True
                    continue
                if not _is_identity(m):
                    rec["non_identity_cm"] = True
        try:
            rec["resources"] = r01._form_resources(xo)
        except Exception as e:                               # pragma: no cover
            rec["resources"] = None
            rec["resources_error"] = str(e)
        forms.append(rec)
    return forms


# ----------------------------------------------------------------------- probe
def _scope_blocks(blocks, mb, source_cell_td, prune_rects_td):
    """`(kept, n_in_cell, pruned_exempt)` for the region-scoped findings.

    `blocks` is NEVER mutated: a NEW list is built and returned, so
    `counts["text_blocks"]` and `counts["max_runs_per_bt_block"]` still describe
    the WHOLE page.

    Block inclusion mirrors the engine's cell test at `r02_classify.in_cell`
    (the `TextBlock` branch): the block's first-run origin, converted to
    top-down, must sit inside `source_cell_td +- CELL_TOL_PT`.

    Prune exemption uses the ORIGIN predicate only.  The probe's walk carries
    `(origin, direction, size)` with no advance, so it cannot reproduce
    `TextBlock.bbox`.  That is safe: anchor-in-rect implies bbox-intersects,
    which implies probe-exempt, which implies the engine prunes under BOTH
    `prune_match` modes.  The probe can therefore only ever exempt a block the
    engine also drops - it can never exempt one the engine keeps.
    """
    y_flip = float(mb[3])
    kept = []
    n_in_cell = 0
    exempt = []
    for i, b in enumerate(blocks):
        runs = b["runs"]
        if not runs:
            continue
        ox, oy = runs[0][0]
        ax, ay = ox, y_flip - oy
        if source_cell_td is not None:
            c = source_cell_td
            if not (c[0] - CELL_TOL_PT <= ax <= c[2] + CELL_TOL_PT
                    and c[1] - CELL_TOL_PT <= ay <= c[3] + CELL_TOL_PT):
                continue
        n_in_cell += 1
        hit = None
        for pr in (prune_rects_td or ()):
            if not isinstance(pr, dict):
                continue
            r = pr.get("rect")
            if not isinstance(r, (list, tuple)) or len(r) != 4:
                continue
            if r[0] <= ax <= r[2] and r[1] <= ay <= r[3]:
                hit = pr
                break
        if hit is not None:
            exempt.append({"bt_index": i, "n_runs": len(runs),
                           "anchor_td": [round(ax, 6), round(ay, 6)],
                           "name": hit.get("name"),
                           "reason": hit.get("reason")})
            continue
        kept.append(b)
    return kept, n_in_cell, exempt


def probe(src_path: str, page_index: int = 0,
          max_runs_per_bt: int = DEFAULT_MAX_RUNS_PER_BT,
          *,
          source_cell_td: tuple | None = None,
          prune_rects_td: list | None = None,
          prune_match: str = "bbox") -> dict:
    """Return ``{"supported": bool, "findings": [...], "counts": {...}}``.

    `source_cell_td` / `prune_rects_td` / `prune_match` are KEYWORD-ONLY with
    defaults, so the existing positional 3-arg call stays valid.

    RESTATED SCOPE.  Region-INDEPENDENT findings are UNAFFECTED by these
    parameters: FORM_INTERNAL_CM, UNMODELLED_TEXT_STATE, TEXT_STATE_TZ,
    FORM_UNMODELLED_OPS, TEXT_STATE_ACROSS_BT, FORM_LOCAL_RESOURCES,
    UNSUPPORTED_EXTGSTATE_KEY, NON_SIMILARITY_CTM, UNSUPPORTED_PAINT,
    INLINE_IMAGE, UNPARSABLE_STREAM.  MULTI_LABEL_BT and
    UNSUPPORTED_MATHTEXT_FRACTION are
    DELIBERATELY region-scoped: a BT block the engine will prune, or that
    falls outside the reflowed cell, cannot mis-anchor a label the engine never
    emits.  That IS a behaviour change - a source previously UNSUPPORTED can
    become SUPPORTED - so this function does NOT claim it cannot weaken any
    blocking finding.
    """
    findings: list[dict] = []
    counts: dict = {}

    # Read-only by construction: `pikepdf.open` never writes to the input
    # (`allow_overwriting_input` defaults to False) and this module contains no
    # `save` / `write` call on the source.  `tests/test_extract_gates.py` pins
    # that by asserting the source file's bytes and mtime are untouched.
    pdf = pikepdf.open(src_path)
    try:
        page = pdf.pages[page_index]
        mb = [float(v) for v in page.obj["/MediaBox"]]
        res = page.obj.get("/Resources", pikepdf.Dictionary())
        xobjs = res.get("/XObject", pikepdf.Dictionary())
        fonts_res = res.get("/Font", pikepdf.Dictionary())
        gss = res.get("/ExtGState", pikepdf.Dictionary())

        page_gs = _plain_dict(gss)
        walk = _walk_page(page.obj, max_runs_per_bt)
        forms = _scan_forms(xobjs)

        # `walk["blocks"]` is never mutated: the scoped list is NEW, so the
        # whole-page counts below still describe the whole page.
        blocks_all = walk.get("blocks", [])
        scoped_blocks, n_in_cell, pruned_exempt = _scope_blocks(
            blocks_all, mb, source_cell_td, prune_rects_td)

        # ---- 1. FORM_INTERNAL_CM ------------------------------------------
        bad = [f["name"] for f in forms if f["non_identity_cm"]]
        if bad:
            findings.append(_finding(
                "FORM_INTERNAL_CM", BLOCK,
                f"{len(bad)} Form XObject(s) carry a non-identity internal /cm; the "
                f"engine flattens only construction ops, so every such marker is "
                f"anchored at the /Do CTM origin and its internal translation is "
                f"lost", len(bad), bad))

        # ---- 2. MULTI_LABEL_BT --------------------------------------------
        if "blocks" in walk:
            multi = _multi_label_blocks(scoped_blocks, max_runs_per_bt)
            if multi:
                findings.append(_finding(
                    "MULTI_LABEL_BT", BLOCK,
                    f"{len(multi)} BT block(s) hold more than one label group "
                    f"(writing direction changes, an origin jumps back on the same "
                    f"baseline, an origin steps OFF the baseline so two labels are "
                    f"stacked vertically, or the block exceeds the declared cap of "
                    f"{max_runs_per_bt} runs); the engine models one BT block as "
                    f"exactly one label and would give both labels the same anchor",
                    len(multi), [f"BT#{i} ({n} runs, {why})" for i, n, why in multi]))

        # ---- 2a. UNSUPPORTED_MATHTEXT_FRACTION ----------------------------
        # A re-label of the STACKED-LABEL branch, never a NEW refusal: its base
        # predicate is identical and every extra conjunct only narrows it, so
        # it is a strict subset of `MULTI_LABEL_BT` - which already yields a
        # BLOCK - and `supported` is `not any(severity == BLOCK)`.  It is
        # therefore BLOCK itself, naming the pair for what it is.  While either
        # threshold is unset the finding is SKIPPED with a recorded reason
        # rather than emitted half-configured.
        if "blocks" in walk:
            frac = _fraction_groups(scoped_blocks, max_runs_per_bt)
            if frac is None:
                findings.append(_finding(
                    "UNSUPPORTED_MATHTEXT_FRACTION_SKIPPED", INFO,
                    "FRACTION_MAX_EM / FRACTION_SIZE_TOL_EM are not set, so "
                    "UNSUPPORTED_MATHTEXT_FRACTION cannot be computed; the "
                    "finding is skipped rather than emitted half-configured. "
                    "Set both from a measurement gate.", 0, []))
            elif frac:
                findings.append(_finding(
                    "UNSUPPORTED_MATHTEXT_FRACTION", BLOCK,
                    f"{len(frac)} BT block(s) hold a mathtext fraction pair "
                    f"(same direction, same size, a small perpendicular "
                    f"restart) the engine cannot model; the predicate is a "
                    f"strict subset of the stacked-label branch, so this "
                    f"re-labels a pair `MULTI_LABEL_BT` already refused rather "
                    f"than refusing anything new",
                    len(frac),
                    [f"BT#{i} ({n} runs, {k} pair(s), max |dpy|/size "
                     f"{m:.4f})" for i, n, k, m in frac]))

        # ---- 2z. PRUNED_EXEMPT -------------------------------------------
        # INFO: every block the region scoping skipped because a declared
        # prune rect contains its anchor.  The prune rect's `name` is REQUIRED
        # by `r00_spec`, so the exemption report is never ambiguous.
        if pruned_exempt:
            findings.append(_finding(
                "PRUNED_EXEMPT", INFO,
                f"{len(pruned_exempt)} BT block(s) were skipped by the region "
                f"scoping because a declared prune rect contains the block's "
                f"anchor (prune_match={prune_match!r}); the engine drops them "
                f"too, so they cannot mis-anchor a label the engine never emits",
                len(pruned_exempt),
                [f"BT#{e['bt_index']} ({e['n_runs']} runs, anchor_td "
                 f"{e['anchor_td']}, rect {e['name']!r})"
                 for e in pruned_exempt]))

        # ---- 2b. TEXT_STATE_TZ --------------------------------------------
        # `Tz` scales the horizontal axis of text; the ENGINE's device size is
        # `tfs * th * ln` while the probe's is `tfs * ln`, so a non-default
        # `Tz` makes every size-relative floor here disagree with the engine
        # in the UNDER-REFUSING direction.  The run tuple is unchanged.
        tz_vals = walk.get("tz_values", [])
        if tz_vals:
            findings.append(_finding(
                "TEXT_STATE_TZ", BLOCK,
                f"{len(tz_vals)} `Tz` operator(s) set a horizontal scaling other "
                f"than 100: {sorted(set(tz_vals))}. The probe's device size is "
                f"`tfs * ln` while the engine's is `tfs * th * ln` "
                f"(`r01_extract`), so every size-relative floor in this probe "
                f"is computed from a size the engine disagrees with, in the "
                f"UNDER-REFUSING direction",
                len(tz_vals), [f"Tz {v}" for v in tz_vals]))

        # ---- 2c. UNMODELLED_TEXT_STATE ------------------------------------
        # `Tc` / `Tw` / `Tr` are in `MODELLED_OPS` but the extractor DISCARDS
        # all three: the advance omits character and word spacing, and `Tr 3`
        # invisible text is emitted VISIBLE.  Refusing is cheaper and safer than
        # teaching the extractor to honour them, and it is the probe's whole
        # purpose to refuse a source the engine would silently mis-render.
        uts = walk.get("unmodelled_text_state", [])
        if uts:
            seen: dict[str, float] = {}
            for op, val in uts:
                seen[op] = val
            findings.append(_finding(
                "UNMODELLED_TEXT_STATE", BLOCK,
                f"{len(uts)} text-state operator(s) set a value the engine "
                f"discards: {dict(sorted(seen.items()))}. `r01_extract` "
                f"`continue`s on `Tc`, `Tw` and `Tr`, so the emitted advance "
                f"omits character and word spacing and `Tr 3` invisible text is "
                f"written VISIBLE; the label would be mis-laid-out with no "
                f"refusal and no audit flag",
                len(uts), [f"{op} {val}" for op, val in uts]))

        # ---- 2d. FORM_UNMODELLED_OPS --------------------------------------
        # `r05_layer2.form_subpaths` walks a marker Form and records per-subpath
        # state for the operators in `FORM_MODELLED_OPS`; every other operator
        # falls through the loop with no `else` and is DROPPED from the output
        # with a SUPPORTED verdict.  `q`/`Q` are in that dropped set: the state
        # is tracked LINEARLY with no stack, so `3 w q S Q 0.5 w S` gives the
        # second subpath width 3 instead of 0.5, and the emitter writes ONE flat
        # `q ... Q` around the marker and cannot reproduce nested scoping.  A
        # clip (`W`/`W*`) and a nested `Do` are dropped for the same reason.
        form_unmodelled: dict[str, int] = {}
        for f in forms:
            for k, v in f["unmodelled"].items():
                form_unmodelled[k] = form_unmodelled.get(k, 0) + v
        if form_unmodelled:
            findings.append(_finding(
                "FORM_UNMODELLED_OPS", BLOCK,
                f"{sum(form_unmodelled.values())} operator(s) inside a marker Form "
                f"are not modelled by `r05_layer2.form_subpaths` and would be "
                f"silently DROPPED from the emitted marker: "
                f"{dict(sorted(form_unmodelled.items()))}. `form_subpaths` records "
                f"per-subpath state for construction ops, `w`/`d`/`gs`/`j`/`J`/`M` "
                f"and colours only, and tracks that state linearly with no q/Q "
                f"stack; everything else falls through with no `else`",
                sum(form_unmodelled.values()),
                [f"{k} x{v}" for k, v in sorted(form_unmodelled.items())]))

        # ---- 3. TEXT_STATE_ACROSS_BT --------------------------------------
        # T02 made the text state persist across BT/ET, so this can only fire
        # for a show op with no font anywhere in scope - which is malformed
        # PDF, not a persistence problem.
        nofont = walk.get("no_font_shows", [])
        if nofont:
            findings.append(_finding(
                "TEXT_STATE_ACROSS_BT", BLOCK,
                f"{len(nofont)} show op(s) have no font in scope anywhere in the "
                f"graphics-state stack; the extractor cannot resolve a glyph run "
                f"without a `Tf`, so the source cannot be read", len(nofont),
                [f"BT#{i} {op}" for i, op in nofont]))

        # ---- 4. FORM_LOCAL_RESOURCES --------------------------------------
        # A Form that RE-DECLARES a page /ExtGState name with the SAME value is
        # harmless: the emitter dedupes it and reuses the page's own object, so
        # there is nothing to shadow.  What must be blocked is a name the page
        # does not define (the engine's resource table is built from the page,
        # so such a `gs` would resolve to nothing) and a name whose form-local
        # value DIFFERS from the page's (shadowing it would change the meaning
        # of the page resource for every other primitive that uses it).
        hazards = []
        n_local = 0
        for f in forms:
            if f.get("resources_error"):
                hazards.append((f["name"], "/Resources",
                                f"unreadable: {f['resources_error']}"))
                continue
            r = f["resources"]
            if not r or "/ExtGState" not in r:
                continue
            n_local += 1
            for nm, d in r["/ExtGState"].items():
                if nm not in page_gs:
                    hazards.append((f["name"], nm, "not in the page /ExtGState"))
                elif not _same_extgstate(page_gs[nm], d):
                    hazards.append((f["name"], nm, "differs from the page definition"))
        if hazards:
            findings.append(_finding(
                "FORM_LOCAL_RESOURCES", BLOCK,
                f"{len(hazards)} form-local /ExtGState name(s) cannot be resolved "
                f"from the page: the name is absent from the page /ExtGState (the "
                f"engine builds its resource table from the page, so the `gs` "
                f"would resolve to nothing), or its form-local value differs from "
                f"the page's (shadowing it would change that resource for every "
                f"other primitive).  An IDENTICAL re-declaration is allowed and "
                f"is deduped by the emitter",
                len(hazards), [f"{a} {b} ({c})" for a, b, c in hazards]))

        # ---- 5. UNSUPPORTED_EXTGSTATE_KEY ---------------------------------
        bad_keys = []
        for nm, d in page_gs.items():
            for k in d:
                if k not in EXTGSTATE_KEY_WHITELIST:
                    bad_keys.append(f"page {nm} {k}")
        for f in forms:
            r = f["resources"]
            if not r or "/ExtGState" not in r:
                continue
            for nm, d in r["/ExtGState"].items():
                for k in d:
                    if k not in EXTGSTATE_KEY_WHITELIST:
                        bad_keys.append(f"{f['name']} {nm} {k}")
        if bad_keys:
            findings.append(_finding(
                "UNSUPPORTED_EXTGSTATE_KEY", BLOCK,
                f"{len(bad_keys)} ExtGState key(s) are outside the emitted "
                f"whitelist {list(EXTGSTATE_KEY_WHITELIST)}",
                len(bad_keys), bad_keys))

        # ---- 6. NON_SIMILARITY_CTM ----------------------------------------
        ns = walk.get("non_similarity", [])
        if ns:
            findings.append(_finding(
                "NON_SIMILARITY_CTM", BLOCK,
                f"{len(ns)} primitive(s) are painted under a non-similarity CTM; "
                f"the device-space font size, advance, line width and dash pattern "
                f"have no single scale factor",
                len(ns), [f"{k} {i} ctm={tuple(round(v, 6) for v in m)}"
                          for k, i, m in ns]))

        # ---- 7. UNSUPPORTED_PAINT -----------------------------------------
        unsup: dict[str, int] = dict(walk.get("unsupported", {}))
        for f in forms:
            for k, v in f["unsupported"].items():
                unsup[k] = unsup.get(k, 0) + v
        bad_xobj = []
        for name, xo in xobjs.items():
            sub = str(xo.get("/Subtype", "?"))
            if sub not in ("/Form", "/Image"):
                bad_xobj.append(f"{name} ({sub})")
        for nm in bad_xobj:
            unsup[f"Do {nm}"] = unsup.get(f"Do {nm}", 0) + 1
        if unsup:
            findings.append(_finding(
                "UNSUPPORTED_PAINT", BLOCK,
                f"{sum(unsup.values())} content-stream construct(s) are not modelled "
                f"by the extractor (unknown operators, shading, unsupported XObject "
                f"/Subtype); they would be carried through verbatim",
                sum(unsup.values()),
                [f"{k} x{v}" for k, v in sorted(unsup.items())]))

        # ---- 8. INLINE_IMAGE ----------------------------------------------
        n_inline = walk.get("n_inline", 0)
        form_inline = [(f["name"], f["n_inline"]) for f in forms if f["n_inline"]]
        total_inline = n_inline + sum(v for _, v in form_inline)
        if total_inline:
            findings.append(_finding(
                "INLINE_IMAGE", BLOCK,
                f"{total_inline} inline image(s) ({n_inline} in the page stream, "
                f"{total_inline - n_inline} inside Form XObjects); the extractor "
                f"refuses inline images", total_inline,
                ["page stream"] * min(n_inline, N_EXAMPLES)
                + [f"{n} x{v}" for n, v in form_inline]))

        # ---- info ----------------------------------------------------------
        counts = {
            "mediabox": [round(v, 6) for v in mb],
            "page_width_pt": round(mb[2] - mb[0], 6),
            "page_height_pt": round(mb[3] - mb[1], 6),
            "paths": walk.get("n_paths", 0),
            "markers": walk.get("n_markers", 0),
            "text_blocks": len(walk.get("blocks", [])),
            "text_blocks_in_cell": n_in_cell,
            "text_blocks_pruned": len(pruned_exempt),
            "fonts": len(fonts_res),
            "extgstates": len(page_gs),
            "form_xobjects": len(forms),
            "forms_with_local_resources": n_local,
            "max_runs_per_bt_block": max((len(b["runs"]) for b in walk.get("blocks", [])),
                                         default=0),
            "declared_max_runs_per_bt": max_runs_per_bt,
        }
        findings.append(_finding(
            "SOURCE_COUNTS", INFO,
            "paths={paths} markers={markers} text_blocks={text_blocks} "
            "fonts={fonts} extgstates={extgstates} "
            "mediabox={mediabox}".format(**counts), 0, []))

        if "parse_error" in walk:
            findings.append(_finding(
                "UNPARSABLE_STREAM", BLOCK,
                f"the page content stream could not be parsed: {walk['parse_error']}",
                1, []))
    finally:
        pdf.close()

    supported = not any(f["severity"] == BLOCK for f in findings)
    return {"supported": supported, "findings": findings, "counts": counts}


def format_report(src_path: str, page_index: int, rep: dict) -> str:
    lines = [f"r00b_probe: {src_path} (page {page_index})"]
    for f in rep["findings"]:
        lines.append(f"  [{f['severity']:<5}] {f['code']} (n={f['count']}): {f['detail']}")
        if f["examples"]:
            lines.append(f"           e.g. {', '.join(f['examples'])}")
    blocking = [f for f in rep["findings"] if f["severity"] == BLOCK]
    if rep["supported"]:
        lines.append(f"RESULT: SUPPORTED ({len(blocking)} blocking findings)")
    else:
        codes = ", ".join(sorted({f["code"] for f in blocking}))
        lines.append(f"RESULT: UNSUPPORTED ({len(blocking)} blocking findings: {codes})")
    return "\n".join(lines)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="Read-only source-shape probe: refuses a source the reflow "
                    "engine would silently mis-render.")
    p.add_argument("src_pdf")
    p.add_argument("page_index", nargs="?", type=int, default=0)
    p.add_argument("--json", dest="json_out", default=None)
    p.add_argument("--max-runs-per-bt", dest="max_runs", type=int,
                   default=DEFAULT_MAX_RUNS_PER_BT)
    ns = p.parse_args(argv)

    try:
        rep = probe(ns.src_pdf, ns.page_index, ns.max_runs)
    except Exception as e:
        print(f"PROBE ERROR: {e}", file=sys.stderr)
        return 2

    print(format_report(ns.src_pdf, ns.page_index, rep))
    if ns.json_out:
        with open(ns.json_out, "w", encoding="utf-8") as fh:
            json.dump(rep, fh, indent=2, sort_keys=False)
            fh.write("\n")
        print(f"wrote {ns.json_out}")
    return 0 if rep["supported"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
