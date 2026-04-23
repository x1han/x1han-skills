#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def load_manifest(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload["stages"]


def file_has_data_rows(path: Path) -> bool:
    if not path.exists():
        return False
    lines = path.read_text(encoding="utf-8").splitlines()
    return len(lines) > 1


def resolution_allows_continue(path: Path) -> bool:
    if not path.exists():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    return bool(payload.get("approved") or payload.get("resolved"))


def resolution_is_fresh(path: Path, freshness_sources: list[Path]) -> bool:
    if not path.exists():
        return False
    if not freshness_sources:
        return True
    resolution_mtime = path.stat().st_mtime
    for source in freshness_sources:
        if source.exists() and source.stat().st_mtime > resolution_mtime:
            return False
    return True


def write_status(artifacts_dir: Path, payload: dict) -> None:
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    (artifacts_dir / "controller_status.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )


def evaluate_human_gate(gate: dict, artifacts_dir: Path) -> tuple[bool, list[str], Path]:
    pending_files = [artifacts_dir / relative for relative in gate.get("pending_files", [])]
    freshness_sources = [artifacts_dir / relative for relative in gate.get("freshness_sources", [])]
    require_pending_rows = gate.get("require_pending_rows", False)
    pending_hits = [str(path) for path in pending_files if (file_has_data_rows(path) if require_pending_rows else path.exists())]
    resolution_file = artifacts_dir / gate["resolution_file"]
    if not pending_hits and require_pending_rows:
        return True, [], resolution_file
    allowed = resolution_allows_continue(resolution_file) and resolution_is_fresh(resolution_file, freshness_sources)
    return allowed, pending_hits, resolution_file


def run_stage(stage: int, db_path: Path, artifacts_dir: Path, hook_runner: Path) -> tuple[int, Path]:
    cmd = [sys.executable, str(hook_runner), "--db", str(db_path), "--stage", str(stage), "--artifacts-dir", str(artifacts_dir)]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    report_path = artifacts_dir / f"gate_{stage:02d}_report.json"
    if result.stdout.strip():
        report_path = Path(result.stdout.strip().splitlines()[-1])
    return result.returncode, report_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the consensus citation workflow controller.")
    parser.add_argument("--db", required=True, help="Path to citation_state.sqlite")
    parser.add_argument("--artifacts-dir", required=True, help="Artifact directory for reports and queues")
    parser.add_argument("--start-stage", type=int, default=1, help="Stage to start from")
    parser.add_argument("--through-stage", type=int, default=12, help="Final stage to attempt")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent
    manifest_path = root / "stage_manifest.json"
    hook_runner = root.parent / "hooks" / "run_gate.py"
    artifacts_dir = Path(args.artifacts_dir)
    db_path = Path(args.db)
    stages = [stage for stage in load_manifest(manifest_path) if args.start_stage <= stage["stage"] <= args.through_stage]

    status = {
        "db_path": str(db_path),
        "artifacts_dir": str(artifacts_dir),
        "current_stage": None,
        "completed_stages": [],
        "state": "RUNNING",
        "message": "",
    }
    write_status(artifacts_dir, status)

    for stage in stages:
        stage_no = stage["stage"]
        status["current_stage"] = stage_no

        pre_gate = stage.get("pre_human_gate")
        if pre_gate:
            allowed, pending, resolution = evaluate_human_gate(pre_gate, artifacts_dir)
            if not allowed:
                status["state"] = "HUMAN_GATE_REQUIRED"
                status["message"] = f"Pre-stage human gate '{pre_gate['name']}' blocks Stage {stage_no}."
                status["pending_files"] = pending
                status["resolution_file"] = str(resolution)
                write_status(artifacts_dir, status)
                return 3

        returncode, report_path = run_stage(stage_no, db_path, artifacts_dir, hook_runner)
        if returncode != 0:
            status["state"] = "STAGE_FAILED"
            status["message"] = f"Stage {stage_no} failed hook validation."
            status["report_file"] = str(report_path)
            write_status(artifacts_dir, status)
            return 1

        status["completed_stages"].append(stage_no)

        post_gate = stage.get("post_human_gate")
        if post_gate:
            allowed, pending, resolution = evaluate_human_gate(post_gate, artifacts_dir)
            if not allowed:
                status["state"] = "HUMAN_GATE_REQUIRED"
                status["message"] = f"Post-stage human gate '{post_gate['name']}' requires review after Stage {stage_no}."
                status["pending_files"] = pending
                status["resolution_file"] = str(resolution)
                write_status(artifacts_dir, status)
                return 3

    status["state"] = "COMPLETE"
    status["message"] = f"Completed stages {status['completed_stages'][-1] if status['completed_stages'] else 'none'} through requested range."
    write_status(artifacts_dir, status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
