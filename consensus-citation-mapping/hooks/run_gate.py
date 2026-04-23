#!/usr/bin/env python3
import argparse
import importlib
import json
import sys
from pathlib import Path

from common import base_report, enforce_required_skills


MODULES = {
    1: "gate_01",
    2: "gate_02",
    3: "gate_03",
    4: "gate_04",
    5: "gate_05",
    6: "gate_06",
    7: "gate_07",
    8: "gate_08",
    9: "gate_09",
    10: "gate_10",
    11: "gate_11",
    12: "gate_12",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a consensus-citation-mapping gate hook.")
    parser.add_argument("--db", required=True, help="Path to citation_state.sqlite")
    parser.add_argument("--stage", required=True, type=int, help="Gate stage number")
    parser.add_argument("--artifacts-dir", required=True, help="Directory for JSON audit artifacts")
    args = parser.parse_args()

    module_name = MODULES.get(args.stage)
    if not module_name:
        print(f"No hook implemented for stage {args.stage}", file=sys.stderr)
        return 2

    hooks_dir = Path(__file__).resolve().parent
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))

    args_artifacts_dir = Path(args.artifacts_dir)
    report = base_report(stage=args.stage, db_path=Path(args.db), artifacts_dir=args_artifacts_dir)
    if not enforce_required_skills(report):
        args_artifacts_dir.mkdir(parents=True, exist_ok=True)
        out_path = args_artifacts_dir / f"gate_{args.stage:02d}_report.json"
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
        print(str(out_path))
        return 1

    module = importlib.import_module(module_name)
    report = module.run(db_path=Path(args.db), artifacts_dir=args_artifacts_dir)

    args_artifacts_dir.mkdir(parents=True, exist_ok=True)
    out_path = args_artifacts_dir / f"gate_{args.stage:02d}_report.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    print(str(out_path))
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
