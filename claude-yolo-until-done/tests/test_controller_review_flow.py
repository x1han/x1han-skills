from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP_PATH = SKILL_ROOT / "workflow" / "bootstrap.py"
CONTROLLER_PATH = SKILL_ROOT / "workflow" / "controller.py"


class ControllerReviewFlowTest(unittest.TestCase):
    def test_worker_submit_then_watcher_reject_approve_and_complete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            spec_path = project_dir / "spec.md"
            plan_path = project_dir / "plan.md"
            run_root = project_dir / "artifacts" / "run-001"

            spec_path.write_text("# Spec\n", encoding="utf-8")
            plan_path.write_text("# Plan\n", encoding="utf-8")

            bootstrap = subprocess.run(
                [
                    sys.executable,
                    str(BOOTSTRAP_PATH),
                    "--spec",
                    str(spec_path),
                    "--plan",
                    str(plan_path),
                    "--run-root",
                    str(run_root),
                    "--goal",
                    "Ship reviewed workflow state transitions.",
                    "--success-criterion",
                    "worker submissions move the run into watcher review.",
                    "--success-criterion",
                    "watchers can reject, approve, and complete the run.",
                ],
                cwd=project_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bootstrap.returncode, 0, bootstrap.stderr)

            submit = subprocess.run(
                [
                    sys.executable,
                    str(CONTROLLER_PATH),
                    "--run-root",
                    str(run_root),
                    "--actor",
                    "worker",
                    "--action",
                    "submit",
                    "--worker-claim",
                    "Implemented review flow.",
                    "--files-changed",
                    "workflow/controller.py",
                    "workflow/state.py",
                    "--verification-command",
                    "python -m unittest tests.test_controller_review_flow",
                    "--verification-result",
                    "pass",
                ],
                cwd=project_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(submit.returncode, 0, submit.stderr)

            state = json.loads((run_root / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "needs_review")
            self.assertEqual(state["owner"], "watcher")
            self.assertEqual(state["next_action"], "watcher_review")
            self.assertEqual(state["worker_claim"], "Implemented review flow.")
            self.assertEqual(state["files_changed"], ["workflow/controller.py", "workflow/state.py"])
            self.assertEqual(state["verification_command"], "python -m unittest tests.test_controller_review_flow")
            self.assertEqual(state["verification_result"], "pass")
            self.assertTrue(state["submitted_at"])
            self.assertEqual(state["review"], {})

            worker_complete = subprocess.run(
                [
                    sys.executable,
                    str(CONTROLLER_PATH),
                    "--run-root",
                    str(run_root),
                    "--actor",
                    "worker",
                    "--action",
                    "complete",
                ],
                cwd=project_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(worker_complete.returncode, 0)

            reject = subprocess.run(
                [
                    sys.executable,
                    str(CONTROLLER_PATH),
                    "--run-root",
                    str(run_root),
                    "--actor",
                    "watcher",
                    "--action",
                    "review",
                    "--verdict",
                    "rework_required",
                    "--scope-checked",
                    "workflow/controller.py",
                    "--problem",
                    "Completion is not gated on an approved review.",
                    "--required-rework",
                    "Require watcher approval before completion.",
                ],
                cwd=project_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(reject.returncode, 0, reject.stderr)

            state = json.loads((run_root / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "rework_required")
            self.assertEqual(state["owner"], "worker")
            self.assertEqual(state["next_action"], "worker_rework")
            self.assertEqual(state["review"]["verdict"], "rework_required")
            self.assertEqual(state["review"]["scope_checked"], ["workflow/controller.py"])
            self.assertEqual(state["review"]["problems"], ["Completion is not gated on an approved review."])
            self.assertEqual(state["review"]["required_rework"], ["Require watcher approval before completion."])
            self.assertEqual(state["review"]["acceptance_basis"], [])
            self.assertTrue(state["reviewed_at"])

            resubmit = subprocess.run(
                [
                    sys.executable,
                    str(CONTROLLER_PATH),
                    "--run-root",
                    str(run_root),
                    "--actor",
                    "worker",
                    "--action",
                    "submit",
                    "--worker-claim",
                    "Addressed watcher rework.",
                    "--files-changed",
                    "workflow/controller.py",
                    "workflow/state.py",
                    "--verification-command",
                    "python -m unittest tests.test_controller_review_flow",
                    "--verification-result",
                    "pass after rework",
                ],
                cwd=project_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(resubmit.returncode, 0, resubmit.stderr)

            approve = subprocess.run(
                [
                    sys.executable,
                    str(CONTROLLER_PATH),
                    "--run-root",
                    str(run_root),
                    "--actor",
                    "watcher",
                    "--action",
                    "review",
                    "--verdict",
                    "approve",
                    "--scope-checked",
                    "workflow/controller.py",
                    "workflow/state.py",
                    "--acceptance-basis",
                    "Completion is now gated on approved review.",
                    "--acceptance-basis",
                    "Submission and rework transitions match the workflow contract.",
                ],
                cwd=project_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(approve.returncode, 0, approve.stderr)

            state = json.loads((run_root / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "approved")
            self.assertEqual(state["owner"], "watcher")
            self.assertEqual(state["next_action"], "watcher_complete")
            self.assertEqual(state["review"]["verdict"], "approve")
            self.assertEqual(state["review"]["scope_checked"], ["workflow/controller.py", "workflow/state.py"])
            self.assertEqual(state["review"]["problems"], [])
            self.assertEqual(state["review"]["required_rework"], [])
            self.assertEqual(
                state["review"]["acceptance_basis"],
                [
                    "Completion is now gated on approved review.",
                    "Submission and rework transitions match the workflow contract.",
                ],
            )

            complete = subprocess.run(
                [
                    sys.executable,
                    str(CONTROLLER_PATH),
                    "--run-root",
                    str(run_root),
                    "--actor",
                    "watcher",
                    "--action",
                    "complete",
                ],
                cwd=project_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(complete.returncode, 0, complete.stderr)

            state = json.loads((run_root / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "complete")
            self.assertEqual(state["next_action"], "complete")
            self.assertEqual(state["owner"], "watcher")

            trace = (run_root / "trace.md").read_text(encoding="utf-8")
            self.assertIn("worker submit", trace)
            self.assertIn("claim=Implemented review flow.", trace)
            self.assertIn("verification=pass", trace)
            self.assertIn("watcher review: rework_required", trace)
            self.assertIn("problems=Completion is not gated on an approved review.", trace)
            self.assertIn("required_rework=Require watcher approval before completion.", trace)
            self.assertIn("watcher review: approve", trace)
            self.assertIn("acceptance_basis=Completion is now gated on approved review.; Submission and rework transitions match the workflow contract.", trace)
            self.assertIn("watcher complete", trace)

    def test_submit_does_not_leave_unfinished_run_without_runtime_gate_signal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            spec_path = project_dir / "spec.md"
            plan_path = project_dir / "plan.md"
            run_root = project_dir / ".yolo"

            spec_path.write_text("# Spec\n", encoding="utf-8")
            plan_path.write_text("# Plan\n", encoding="utf-8")

            bootstrap = subprocess.run(
                [
                    sys.executable,
                    str(BOOTSTRAP_PATH),
                    "--spec",
                    str(spec_path),
                    "--plan",
                    str(plan_path),
                    "--run-root",
                    str(run_root),
                    "--goal",
                    "Keep unfinished runs visibly blocked from ordinary continuation.",
                    "--success-criterion",
                    "worker submissions move the run into watcher review.",
                ],
                cwd=project_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bootstrap.returncode, 0, bootstrap.stderr)

            submit = subprocess.run(
                [
                    sys.executable,
                    str(CONTROLLER_PATH),
                    "--run-root",
                    str(run_root),
                    "--actor",
                    "worker",
                    "--action",
                    "submit",
                    "--worker-claim",
                    "Finished a verified batch and am handing off to watcher review.",
                    "--files-changed",
                    "src/example.py",
                    "--verification-command",
                    "pytest -q test/test_example.py",
                    "--verification-result",
                    "passed: 1 passed",
                ],
                cwd=project_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(submit.returncode, 0, submit.stderr)

            state = json.loads((run_root / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "needs_review")
            self.assertEqual(state["owner"], "watcher")
            self.assertEqual(state["next_action"], "watcher_review")

            self.assertIn("runtime_gate", state)
            self.assertEqual(state["runtime_gate"], "watcher_review_required")


if __name__ == "__main__":
    unittest.main()
