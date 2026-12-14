# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "pikepdf>=10.0",
#   "PyMuPDF>=1.24",
#   "fonttools>=4.50",
#   "pyyaml>=6.0",
#   "numpy>=1.26",
#   "matplotlib>=3.8",
#   "pillow>=10.0",
#   "pycairo>=1.25",
# ]
# ///
"""T26 / Domain-5 small-square discriminator tests.

`tests/test_fig_preflight.py` is FROZEN (it predates the T26 counters), and
`tests/test_reflow_junction.py` is opt-in and needs a real spec, so the
small-square family discriminator gets its own non-opt-in suite here.

Every case drives `fp._stream_ast_diagnostics(pdf, 0, cfg=fp.load_profile(None))`
on a synthetic `re B` fixture and asserts all three T26 counters:
`stroked_bar_rects_count` / `small_square_marker_rects_count` /
`small_square_bar_rects_count`.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

import pikepdf

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "scripts")))
import fig_preflight as fp  # noqa: E402


def _rect_stream(rects) -> bytes:
    """Build a `re B` content stream for `(x0, y0, w, h)` rects.

    `0.5 w` keeps `eff_bar_w` above `bar_stroke_width_pt + line_width_tolerance_pt`
    so every rect is counted in `stroked_bar_rects`.
    """
    parts = [b"0.5 w 0 0 0 RG 0.2 0.4 0.8 rg"]
    for x0, y0, w, h in rects:
        parts.append(f"{x0} {y0} {w} {h} re B".encode("ascii"))
    return b" ".join(parts)


def _write_pdf(path: str, rects) -> str:
    with pikepdf.new() as pdf:
        pg = pdf.add_blank_page(page_size=(200, 160))
        pg.Contents = pdf.make_stream(_rect_stream(rects))
        pdf.save(path)
    return path


class TestDomain5SmallSquareFamily(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="sfp_dom5_")
        self.cfg = fp.load_profile(None)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _counters(self, rects):
        p = _write_pdf(os.path.join(self.tmp, "fixture.pdf"), rects)
        with pikepdf.open(p) as pdf:
            ast = fp._stream_ast_diagnostics(pdf, 0, cfg=self.cfg)
        return (
            int(ast["stroked_bar_rects_count"]),
            int(ast["small_square_marker_rects_count"]),
            int(ast["small_square_bar_rects_count"]),
        )

    # 1. A lone small square is a genuine small bar -- no marker exemption.
    def test_single_small_square_is_a_bar(self) -> None:
        self.assertEqual(self._counters([(20, 20, 6, 6)]), (1, 0, 1))

    # 2. Three small squares on one baseline are a bar row.
    def test_three_sharing_bottom_edge_are_bars(self) -> None:
        self.assertEqual(
            self._counters([(20, 20, 6, 6), (40, 20, 6, 6), (60, 20, 6, 6)]),
            (3, 0, 3),
        )

    # 3. Three small squares sharing NO edge are a scatter-marker cloud.
    def test_three_with_no_shared_edge_are_markers(self) -> None:
        self.assertEqual(
            self._counters([(20, 20, 6, 6), (40, 35, 6, 6), (60, 50, 6, 6)]),
            (0, 3, 0),
        )

    # 4. Grouped bars (2 groups x 2 bars): two baselines, so the old
    #    `len(set(y0s)) == 1` cardinality test exempted all four as markers.
    def test_grouped_bars_are_not_exempted(self) -> None:
        self.assertEqual(
            self._counters(
                [
                    (20, 20, 6, 6),
                    (40, 20, 6, 6),
                    (60, 40, 6, 6),
                    (80, 40, 6, 6),
                ]
            ),
            (4, 0, 4),
        )

    # 5. A three-bar row with 0.1 pt of baseline jitter is still a bar row.
    def test_baseline_jitter_is_still_a_bar_row(self) -> None:
        self.assertEqual(
            self._counters([(20, 20, 6, 6), (40, 20, 6, 6), (60, 20.1, 6, 6)]),
            (3, 0, 3),
        )

    # 6. The shape filter boundary: both rects are stroked bars but neither
    #    passes the small-square candidate rule, so neither T26 counter moves.
    def test_shape_filter_boundary(self) -> None:
        self.assertEqual(self._counters([(20, 20, 9, 9)]), (1, 0, 0))
        self.assertEqual(self._counters([(20, 20, 6, 10)]), (1, 0, 0))

    # 7. The Domain-5 warning names a small bar and stays silent for a cloud.
    def test_domain5_warning_fires_only_for_bars(self) -> None:
        marker = "small square stroked rect(s)"

        p_bar = _write_pdf(os.path.join(self.tmp, "bar.pdf"), [(20, 20, 6, 6)])
        rv_bar = fp.run_verify(p_bar, self.cfg)
        self.assertTrue(
            any(marker in w for w in rv_bar["warnings"]),
            f"expected the small-square bar warning, got {rv_bar['warnings']}",
        )

        p_cloud = _write_pdf(
            os.path.join(self.tmp, "cloud.pdf"),
            [(20, 20, 6, 6), (40, 35, 6, 6), (60, 50, 6, 6)],
        )
        rv_cloud = fp.run_verify(p_cloud, self.cfg)
        self.assertFalse(
            any(marker in w for w in rv_cloud["warnings"]),
            f"marker cloud must not raise the small-square bar warning: {rv_cloud['warnings']}",
        )
        self.assertEqual(rv_cloud["summary"]["small_square_bar_rects_count"], 0)
        self.assertEqual(rv_cloud["summary"]["small_square_marker_rects_count"], 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
