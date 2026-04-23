#!/usr/bin/env python3
import argparse
import importlib
import json
import sys
from pathlib import Path

from common import base_report, enforce_required_skills, load_manifest


MODULES = {
    "0a": "gate_0a",
    "0b": "gate_0b",
    "0c": "gate_0c",
    "0d": "gate_0d",
    "0e": "gate_0e",
    "0f": "gate_0f",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a results-to-introduction-discussion stage0 gate hook.")
    parser.add_argument("--stage", required=True, help="Stage id, for example 0a or 0f")
    parser.add_argument("--manifest", required=True, help="Path to stage0 manifest JSON")
    args = parser.parse_args()

    module_name = MODULES.get(args.stage.lower())
    if not module_name:
        print(f"No hook implemented for stage {args.stage}", file=sys.stderr)
        return 2

    hooks_dir = Path(__file__).resolve().parent
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))

    manifest_path = Path(args.manifest)
    manifest = load_manifest(manifest_path)
    artifacts_dir = Path(manifest["artifacts_dir"])
    report = base_report(args.stage.lower(), manifest_path)
    if not enforce_required_skills(report):
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        out_path = artifacts_dir / f"gate_{args.stage.lower()}_report.json"
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
        print(str(out_path))
        return 1

    module = importlib.import_module(module_name)
    report = module.run(manifest_path=manifest_path)

    artifacts_dir.mkdir(parents=True, exist_ok=True)
    out_path = artifacts_dir / f"gate_{args.stage.lower()}_report.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    print(str(out_path))
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
