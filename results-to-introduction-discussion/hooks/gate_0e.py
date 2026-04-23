from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, load_manifest


def run(manifest_path: Path) -> dict:
    manifest = load_manifest(manifest_path)
    report = base_report("0e", manifest_path)
    artifacts_dir = Path(manifest["artifacts_dir"])

    required = [
        artifacts_dir / "stage0_manifest.json",
        artifacts_dir / "narrative_modules.tsv",
        artifacts_dir / "section_claim_map.tsv",
        artifacts_dir / "literature_harvest.tsv",
        artifacts_dir / "handoff_bundle.json",
    ]
    for path in required:
        add_check(report, f"{path.name}_exists", path.exists(), f"Expected artifact: {path}")
    return report
