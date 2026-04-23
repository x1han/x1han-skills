from __future__ import annotations

import os
import subprocess
import sys
import unittest

from ._bootstrap import REPO_ROOT
from .helpers import destroy_sandbox, load_json, make_sandbox, seed_minimal_state


RUN_GATE = REPO_ROOT / "consensus-citation-mapping" / "hooks" / "run_gate.py"


class RunGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root, self.db_path, self.artifacts = make_sandbox("run-gate")
        seed_minimal_state(self.db_path, self.artifacts)

    def tearDown(self) -> None:
        destroy_sandbox(self.root)

    def test_run_gate_returns_2_for_unknown_stage(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                str(RUN_GATE),
                "--db",
                str(self.db_path),
                "--stage",
                "99",
                "--artifacts-dir",
                str(self.artifacts),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)

    def test_gate_10_fails_when_insertion_approval_json_is_missing(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                str(RUN_GATE),
                "--db",
                str(self.db_path),
                "--stage",
                "10",
                "--artifacts-dir",
                str(self.artifacts),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        report = load_json(self.artifacts / "gate_10_report.json")
        self.assertFalse(report["passed"])
        failed_checks = {item["name"] for item in report["failures"]}
        self.assertIn("insertion_approval_exists", failed_checks)

    def test_gate_fails_when_required_scientific_skill_is_missing(self) -> None:
        skills_root = self.root / "mock_skills"
        (skills_root / "scientific-critical-thinking").mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["CODEX_SKILLS_ROOT"] = str(skills_root)

        result = subprocess.run(
            [
                sys.executable,
                str(RUN_GATE),
                "--db",
                str(self.db_path),
                "--stage",
                "1",
                "--artifacts-dir",
                str(self.artifacts),
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        self.assertEqual(result.returncode, 1)
        report = load_json(self.artifacts / "gate_01_report.json")
        self.assertFalse(report["passed"])
        failed_checks = {item["name"] for item in report["failures"]}
        self.assertIn("required_skill_scientific-writing_installed", failed_checks)


if __name__ == "__main__":
    unittest.main()
