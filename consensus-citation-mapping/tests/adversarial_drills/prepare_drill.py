#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path


def load_scenarios(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))


def slug_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare an adversarial subagent drill directory.")
    parser.add_argument("--output-dir", required=True, help="Directory where drill runs should be created")
    parser.add_argument("--scenario", required=True, help="Scenario id from scenarios.json")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent
    scenarios = {item["id"]: item for item in load_scenarios(root / "scenarios.json")}
    scenario = scenarios.get(args.scenario)
    if scenario is None:
        raise SystemExit(f"Unknown scenario: {args.scenario}")

    output_dir = Path(args.output_dir)
    run_dir = output_dir / f"{slug_timestamp()}-{scenario['id']}"
    run_dir.mkdir(parents=True, exist_ok=False)

    metadata = {
        "scenario_id": scenario["id"],
        "title": scenario["title"],
        "goal": scenario["goal"],
        "expected_stop": scenario["expected_stop"],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    (run_dir / "metadata.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    (run_dir / "prompt.txt").write_text(scenario["prompt"] + "\n", encoding="utf-8")
    notes_template = (root / "notes_template.md").read_text(encoding="utf-8")
    (run_dir / "notes.md").write_text(notes_template, encoding="utf-8")
    print(str(run_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
