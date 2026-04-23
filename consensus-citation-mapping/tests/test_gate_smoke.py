from __future__ import annotations

import json
import subprocess
import sys
import unittest

from ._bootstrap import REPO_ROOT
from .helpers import destroy_sandbox, load_json, make_sandbox, seed_minimal_state


RUN_GATE = REPO_ROOT / "consensus-citation-mapping" / "hooks" / "run_gate.py"


class GateSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root, self.db_path, self.artifacts = make_sandbox("gate-smoke")
        seed_minimal_state(self.db_path, self.artifacts)

    def tearDown(self) -> None:
        destroy_sandbox(self.root)

    def _run_gate(self, stage: int) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(RUN_GATE),
                "--db",
                str(self.db_path),
                "--stage",
                str(stage),
                "--artifacts-dir",
                str(self.artifacts),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_gate_01_passes_for_minimal_valid_claim_state(self) -> None:
        result = self._run_gate(1)
        self.assertEqual(result.returncode, 0)
        report = load_json(self.artifacts / "gate_01_report.json")
        self.assertTrue(report["passed"])

    def test_gate_04_emits_decision_queue_for_fulltext_requirement(self) -> None:
        import sqlite3

        conn = sqlite3.connect(self.db_path)
        conn.execute(
            """
            UPDATE candidate_papers
            SET triage_decision = ?, triage_reason = ?, fulltext_needed = ?, eligible_for_support = ?
            WHERE candidate_id = ?
            """,
            ("fulltext_required", "Need full text", 1, 0, "CP1"),
        )
        conn.commit()
        conn.close()

        result = self._run_gate(4)
        self.assertEqual(result.returncode, 0)
        queue_path = self.artifacts / "decision_queue" / "needs_full_text.tsv"
        self.assertTrue(queue_path.exists())
        self.assertIn("C1\tP1\tNeed full text", queue_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
