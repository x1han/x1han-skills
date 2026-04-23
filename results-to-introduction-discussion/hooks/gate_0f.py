from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, load_manifest


FORBIDDEN = [
    "Claim Routing Notes",
    "Source Results",
    "Planning Notes",
    "Evidence Notes",
    "Outline",
]


def run(manifest_path: Path) -> dict:
    manifest = load_manifest(manifest_path)
    report = base_report("0f", manifest_path)
    draft = Path(manifest["draft_manuscript_path"])
    add_check(report, "draft_manuscript_exists", draft.exists(), f"Expected manuscript: {draft}")
    if not draft.exists():
        return report

    text = draft.read_text(encoding="utf-8")
    headings = [line.strip() for line in text.splitlines() if line.startswith("# ")]
    add_check(report, "exact_heading_order", headings == ["# Introduction", "# Results", "# Discussion"], f"Top-level headings: {headings}")
    for token in FORBIDDEN:
        add_check(report, f"forbidden_{token.replace(' ', '_').lower()}_absent", token not in text, f"Forbidden text token: {token}")
    return report
