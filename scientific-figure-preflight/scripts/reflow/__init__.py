"""Vendored reflow-panel engine (v2.0).

The engine modules (`r00_spec`, `r00b_probe`, `r01_extract` ... `r08_audit`,
`v01_marker_integrity` ... `v06_frame_placement`, `vcommon`, `reflow_panel`)
import each other as TOP-LEVEL modules (`import r01_extract`), because that is
how they were written and they must stay byte-identical to the verified
prototype.  Importing this package puts its own directory on `sys.path` so
those sibling imports resolve.

`fig_preflight.py` imports this package LAZILY, inside the `reflow-panel`
handler only.  Nothing here runs at `fig_preflight` import time, so a missing
or broken `scripts/reflow/` cannot regress the preflight tool or its tests.
"""
from __future__ import annotations

import os
import sys

# `__file__` is absolute for imported modules on every supported CPython, but
# `abspath` costs nothing and removes the assumption.
_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
if _PKG_DIR not in sys.path:
    sys.path.insert(0, _PKG_DIR)

__all__ = [
    "r00_spec",
    "r00b_probe",
    "r01_extract",
    "r02_classify",
    "r03_affine",
    "r04_layer1",
    "r05_layer2",
    "r06_layer3",
    "r07_emit",
    "r08_audit",
    "reflow_panel",
    "vcommon",
    "v01_marker_integrity",
    "v02_stroke_audit",
    "v03_text_audit",
    "v04_datacoord_parity",
    "v05_render_compare",
    "v06_frame_placement",
]
