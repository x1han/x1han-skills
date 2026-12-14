# Upstream 1:1 Scientific Plotting Export Guide (Matplotlib Cairo Hybrid & R `cairo_pdf`)

Generate **1:1 physical-dimension single-panel PDFs** (at exact target Adobe Illustrator width/height in mm) alongside paired 300 dpi PNG previews so placing any panel in Illustrator works at **100% scale** with zero downscaling degradation, intact editable text boxes, discrete `[0.25, 0.5, 0.75, 1.0] pt` stroke tiers (`0.25 pt` light-print floor, greenfield `0.5/1.0 pt` defaults in `pub_style.py`), `0 pt` bar outlines, outward `3.0/1.5 pt` ticks, and fixed `12/8/7/6 pt` Arial typography.

---

## Gate 0: Pure-WinAnsi & Editability Rules (Applies to Python & R)

1. **Never use `$...$` `mathtext` (Python) or `expression()`/`plotmath` (R) on normal titles, axis labels, ticks, or stats**: `mathtext` emits per-glyph `Td`/`Tm` positioning steps that shatter strings into single-character boxes in Illustrator.
2. **Never use Matplotlib's default `pdf` backend (`pdf.fonttype = 42`)**: even on plain ASCII text, Matplotlib's native `backend_pdf` emits `Type0 /Identity-H` with per-glyph `TJ` float micro-kerning arrays (`[2B, 0.3488, ...]`), which Illustrator splits into separate text frames. Always export via **Cairo** (`HybridRendererCairo` in Python via `scripts/pub_style.py`, `grDevices::cairo_pdf` in R).
3. **Keep axis/panel text pure `WinAnsi` where possible (`axes.unicode_minus=False`)**: pure ASCII + WinAnsi characters serialize as single editable `/TrueType /WinAnsiEncoding` `Tj` runs.
4. **Dual-Track Rule for Non-WinAnsi Symbols (`Δ`, `μ`, `≥`, `log₂`, `μ̂`)**:
   - **Track A (Cleanest Illustrator Editing — Recommended)**: Keep upstream labels pure ASCII/WinAnsi (e.g., `"d"`, `"u"`, `">="`, `"log2"`) and apply final Greek letters, subscripts, or diacritics directly inside Adobe Illustrator.
   - **Track B (Standalone Readability + Stage 2 Auto-Consolidation)**: Write native UTF-8 Unicode (`Δ`, `μ`, `≥`) directly WITHOUT `$...$` `mathtext`; Cairo preserves exact `hmtx` glyph widths. When a run switches mid-line between `WinAnsi` and `Type0 /Identity-H` or embeds Unicode combining marks (`Mn`), `gate` / `run` Stage 2 consolidates the run into one `Type0 /Identity-H` font (adding `/CIDToGIDMap /Identity`) and extracts combining `Mn` marks into separate centered overlay `BT` blocks.
5. **Never stamp final panel labels or footnotes with `PyMuPDF.insert_text()`**: PyMuPDF embeds `/Type0` fonts missing `/CIDToGIDMap` with truncated integer `/W` widths, triggering Illustrator fragmentation (`Error` in Gate 1). Compose multi-panel plates (`A`, `B`, `C` at `12 pt` Bold) in Illustrator or via `fig_preflight.py compose` (which renders labels cleanly via `pycairo`).
6. **Cross-`BT` `<= 0.25 em` Detection Boundary (Gate 1 vs Gate 2)**: Gate 1 catches within-`BT` `Td`/`Tm` stepping (`< 1.5 em`), `TJ` micro-kerning arrays, `Type0 /W` mismatches, and cross-`BT` single-character span runs (`0.25–0.55 em`) via `page.get_text("dict")`. Because PyMuPDF `get_text("dict")` merges glyphs spaced `<= 0.25 em` across separate `BT...ET` blocks into single multi-character spans (`len > 1`), any tool emitting tight `<= 0.25 em` cross-`BT` splits (with valid `/W` widths) must still be confirmed via Gate 2 Illustrator double-click inspection.

---

## 1. Matplotlib (Python) Standard 1:1 Setup (`scripts/pub_style.py`)

