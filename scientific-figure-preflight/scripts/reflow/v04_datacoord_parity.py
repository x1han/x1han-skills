# /// script
# dependencies = ["pikepdf>=9", "pymupdf>=1.24", "fonttools>=4.50", "pillow>=10", "numpy>=1.26"]
# ///
"""v04_datacoord_parity.py - catches a moved or lost data point (B6 split).

B6 requires TWO separate invariants; the plan's single "0 added / 0 removed"
assertion was ambiguous against its own B->S normalisation of 90 zero-area
Layer-2 paths.

LAYER 1 (the data skeleton):
  * every emitted construction point, pushed back through the inverse of the
    declared (sx, sy, tx, ty), matches a source point within 1e-6 pt;
  * the multiset of Layer-1 construction points is exactly consumed:
    0 points added, 0 points removed.

LAYER 2 (shape-invariant ornaments):
  * every marker anchor maps back exactly;
  * every cap and tick point maps back exactly;
  * cap and tick LENGTHS equal the DECLARED lengths, not the affine image.

Every expected count is DERIVED from the source classification rather than
hard-coded, so a different panel is measured against its own expectation.

Usage: uv run scripts/v04_datacoord_parity.py <out.pdf> <audit.json> <report.json>
"""
from __future__ import annotations

import math
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import r02_classify
import r05_layer2
import vcommon
from vcommon import check, finish

TOL = 1e-6


def inv(aff, p):
    return ((p[0] - aff["tx"]) / aff["sx"], (p[1] - aff["ty"]) / aff["sy"])


