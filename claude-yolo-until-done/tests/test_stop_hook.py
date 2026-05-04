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

from claude_hook_bridge import session_start, stop
from hook_settings import install_hook_set


class StopHookTest(unittest.TestCase):
    def test_session_start_reinjects_unfinished_workflow_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            run_root = project_dir / ".yolo"
            run_root.mkdir(parents=True)
            (run_root / "state.json").write_text(
                json.dumps(
                    {
                        "goal": "Fix it.",
                        "success_criteria": ["It works."],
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
                        "runtime_gate": "continue_required",
                        "plan_path": "docs/plan.md",
                        "spec_path": "docs/spec.md",
                        "updated_at": "2026-05-01T00:00:00Z",
                    }
                ),
                encoding="utf-8",
            )
            with io.StringIO() as stream, contextlib.redirect_stdout(stream):
                decision = session_start(project_dir, run_root)
                payload = json.loads(stream.getvalue())
            self.assertEqual(decision, 0)
            context = payload["hookSpecificOutput"]["additionalContext"]
            self.assertIn("reload state.json and continue the unfinished workflow now", context.lower())
            self.assertIn("worker_update", context)
            self.assertIn("continue_required", context)

    def test_stop_blocks_incomplete_workflow_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            run_root = project_dir / ".yolo"
            run_root.mkdir(parents=True)
            status_cases = {
                "active": "continue_required",
                "needs_review": "watcher_review_required",
                "rework_required": "continue_required",
                "approved": "watcher_completion_required",
            }
            for status, runtime_gate in status_cases.items():
                (run_root / "state.json").write_text(
                    json.dumps(
                        {
                            "goal": "Fix it.",
                            "success_criteria": ["It works."],
                            "status": status,
                            "worker_claim": "",
                            "files_changed": [],
                            "verification_command": "",
                            "verification_result": "",
                            "submitted_at": "",
                            "review": {},
                            "reviewed_at": "",
                            "owner": "worker",
                            "next_action": "worker_update",
                            "runtime_gate": runtime_gate,
                            "plan_path": "docs/plan.md",
                            "spec_path": "docs/spec.md",
                            "updated_at": "2026-05-01T00:00:00Z",
                        }
                    ),
                    encoding="utf-8",
                )
                with io.StringIO() as stream, contextlib.redirect_stdout(stream):
                    decision = stop(project_dir, run_root, {})
                    payload = json.loads(stream.getvalue())
                self.assertEqual(decision, 0)
                self.assertEqual(payload["decision"], "block")
                self.assertIn(status, payload["reason"])
                self.assertIn("continue the current goal", payload["reason"])
                self.assertIn(runtime_gate, payload["reason"])

    def test_stop_blocks_invalid_complete_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            run_root = project_dir / ".yolo"
            run_root.mkdir(parents=True)
            (run_root / "state.json").write_text(
                json.dumps(
                    {
                        "goal": "Fix it.",
                        "success_criteria": ["It works."],
                        "status": "complete",
                        "worker_claim": "Updated src/app.py.",
                        "files_changed": ["src/app.py"],
                        "verification_command": "pytest -q",
                        "verification_result": "passed: 1 passed",
                        "submitted_at": "2026-05-01T00:00:00Z",
                        "review": {"verdict": "rework_required", "scope_checked": [], "problems": ["x"], "required_rework": ["y"], "acceptance_basis": []},
                        "reviewed_at": "2026-05-01T00:01:00Z",
                        "owner": "watcher",
                        "next_action": "complete",
                        "runtime_gate": "complete",
                        "plan_path": "docs/plan.md",
                        "spec_path": "docs/spec.md",
                        "updated_at": "2026-05-01T00:01:00Z",
                    }
                ),
                encoding="utf-8",
            )
            with io.StringIO() as stream, contextlib.redirect_stdout(stream):
                decision = stop(project_dir, run_root, {})
                payload = json.loads(stream.getvalue())
            self.assertEqual(decision, 0)
            self.assertEqual(payload["decision"], "block")
            self.assertIn("completion validation", payload["reason"])

    def test_stop_blocks_when_workflow_marker_exists_but_state_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            run_root = project_dir / ".yolo"
            settings_path = project_dir / ".claude" / "settings.local.json"
            bridge_path = WORKFLOW_DIR / "claude_hook_bridge.py"

            settings = install_hook_set(settings_path, Path(sys.executable), bridge_path, ".yolo", ".claude/settings.local.json")

            self.assertIn("SessionStart", settings["hooks"])
            self.assertIn("Stop", settings["hooks"])
            self.assertIn("SessionEnd", settings["hooks"])
            self.assertNotIn("UserPromptSubmit", settings["hooks"])

            with io.StringIO() as stream, contextlib.redirect_stdout(stream):
                decision = stop(project_dir, run_root, {})
                payload = json.loads(stream.getvalue())

            self.assertEqual(decision, 0)
            self.assertEqual(payload["decision"], "block")
            self.assertIn("state.json", payload["reason"])


if __name__ == "__main__":
    unittest.main()
