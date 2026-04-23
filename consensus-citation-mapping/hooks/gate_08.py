from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, connect, has_table, scalar


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=8, db_path=db_path, artifacts_dir=artifacts_dir)
    conn = connect(db_path)
    try:
        required_tables = ["refs", "papers"]
        missing = [name for name in required_tables if not has_table(conn, name)]
        add_check(report, "required_tables_present", not missing, f"Missing tables: {missing}" if missing else "All required tables exist.")
        if missing:
            return report

        duplicate_numbers = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM (
                SELECT reference_number
                FROM refs
                WHERE reference_number IS NOT NULL
                GROUP BY reference_number
                HAVING COUNT(DISTINCT paper_id) > 1
            ) x
            """,
        )
        add_check(
            report,
            "reference_numbers_unique_per_paper",
            duplicate_numbers == 0,
            f"Reference numbers assigned to multiple papers: {duplicate_numbers}",
        )

        missing_url_match = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM refs r
            JOIN papers p ON p.paper_id = r.paper_id
            WHERE COALESCE(r.consensus_url, '') <> COALESCE(p.consensus_url, '')
            """,
        )
        add_check(
            report,
            "refs_match_paper_consensus_url",
            missing_url_match == 0,
            f"Refs with mismatched Consensus URLs: {missing_url_match}",
        )

        non_journal_refs = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM refs
            WHERE COALESCE(status, '') <> 'removed'
              AND COALESCE(is_journal_article, 0) = 0
            """,
        )
        add_check(
            report,
            "only_journal_articles_numbered",
            non_journal_refs == 0,
            f"Non-journal references assigned active numbers: {non_journal_refs}",
        )
        return report
    finally:
        conn.close()
