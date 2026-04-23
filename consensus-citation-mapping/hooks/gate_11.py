from __future__ import annotations

from pathlib import Path

from common import add_check, base_report


REQUIRED_COLUMNS = ["occurrence_id", "citation_block", "overlap_audit_status"]


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=11, db_path=db_path, artifacts_dir=artifacts_dir)
    path = artifacts_dir / "audits" / "citation_overlap_audit.tsv"
    exists = path.exists()
    add_check(report, "overlap_audit_exists", exists, f"Expected overlap audit: {path}")
    if not exists:
        return report

    lines = path.read_text(encoding="utf-8").splitlines()
    header = lines[0].split("\t") if lines else []
    for column in REQUIRED_COLUMNS:
        add_check(report, f"overlap_audit_has_{column}", column in header, f"Header columns: {header}")
    unresolved = [line for line in lines[1:] if "unresolved" in line.lower()]
    add_check(report, "overlap_audit_has_no_unresolved_rows", len(unresolved) == 0, f"Unresolved overlap rows: {len(unresolved)}")
    return report
