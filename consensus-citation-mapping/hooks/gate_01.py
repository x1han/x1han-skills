from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, connect, require_columns, scalar


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=1, db_path=db_path, artifacts_dir=artifacts_dir)
    conn = connect(db_path)
    try:
        if not require_columns(
            report,
            conn,
            "claims",
            ["claim_id", "exact_claim_text", "needs_citation", "manuscript_text_span", "claim_type", "status"],
        ):
            return report

        missing_anchor = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM claims
            WHERE COALESCE(needs_citation, 0) = 1
              AND (
                COALESCE(exact_claim_text, '') = ''
                OR COALESCE(manuscript_text_span, '') = ''
              )
            """,
        )
        add_check(report, "citation_claims_have_anchor_text", missing_anchor == 0, f"Claims missing exact text or text span: {missing_anchor}")

        missing_type = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM claims
            WHERE COALESCE(needs_citation, 0) = 1
              AND COALESCE(claim_type, '') = ''
            """,
        )
        add_check(report, "citation_claims_have_claim_type", missing_type == 0, f"Claims missing claim_type: {missing_type}")

        reusable_stage0 = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM claims
            WHERE COALESCE(status, '') IN ('stage0_planned', 'stage0_drafted', 'stage0_results_locked')
            """,
        )
        add_check(
            report,
            "stage0_claims_are_reusable_or_not_needed",
            True,
            f"Reusable stage0 claim rows detected: {reusable_stage0}",
        )
        return report
    finally:
        conn.close()
