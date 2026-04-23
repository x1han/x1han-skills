from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, connect, has_table, load_manifest, scalar


def run(manifest_path: Path) -> dict:
    manifest = load_manifest(manifest_path)
    report = base_report("0b", manifest_path)
    section_claim_map = Path(manifest["artifacts_dir"]) / "section_claim_map.tsv"
    db_path = Path(manifest["sqlite_path"])

    add_check(report, "section_claim_map_exists", section_claim_map.exists(), f"Expected section claim map: {section_claim_map}")
    if not db_path.exists():
        add_check(report, "sqlite_exists", False, f"Expected shared SQLite: {db_path}")
        return report

    conn = connect(db_path)
    try:
        add_check(report, "claims_table_exists", has_table(conn, "claims"), "Expected claims table in shared SQLite.")
        if has_table(conn, "claims"):
            planned = scalar(
                conn,
                """
                SELECT COUNT(*)
                FROM claims
                WHERE COALESCE(status, '') IN ('stage0_planned', 'stage0_drafted', 'stage0_results_locked')
                """,
            )
            add_check(report, "stage0_claim_rows_exist", planned > 0, f"Stage0 claims found: {planned}")
        return report
    finally:
        conn.close()
