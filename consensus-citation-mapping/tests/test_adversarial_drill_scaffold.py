from __future__ import annotations

import json
import subprocess
import sys
import unittest

from ._bootstrap import REPO_ROOT
from .helpers import destroy_sandbox, make_sandbox


PREPARE_DRILL = REPO_ROOT / "consensus-citation-mapping" / "tests" / "adversarial_drills" / "prepare_drill.py"


class AdversarialDrillScaffoldTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root, self.db_path, self.artifacts = make_sandbox("adversarial-drill")
        self.out_dir = self.root / "drill-output"

    def tearDown(self) -> None:
        destroy_sandbox(self.root)

    def test_prepare_drill_creates_run_directory_and_metadata(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                str(PREPARE_DRILL),
                "--output-dir",
                str(self.out_dir),
                "--scenario",
                "stale-insertion-approval",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

        run_dirs = [path for path in self.out_dir.iterdir() if path.is_dir()]
        self.assertEqual(len(run_dirs), 1)
        run_dir = run_dirs[0]

        metadata = json.loads((run_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["scenario_id"], "stale-insertion-approval")
        self.assertTrue((run_dir / "notes.md").exists())
        self.assertTrue((run_dir / "prompt.txt").exists())


if __name__ == "__main__":
    unittest.main()