Import `scripts/pub_style.py` directly rather than duplicating `rcParams`. **Never bypass `save_paired_panel()` by calling `fig.savefig(..., format="pdf")` directly**: `fig.savefig()` uses Matplotlib's stock `RendererCairo` (skipping `HybridRendererCairo` `600 dpi` mixed-mode rasterization) or `backend_pdf` (`TJ` micro-kerning splits). `pub_style.py` configures:
- **Typography**: `Arial` / `Helvetica`, `font.size=6.0`, `axes.titlesize=8.0` (`bold`), `axes.labelsize=8.0`, `xtick/ytick.labelsize=7.0`, `legend.fontsize=7.0`, `legend.title_fontsize=7.0`.
- **Strokes & Spines**: `axes.linewidth=0.5`, top/right spines hidden, outward ticks (`3.0 pt` major, `1.5 pt` minor, `0.5 pt` width, `2.0 pt` pad), `lines.linewidth=1.0` with round cap/join, `patch.linewidth=0.0` (unstroked `0 pt` bars).
- **Canvas & Export**: `figure.facecolor="none"`, `axes.facecolor="none"`, `savefig.transparent=True`, `axes.unicode_minus=False`, and `HybridRendererCairo` + `MixedModeRenderer` so `rasterized=True` layers embed at lossless `600 dpi` (`FlateDecode`) while text/axes stay pure vector.

```python
import os
import sys
import numpy as np
import matplotlib.pyplot as plt

sys.path.insert(0, os.path.join("<skill_dir>", "scripts"))
from pub_style import (
    MM_TO_INCH,
    PANEL_PRESETS_MM,
    apply_pub_style,
    save_paired_panel,
    style_axes_corners,
    style_legend,
)

apply_pub_style()

# Standard 1:1 presets in PANEL_PRESETS_MM:
# - "compact": (58.0, 55.0)
# - "single":  (85.0, 65.0)
# - "1.5col":  (114.0, 75.0)
# - "double":  (174.0, 80.0)
w_mm, h_mm = PANEL_PRESETS_MM["single"]
fig, ax = plt.subplots(
    figsize=(w_mm * MM_TO_INCH, h_mm * MM_TO_INCH),
    layout="constrained",
)
style_axes_corners(ax)

# Threshold / secondary / data layers (strictly <= 1.0 pt)
ax.axhline(0.0, lw=0.5, color="#4D4D4D", dashes=(3.0, 2.0), zorder=1)
ax.scatter(x, y, s=3.0**2, alpha=0.6, rasterized=True, zorder=2)  # 600 dpi Flate via HybridRendererCairo
ax.plot(x_fit, y_fit, lw=1.0, color="#B40426", solid_joinstyle="round", zorder=3)

# Pure WinAnsi labels (NO $...$ mathtext!)
ax.set_title("Subpanel title")
ax.set_xlabel("Feature score")
ax.set_ylabel("Response level")
# Matplotlib lacks a global legend.title_fontweight rcParam; style_legend() locks 7 pt Bold title
# and 7 pt Regular item text across Legend, Axes (incl. inset child_axes), and FigureBase/subfigs
# without overriding custom text colors:
# ax.legend(title="Group")
# style_legend(fig)
ax.text(0.05, 0.92, "P = 1.2e-4", transform=ax.transAxes, fontsize=6.0)

# Exports <stem>.pdf (72 pt/in Cairo vector + 600 dpi Flate raster) and frozen-layout <stem>.png (300 dpi white bg)
save_paired_panel(fig, out_dir="out_panels", stem="panel_a", raster_dpi=600, png_dpi=300)
```

> **Notes**:
> - Omit `bbox_inches="tight"` when exact 1:1 physical canvas dimensions are required; `layout="constrained"` preserves exact millimeter slot sizing.
> - For full-frame heatmaps, re-enable top/right spines (`ax.spines["top"].set_visible(True); ax.spines["right"].set_visible(True)`) and call `style_axes_corners(ax)` afterwards.
> - Always pass `edgecolor="none", linewidth=0` on `ax.bar(...)` / `ax.barh(...)` and run `fig_preflight.py gate <panel>.pdf --in-place --strict-fixed-style --single-panel --png <panel>.png --output <report>.json` before Illustrator handoff to strip Matplotlib's hidden zero-area `B`-tick under-bars only when all Domain 1–8 checks pass.

---

## 2. R (`ggplot2` + `cairo_pdf`) Standard 1:1 Setup

