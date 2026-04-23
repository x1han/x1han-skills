from __future__ import annotations

from pathlib import Path

from common import add_check, artifacts_subdir, base_report, connect, fetch_rows, require_columns, scalar, write_tsv


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=4, db_path=db_path, artifacts_dir=artifacts_dir)
    conn = connect(db_path)
    try:
        ok = require_columns(
            report,
            conn,
            "candidate_papers",
            ["claim_id", "paper_id", "triage_decision", "triage_reason", "fulltext_needed", "eligible_for_support"],
        )
        if not ok:
            return report

        undecided = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM candidate_papers
            WHERE COALESCE(triage_decision, '') = ''
               OR COALESCE(triage_reason, '') = ''
            """,
        )
        add_check(report, "all_candidates_have_triage_decision", undecided == 0, f"Candidate rows missing triage decision or rationale: {undecided}")

        bad_fulltext_flags = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM candidate_papers
            WHERE COALESCE(triage_decision, '') = 'fulltext_required'
              AND (
                COALESCE(fulltext_needed, 0) = 0
                OR COALESCE(eligible_for_support, 0) = 1
              )
            """,
        )
        add_check(report, "fulltext_required_rows_block_support", bad_fulltext_flags == 0, f"fulltext_required rows with bad support flags: {bad_fulltext_flags}")

        queue_dir = artifacts_subdir(artifacts_dir, "decision_queue")
        fulltext_rows = fetch_rows(
            conn,
            """
            SELECT claim_id, paper_id, triage_reason
            FROM candidate_papers
            WHERE COALESCE(triage_decision, '') = 'fulltext_required'
            ORDER BY claim_id, paper_id
            """,
        )
        write_tsv(
            queue_dir / "needs_full_text.tsv",
            ["claim_id", "paper_id", "triage_reason"],
            [dict(row) for row in fulltext_rows],
        )

        deletion_rows = fetch_rows(
            conn,
            """
            SELECT claim_id, paper_id, triage_reason
            FROM candidate_papers
            WHERE COALESCE(triage_decision, '') = 'not_supporting'
            ORDER BY claim_id, paper_id
            """,
        )
        write_tsv(
            queue_dir / "suggested_deletions.tsv",
            ["claim_id", "paper_id", "triage_reason"],
            [dict(row) for row in deletion_rows],
        )
        return report
    finally:
        conn.close()
