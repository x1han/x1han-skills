from __future__ import annotations

from pathlib import Path

from common import add_check, artifacts_subdir, base_report, connect, fetch_rows, has_table, scalar, write_tsv


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=6, db_path=db_path, artifacts_dir=artifacts_dir)
    conn = connect(db_path)
    try:
        required_tables = ["claims", "claim_support"]
        missing = [name for name in required_tables if not has_table(conn, name)]
        add_check(report, "required_tables_present", not missing, f"Missing tables: {missing}" if missing else "All required tables exist.")
        if missing:
            return report

        unresolved = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM claims
            WHERE COALESCE(needs_citation, 0) = 1
              AND COALESCE(status, '') NOT IN ('mapped', 'blocked', 'removed_from_scope')
            """,
        )
        add_check(
            report,
            "claim_status_closed",
            unresolved == 0,
            f"Claims needing citation without final status: {unresolved}",
        )

        mapped_without_support = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM claims c
            WHERE COALESCE(c.needs_citation, 0) = 1
              AND COALESCE(c.status, '') = 'mapped'
              AND NOT EXISTS (
                SELECT 1
                FROM claim_support cs
                WHERE cs.claim_id = c.claim_id
                  AND COALESCE(cs.eligible_for_final_citation, 0) = 1
              )
            """,
        )
        add_check(
            report,
            "mapped_claims_have_final_support",
            mapped_without_support == 0,
            f"Mapped claims without final-eligible support: {mapped_without_support}",
        )

        blocked_without_reason = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM claims
            WHERE COALESCE(needs_citation, 0) = 1
              AND COALESCE(status, '') = 'blocked'
              AND COALESCE(blocking_status, '') = ''
            """,
        )
        add_check(
            report,
            "blocked_claims_have_reason",
            blocked_without_reason == 0,
            f"Blocked claims without blocking reason: {blocked_without_reason}",
        )
        queue_dir = artifacts_subdir(artifacts_dir, "decision_queue")
        blocked_rows = fetch_rows(
            conn,
            """
            SELECT claim_id, section, sentence_id, exact_claim_text, blocking_status
            FROM claims
            WHERE COALESCE(needs_citation, 0) = 1
              AND COALESCE(status, '') = 'blocked'
            ORDER BY claim_id
            """,
        )
        write_tsv(
            queue_dir / "blocked_claims.tsv",
            ["claim_id", "section", "sentence_id", "exact_claim_text", "blocking_status"],
            [dict(row) for row in blocked_rows],
        )
        return report
    finally:
        conn.close()
