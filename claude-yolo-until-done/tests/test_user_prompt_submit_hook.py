from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = SKILL_ROOT / "workflow"
if str(WORKFLOW_DIR) not in sys.path:
    sys.path.insert(0, str(WORKFLOW_DIR))

from claude_hook_bridge import user_prompt_submit


class UserPromptSubmitHookTest(unittest.TestCase):
    def test_active_run_blocks_ordinary_user_prompt_and_reinjects_next_action(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            run_root = project_dir / ".yolo"
            run_root.mkdir(parents=True)
            (run_root / "state.json").write_text(
                json.dumps(
                    {
                        "goal": "Implement the feature.",
                        "success_criteria": ["Tests pass."],
                        "status": "active",
                        "worker_claim": "",
                        "files_changed": [],
                        "verification_command": "",
                        "verification_result": "",
                        "submitted_at": "",
                        "review": {},
                        "reviewed_at": "",
                        "owner": "worker",
                        "next_action": "worker_update",
                        "plan_path": "docs/plan.md",
                        "spec_path": "docs/spec.md",
                        "updated_at": "2026-05-01T00:00:00Z"
                    }
                ),
                encoding="utf-8",
            )

            hook_input = {"prompt": "为什么停下来了，汇报一下进展"}
            with io.StringIO() as stream, contextlib.redirect_stdout(stream):
                decision = user_prompt_submit(project_dir, run_root, hook_input)
                payload = json.loads(stream.getvalue())

            self.assertEqual(decision, 0)
            self.assertEqual(payload["decision"], "block")
            self.assertIn("worker_update", payload["reason"])
            self.assertIn("state.json", payload["systemMessage"])


if __name__ == "__main__":
    unittest.main()
