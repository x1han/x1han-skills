from __future__ import annotations

import sqlite3
from os import environ
from csv import DictWriter
from datetime import datetime, timezone
from pathlib import Path


REQUIRED_SKILLS = ("scientific-critical-thinking", "scientific-writing")


def base_report(stage: int, db_path: Path, artifacts_dir: Path) -> dict:
    return {
        "stage": stage,
        "passed": True,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "db_path": str(db_path),
        "artifacts_dir": str(artifacts_dir),
        "checks": [],
        "failures": [],
        "warnings": [],
        "unchecked": [],
    }


def add_check(report: dict, name: str, passed: bool, detail: str) -> None:
    report["checks"].append({"name": name, "passed": passed, "detail": detail})
    if not passed:
        report["passed"] = False
        report["failures"].append({"name": name, "detail": detail})


def connect(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def has_table(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


def scalar(conn: sqlite3.Connection, query: str) -> int:
    row = conn.execute(query).fetchone()
    if row is None:
        return 0
    return int(row[0] or 0)


def fetch_rows(conn: sqlite3.Connection, query: str) -> list[sqlite3.Row]:
    return conn.execute(query).fetchall()


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def artifacts_subdir(artifacts_dir: Path, name: str) -> Path:
    path = artifacts_dir / name
    ensure_dir(path)
    return path


def write_tsv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    ensure_dir(path.parent)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = DictWriter(handle, fieldnames=fieldnames, delimiter="\t")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def require_columns(report: dict, conn: sqlite3.Connection, table: str, expected: list[str]) -> bool:
    if not has_table(conn, table):
        add_check(report, f"{table}_table_present", False, f"Missing table: {table}")
        return False
    actual = table_columns(conn, table)
    missing = [name for name in expected if name not in actual]
    add_check(report, f"{table}_required_columns", not missing, f"Missing columns: {missing}" if missing else f"{table} contains required columns.")
    return not missing


def skills_root() -> Path:
    override = environ.get("CODEX_SKILLS_ROOT")
    if override:
        return Path(override)
    return Path.home() / ".codex" / "skills"


def enforce_required_skills(report: dict) -> bool:
    root = skills_root()
    all_present = True
    for skill_name in REQUIRED_SKILLS:
        skill_dir = root / skill_name
        installed = skill_dir.exists() and (skill_dir / "SKILL.md").exists()
        add_check(
            report,
            f"required_skill_{skill_name}_installed",
            installed,
            f"Required skill path: {skill_dir}",
        )
        all_present = all_present and installed
    return all_present
