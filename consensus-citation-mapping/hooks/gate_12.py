from __future__ import annotations

from pathlib import Path

from common import add_check, base_report


REQUIRED_COLUMNS = [
    "occurrence_id",
    "section",
    "sentence_id",
    "claim_id",
    "claim_text",
    "citation_block",
    "reference_number",
    "paper_id",
    "title",
    "authors",
    "year",
    "journal",
    "consensus_url",
    "support_state",
    "source_type",
    "evidence_depth_decision",
    "evidence_span",
    "cite_reason",
    "evidence_snippet",
    "caution_note",
    "fulltext_needed",
    "eligible_for_final_citation",
    "insertion_status",
    "overlap_audit_status",
    "merge_justification",
]


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=12, db_path=db_path, artifacts_dir=artifacts_dir)
    path = artifacts_dir / "exports" / "citation_final_human_review.tsv"
    exists = path.exists()
    add_check(report, "final_human_review_exists", exists, f"Expected final human review export: {path}")
    if not exists:
        return report

    lines = path.read_text(encoding="utf-8").splitlines()
    header = lines[0].split("\t") if lines else []
    missing = [column for column in REQUIRED_COLUMNS if column not in header]
    add_check(report, "final_human_review_has_required_columns", not missing, f"Missing columns: {missing}" if missing else "All required columns present.")
    add_check(report, "final_human_review_has_rows", len(lines) > 1, f"Data rows: {max(len(lines) - 1, 0)}")
    return report