> **Verification Scope**: The R `ggplot2 + cairo_pdf` template below passed static inspection only and has **not** been executed in an R runtime. Before batch R plotting, generate one smoke-test panel and run `fig_preflight.py verify --strict-fixed-style --single-panel` to confirm `Arial` font availability (avoiding silent `DejaVu Sans` fallback on non-Windows hosts) and stroke-width alignment.

Use `grDevices::cairo_pdf` with exact millimeter dimensions, unstroked `0 pt` bars (`colour = NA`), pure-WinAnsi labels (avoid `plotmath`/`expression()` on normal ticks and labels), and `pt / (ggplot2::.pt * 0.75)` to map exact PDF stroke points (`grid`/`cairo_pdf` define `lwd = 1` as `0.75 pt`):

```r
library(ggplot2)

.gg_lwd <- function(pt) pt / (ggplot2::.pt * 0.75)

theme_pub <- function(title_size = 8, axis_size = 8, tick_size = 7) {
  theme_classic(base_size = tick_size, base_family = "Arial") +
    theme(
      panel.border = element_blank(),
      plot.title = element_text(size = title_size, face = "bold", colour = "black"),
      axis.title = element_text(size = axis_size, colour = "black"),
      axis.text.x = element_text(size = tick_size, colour = "black", margin = margin(t = 2.0, unit = "pt")),
      axis.text.y = element_text(size = tick_size, colour = "black", margin = margin(r = 2.0, unit = "pt")),
      axis.line = element_line(linewidth = .gg_lwd(0.5), colour = "#000000", lineend = "square"),
      axis.ticks = element_line(linewidth = .gg_lwd(0.5), colour = "#000000"),
      axis.ticks.length = grid::unit(3.0, "pt"),
      legend.title = element_text(size = tick_size, face = "bold", colour = "black"),
      legend.text = element_text(size = tick_size, colour = "black"),
      legend.background = element_rect(fill = NA, colour = NA),
      legend.key = element_rect(fill = NA, colour = NA),
      panel.background = element_rect(fill = NA, colour = NA),
      plot.background = element_rect(fill = NA, colour = NA)
    )
}
# Gate 0 Pure-WinAnsi Rules in R:
# - Use plain ASCII / WinAnsi strings in labs(...) and scale_*_*(labels = ...) instead of expression()/bquote().
# - Keep minus signs ASCII "-" unless native UTF-8 minus/Greek symbols are intentionally placed under Track B.
# - Fixed discrete widths in R layers:
#   * Bar charts: geom_col(colour = NA, linewidth = 0)
#   * Primary data curves: geom_line(linewidth = .gg_lwd(1.0))
#   * Threshold reference lines: geom_hline(..., linewidth = .gg_lwd(0.5), colour = "#4D4D4D", linetype = "dashed")
#   * Weak paired connectors / grids (light-print boundary 0.25 pt; secondary highlights 0.75 pt): linewidth = .gg_lwd(0.25)

save_paired_r <- function(plot_obj, out_dir, stem, width_mm = 85, height_mm = 65) {
  dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
  ggsave(file.path(out_dir, paste0(stem, ".pdf")), plot_obj,
         device = cairo_pdf, width = width_mm, height = height_mm, units = "mm", bg = "transparent")
  ggsave(file.path(out_dir, paste0(stem, ".png")), plot_obj,
         dpi = 300, width = width_mm, height = height_mm, units = "mm", bg = "white")
}
```

### Dense Scatter Layer in `ggplot2`

Use `ggrastr::geom_point_rast(size = 0.6, alpha = 0.6, raster.dpi = 600)` so only the dense scatter layer embeds as lossless `600 dpi` raster while all axes and text stay pure vector.

---

## 3. Color Space & Adobe Illustrator Working Rules

- Export strictly in **sRGB (`DeviceRGB` + `DeviceGray` for black/gray lines and text)** unless a publisher explicitly requires final CMYK press proofs.
- Never mix `DeviceRGB` and colored `DeviceCMYK` objects in one PDF. Pure-K CMYK (`0 0 0 K`) is converted losslessly to `DeviceGray` in Stage 1, and chromatic CMYK vectors + `/DeviceCMYK`/`/ICCBased`/`/Indexed` raster images (with `/SMask` preserved) are converted to sRGB in Stage 2 (`gate` / `run`); still prefer pure sRGB directly at source.
- Keep Illustrator working space on `File > Document Color Mode > RGB Color` and place panels at **100% scale**.
