from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, load_manifest


def run(manifest_path: Path) -> dict:
    manifest = load_manifest(manifest_path)
    report = base_report("0a", manifest_path)
    source = Path(manifest["source_manuscript_path"])
    narrative_tsv = Path(manifest["artifacts_dir"]) / "narrative_modules.tsv"

    exists = source.exists()
    add_check(report, "source_manuscript_exists", exists, f"Source manuscript: {source}")
    if not exists:
        return report

    text = source.read_text(encoding="utf-8")
    add_check(report, "results_heading_present", "# Results" in text or "## Results" in text, "Expected a Results section in the source manuscript.")
    add_check(report, "narrative_modules_tsv_exists", narrative_tsv.exists(), f"Expected narrative modules TSV: {narrative_tsv}")
    return report
