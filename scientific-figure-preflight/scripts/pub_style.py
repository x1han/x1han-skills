# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "matplotlib>=3.8",
#   "pycairo>=1.25",
#   "numpy>=1.26",
# ]
# ///
"""1:1 physical-dimension scientific publication styling and Cairo hybrid PDF/PNG export."""
from __future__ import annotations

import os
from typing import Any, Dict, Mapping, Optional, Tuple

import cairo
import matplotlib as mpl
from matplotlib.backends.backend_cairo import RendererCairo
from matplotlib.backends.backend_mixed import MixedModeRenderer
import numpy as np

MM_TO_INCH: float = 1.0 / 25.4

PANEL_PRESETS_MM: Dict[str, Tuple[float, float]] = {
    "single": (85.0, 65.0),
    "compact": (58.0, 55.0),
    "1.5col": (114.0, 75.0),
    "double": (174.0, 80.0),
}

_PUB_RC_PARAMS: Dict[str, Any] = {
    "font.family": "sans-serif",
    "font.sans-serif": ["Arial", "Helvetica"],
    "font.size": 6.0,
    "axes.titlesize": 8.0,
    "axes.titleweight": "bold",
    "axes.labelsize": 8.0,
    "xtick.labelsize": 7.0,
    "ytick.labelsize": 7.0,
    "legend.fontsize": 7.0,
    "legend.title_fontsize": 7.0,
    "axes.linewidth": 0.5,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "xtick.major.width": 0.5,
    "ytick.major.width": 0.5,
    "xtick.minor.width": 0.5,
    "ytick.minor.width": 0.5,
    "xtick.direction": "out",
    "ytick.direction": "out",
    "xtick.major.size": 3.0,
    "ytick.major.size": 3.0,
    "xtick.minor.size": 1.5,
    "ytick.minor.size": 1.5,
    "xtick.major.pad": 2.0,
    "ytick.major.pad": 2.0,
    "lines.linewidth": 1.0,
    "lines.solid_capstyle": "round",
    "lines.solid_joinstyle": "round",
    "patch.linewidth": 0.0,
    "figure.facecolor": "none",
    "axes.facecolor": "none",
    "savefig.transparent": True,
    "axes.unicode_minus": False,
}


def apply_pub_style(overrides: Optional[Mapping[str, Any]] = None) -> None:
    """Apply fixed 1:1 publication typography, stroke tiers, and transparent-canvas rcParams."""
    params = dict(_PUB_RC_PARAMS)
    if overrides:
        params.update(overrides)
    mpl.rcParams.update(params)


def style_axes_corners(ax: Any) -> Any:
    """Apply crisp projecting caps and miter joins to visible axis spines."""
    for sp in ax.spines.values():
        sp.set_capstyle("projecting")
        sp.set_joinstyle("miter")
    return ax


def style_legend(
    target: Any,
    *,
    title_size: float = 7.0,
    label_size: float = 7.0,
) -> Any:
    """Apply 7 pt Bold title and 7 pt Regular item typography across Legend, Axes, or FigureBase."""
    from matplotlib.axes import Axes
    from matplotlib.figure import FigureBase
    from matplotlib.legend import Legend

    seen_legends: set[int] = set()
    seen_axes: set[int] = set()
    seen_figs: set[int] = set()

    def _apply_to_legend(leg: Any) -> None:
        if leg is None or not isinstance(leg, Legend) or id(leg) in seen_legends:
            return
        seen_legends.add(id(leg))
        title_txt = leg.get_title()
        if title_txt is not None:
            title_txt.set_fontfamily(["Arial", "Helvetica"])
            title_txt.set_fontsize(float(title_size))
            title_txt.set_fontweight("bold")
        for item_txt in leg.get_texts():
            item_txt.set_fontfamily(["Arial", "Helvetica"])
            item_txt.set_fontsize(float(label_size))
            item_txt.set_fontweight("normal")

    def _walk_axes(ax: Any) -> None:
        if ax is None or not isinstance(ax, Axes) or id(ax) in seen_axes:
            return
        seen_axes.add(id(ax))
        _apply_to_legend(ax.get_legend())
        for art in getattr(ax, "artists", ()):
            if isinstance(art, Legend):
                _apply_to_legend(art)
        for child_ax in getattr(ax, "child_axes", ()):
            _walk_axes(child_ax)

    def _walk_fig(fig: Any) -> None:
        if fig is None or not isinstance(fig, FigureBase) or id(fig) in seen_figs:
            return
        seen_figs.add(id(fig))
        for leg in getattr(fig, "legends", ()):
            _apply_to_legend(leg)
        for ax in getattr(fig, "axes", ()):
            _walk_axes(ax)
        for sf in getattr(fig, "subfigs", ()):
            _walk_fig(sf)

    if isinstance(target, Legend):
        _apply_to_legend(target)
    elif isinstance(target, Axes):
        _walk_axes(target)
    elif isinstance(target, FigureBase):
        _walk_fig(target)
    else:
        raise TypeError(f"style_legend() expects Legend, Axes, or FigureBase, got {type(target).__name__}")
    return target


