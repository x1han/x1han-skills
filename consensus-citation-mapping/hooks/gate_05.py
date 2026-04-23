from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, connect, require_columns, scalar


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=5, db_path=db_path, artifacts_dir=artifacts_dir)
    conn = connect(db_path)
    try:
        ok = require_columns(
            report,
            conn,
            "claim_support",
            [
                "claim_id",
                "paper_id",
                "support_state",
                "evidence_depth_decision",
                "evidence_span",
                "cite_reason",
                "eligible_for_final_citation",
                "fulltext_needed",
            ],
        )
        if not ok:
            return report

        incomplete = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM claim_support
            WHERE COALESCE(support_state, '') = ''
               OR COALESCE(evidence_depth_decision, '') = ''
               OR COALESCE(cite_reason, '') = ''
            """,
        )
        add_check(report, "support_rows_have_rationale", incomplete == 0, f"Support rows missing state, decision, or cite reason: {incomplete}")

        bad_fulltext = scalar(
            conn,
            """
            SELECT COUNT(*)
            FROM claim_support
            WHERE COALESCE(support_state, '') = 'fulltext_supported'
              AND (
                COALESCE(evidence_span, '') = ''
                OR COALESCE(fulltext_needed, 0) = 1
              )
            """,
        )
        add_check(report, "fulltext_supported_rows_have_evidence_span", bad_fulltext == 0, f"fulltext_supported rows missing evidence span or still marked fulltext_needed: {bad_fulltext}")
        return report
    finally:
        conn.close()
