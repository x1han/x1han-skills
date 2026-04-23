from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, load_manifest


def run(manifest_path: Path) -> dict:
    manifest = load_manifest(manifest_path)
    report = base_report("0d", manifest_path)
    draft = Path(manifest["draft_manuscript_path"])
    add_check(report, "draft_manuscript_exists", draft.exists(), f"Expected draft manuscript: {draft}")
    if not draft.exists():
        return report

    text = draft.read_text(encoding="utf-8")
    add_check(report, "introduction_present", "# Introduction" in text, "Expected Introduction heading.")
    add_check(report, "results_present", "# Results" in text, "Expected Results heading.")
    add_check(report, "discussion_present", "# Discussion" in text, "Expected Discussion heading.")
    return report
