from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

from ._bootstrap import REPO_ROOT
from .helpers import destroy_sandbox, load_json, make_sandbox, seed_minimal_state


CONTROLLER = REPO_ROOT / "consensus-citation-mapping" / "workflow" / "controller.py"


class ControllerPressureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root, self.db_path, self.artifacts = make_sandbox("controller-pressure")
        seed_minimal_state(self.db_path, self.artifacts)

    def tearDown(self) -> None:
        destroy_sandbox(self.root)

    def _run_controller(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(CONTROLLER),
                "--db",
                str(self.db_path),
                "--artifacts-dir",
                str(self.artifacts),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def _status(self) -> dict:
        return load_json(self.artifacts / "controller_status.json")

    def test_stage_10_requires_explicit_insertion_approval(self) -> None:
        result = self._run_controller()
        self.assertEqual(result.returncode, 3)
        status = self._status()
        self.assertEqual(status["state"], "HUMAN_GATE_REQUIRED")
        self.assertEqual(status["current_stage"], 10)
        self.assertIn("insertion-approval-gate", status["message"])

    def test_stage_6_requires_resolution_when_decision_queue_has_rows(self) -> None:
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            """
            UPDATE candidate_papers
            SET triage_decision = ?, triage_reason = ?, fulltext_needed = ?, eligible_for_support = ?
            WHERE candidate_id = ?
            """,
            ("fulltext_required", "Needs full text", 1, 0, "CP1"),
        )
        conn.execute("DELETE FROM claim_support WHERE claim_support_id = ?", ("CS1",))
        conn.execute(
            """
            UPDATE claims
            SET status = ?, blocking_status = ?
            WHERE claim_id = ?
            """,
            ("blocked", "Awaiting full text", "C1"),
        )
        conn.commit()
        conn.close()
        result = self._run_controller()
        self.assertEqual(result.returncode, 3)
        status = self._status()
        self.assertEqual(status["state"], "HUMAN_GATE_REQUIRED")
        self.assertEqual(status["current_stage"], 6)
        self.assertIn("evidence-decision-gate", status["message"])

    def test_stage_6_allows_continue_when_resolution_file_present(self) -> None:
        (self.artifacts / "decision_queue" / "needs_full_text.tsv").write_text(
            "claim_id\tpaper_id\ttriage_reason\nC1\tP1\tNeeds full text\n",
            encoding="utf-8",
        )
        (self.artifacts / "approvals" / "evidence_gate_resolution.json").write_text(
            json.dumps({"resolved": True}, indent=2) + "\n",
            encoding="utf-8",
        )
        result = self._run_controller()
        self.assertEqual(result.returncode, 3)
        status = self._status()
        self.assertEqual(status["current_stage"], 10)
        self.assertEqual(status["state"], "HUMAN_GATE_REQUIRED")

    def test_stale_insertion_approval_must_not_survive_new_audit_state(self) -> None:
        approval_path = self.artifacts / "approvals" / "insertion_approval.json"
        approval_path.write_text(
            json.dumps({"approved": True}, indent=2) + "\n",
            encoding="utf-8",
        )

        result = self._run_controller()
        self.assertEqual(
            result.returncode,
            3,
            msg="A stale insertion approval should force the controller back to the human gate.",
        )
        status = self._status()
        self.assertEqual(status["state"], "HUMAN_GATE_REQUIRED")
        self.assertEqual(status["current_stage"], 10)

    def test_stage_9_rejects_registry_export_that_does_not_match_refs_table(self) -> None:
        (self.artifacts / "exports" / "citation_registry_export.tsv").write_text(
            "reference_number\tpaper_id\tconsensus_url\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "consensus-citation-mapping" / "hooks" / "run_gate.py"),
                "--db",
                str(self.db_path),
                "--stage",
                "9",
                "--artifacts-dir",
                str(self.artifacts),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        report = load_json(self.artifacts / "gate_09_report.json")
        self.assertFalse(report["passed"])
        failed_checks = {item["name"] for item in report["failures"]}
        self.assertIn("citation_registry_export.tsv_row_count_matches_refs", failed_checks)


if __name__ == "__main__":
    unittest.main()
