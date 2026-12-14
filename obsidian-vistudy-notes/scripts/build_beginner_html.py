#!/usr/bin/env python3
"""Build one beginner-friendly single-file HTML page from one input note.

This script is intentionally dependency-free. Run it with one Markdown file:

  python3 build_beginner_html.py "1.机器学习基础 - 学习日记.md"

It writes only the same-stem `.html` file for that input, with:
  - left navigation
  - clean reading layout
  - curated beginner sections
  - built-in HTML/CSS concept diagrams for key terms
"""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path

from study_diagrams import concept_diagram, diagram_for, zscore_formula_html

BASE = Path(__file__).resolve().parent

PAGE_CONFIG = {
    "1.机器学习基础 - 学习日记.md": (
        "diary",
        "机器学习基础：学习日记",
        "持续整理机器学习基础的学习路线、图解、公式和易混点。",
    ),
    "2.机器学习基础 - 总体笔记.md": (
        "overall",
        "机器学习基础：知识地图",
        "从生物数据表示，到梯度学习，再到概率推断。",
    ),
}


def beginner_page(title: str, subtitle: str, sections: list[dict[str, str]]) -> str:
    links = "".join(
        f'<a class="nav-l2" href="#{s["id"]}">{html.escape(s["title"])}</a>'
        for s in sections
    )
    body = "\n".join(
        f'''<section id="{s["id"]}" class="section">
  <h2>{html.escape(s["title"])}</h2>
  {s["html"]}
</section>'''
        for s in sections
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <style>
    :root {{ --bg:#f7f8f6; --surface:#ffffff; --surface-2:#f2f6f6; --fg:#22313a; --muted:#667784; --border:#d9e1e5; --accent:#3f7f7d; --accent-2:#c48639; --success:#4f8a5f; --warning:#c48639; --shadow:0 10px 30px rgba(30,45,55,.08); --font-body:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",Arial,sans-serif; --font-display:var(--font-body); --font-mono:ui-monospace,"SFMono-Regular",Consolas,monospace; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:var(--font-body); color:var(--fg); background:var(--bg); line-height:1.72; }}
    .shell {{ display:grid; grid-template-columns:280px minmax(0,1fr); min-height:100vh; }}
    .study-nav, aside {{ position:sticky; top:0; height:100vh; overflow:auto; border-right:1px solid var(--border); background:var(--surface); padding:24px 18px; }}
    aside h1 {{ font-size:18px; line-height:1.35; margin:0 0 8px; }}
    aside p {{ color:var(--muted); font-size:13px; margin:0 0 18px; }}
    aside a {{ display:block; color:#31546b; text-decoration:none; padding:7px 8px; border-radius:7px; font-size:14px; }}
    aside a:hover {{ background:#edf5f5; }}
    main {{ max-width:980px; padding:42px 48px 80px; }}
    .hero {{ background:linear-gradient(135deg,var(--surface),var(--surface-2)); border:1px solid var(--border); border-left:5px solid var(--accent); border-radius:14px; padding:26px 28px; margin-bottom:24px; box-shadow:var(--shadow); }}
    .hero h1 {{ font-size:34px; line-height:1.2; margin:0 0 12px; }}
    .hero p {{ font-size:18px; color:var(--muted); margin:0; }}
    .section {{ background:var(--surface); border:1px solid var(--border); border-left:4px solid rgba(63,127,125,.36); border-radius:12px; padding:24px 26px; margin:20px 0; box-shadow:var(--shadow); }}
    h2 {{ font-size:27px; margin:4px 0 14px; line-height:1.25; }}
    h3 {{ font-size:20px; margin:20px 0 8px; }}
    code {{ background:#eef3f5; padding:2px 5px; border-radius:5px; }}
    pre, .formula {{ background:#f5f8fa; border:1px solid #dbe5e9; border-radius:10px; padding:14px 16px; overflow:auto; }}
    .formula.math-display {{ text-align:center; font-size:22px; font-weight:700; color:#22313a; }}
    .formula.math-display math {{ font-family:"Cambria Math","STIX Two Math","Times New Roman",serif; }}
    .note {{ border-left:4px solid var(--warning); background:#fff8ee; padding:12px 14px; border-radius:8px; }}
    .visual-panel, .diagram {{ margin:16px 0; border:1px solid var(--border); border-radius:12px; background:linear-gradient(180deg,#ffffff,#f8fbfb); padding:12px; }}
    .visual-panel svg, .diagram svg {{ width:100%; height:auto; display:block; }}
    .flow-wrap {{ display:flex; align-items:center; justify-content:center; gap:10px; flex-wrap:wrap; min-height:120px; padding:18px; }}
    .flow-node {{ min-width:120px; min-height:54px; border:2px solid #9aa; border-radius:14px; display:flex; align-items:center; justify-content:center; flex-direction:column; font-weight:700; background:#f8fbfc; }}
    .flow-node span {{ font-size:.82em; font-weight:500; color:var(--muted); margin-top:2px; }}
    .flow-arrow {{ color:#31546b; font-size:24px; font-weight:700; line-height:1; }}
    .flow-node.teal {{ background:#e8f2f2; border-color:#6aa3a0; }}
    .flow-node.blue {{ background:#eef0fb; border-color:#7c8ed8; }}
    .flow-node.amber {{ background:#fff1df; border-color:#d59b55; }}
    .flow-node.purple {{ background:#f4eafa; border-color:#b684ce; }}
    .flow-node.green {{ background:#eaf5e7; border-color:#83b56f; }}
    .flow-formula {{ flex-basis:100%; text-align:center; margin-top:8px; color:#26343d; font-weight:700; }}
    .flow-stack {{ display:grid; gap:14px; padding:16px; }}
    .flow-row {{ display:flex; align-items:center; justify-content:center; gap:10px; flex-wrap:wrap; }}
    .flow-title {{ min-width:92px; font-weight:800; color:#31546b; text-align:right; }}
    .flow-chip {{ min-width:116px; min-height:48px; border:2px solid #9aa; border-radius:10px; display:flex; align-items:center; justify-content:center; text-align:center; padding:8px 10px; font-weight:700; background:#f8fbfc; }}
    .flow-chip.small {{ min-width:96px; font-size:14px; }}
    .flow-chip.red {{ background:#fff0f0; border-color:#d65f5f; color:#914141; }}
    .flow-chip.blue {{ background:#eef0fb; border-color:#7c8ed8; }}
    .flow-chip.green {{ background:#eaf5e7; border-color:#83b56f; }}
    .flow-chip.amber {{ background:#fff1df; border-color:#d59b55; }}
    .flow-note {{ text-align:center; color:#26343d; font-weight:800; }}
    .concept-plot {{ position:relative; min-height:240px; overflow:hidden; border-radius:10px; background:linear-gradient(180deg,#fff,#fbfdfe); }}
    .gradient-plot .axis-x {{ position:absolute; left:12%; right:10%; bottom:46px; height:2px; background:#cbd8de; }}
    .gradient-plot .axis-y {{ position:absolute; left:12%; top:38px; bottom:46px; width:2px; background:#cbd8de; }}
    .gradient-plot .axis-label-x {{ position:absolute; right:10%; bottom:22px; color:#667784; font-size:13px; font-weight:700; }}
    .gradient-plot .axis-label-y {{ position:absolute; left:16px; top:54px; color:#667784; font-size:13px; font-weight:700; }}
    .gradient-plot .curve-seg {{ position:absolute; height:6px; background:#47708a; border-radius:999px; transform-origin:left center; }}
    .gradient-plot .seg1 {{ left:20%; top:116px; width:80px; transform:rotate(38deg); }}
    .gradient-plot .seg2 {{ left:32%; top:158px; width:98px; transform:rotate(18deg); }}
    .gradient-plot .seg3 {{ left:47%; top:182px; width:98px; transform:rotate(-18deg); }}
    .gradient-plot .seg4 {{ left:62%; top:154px; width:92px; transform:rotate(-38deg); }}
    .gradient-plot .current-dot, .gradient-plot .next-dot {{ position:absolute; width:18px; height:18px; border-radius:50%; border:3px solid #fff; box-shadow:0 1px 4px rgba(30,45,55,.25); z-index:3; }}
    .gradient-plot .current-dot {{ left:70%; top:96px; background:#d65f5f; }}
    .gradient-plot .next-dot {{ left:58%; top:144px; background:#3f7f7d; }}
    .gradient-plot .grad-arrow, .gradient-plot .neg-grad-arrow {{ position:absolute; z-index:4; padding:3px 7px; border-radius:999px; font-size:14px; font-weight:800; background:#fff; box-shadow:0 1px 4px rgba(30,45,55,.12); white-space:nowrap; }}
    .gradient-plot .grad-arrow {{ left:72%; top:60px; color:#d65f5f; }}
    .gradient-plot .neg-grad-arrow {{ left:46%; top:118px; color:#3f7f7d; }}
    .gradient-plot .valley-label {{ position:absolute; left:43%; bottom:48px; color:#31546b; font-size:13px; font-weight:800; }}
    .gaussian-svg {{ display:block; width:100%; max-width:980px; height:auto; aspect-ratio:1100 / 650; margin:0 auto; }}
    .plot-label {{ position:absolute; left:16px; right:16px; text-align:center; color:#26343d; font-weight:700; }}
    .plot-label.top {{ top:14px; }}
    .plot-label.bottom {{ bottom:10px; }}
    .svg-study {{ display:block; width:100%; max-width:980px; height:auto; margin:0 auto; }}
    .visual-caption {{ margin:8px 4px 2px; color:var(--muted); font-size:14px; text-align:center; }}
    .mini-table, .symbol-table, .comparison-table {{ width:100%; border-collapse:collapse; margin:16px 0; font-size:15px; }}
    .mini-table th, .mini-table td, .symbol-table th, .symbol-table td, .comparison-table th, .comparison-table td {{ border:1px solid var(--border); padding:10px 12px; vertical-align:top; }}
    .mini-table th, .symbol-table th, .comparison-table th {{ background:#eef5f5; color:#31546b; text-align:left; }}
    .module-grid, .cards {{ display:grid; grid-template-columns:repeat(3,1fr); gap:12px; margin:16px 0; }}
    .module, .card {{ border:1px solid var(--border); border-radius:10px; padding:14px; background:#fcfefe; box-shadow:0 1px 0 rgba(30,45,55,.03); }}
    .module strong, .card strong {{ display:block; margin-bottom:6px; }}
    @media (max-width:860px) {{ .shell {{ display:block; }} aside {{ position:relative; height:auto; border-right:0; border-bottom:1px solid var(--border); }} main {{ padding:28px 18px 60px; }} .module-grid, .cards {{ grid-template-columns:1fr; }} }}
  </style>
</head>
<body>
  <div class="shell page">
    <aside class="study-nav"><h1>{html.escape(title)}</h1><p>{html.escape(subtitle)}</p><nav>{links}</nav></aside>
    <main class="container"><div class="hero"><h1>{html.escape(title)}</h1><p>{html.escape(subtitle)}</p></div>{body}</main>
  </div>
</body>
</html>"""


def strip_frontmatter(text: str) -> str:
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            return text[end + 5 :].lstrip()
    return text


def slugify(title: str, used: set[str]) -> str:
    raw = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", title.lower()).strip("-")
    slug = raw or "section"
    base = slug
    i = 2
    while slug in used:
        slug = f"{base}-{i}"
        i += 1
    used.add(slug)
    return slug


def inline_markup(text: str) -> str:
    text = html.escape(text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    return text


def render_formula_latex(src: str) -> str:
    """Render display math as readable browser-native HTML without external JS."""
    return '<div class="formula math-display">' + inline_markup(src.strip()) + "</div>"


def is_table_separator(line: str) -> bool:
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    return bool(cells) and all(re.match(r"^:?-{3,}:?$", c) for c in cells)


def split_table_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def render_table(rows: list[str]) -> str:
    if len(rows) < 2 or not is_table_separator(rows[1]):
        return ""
    header = split_table_row(rows[0])
    body = [split_table_row(row) for row in rows[2:]]
    parts = ['<table class="comparison-table">']
    parts.append("<tr>" + "".join(f"<th>{inline_markup(cell)}</th>" for cell in header) + "</tr>")
    for row in body:
        if len(row) < len(header):
            row = row + [""] * (len(header) - len(row))
        parts.append("<tr>" + "".join(f"<td>{inline_markup(cell)}</td>" for cell in row[: len(header)]) + "</tr>")
    parts.append("</table>")
    return "\n".join(parts)


def markdown_to_html(md: str) -> tuple[list[tuple[int, str, str]], str]:
    """Small Markdown subset sufficient for these notes."""
    lines = strip_frontmatter(md).splitlines()
    used: set[str] = set()
    nav: list[tuple[int, str, str]] = []
    out: list[str] = []
    in_code = False
    code_buf: list[str] = []
    para: list[str] = []
    in_ul = False
    in_math = False
    math_buf: list[str] = []
    table_buf: list[str] = []

    def flush_para() -> None:
        nonlocal para
        if para:
            out.append("<p>" + inline_markup(" ".join(para).strip()) + "</p>")
            para = []

    def close_ul() -> None:
        nonlocal in_ul
        if in_ul:
            out.append("</ul>")
            in_ul = False

    def flush_table() -> None:
        nonlocal table_buf
        if table_buf:
            rendered = render_table(table_buf)
            if rendered:
                out.append(rendered)
            else:
                out.extend("<p>" + inline_markup(row) + "</p>" for row in table_buf)
            table_buf = []

    for line in lines:
        if line.startswith("```"):
            flush_table()
            if in_code:
                out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
                code_buf = []
                in_code = False
            else:
                flush_para()
                close_ul()
                in_code = True
            continue
        if in_code:
            code_buf.append(line)
            continue

        if line.strip() == "$$":
            flush_para()
            close_ul()
            flush_table()
            if in_math:
                out.append(render_formula_latex("\n".join(math_buf)))
                math_buf = []
                in_math = False
            else:
                in_math = True
            continue
        if in_math:
            math_buf.append(line)
            continue

        if line.strip().startswith("|") and line.strip().endswith("|"):
            flush_para()
            close_ul()
            table_buf.append(line)
            continue

        if not line.strip():
            flush_para()
            close_ul()
            flush_table()
            continue

        m = re.match(r"^(#{1,4})\s+(.+)$", line)
        if m:
            flush_para()
            close_ul()
            flush_table()
            level = len(m.group(1))
            title = re.sub(r"\s*<!--.*?-->\s*", "", m.group(2)).strip()
            sid = slugify(title, used)
            nav.append((level, title, sid))
            out.append(f'<section id="{sid}" class="section level-{level}">')
            out.append(f"<h{min(level, 3)}>{inline_markup(title)}</h{min(level, 3)}>")
            continue

        if line.startswith("> "):
            flush_para()
            close_ul()
            flush_table()
            out.append('<div class="module note">' + inline_markup(line[2:].strip()) + "</div>")
            continue

        if re.match(r"^\s*[-*]\s+", line):
            flush_para()
            flush_table()
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            item = re.sub(r"^\s*[-*]\s+", "", line)
            out.append("<li>" + inline_markup(item) + "</li>")
            continue

        para.append(line.strip())

    flush_para()
    close_ul()
    flush_table()
    if in_code:
        out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
    if in_math:
        out.append(render_formula_latex("\n".join(math_buf)))

    # Add concept diagrams after selected h2 sections.
    html_text = "\n".join(out)
    for level, title, sid in nav:
        if level == 2:
            marker = f'<h2>{inline_markup(title)}</h2>'
            idx = html_text.find(marker)
            if idx != -1:
                chunk = html_text[idx : idx + 1200]
                diagram = diagram_for(title, chunk)
                if diagram and diagram not in html_text[idx : idx + 1500]:
                    html_text = html_text.replace(marker, marker + "\n" + diagram, 1)

    html_text = html_text.replace('<section id="', '</section>\n<section id="', 1)
    if html_text.startswith("</section>"):
        html_text = html_text[len("</section>\n") :]
    html_text += "\n</section>"
    return nav, html_text


def page(title: str, subtitle: str, md: str) -> str:
    nav, content = markdown_to_html(md)
    links = []
    for level, item_title, sid in nav:
        if level <= 2:
            links.append(f'<a class="nav-l{level}" href="#{sid}">{html.escape(item_title)}</a>')
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <style>
    :root {{ --bg:#f7f8f6; --surface:#ffffff; --surface-2:#f2f6f6; --fg:#22313a; --muted:#667784; --border:#d9e1e5; --accent:#3f7f7d; --accent-2:#c48639; --success:#4f8a5f; --warning:#c48639; --shadow:0 10px 30px rgba(30,45,55,.08); --font-body:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",Arial,sans-serif; --font-display:var(--font-body); --font-mono:ui-monospace,"SFMono-Regular",Consolas,monospace; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:var(--font-body); color:var(--fg); background:var(--bg); line-height:1.72; }}
    .shell {{ display:grid; grid-template-columns:280px minmax(0,1fr); min-height:100vh; }}
    .study-nav, aside {{ position:sticky; top:0; height:100vh; overflow:auto; border-right:1px solid var(--border); background:var(--surface); padding:24px 18px; }}
    aside h1 {{ font-size:18px; line-height:1.35; margin:0 0 8px; }}
    aside p {{ color:var(--muted); font-size:13px; margin:0 0 18px; }}
    aside a {{ display:block; color:#31546b; text-decoration:none; padding:6px 8px; border-radius:7px; font-size:14px; }}
    aside a.nav-l1 {{ font-weight:700; }}
    aside a.nav-l2 {{ padding-left:18px; color:#496879; }}
    aside a:hover {{ background:#edf5f5; }}
    main {{ max-width:980px; padding:42px 48px 80px; }}
    .hero {{ background:linear-gradient(135deg,var(--surface),var(--surface-2)); border:1px solid var(--border); border-left:5px solid var(--accent); border-radius:14px; padding:26px 28px; margin-bottom:24px; box-shadow:var(--shadow); }}
    .hero h1 {{ font-size:34px; line-height:1.2; margin:0 0 12px; }}
    .hero p {{ font-size:18px; color:var(--muted); margin:0; }}
    .section {{ background:var(--surface); border:1px solid var(--border); border-left:4px solid rgba(63,127,125,.36); border-radius:12px; padding:24px 26px; margin:20px 0; box-shadow:var(--shadow); }}
    h1, h2, h3 {{ line-height:1.25; }}
    h2 {{ font-size:27px; margin:4px 0 14px; }}
    h3 {{ font-size:20px; margin:20px 0 8px; }}
    code {{ background:#eef3f5; padding:2px 5px; border-radius:5px; }}
    pre {{ background:#f5f8fa; border:1px solid #dbe5e9; border-radius:10px; padding:14px 16px; overflow:auto; }}
    .note {{ border-left:4px solid var(--warning); background:#fff8ee; padding:12px 14px; border-radius:8px; }}
    .module {{ border:1px solid var(--border); border-radius:10px; padding:14px; background:#fcfefe; box-shadow:0 1px 0 rgba(30,45,55,.03); }}
    .visual-panel, .diagram {{ margin:16px 0; border:1px solid var(--border); border-radius:12px; background:linear-gradient(180deg,#ffffff,#f8fbfb); padding:12px; }}
    .visual-panel svg, .diagram svg {{ width:100%; height:auto; display:block; }}
    .flow-wrap {{ display:flex; align-items:center; justify-content:center; gap:10px; flex-wrap:wrap; min-height:120px; padding:18px; }}
    .flow-node {{ min-width:120px; min-height:54px; border:2px solid #9aa; border-radius:14px; display:flex; align-items:center; justify-content:center; flex-direction:column; font-weight:700; background:#f8fbfc; }}
    .flow-node span {{ font-size:.82em; font-weight:500; color:var(--muted); margin-top:2px; }}
    .flow-arrow {{ color:#31546b; font-size:24px; font-weight:700; line-height:1; }}
    .flow-node.teal {{ background:#e8f2f2; border-color:#6aa3a0; }}
    .flow-node.blue {{ background:#eef0fb; border-color:#7c8ed8; }}
    .flow-node.amber {{ background:#fff1df; border-color:#d59b55; }}
    .flow-node.purple {{ background:#f4eafa; border-color:#b684ce; }}
    .flow-node.green {{ background:#eaf5e7; border-color:#83b56f; }}
    .flow-formula {{ flex-basis:100%; text-align:center; margin-top:8px; color:#26343d; font-weight:700; }}
    .flow-stack {{ display:grid; gap:14px; padding:16px; }}
    .flow-row {{ display:flex; align-items:center; justify-content:center; gap:10px; flex-wrap:wrap; }}
    .flow-title {{ min-width:92px; font-weight:800; color:#31546b; text-align:right; }}
    .flow-chip {{ min-width:116px; min-height:48px; border:2px solid #9aa; border-radius:10px; display:flex; align-items:center; justify-content:center; text-align:center; padding:8px 10px; font-weight:700; background:#f8fbfc; }}
    .flow-chip.red {{ background:#fff0f0; border-color:#d65f5f; color:#914141; }}
    .flow-chip.blue {{ background:#eef0fb; border-color:#7c8ed8; }}
    .flow-chip.green {{ background:#eaf5e7; border-color:#83b56f; }}
    .flow-chip.amber {{ background:#fff1df; border-color:#d59b55; }}
    .flow-note {{ text-align:center; color:#26343d; font-weight:800; }}
    .gaussian-svg {{ display:block; width:100%; max-width:980px; height:auto; aspect-ratio:1100 / 650; margin:0 auto; }}
    @media (max-width:860px) {{ .shell {{ display:block; }} aside {{ position:relative; height:auto; border-right:0; border-bottom:1px solid var(--border); }} main {{ padding:28px 18px 60px; }} }}
  </style>
</head>
<body>
  <div class="shell page">
    <aside class="study-nav"><h1>{html.escape(title)}</h1><p>{html.escape(subtitle)}</p><nav>{''.join(links)}</nav></aside>
    <main class="container"><div class="hero"><h1>{html.escape(title)}</h1><p>{html.escape(subtitle)}</p></div>{content}</main>
  </div>
</body>
</html>"""


def build_sections(kind: str) -> tuple[str, str, list[dict[str, str]]]:
    diary_sections = [
        {
            "id": "overview",
            "title": "学习路线",
            "html": f"""
<p>这份笔记不是一堆零散概念，而是一条持续更新的学习路线：先把生物对象变成数字，再让模型计算和学习，最后用概率处理噪声和不确定性。</p>
{concept_diagram("overview")}
<table class="comparison-table">
  <tr><th>基础词</th><th>最短定义</th><th>生物/机器学习例子</th></tr>
  <tr><td>样本 sample</td><td>模型一次处理的一个对象</td><td>一个细胞、一条 DNA 序列、一张显微图像</td></tr>
  <tr><td>特征 feature</td><td>描述样本的一个数字</td><td>一个基因表达量、一个像素亮度</td></tr>
  <tr><td>参数 parameter</td><td>模型训练中要学习的数字</td><td>权重 w、偏置 b</td></tr>
  <tr><td>预测 pred</td><td>模型算出的答案</td><td>患病概率、结合概率、荧光强度</td></tr>
  <tr><td>损失 loss</td><td>预测错得有多严重</td><td>pred 和真实标签之间的差距</td></tr>
</table>
<div class="module-grid">
  <div class="module"><strong>表示</strong>向量、矩阵、tensor、shape、axis。</div>
  <div class="module"><strong>学习</strong>loss、导数、梯度、链式法则、<code>jax.grad</code>。</div>
  <div class="module"><strong>判断</strong>高斯分布、MLE、MSE、贝叶斯。</div>
</div>
""",
        },
        {
            "id": "lesson-1",
            "title": "第 1 节：向量的几何与物理意义",
            "html": f"""
<p>这节解决的问题是：生物对象怎样变成模型能计算的数字。向量可以理解成一组有顺序的数字，也可以理解成空间里的箭头。</p>
{concept_diagram("vector")}
<pre>v = [3, 4]
||v|| = sqrt(3^2 + 4^2) = 5</pre>
<ul>
  <li><strong>一个样本</strong> 可以是一个向量。</li>
  <li><strong>维度</strong> 是特征数，不是样本数。</li>
  <li><strong>长度</strong> 表示总体强度，<strong>方向</strong> 常表示模式。</li>
</ul>
<p class="module note">生物学例子：一个细胞的 20000 个基因表达值，可以组成一个 20000 维向量。</p>
""",
        },
        {
            "id": "lesson-2",
            "title": "第 2 节：向量内积的本质",
            "html": f"""
<p>这节解决的问题是：怎样判断两个向量像不像。内积可以理解成“输入和模式的匹配程度”。</p>
{concept_diagram("dot")}
<pre>a · b = a1*b1 + a2*b2 + ... + an*bn
a · b = ||a|| ||b|| cos(theta)</pre>
<ul>
  <li>内积大：方向更一致，或者强度更大。</li>
  <li>余弦相似度去掉长度影响，只看方向。</li>
  <li>one-hot 碱基之间正交，避免人为大小关系。</li>
</ul>
<p class="module note">生物学例子：两个蛋白 embedding 方向相近，可能说明功能或结构表示相似。</p>
""",
        },
        {
            "id": "lesson-3",
            "title": "第 3 节：矩阵运算",
            "html": f"""
<p>这节解决的问题是：怎样一次处理很多样本和很多特征。矩阵就是很多向量按行或列组织起来。</p>
{concept_diagram("matrix")}
<pre>X.shape = (样本数, 特征数)
(m x n) @ (n x p) -> (m x p)</pre>
<p>矩阵乘法本质上是批量内积：结果矩阵中的每个元素，都是左边一行和右边一列的内积。</p>
<p class="module note">生物学例子：单细胞表达矩阵可以是 <code>(细胞数, 基因数)</code>；DNA one-hot 可以是 <code>(序列长度, 4)</code>。</p>
""",
        },
        {
            "id": "lesson-4",
            "title": "第 4 节：JAX 编程基础",
            "html": f"""
<p>这节解决的问题是：数学对象在代码里怎样表示。JAX 里常用 array/tensor 统一表示标量、向量、矩阵和更高维数组。</p>
{concept_diagram("shape-axis")}
<table class="mini-table">
  <tr><th>对象</th><th>shape 例子</th><th>生物学含义</th></tr>
  <tr><td>标量</td><td>()</td><td>一个 loss 或一个测量值</td></tr>
  <tr><td>向量</td><td>(genes,)</td><td>一个细胞的基因表达</td></tr>
  <tr><td>矩阵</td><td>(cells, genes)</td><td>一批细胞的表达矩阵</td></tr>
  <tr><td>Tensor</td><td>(batch, height, width, channel)</td><td>一批显微图像</td></tr>
</table>
<pre>scalar -> shape ()
vector -> shape (n,)
matrix -> shape (m, n)
tensor -> shape (d1, d2, ...)</pre>
<ul>
  <li><strong>shape</strong> 是结构说明书。</li>
  <li><strong>axis</strong> 是每个维度的编号。</li>
  <li><code>jnp.mean(X, axis=0)</code> 和 <code>axis=1</code> 的生物学含义不同。</li>
</ul>
<p class="module note">看到任何数据对象，先问 shape 是什么，每个 axis 代表什么。</p>
""",
        },
        {
            "id": "lesson-5",
            "title": "第 5 节：导数的定义与切线斜率",
            "html": f"""
<p>这节解决的问题是：输入变一点，输出会怎么变。导数就是瞬时变化率。</p>
{concept_diagram("derivative")}
<pre>f'(x) = lim h->0 [f(x+h) - f(x)] / h</pre>
<ul>
  <li>割线斜率：两个点之间的平均变化率。</li>
  <li>切线斜率：间隔无限小时的瞬时变化率。</li>
  <li>训练中，导数告诉我们参数变大时 loss 会变大还是变小。</li>
</ul>
<p class="module note">生物学例子：药物剂量增加一点，细胞死亡率变化多少，就是一种“灵敏度”。</p>
""",
        },
        {
            "id": "lesson-6",
            "title": "第 6 节：偏导数与多变量函数",
            "html": f"""
<p>这节解决的问题是：如果 loss 同时依赖很多参数，怎样知道每个参数的影响。偏导数就是“只动一个变量，其他变量先固定”。</p>
{concept_diagram("gradient-vector")}
<table class="symbol-table">
  <tr><th>符号</th><th>意思</th><th>训练时怎么用</th></tr>
  <tr><td>∂Loss/∂w1</td><td>只改变 w1 时 loss 的变化率</td><td>决定 w1 的更新方向和幅度</td></tr>
  <tr><td>∂Loss/∂w2</td><td>只改变 w2 时 loss 的变化率</td><td>决定 w2 的更新方向和幅度</td></tr>
  <tr><td>∇Loss</td><td>所有偏导数组成的向量</td><td>一次性指导所有参数一起更新</td></tr>
</table>
<pre>pred = w1*x1 + w2*x2 + b
Loss = 1/2 * (pred - y)^2

gradient = [dLoss/dw1, dLoss/dw2, dLoss/db]</pre>
<p>梯度是所有偏导数组成的向量，它告诉模型每个参数该怎么改。</p>
<p class="module note">生物学例子：多个基因表达值共同预测疾病风险，每个权重都有自己的偏导数。</p>
""",
        },
        {
            "id": "lesson-7",
            "title": "第 7 节：链式法则、前向传播与反向传播",
            "html": f"""
<p>这节解决的问题是：早期参数离 loss 很远，误差信号怎样传回去。答案是链式法则。</p>
<pre>z = w*x + b
pred = sigmoid(z)
Loss = 1/2 * (pred - y)^2

dLoss/dw = dLoss/dpred * dpred/dz * dz/dw</pre>
<ul>
  <li><strong>前向传播</strong>：从输入算到预测和 loss。</li>
  <li><strong>反向传播</strong>：从 loss 往回算梯度。</li>
  <li><strong>sigmoid</strong>：把原始分数 z 转成 0 到 1 的概率。</li>
</ul>
{concept_diagram("sigmoid")}
{concept_diagram("chain")}
""",
        },
        {
            "id": "lesson-8",
            "title": "第 8 节：jax.grad 自动求导",
            "html": f"""
<p>这节解决的问题是：复杂模型的导数不可能手算，JAX 怎样自动求梯度。</p>
<pre>grad_w = jax.grad(loss_fn, argnums=0)(w, b, x, y)
grad_w, grad_b = jax.grad(loss_fn, argnums=(0, 1))(w, b, x, y)</pre>
<ul>
  <li><code>jax.grad</code> 不是有限差分，不是试探 <code>x+h</code>。</li>
  <li>它追踪计算过程，再用链式法则反向求导。</li>
  <li>标量输出对应梯度；向量输出对应 Jacobian。</li>
</ul>
{concept_diagram("jax-grad")}
<p class="module note">训练模型时，我们写前向和 loss，JAX 负责算参数梯度。</p>
{concept_diagram("autograd")}
""",
        },
        {
            "id": "lesson-9",
            "title": "第 9 节：高斯分布与 z-score",
            "html": f"""
<p>这节解决的问题是：实验数据有噪声，怎样描述正常波动和异常值。</p>
{concept_diagram("normal")}
{zscore_formula_html()}
<ul>
  <li><code>μ</code>：背景平均水平。</li>
  <li><code>σ</code>：正常波动尺度。</li>
  <li><code>z-score</code>：一个值离均值有几个标准差。</li>
</ul>
<p class="module note">显微图像里，超过 <code>μ + 3σ</code> 的像素可以作为候选信号，但不等于一定是真实信号。</p>
""",
        },
        {
            "id": "lesson-10",
            "title": "第 10 节：MLE、NLL 和 MSE",
            "html": f"""
<p>这节解决的问题是：数据已经发生了，怎样反推最能解释它们的参数。</p>
{concept_diagram("mse-mle")}
<pre>Likelihood: L(theta)
Log-likelihood: log L(theta)
NLL: -log L(theta)</pre>
<ul>
  <li><strong>MLE</strong>：找让当前数据最可能出现的参数。</li>
  <li><strong>NLL</strong>：把最大化似然变成最小化 loss。</li>
  <li><strong>MSE</strong>：<code>mean((pred - y)^2)</code>。</li>
</ul>
<p class="module note">如果误差服从高斯分布，那么最大化似然等价于最小化 MSE。</p>
""",
        },
        {
            "id": "lesson-11",
            "title": "第 11 节：贝叶斯是更新信念",
            "html": f"""
<p>这节解决的问题是：除了当前数据，我们能不能把已有知识也纳入判断。贝叶斯的答案是可以。</p>
{concept_diagram("bayes")}
<div class="formula">posterior = likelihood × prior / evidence</div>
{concept_diagram("bayes-numeric")}
<table class="comparison-table">
  <tr><th>角色</th><th>学习理解</th><th>例子：罕见病检测</th></tr>
  <tr><td>Prior</td><td>看数据前本来相信什么</td><td>人群发病率很低</td></tr>
  <tr><td>Likelihood</td><td>新数据对某个假设有多支持</td><td>患病时检测阳性的概率高</td></tr>
  <tr><td>Evidence</td><td>所有原因导致阳性的总概率</td><td>真阳性 + 假阳性</td></tr>
  <tr><td>Posterior</td><td>看完数据后更新出来的信念</td><td>阳性后真实患病概率</td></tr>
</table>
<ul>
  <li><strong>prior</strong>：看数据前的信念。</li>
  <li><strong>likelihood</strong>：新数据对假设的支持。</li>
  <li><strong>posterior</strong>：看完数据后的新信念。</li>
  <li><strong>evidence</strong>：所有可能来源加起来的总概率。</li>
</ul>
<p class="module note">MLE 问“哪组参数最能解释数据”；贝叶斯问“结合已有知识和新数据后，我现在应该相信什么”。</p>
""",
        },
    ]
    overall_sections = [
        {
            "id": "map",
            "title": "知识地图",
            "html": f"""
<p>总体笔记的目标是把课程压成一个长期可复习的概念系统。</p>
{concept_diagram("overview")}
<p>完整推导和深入解释仍保存在 Markdown 总体笔记中；这里保留最适合快速建立框架的部分。</p>
""",
        },
        {
            "id": "representation",
            "title": "表示：向量、矩阵、Tensor",
            "html": """
<p>机器学习的第一步是把生物对象转成数字。一个细胞可以是向量，一批细胞可以是矩阵，DNA 和图像常常是更高维 tensor。</p>
<pre>cell_vector = [gene1, gene2, gene3, ...]
expression_matrix.shape = (cells, genes)
dna_onehot.shape = (sequence_length, 4)</pre>
""",
        },
        {
            "id": "optimization",
            "title": "学习：梯度、反向传播、jax.grad",
            "html": f"""
{concept_diagram("learn")}
<p>导数描述变化率，链式法则和 <code>jax.grad</code> 用来算梯度；梯度下降再用这些梯度更新参数。</p>
<div class="formula">w_new = w - eta * grad</div>
""",
        },
        {
            "id": "uncertainty",
            "title": "不确定性：高斯分布、z-score",
            "html": f"""
{concept_diagram("normal")}
<p>高斯分布是噪声建模的起点。<code>μ</code> 表示中心，<code>σ</code> 表示正常波动尺度。</p>
{zscore_formula_html()}
""",
        },
        {
            "id": "estimation",
            "title": "估计：MLE、MSE、贝叶斯",
            "html": f"""
<p>MLE 从数据反推最能解释它的参数；MSE 是高斯误差假设下自然出现的 loss；贝叶斯把旧知识和新证据结合起来。</p>
{concept_diagram("bayes")}
<div class="formula">posterior = likelihood × prior / evidence</div>
""",
        },
    ]

    if kind == "diary":
        return (
            "机器学习基础：学习日记",
            "持续整理机器学习基础的学习路线、图解、公式和易混点。",
            diary_sections,
        )
    return (
        "机器学习基础：知识地图",
        "从生物数据表示，到梯度学习，再到概率推断。",
        overall_sections,
    )


def resolve_input(arg: str) -> Path:
    path = Path(arg)
    if not path.is_absolute():
        path = BASE / path
    path = path.resolve()
    if path.suffix.lower() != ".md":
        raise SystemExit(f"Input must be a Markdown file: {path}")
    if not path.exists():
        raise SystemExit(f"Input file not found: {path}")
    return path


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        raise SystemExit('Usage: python3 build_beginner_html.py "<input.md>"')

    source = resolve_input(args[0])
    output = source.with_suffix(".html")
    config = PAGE_CONFIG.get(source.name)

    if config:
        kind, _, _ = config
        title, subtitle, sections = build_sections(kind)
        html_text = beginner_page(title, subtitle, sections)
    else:
        title = source.stem
        subtitle = "由同名 Markdown 生成的学习 HTML。"
        html_text = page(title, subtitle, source.read_text(encoding="utf-8-sig"))

    output.write_text(html_text, encoding="utf-8")
    print(f"wrote {output}")


if __name__ == "__main__":
    main()