class HybridRendererCairo(RendererCairo):
    """Cairo vector renderer pairing lossless high-DPI MixedModeRenderer raster layers."""

    def __init__(self, dpi: float = 72.0, *, raster_dpi: float = 600.0) -> None:
        super().__init__(dpi)
        self.raster_dpi = float(raster_dpi)

    def option_image_nocomposite(self) -> bool:
        return False

    def get_image_magnification(self) -> float:
        return self.raster_dpi / float(self.dpi)

    def draw_image(self, gc: Any, x: float, y: float, im: np.ndarray) -> None:
        if im.size == 0:
            return
        rgba = im[::-1]
        if np.issubdtype(rgba.dtype, np.floating):
            rgba = np.clip(np.round(rgba * 255.0), 0, 255).astype(np.uint8)
        else:
            rgba = np.asarray(rgba, dtype=np.uint8)
        if rgba.ndim == 2:
            rgba = np.stack([rgba, rgba, rgba, np.full_like(rgba, 255)], axis=2)
        elif rgba.shape[2] == 3:
            alpha = np.full(rgba.shape[:2] + (1,), 255, dtype=np.uint8)
            rgba = np.concatenate([rgba, alpha], axis=2)
        a16 = rgba[:, :, 3].astype(np.uint16)
        r32 = ((rgba[:, :, 0].astype(np.uint16) * a16 + 127) // 255).astype(np.uint32)
        g32 = ((rgba[:, :, 1].astype(np.uint16) * a16 + 127) // 255).astype(np.uint32)
        b32 = ((rgba[:, :, 2].astype(np.uint16) * a16 + 127) // 255).astype(np.uint32)
        a32 = a16.astype(np.uint32)
        im_argb = np.ascontiguousarray(
            (a32 << 24) | (r32 << 16) | (g32 << 8) | b32,
            dtype=np.uint32,
        )
        surface = cairo.ImageSurface.create_for_data(
            im_argb.ravel().data,
            cairo.FORMAT_ARGB32,
            im_argb.shape[1],
            im_argb.shape[0],
            im_argb.shape[1] * 4,
        )
        ctx = gc.ctx
        scale = float(self.dpi) / self.raster_dpi
        y_top = self.height - float(y) - im_argb.shape[0] * scale
        ctx.save()
        ctx.translate(float(x), float(y_top))
        ctx.scale(scale, scale)
        ctx.set_source_surface(surface, 0.0, 0.0)
        ctx.paint()
        ctx.restore()


def save_paired_panel(
    fig: Any,
    out_dir: str,
    stem: str,
    *,
    raster_dpi: int = 600,
    png_dpi: int = 300,
) -> Tuple[str, str]:
    """Export paired 1:1 Cairo PDF (transparent, 600 dpi Flate raster layers) and 300 dpi white PNG."""
    os.makedirs(out_dir, exist_ok=True)
    pdf_path = os.path.join(out_dir, f"{stem}.pdf")
    png_path = os.path.join(out_dir, f"{stem}.png")

    orig_dpi = fig.dpi
    orig_layout = fig.get_layout_engine()
    orig_fc = fig.patch.get_facecolor()
    orig_alpha = fig.patch.get_alpha()

    try:
        fig.dpi = 72.0
        w_in, h_in = fig.get_size_inches()
        with open(pdf_path, "wb") as fh:
            surface = cairo.PDFSurface(fh, float(w_in) * 72.0, float(h_in) * 72.0)
            try:
                vr = HybridRendererCairo(72.0, raster_dpi=float(raster_dpi))
                ctx = cairo.Context(surface)
                vr.set_context(ctx)
                mr = MixedModeRenderer(fig, w_in, h_in, float(raster_dpi), vr)
                fig.draw(mr)
                ctx.show_page()
            finally:
                surface.finish()

        fig.set_layout_engine("none")
        fig.patch.set_facecolor("#FFFFFF")
        fig.patch.set_alpha(1.0)
        fig.savefig(
            png_path,
            dpi=png_dpi,
            backend="cairo",
            transparent=False,
            facecolor="#FFFFFF",
        )
    finally:
        fig.dpi = orig_dpi
        fig.set_layout_engine("none" if orig_layout is None else orig_layout)
        fig.patch.set_facecolor(orig_fc)
        fig.patch.set_alpha(orig_alpha)

    return pdf_path, png_path
