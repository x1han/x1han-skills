from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, connect, has_table, load_manifest


def run(manifest_path: Path) -> dict:
    manifest = load_manifest(manifest_path)
    report = base_report("0c", manifest_path)
    harvest = Path(manifest["artifacts_dir"]) / "literature_harvest.tsv"
    db_path = Path(manifest["sqlite_path"])

    add_check(report, "literature_harvest_exists", harvest.exists(), f"Expected literature harvest TSV: {harvest}")
    if not db_path.exists():
        add_check(report, "sqlite_exists", False, f"Expected shared SQLite: {db_path}")
        return report

    conn = connect(db_path)
    try:
        add_check(report, "search_logs_table_exists", has_table(conn, "search_logs"), "Expected search_logs table.")
        add_check(report, "candidate_papers_table_exists", has_table(conn, "candidate_papers"), "Expected candidate_papers table.")
        add_check(report, "papers_table_exists", has_table(conn, "papers"), "Expected papers table.")
        return report
    finally:
        conn.close()
