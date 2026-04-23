from __future__ import annotations

import json
from pathlib import Path

from common import add_check, base_report


def run(db_path: Path, artifacts_dir: Path) -> dict:
    report = base_report(stage=10, db_path=db_path, artifacts_dir=artifacts_dir)
    approval_path = artifacts_dir / "approvals" / "insertion_approval.json"
    exists = approval_path.exists()
    add_check(report, "insertion_approval_exists", exists, f"Expected approval file: {approval_path}")
    if not exists:
        return report

    approval = json.loads(approval_path.read_text(encoding="utf-8"))
    approved = bool(approval.get("approved"))
    add_check(report, "insertion_approval_granted", approved, f"Approval payload: {approval}")
    return report
