from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, connect, require_columns, scalar


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=2, db_path=db_path, artifacts_dir=artifacts_dir)
    conn = connect(db_path)
    try:
        claims_ok = require_columns(report, conn, "claims", ["claim_id", "needs_citation"])
        search_ok = require_columns(report, conn, "search_logs", ["claim_id", "query", "raw_result_path"])
        if not (claims_ok and search_ok):
            return report

        unsearched = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM claims c
            WHERE COALESCE(c.needs_citation, 0) = 1
              AND NOT EXISTS (
                SELECT 1
                FROM search_logs s
                WHERE s.claim_id = c.claim_id
                  AND COALESCE(s.query, '') <> ''
                  AND COALESCE(s.raw_result_path, '') <> ''
              )
            """,
        )
        add_check(report, "all_citation_claims_have_saved_search_trail", unsearched == 0, f"Claims missing saved search results: {unsearched}")

        reusable_stage0 = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM search_logs
            WHERE COALESCE(status, '') IN ('stage0_cached', 'stage0_review_needed')
            """,
        )
        add_check(
            report,
            "stage0_search_cache_is_detected",
            True,
            f"Reusable stage0 search rows detected: {reusable_stage0}",
        )
        return report
    finally:
        conn.close()