def main(argv) -> int:
    out_pdf, audit_path, report_path = argv[1], argv[2], argv[3]
    audit = vcommon.load_audit(audit_path)
    spec = audit["spec"]
    aff = audit["affine"]
    checks = []

    # ---- source reference -------------------------------------------------
    src = vcommon.parse(spec["source_pdf"], spec["source_page"])
    cls = r02_classify.classify(src, spec)
    src_by_idx = {id(p): p for p in cls["cell_prims"]}
    src_by_index = {}
    for p in cls["cell_prims"]:
        src_by_index[(type(p).__name__, p.idx)] = p

    # ---- emitted file -----------------------------------------------------
    page = vcommon.parse_output(out_pdf, audit)
    # P0: the emitted page is a LOCAL zero-origin window.  `page.y_flip` is the
    # file's own `out_h`, so a y read back is already a delivered-page top-down
    # y, but an x read back is LOCAL and must have `origin_x` added back before
    # it is pushed through the INVERSE affine (which is expressed in delivered
    # coordinates).
    origin_x = vcommon.output_frame(audit)["origin_x"]
    log = [e for e in audit["emission_log"]
           if e["kind"] in ("path", "cap", "tick", "marker")]
    checks.append(check("emitted path count equals the emission log",
                        len(page.paths) == len(log),
                        f"output paths={len(page.paths)} log entries={len(log)}"))
    if len(page.paths) != len(log):
        return finish(report_path, checks, {"output_pdf": out_pdf})

    # ======================================================= LAYER 1 =======
    l1_src_pts = []
    l1_out_pts = []
    l1_bad = []
    per_role = Counter()
    for p, e in zip(page.paths, log):
        role = e["role"]
        if not role.startswith("L1_"):
            continue
        sp = src_by_index.get(("PathPrim", e["source_index"]))
        if sp is None:
            l1_bad.append(f"no source prim for log entry {e['source_index']}")
            continue
        s_pts = [tuple(q) for q in sp.pts_td(src.page_h)]
        o_pts = [(x + origin_x, y) for (x, y) in p.pts_td(page.y_flip)]
        if len(s_pts) != len(o_pts):
            l1_bad.append(f"{role}#{e['source_index']}: {len(s_pts)} source pts vs "
                          f"{len(o_pts)} emitted pts")
            continue
        back = [inv(aff, q) for q in o_pts]
        err = max(max(abs(b[0] - s[0]), abs(b[1] - s[1]))
                  for b, s in zip(back, s_pts))
        if err > TOL:
            l1_bad.append(f"{role}#{e['source_index']}: max inverse error {err:.3e} pt")
        l1_src_pts.extend(s_pts)
        l1_out_pts.extend(back)
        per_role[role] += len(s_pts)

    total = sum(per_role.values())
    # The expected total is DERIVED from the source classification rather than
    # hard-coded, so a variant that drops the gridlines (drop_gridlines) is
    # measured against its own expectation instead of failing at 220.
    drop_grid = bool(spec.get("drop_gridlines", False))
    expected_total = 0
    for sp in cls["cell_prims"]:
        if type(sp).__name__ != "PathPrim" or not sp.role.startswith("L1_"):
            continue
        if drop_grid and sp.role == "L1_GRID":
            continue
        expected_total += sp.n_pts
    checks.append(check("Layer-1 construction point total equals the source total",
                        total == expected_total,
                        f"total = {total}; expected {expected_total}; "
                        f"per role {dict(per_role)}"))
    checks.append(check("every Layer-1 point maps back to its source point",
                        not l1_bad, l1_bad[:3] or f"max error within {TOL:g} pt"))

    def key(pt):
        return (round(pt[0], 6), round(pt[1], 6))

    cs, co = Counter(key(q) for q in l1_src_pts), Counter(key(q) for q in l1_out_pts)
    added = co - cs
    removed = cs - co
    checks.append(check("Layer-1 multiset: 0 points added, 0 points removed",
                        not added and not removed,
                        f"source={sum(cs.values())} emitted={sum(co.values())} "
                        f"added={sum(added.values())} removed={sum(removed.values())}"))

    # ======================================================= LAYER 2 =======
    frame_td = spec["target_frame_td"]
    ftol = float(spec["geom_tolerance_pt"])
    marker_bad, cap_bad, tick_bad, len_bad = [], [], [], []
    n_marker = n_cap = n_tick = 0
    l2_points = 0
    len_report = []
    # T16: the expected counts are DERIVED from the source classification, the
    # same way the Layer-1 point total above is.
    n_markers_expected = sum(1 for p in cls["cell_prims"]
                             if type(p).__name__ == "MarkerPrim")
    n_caps_expected = sum(1 for p in cls["cell_prims"]
                          if getattr(p, "role", None) == "L2_CAP")
    n_ticks_expected = sum(1 for p in cls["cell_prims"]
                           if getattr(p, "role", None) == "L2_TICK")
    l2_points_expected = 2 * (n_caps_expected + n_ticks_expected)

    for p, e in zip(page.paths, log):
        role = e["role"]
        if role not in ("L2_MARKER", "L2_CAP", "L2_TICK"):
            continue
        d = e["detail"]
        o_pts = [(x + origin_x, y) for (x, y) in p.pts_td(page.y_flip)]

        if role == "L2_MARKER":
            n_marker += 1
            key_ = (round(d["source_anchor_td"][0], 6), round(d["source_anchor_td"][1], 6))
            sp = None
            for m in src.markers:
                a = src.td(m.anchor)
                if (round(a[0], 6), round(a[1], 6)) == key_:
                    sp = m
                    break
            if sp is None:
                marker_bad.append(f"no source marker at {key_}")
                continue
            scale = r05_layer2._assert_translate_only(sp)
            rel = [(scale * px, -scale * py) for (px, py) in r05_layer2.form_points(sp)]
            anchors = [(o_pts[i][0] - rel[i][0], o_pts[i][1] - rel[i][1])
                       for i in range(len(rel))]
            a0 = anchors[0]
            spread = max(max(abs(a[0] - a0[0]), abs(a[1] - a0[1])) for a in anchors)
            back = inv(aff, a0)
            err = max(abs(back[0] - d["source_anchor_td"][0]),
                      abs(back[1] - d["source_anchor_td"][1]))
            if spread > 1e-6 or err > TOL:
                marker_bad.append(f"{d['form']}: anchor spread {spread:.3e} pt, "
                                  f"inverse error {err:.3e} pt")

        elif role == "L2_CAP":
            n_cap += 1
            l2_points += len(o_pts)
            if len(o_pts) != 2:
                cap_bad.append(f"cap#{e['source_index']} has {len(o_pts)} points")
                continue
            cx = 0.5 * (o_pts[0][0] + o_pts[1][0])
            cy = 0.5 * (o_pts[0][1] + o_pts[1][1])
            back = inv(aff, (cx, cy))
            err = max(abs(back[0] - d["source_centre_td"][0]),
                      abs(back[1] - d["source_centre_td"][1]))
            if err > TOL:
                cap_bad.append(f"cap#{e['source_index']}: centre inverse error {err:.3e}")
            L = math.hypot(o_pts[1][0] - o_pts[0][0], o_pts[1][1] - o_pts[0][1])
            if abs(L - d["emitted_length_pt"]) > 1e-6:
                len_bad.append(f"cap#{e['source_index']}: length {L:.6f} != declared "
                               f"{d['emitted_length_pt']:.6f}")
            len_report.append(("cap", d["source_length_pt"], L,
                               d["source_length_pt"] * abs(aff["sx"])))

        elif role == "L2_TICK":
            n_tick += 1
            l2_points += len(o_pts)
            if len(o_pts) != 2:
                tick_bad.append(f"tick#{e['source_index']} has {len(o_pts)} points")
                continue

            def on_edge(q):
                return (abs(q[0] - frame_td[0]) <= ftol or abs(q[0] - frame_td[2]) <= ftol
                        or abs(q[1] - frame_td[1]) <= ftol or abs(q[1] - frame_td[3]) <= ftol)

            e0, e1 = on_edge(o_pts[0]), on_edge(o_pts[1])
            if e0 == e1:
                tick_bad.append(f"tick#{e['source_index']}: endpoint edge test failed")
                continue
            on = o_pts[0] if e0 else o_pts[1]
            back = inv(aff, on)
            err = max(abs(back[0] - d["source_on_spine_td"][0]),
                      abs(back[1] - d["source_on_spine_td"][1]))
            if err > TOL:
                tick_bad.append(f"tick#{e['source_index']}: on-spine inverse error "
                                f"{err:.3e}")
            L = math.hypot(o_pts[1][0] - o_pts[0][0], o_pts[1][1] - o_pts[0][1])
            if abs(L - d["emitted_length_pt"]) > 1e-6:
                len_bad.append(f"tick#{e['source_index']}: length {L:.6f} != declared "
                               f"{d['emitted_length_pt']:.6f}")
            len_report.append(("tick-" + str(d["subrole"]), d["source_length_pt"], L,
                               d["source_length_pt"] * abs(aff["sx"])))

    checks.append(check(f"{n_markers_expected} marker anchors map back exactly",
                        n_marker == n_markers_expected and not marker_bad,
                        f"n={n_marker} (expected {n_markers_expected}); "
                        f"{marker_bad[:3] or 'all exact'}"))
    checks.append(check(f"{n_caps_expected} caps x 2 + {n_ticks_expected} ticks x 2 = "
                        f"{l2_points_expected} Layer-2 points, each mapping back exactly",
                        n_cap == n_caps_expected and n_tick == n_ticks_expected
                        and l2_points == l2_points_expected
                        and not cap_bad and not tick_bad,
                        f"caps={n_cap} ticks={n_tick} points={l2_points} "
                        f"(expected {n_caps_expected}/{n_ticks_expected}/"
                        f"{l2_points_expected}); "
                        f"{cap_bad[:2] + tick_bad[:2] or 'all exact'}"))
    checks.append(check("cap and tick lengths equal the DECLARED lengths, not the "
                        "affine image", not len_bad,
                        f"{len_bad[:3] or 'all exact'}; "
                        f"sample (kind, source_len, emitted_len, affine_image_len) = "
                        f"{[(k, round(a, 4), round(b, 4), round(c, 4)) for k, a, b, c in len_report[:4]]}"))

    return finish(report_path, checks, {
        "output_pdf": out_pdf,
        "layer1": {"total_points": total, "per_role": dict(per_role),
                   "added": sum(added.values()), "removed": sum(removed.values())},
        "layer2": {"markers": n_marker, "caps": n_cap, "ticks": n_tick,
                   "points": l2_points},
        "length_samples": [{"kind": k, "source_length_pt": round(a, 6),
                            "emitted_length_pt": round(b, 6),
                            "affine_image_length_pt": round(c, 6)}
                           for k, a, b, c in len_report[:12]],
    })


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
