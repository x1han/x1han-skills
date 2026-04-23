from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, connect, require_columns, scalar


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=3, db_path=db_path, artifacts_dir=artifacts_dir)
    conn = connect(db_path)
    try:
        candidates_ok = require_columns(report, conn, "candidate_papers", ["paper_id", "claim_id", "search_id"])
        papers_ok = require_columns(report, conn, "papers", ["paper_id", "consensus_url", "title", "authors", "year", "journal", "raw_metadata_json"])
        if not (candidates_ok and papers_ok):
            return report

        missing_papers = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM candidate_papers cp
            LEFT JOIN papers p ON p.paper_id = cp.paper_id
            WHERE p.paper_id IS NULL
            """,
        )
        add_check(report, "all_candidates_link_to_papers", missing_papers == 0, f"Candidate rows without paper rows: {missing_papers}")

        missing_metadata = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM papers
            WHERE COALESCE(consensus_url, '') = ''
               OR COALESCE(title, '') = ''
               OR COALESCE(authors, '') = ''
               OR year IS NULL
               OR COALESCE(journal, '') = ''
               OR COALESCE(raw_metadata_json, '') = ''
            """,
        )
        add_check(report, "papers_preserve_consensus_metadata", missing_metadata == 0, f"Paper rows missing required Consensus metadata fields: {missing_metadata}")

        reusable_stage0 = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM candidate_papers
            WHERE COALESCE(triage_decision, '') IN ('stage0_candidate', 'stage0_needs_consensus_validation', 'stage0_fulltext_possible')
            """,
        )
        add_check(
            report,
            "stage0_candidate_rows_are_detected",
            True,
            f"Reusable stage0 candidate rows detected: {reusable_stage0}",
        )
        return report
    finally:
        conn.close()
