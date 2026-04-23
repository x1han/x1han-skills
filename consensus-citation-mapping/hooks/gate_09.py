from __future__ import annotations

from pathlib import Path

from common import add_check, base_report, connect, has_table, scalar


REQUIRED_FILES = {
    "citation_registry_export.tsv": ["consensus_url"],
    "citation_occurrences.tsv": ["consensus_url"],
}


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=9, db_path=db_path, artifacts_dir=artifacts_dir)
    db_mtime = db_path.stat().st_mtime if db_path.exists() else None
    exports_dir = artifacts_dir / "exports"
    conn = connect(db_path)

    try:
        for name, required_columns in REQUIRED_FILES.items():
            path = exports_dir / name
            exists = path.exists()
            add_check(report, f"{name}_exists", exists, f"Expected export file: {path}")
            if not exists:
                continue

            if db_mtime is not None:
                fresh = path.stat().st_mtime >= db_mtime
                add_check(
                    report,
                    f"{name}_fresh_vs_db",
                    fresh,
                    f"Export mtime={path.stat().st_mtime}, db mtime={db_mtime}",
                )

            lines = path.read_text(encoding="utf-8").splitlines()
            header = lines[0] if lines else ""
            for column in required_columns:
                add_check(
                    report,
                    f"{name}_has_{column}",
                    column in header.split("\t"),
                    f"Header columns: {header}",
                )

            data_rows = max(len(lines) - 1, 0)
            if name == "citation_registry_export.tsv" and has_table(conn, "refs"):
                expected = scalar(
                    conn,
                    """
                    SELECT COUNT(*)
                    FROM refs
                    WHERE COALESCE(status, '') <> 'removed'
                    """,
                )
                add_check(
                    report,
                    "citation_registry_export.tsv_row_count_matches_refs",
                    data_rows == expected,
                    f"Export rows={data_rows}, expected refs={expected}",
                )
            if name == "citation_occurrences.tsv" and has_table(conn, "citation_occurrences"):
                expected = scalar(conn, "SELECT COUNT(*) FROM citation_occurrences")
                add_check(
                    report,
                    "citation_occurrences.tsv_row_count_matches_occurrences",
                    data_rows == expected,
                    f"Export rows={data_rows}, expected occurrences={expected}",
                )
        return report
    finally:
        conn.close()
