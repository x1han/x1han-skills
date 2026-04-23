from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, connect, has_table, scalar


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=7, db_path=db_path, artifacts_dir=artifacts_dir)
    conn = connect(db_path)
    try:
        required_tables = ["claims", "claim_support", "papers", "refs"]
        missing = [name for name in required_tables if not has_table(conn, name)]
        add_check(report, "required_tables_present", not missing, f"Missing tables: {missing}" if missing else "All required tables exist.")
        if missing:
            return report

        final_support_without_paper = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM claim_support cs
            LEFT JOIN papers p ON p.paper_id = cs.paper_id
            WHERE COALESCE(cs.eligible_for_final_citation, 0) = 1
              AND p.paper_id IS NULL
            """,
        )
        add_check(
            report,
            "final_support_rows_link_to_papers",
            final_support_without_paper == 0,
            f"Final-eligible support rows missing papers: {final_support_without_paper}",
        )

        bad_metadata = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM papers p
            WHERE EXISTS (
                SELECT 1
                FROM claim_support cs
                WHERE cs.paper_id = p.paper_id
                  AND COALESCE(cs.eligible_for_final_citation, 0) = 1
            )
              AND (
                COALESCE(p.consensus_url, '') = ''
                OR COALESCE(p.title, '') = ''
                OR COALESCE(p.authors, '') = ''
                OR p.year IS NULL
                OR COALESCE(p.journal, '') = ''
              )
            """,
        )
        add_check(
            report,
            "final_papers_have_required_metadata",
            bad_metadata == 0,
            f"Final-eligible papers missing required metadata: {bad_metadata}",
        )

        bad_urls = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM papers p
            WHERE EXISTS (
                SELECT 1
                FROM claim_support cs
                WHERE cs.paper_id = p.paper_id
                  AND COALESCE(cs.eligible_for_final_citation, 0) = 1
            )
              AND COALESCE(p.consensus_url, '') NOT LIKE 'https://consensus.app/papers/details/%'
            """,
        )
        add_check(
            report,
            "final_urls_are_stable_consensus_urls",
            bad_urls == 0,
            f"Final-eligible papers with non-stable Consensus URLs: {bad_urls}",
        )

        final_with_fulltext_flag = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM claim_support
            WHERE COALESCE(eligible_for_final_citation, 0) = 1
              AND COALESCE(fulltext_needed, 0) = 1
            """,
        )
        add_check(
            report,
            "no_final_support_needs_unread_fulltext",
            final_with_fulltext_flag == 0,
            f"Final-eligible support rows still marked fulltext_needed: {final_with_fulltext_flag}",
        )

        duplicate_refs = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM (
                SELECT paper_id
                FROM refs
                GROUP BY paper_id
                HAVING COUNT(DISTINCT reference_number) > 1
            ) x
            """,
        )
        add_check(
            report,
            "no_conflicting_reference_assignments",
            duplicate_refs == 0,
            f"Papers with conflicting reference numbers: {duplicate_refs}",
        )
        return report
    finally:
        conn.close()
