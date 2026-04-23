from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

from ._bootstrap import REPO_ROOT
from .helpers import destroy_sandbox, load_json, make_sandbox, write_manifest


RUN_GATE = REPO_ROOT / "results-to-introduction-discussion" / "hooks" / "run_gate.py"


class RunGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_sandbox("run-gate")
        self.manifest_path = write_manifest(self.root)
        self.artifacts_dir = self.root / "artifacts"

    def tearDown(self) -> None:
        destroy_sandbox(self.root)

    def test_run_gate_returns_2_for_unknown_stage(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                str(RUN_GATE),
                "--stage",
                "0z",
                "--manifest",
                str(self.manifest_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)

    def test_gate_fails_when_required_scientific_skill_is_missing(self) -> None:
        skills_root = self.root / "mock_skills"
        (skills_root / "scientific-critical-thinking").mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["CODEX_SKILLS_ROOT"] = str(skills_root)

        result = subprocess.run(
            [
                sys.executable,
                str(RUN_GATE),
                "--stage",
                "0a",
                "--manifest",
                str(self.manifest_path),
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        self.assertEqual(result.returncode, 1)
        report = load_json(self.artifacts_dir / "gate_0a_report.json")
        self.assertFalse(report["passed"])
        failed_checks = {item["name"] for item in report["failures"]}
        self.assertIn("required_skill_scientific-writing_installed", failed_checks)

    def test_gate_accepts_utf8_bom_manifest(self) -> None:
        manifest_text = self.manifest_path.read_text(encoding="utf-8")
        self.manifest_path.write_text(manifest_text, encoding="utf-8-sig")

        skills_root = self.root / "mock_skills"
        for skill_name in ("scientific-critical-thinking", "scientific-writing"):
            skill_dir = skills_root / skill_name
            skill_dir.mkdir(parents=True, exist_ok=True)
            (skill_dir / "SKILL.md").write_text(f"# {skill_name}\n", encoding="utf-8")

        env = os.environ.copy()
        env["CODEX_SKILLS_ROOT"] = str(skills_root)

        result = subprocess.run(
            [
                sys.executable,
                str(RUN_GATE),
                "--stage",
                "0e",
                "--manifest",
                str(self.manifest_path),
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        self.assertEqual(result.returncode, 1)
        report = load_json(self.artifacts_dir / "gate_0e_report.json")
        self.assertIn("checks", report)


if __name__ == "__main__":
    unittest.main()
