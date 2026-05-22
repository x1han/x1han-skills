#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from bootstrap import bootstrap_run, fail_if_unsupported_headless_mode
from checklist import build_checklist_from_state
from hook_settings import HOOK_RESULT_KEY, agent_worktree_environment_approval_payload, agent_worktree_problem, install_hook_set, installed_hook_config_hash, load_json as load_settings_json
from lifecycle import is_completed_cleanup_state
from loop_scheduler import loop_execution_unit_problem
from orchestrator import recover_dispatch_for_resume
from state import append_trace_event, build_current_task_view, build_loop_state, cleanup_receipt_path, detect_dialogue_language, load_json, load_state, serialize_path, state_path, trace_path, transition_state, write_json
from validate_grill_docs import GrillDocsError, ensure_ready_for_execution, has_template_only_lines, plan_quality_errors, status_value


ACTIVE_ENTRYPOINT = "cli"
HEADLESS_ENTRYPOINT = "print"


def read_process_chain() -> str:
    try:
        result = subprocess.run(
            ["ps", "-o", "pid,ppid,args", "-p", str(os.getpid()), str(os.getppid())],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout


def verify_runtime() -> dict:
    fail_if_unsupported_headless_mode()
    entrypoint = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "")
    if entrypoint and entrypoint != ACTIVE_ENTRYPOINT:
        raise SystemExit(f"Unsupported Claude Code entrypoint: {entrypoint}")

    process_chain = read_process_chain()
    skip_permissions_verified = "--dangerously-skip-permissions" in process_chain

    return {
        "entrypoint": entrypoint or ACTIVE_ENTRYPOINT,
        "process_chain": process_chain,
        "skip_permissions_verified": skip_permissions_verified,
        "warnings": [] if skip_permissions_verified else ["Could not positively verify --dangerously-skip-permissions for the current Claude Code session."],
    }



def classify_run(run_root: Path, run_root_arg: str) -> str:
    has_state = state_path(run_root).exists()
    has_trace = trace_path(run_root).exists()
    if has_state and has_trace:
        state = load_state(run_root)
        if is_completed_cleanup_state(state):
            if cleanup_receipt_path(run_root).exists():
                return "completed_cleanup"
            emit_blocked_payload(repair_state_payload(run_root_arg, f"{run_root_arg}/cleanup_receipt.json is missing from completed cleanup bundle"))
        if state.get("status") == "complete":
            emit_blocked_payload(repair_state_payload(run_root_arg, "completed cleanup state is invalid or incomplete"))
        return "continue_run"
    if has_state:
        emit_blocked_payload(repair_state_payload(run_root_arg, f"{run_root_arg}/state.json exists without {run_root_arg}/trace.md"))
    if has_trace:
        emit_blocked_payload(repair_state_payload(run_root_arg, f"{run_root_arg}/trace.md exists without {run_root_arg}/state.json"))
    return "new_run"


def require_state_version(state: dict) -> int:
    state_version = state.get("state_version")
    if not isinstance(state_version, int) or state_version < 1:
        raise SystemExit("Continue-run state is missing valid positive integer state_version.")
    return state_version


def validate_authoritative_task_state(state: dict) -> None:
    require_state_version(state)
    task_inputs = state.get("task_inputs")
    if not isinstance(task_inputs, dict) or not task_inputs:
        raise SystemExit("Continue-run state is missing task_inputs needed to validate watcher_checklist.json")

    task_id = str(state.get("task_id", "")).strip()
    task_title = str(state.get("task_title", "")).strip()
    input_task_id = str(task_inputs.get("task_id", "")).strip()
    input_task_title = str(task_inputs.get("task_title", "")).strip()

    if not task_id:
        raise SystemExit("Continue-run state is missing non-empty task_id needed to validate watcher_checklist.json")
    if not task_title:
        raise SystemExit("Continue-run state is missing non-empty task_title needed to validate watcher_checklist.json")
    if not input_task_id:
        raise SystemExit("Continue-run state is missing non-empty task_inputs.task_id needed to validate watcher_checklist.json")
    if not input_task_title:
        raise SystemExit("Continue-run state is missing non-empty task_inputs.task_title needed to validate watcher_checklist.json")
    if task_id != input_task_id:
        raise SystemExit("Continue-run mismatch: state task_id does not match task_inputs.task_id")
    if task_title != input_task_title:
        raise SystemExit("Continue-run mismatch: state task_title does not match task_inputs.task_title")



def load_current_checklist_task(checklist_path: Path, state: dict) -> dict:
    validate_authoritative_task_state(state)
    expected_current_task = build_current_task_view(state)
    expected_checklist = build_checklist_from_state(state)
    if not checklist_path.exists():
        write_json(checklist_path, expected_checklist)
        return expected_current_task

    checklist = load_json(checklist_path)
    if checklist != expected_checklist:
        write_json(checklist_path, expected_checklist)
        return expected_current_task

    return checklist.get("current_task", {})


def is_default_grill_storm_bundle(project_dir: Path, spec_path: Path, plan_path: Path) -> bool:
    docs_root = (project_dir / "docs").resolve()
    return spec_path == (docs_root / "spec.md").resolve() and plan_path == (docs_root / "plan.md").resolve()



def validate_grill_storm_bundle(project_dir: Path) -> None:
    try:
        ensure_ready_for_execution(project_dir, "docs")
    except GrillDocsError as error:
        raise SystemExit(f"grill-storm planning docs are not execution-ready: {error}") from error



def validate_explicit_planning_artifacts(spec_path: Path, plan_path: Path) -> None:
    spec_text = spec_path.read_text(encoding="utf-8")
    plan_text = plan_path.read_text(encoding="utf-8")
    errors: list[str] = []
    if status_value(spec_text) != "approved":
        errors.append("explicit spec is not approved")
    if status_value(plan_text) != "approved":
        errors.append("explicit plan is not approved")
    if has_template_only_lines(spec_text):
        errors.append("explicit spec contains template-only placeholders")
    if has_template_only_lines(plan_text):
        errors.append("explicit plan contains template-only placeholders")
    if "## Acceptance Criteria" not in spec_text:
        errors.append("explicit spec is missing acceptance criteria")
    if "## Steps" not in plan_text:
        errors.append("explicit plan is missing implementation steps")
    errors.extend(f"explicit {error}" for error in plan_quality_errors(plan_text))
    if errors:
        raise SystemExit("explicit spec/plan are not execution-ready: " + "; ".join(errors))



def default_grill_storm_paths(project_dir: Path) -> tuple[Path, Path]:
    docs_root = project_dir / "docs"
    return (docs_root / "spec.md").resolve(), (docs_root / "plan.md").resolve()



def resolve_planning_paths(project_dir: Path, spec_arg: str | None, plan_arg: str | None) -> tuple[Path, Path, str]:
    if bool(spec_arg) != bool(plan_arg):
        raise SystemExit("--spec and --plan must be provided together, or both omitted to use default grill-storm docs.")
    if spec_arg and plan_arg:
        return Path(spec_arg).resolve(), Path(plan_arg).resolve(), "explicit"
    spec_path, plan_path = default_grill_storm_paths(project_dir)
    return spec_path, plan_path, "grill-storm"



def grill_storm_status_text(project_dir: Path) -> str:
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parent / "grill_storm.py"), "--status", "--project-dir", str(project_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    text = (result.stdout or result.stderr).strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text
    status = payload.get("status")
    if status in {"human_dialogue", "human_spec_review", "human_plan_review"}:
        return text + "\nmain session must ask the human and record approval with workflow/human_approvals.py before execution."
    return text



def emit_blocked_payload(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=True))
    raise SystemExit(1)


def missing_default_docs_payload(project_dir: Path) -> dict:
    return {
        "classification": "planning_needed",
        "action": "init_planning",
        "current_state": "Planning docs are not present yet.",
        "evidence": str((project_dir / "docs").resolve()),
        "blocked_on": "docs/intent.md docs/open-questions.md docs/decisions.md docs/spec.md docs/plan.md",
        "next": "Create planning docs: run workflow/init_grill_docs.py --project-dir <project> --request <request>, then author and review docs/spec.md and docs/plan.md before execution approval.",
        "human_required": True,
    }


def planning_not_ready_payload(project_dir: Path, detail: str) -> dict:
    lower_detail = detail.lower()
    needs_planning = any(
        marker in lower_detail
        for marker in (
            "missing accepted muse",
            "missing accepted logos",
            "missing accepted logos spec self-review",
            "still contains template-only",
            "still contains blocking",
            "missing acceptance criteria",
            "missing implementation steps",
            "forbidden placeholder marker",
            "missing exact files",
            "missing exact commands",
            "missing expected outputs",
            "plan.md is missing",
            "next_actor",
        )
    )
    explicit_human_status = any(
        marker in lower_detail for marker in ("human_spec_review", "human_plan_review", "human_dialogue", '"status": "ask_user"')
    )
    approval_only_blocker = (
        "missing accepted human" in lower_detail
        or "missing verified human" in lower_detail
        or "main session must ask the human" in lower_detail
    )
    human_required = explicit_human_status or approval_only_blocker
    await_human_approval = explicit_human_status or (approval_only_blocker and not needs_planning)
    return {
        "classification": "planning_needed",
        "action": "await_human_approval" if await_human_approval else "continue_planning",
        "current_state": "Planning docs exist but are not ready for execution.",
        "evidence": str((project_dir / "docs").resolve()),
        "blocked_on": detail,
        "next": "Record required human approval before execution." if await_human_approval else "Resolve the blocker in docs/, then rerun preflight.",
        "human_required": human_required,
    }


def repair_state_payload(run_root_arg: str, blocked_on: str) -> dict:
    return {
        "classification": "invalid_run",
        "action": "repair_state",
        "current_state": "Run bundle is incomplete or inconsistent.",
        "evidence": run_root_arg,
        "blocked_on": blocked_on,
        "next": "Safe next step: repair the run bundle, or cancel/remove the incomplete run root after confirming no work must be preserved.",
        "human_required": True,
    }


MAX_TRACKED_WORKSPACE_EVIDENCE_LINES = 20


def tracked_workspace_changes(project_dir: Path) -> list[str]:
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no", "--"],
            cwd=project_dir,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return []
    if result.returncode != 0:
        return []
    changes = [line for line in result.stdout.splitlines() if line.strip()]
    if len(changes) <= MAX_TRACKED_WORKSPACE_EVIDENCE_LINES:
        return changes
    omitted = len(changes) - MAX_TRACKED_WORKSPACE_EVIDENCE_LINES
    return changes[:MAX_TRACKED_WORKSPACE_EVIDENCE_LINES] + [f"... {omitted} more tracked changes omitted"]


def interrupted_worker_workspace_problem(project_dir: Path, state: dict) -> str:
    if state.get("status") != "active" or state.get("owner") != "worker":
        return ""
    if state.get("submitted_at") or state.get("worker_claim"):
        return ""
    changes = tracked_workspace_changes(project_dir)
    if not changes:
        return ""
    return "\n".join(changes)


def interrupted_worker_workspace_payload(project_dir: Path, blocked_on: str) -> dict:
    return {
        "classification": "interrupted_worker_workspace",
        "action": "recover_worker_changes",
        "current_state": "Worker changed tracked files but did not submit a durable result.",
        "evidence": str(project_dir),
        "blocked_on": blocked_on,
        "next": "Inspect the tracked changes and use worker-submit, worker-blocker, or cancel after deciding how to preserve or discard the work.",
        "human_required": True,
    }


def completed_cleanup_payload(run_root: Path, run_root_arg: str) -> dict:
    return {
        "classification": "completed_cleanup",
        "action": "inspect_completed_cleanup",
        "current_state": "Completed cleanup evidence bundle is preserved; ordinary use is unblocked.",
        "evidence": f"{run_root_arg}/state.json, {run_root_arg}/trace.md, and {run_root_arg}/cleanup_receipt.json",
        "blocked_on": "",
        "next": "Inspect the completed cleanup bundle if needed, or start a fresh run after archiving/removing it.",
        "human_required": False,
        "run_root": str(run_root),
        "state_path": str(state_path(run_root)),
        "trace_path": str(trace_path(run_root)),
        "cleanup_receipt_path": str(cleanup_receipt_path(run_root)),
    }


def subagent_workspace_required_payload() -> dict:
    return {
        "classification": "subagent_workspace_required",
        "action": "choose_subagent_workspace",
        "current_state": "Choose where role agents should run before starting.",
        "evidence": "No explicit subagent workspace mode was provided for this new execution run.",
        "blocked_on": "Subagent workspace mode is not selected.",
        "next": "Shared tree: rerun with --agent-workspace direct. Isolated worktrees: rerun with --agent-workspace worktree after git/worktree setup is ready.",
        "human_required": True,
        "options": ["direct", "worktree"],
    }



def resolve_agent_workspace(agent_workspace: str | None, agent_isolation: str | None) -> tuple[str, bool]:
    workspace_isolation = {"direct": "none", "worktree": "worktree"}.get(agent_workspace or "")
    if workspace_isolation is not None and agent_isolation is not None and workspace_isolation != agent_isolation:
        raise ValueError(
            "Conflicting subagent workspace options: "
            f"--agent-workspace {agent_workspace} maps to agent_isolation={workspace_isolation!r}, "
            f"but --agent-isolation {agent_isolation} was provided."
        )
    if workspace_isolation is not None:
        return workspace_isolation, True
    if agent_isolation is not None:
        return agent_isolation, True
    return "none", False



def validate_agent_worktree_readiness(project_dir: Path, settings_path: Path, agent_isolation: str, roles: str) -> None:
    if agent_isolation != "worktree":
        return
    problem = agent_worktree_problem(project_dir, settings_path, roles)
    if problem:
        emit_blocked_payload(agent_worktree_environment_approval_payload(problem))



def require_planning_inputs_ready(project_dir: Path, spec_path: Path, plan_path: Path, planning_source: str) -> None:
    if planning_source == "grill-storm" and (not spec_path.exists() or not plan_path.exists()):
        emit_blocked_payload(missing_default_docs_payload(project_dir))

    if not spec_path.exists():
        raise SystemExit(f"Spec not found: {spec_path}")
    if not plan_path.exists():
        raise SystemExit(f"Plan not found: {plan_path}")

    try:
        if planning_source == "grill-storm" or is_default_grill_storm_bundle(project_dir, spec_path, plan_path):
            validate_grill_storm_bundle(project_dir)
        else:
            validate_explicit_planning_artifacts(spec_path, plan_path)
    except SystemExit as error:
        status = grill_storm_status_text(project_dir) if planning_source == "grill-storm" else ""
        detail = str(error)
        if status:
            detail = f"{detail}\ngrill-storm status: {status}"
        emit_blocked_payload(planning_not_ready_payload(project_dir, detail))



def validate_continue_run_paths(state: dict, project_dir: Path, spec_path: Path, plan_path: Path) -> None:
    expected_spec_path = state.get("spec_path")
    expected_plan_path = state.get("plan_path")
    actual_spec_path = serialize_path(spec_path, project_dir)
    actual_plan_path = serialize_path(plan_path, project_dir)
    if expected_spec_path != actual_spec_path:
        raise SystemExit(
            "Continue-run mismatch: --spec does not match existing run bundle "
            f"(state spec_path={expected_spec_path!r}, provided={actual_spec_path!r})"
        )
    if expected_plan_path != actual_plan_path:
        raise SystemExit(
            "Continue-run mismatch: --plan does not match existing run bundle "
            f"(state plan_path={expected_plan_path!r}, provided={actual_plan_path!r})"
        )



def validate_continue_run_agent_isolation(state: dict, requested_agent_isolation: str) -> None:
    existing = str(state.get("agent_isolation", "none")).strip() or "none"
    if existing != requested_agent_isolation:
        raise SystemExit(
            "Continue-run mismatch: --agent-isolation does not match existing run bundle "
            f"(state agent_isolation={existing!r}, provided={requested_agent_isolation!r})"
        )



def validate_continue_run_mode(state: dict, requested_mode: str, requested_loop: dict) -> None:
    existing_mode = str(state.get("mode", "acyclic")).strip() or "acyclic"
    if existing_mode != requested_mode:
        raise SystemExit(
            "Continue-run mismatch: --mode does not match existing run bundle "
            f"(state mode={existing_mode!r}, provided={requested_mode!r})"
        )

    existing_loop = state.get("loop")
    if not isinstance(existing_loop, dict):
        existing_loop = build_loop_state("acyclic") if existing_mode == "acyclic" else {}
    comparable_existing = {
        "enabled": existing_loop.get("enabled"),
        "max_iterations": existing_loop.get("max_iterations"),
        "stop_on_convergence": existing_loop.get("stop_on_convergence"),
    }
    comparable_requested = {
        "enabled": requested_loop.get("enabled"),
        "max_iterations": requested_loop.get("max_iterations"),
        "stop_on_convergence": requested_loop.get("stop_on_convergence"),
    }
    if comparable_existing != comparable_requested:
        raise SystemExit(
            "Continue-run mismatch: loop policy does not match existing run bundle "
            f"(state loop={comparable_existing!r}, provided={comparable_requested!r})"
        )



def persist_hook_config_hash(run_root: Path, hook_hash: str, state: dict | None = None) -> dict:
    current_state = load_state(run_root) if state is None else state
    if str(current_state.get("hook_config_hash", "")).strip() == hook_hash:
        return current_state

    def apply_transition(authoritative_state: dict, _: str) -> None:
        authoritative_state["hook_config_hash"] = hook_hash

    return transition_state(
        run_root,
        actor="preflight",
        action="persist_hook_config_hash",
        expected_version=require_state_version(current_state),
        apply_transition=apply_transition,
    )



def validate_installed_hook_config(settings_path: Path, run_root_arg: str, state: dict) -> None:
    settings = load_settings_json(settings_path)
    expected_hash = str(state.get("hook_config_hash", "")).strip()
    if not expected_hash:
        raise SystemExit("Continue-run state is missing hook_config_hash; hook integrity cannot be verified.")
    actual_hash = installed_hook_config_hash(settings, run_root_arg)
    if actual_hash != expected_hash:
        raise SystemExit(
            "Continue-run hook_config_hash mismatch: installed hooks for this run root no longer match state.json."
        )


def hook_install_changed(settings: dict) -> bool:
    return bool(settings.get(HOOK_RESULT_KEY, {}).get("changed", False))


def main() -> int:
    parser = argparse.ArgumentParser(description="Classify and prepare a claude-yolo-until-done run before execution.")
    parser.add_argument("--project-dir", required=True, help="Target project directory")
    parser.add_argument("--spec", help="Approved spec path; omit with --plan to use default grill-storm docs")
    parser.add_argument("--plan", help="Approved implementation plan path; omit with --spec to use default grill-storm docs")
    parser.add_argument("--run-root", default=".yolo", help="Run root relative to the project directory")
    parser.add_argument("--settings-file", default=".claude/settings.local.json", help="Settings file path relative to the project directory")
    parser.add_argument("--goal", required=True, help="Run goal")
    parser.add_argument(
        "--success-criterion",
        action="append",
        dest="success_criteria",
        default=[],
        help="Success criterion for this run; repeat to provide multiple entries",
    )
    parser.add_argument("--mode", choices=("acyclic", "loop"), default="acyclic", help="Execution mode; defaults to acyclic")
    parser.add_argument("--agent-workspace", choices=("direct", "worktree"), default=None, help="Required for new runs: subagent working environment mode")
    parser.add_argument("--agent-isolation", choices=("none", "worktree"), default=None, help="Legacy alias for subagent workspace mode")
    parser.add_argument("--dialogue-language", default="", help="Explicit human dialogue language override, such as en or zh-CN")
    parser.add_argument("--latest-user-request", default="", help="Latest substantive user request for human dialogue language detection")
    parser.add_argument("--loop-max-iterations", type=int, default=None, help="Stop loop mode after this many iterations")
    parser.add_argument(
        "--loop-stop-on-convergence",
        action="store_true",
        help="Stop loop mode when convergence is reported",
    )
    args = parser.parse_args()
    try:
        requested_loop = build_loop_state(args.mode, args.loop_max_iterations, args.loop_stop_on_convergence)
    except ValueError as error:
        raise SystemExit(str(error)) from error

    project_dir = Path(args.project_dir).resolve()
    spec_path, plan_path, planning_source = resolve_planning_paths(project_dir, args.spec, args.plan)
    run_root = (project_dir / args.run_root).resolve()
    settings_path = (project_dir / args.settings_file).resolve()
    bridge_path = Path(__file__).resolve().parent / "claude_hook_bridge.py"
    python_exe = Path(sys.executable).resolve()
    try:
        requested_agent_isolation, agent_workspace_chosen = resolve_agent_workspace(args.agent_workspace, args.agent_isolation)
    except ValueError as error:
        raise SystemExit(str(error)) from error

    classification = classify_run(run_root, args.run_root)
    if classification == "completed_cleanup":
        print(json.dumps(completed_cleanup_payload(run_root, args.run_root), ensure_ascii=True))
        return 0

    require_planning_inputs_ready(project_dir, spec_path, plan_path, planning_source)

    try:
        dialogue_language = detect_dialogue_language(args.dialogue_language, args.latest_user_request)
    except ValueError as error:
        raise SystemExit(str(error)) from error

    if classification == "new_run":
        if not agent_workspace_chosen:
            emit_blocked_payload(subagent_workspace_required_payload())
        validate_agent_worktree_readiness(project_dir, settings_path, requested_agent_isolation, "Muse/Logos/Worker/Watcher")

    runtime = verify_runtime()

    if classification == "new_run":
        bootstrap_summary = bootstrap_run(
            spec_path=spec_path,
            plan_path=plan_path,
            run_root=run_root,
            goal=args.goal,
            success_criteria=args.success_criteria,
            repo_root=project_dir,
            mode=args.mode,
            loop_max_iterations=args.loop_max_iterations,
            loop_stop_on_convergence=args.loop_stop_on_convergence,
            dialogue_language=dialogue_language,
            agent_isolation=requested_agent_isolation,
        )
        settings = install_hook_set(settings_path, python_exe, bridge_path, args.run_root)
        persist_hook_config_hash(run_root, installed_hook_config_hash(settings, args.run_root))
        payload = {
            "classification": classification,
            "action": "bootstrap_execution",
            "current_state": "Execution run is bootstrapped and hooks are installed.",
            "evidence": f"{bootstrap_summary['state_path']} and {bootstrap_summary['trace_path']}",
            "blocked_on": "",
            "next": "Dispatch worker for the current approved spec/plan execution unit.",
            "hook_install_changed": hook_install_changed(settings),
            "run_root": bootstrap_summary["run_root"],
            "state_path": bootstrap_summary["state_path"],
            "trace_path": bootstrap_summary["trace_path"],
            "checklist_path": bootstrap_summary["checklist_path"],
            "runtime_entrypoint": runtime["entrypoint"],
            "skip_permissions_verified": runtime["skip_permissions_verified"],
            "runtime_warnings": runtime["warnings"],
            "mode": args.mode,
            "loop": requested_loop,
            "agent_isolation": requested_agent_isolation,
            "dialogue_language": dialogue_language,
        }
        print(json.dumps(payload, ensure_ascii=True))
        return 0

    checklist_path = run_root / "watcher_checklist.json"
    state = load_state(run_root)
    expected_version = require_state_version(state)
    workspace_problem = interrupted_worker_workspace_problem(project_dir, state)
    if workspace_problem:
        emit_blocked_payload(interrupted_worker_workspace_payload(project_dir, workspace_problem))
    validate_continue_run_paths(state, project_dir, spec_path, plan_path)
    validate_continue_run_mode(state, args.mode, requested_loop)
    if agent_workspace_chosen:
        validate_continue_run_agent_isolation(state, requested_agent_isolation)
    unit_problem = loop_execution_unit_problem(state)
    if unit_problem:
        raise SystemExit(f"Continue-run invalid loop execution unit: {unit_problem}")
    if args.dialogue_language:
        requested_language = dialogue_language.get("language", "")
        existing_language = state.get("dialogue_language") if isinstance(state.get("dialogue_language"), dict) else {}
        if requested_language != existing_language.get("language"):
            raise SystemExit(
                "Continue-run mismatch: --dialogue-language does not match existing run bundle "
                f"(state language={existing_language.get('language')!r}, provided={requested_language!r})"
            )
    validate_installed_hook_config(settings_path, args.run_root, state)
    current_checklist_task = load_current_checklist_task(checklist_path, state)
    if build_current_task_view(state) != current_checklist_task:
        raise SystemExit(
            f"Continue-run mismatch: state current task does not match current task in {checklist_path}"
        )
    settings = install_hook_set(settings_path, python_exe, bridge_path, args.run_root)
    installed_hook_hash = installed_hook_config_hash(settings, args.run_root)
    dispatch_recovery: dict[str, object] = {"result": "unchanged", "reason": "no continue-run mutation needed"}
    hook_hash_changed = str(state.get("hook_config_hash", "")).strip() != installed_hook_hash
    needs_dispatch_recovery = recover_dispatch_for_resume(dict(state)).get("result") != "unchanged"
    if hook_hash_changed or needs_dispatch_recovery:
        def apply_transition(current_state: dict, timestamp: str) -> None:
            nonlocal dispatch_recovery
            if hook_hash_changed:
                current_state["hook_config_hash"] = installed_hook_hash
            dispatch_recovery = recover_dispatch_for_resume(current_state, now=timestamp)

        state = transition_state(
            run_root,
            actor="preflight",
            action="continue_run_recovery",
            expected_version=expected_version,
            apply_transition=apply_transition,
        )
    if dispatch_recovery["result"] != "unchanged":
        append_trace_event(
            run_root,
            f"preflight recovered expired dispatch claim: result={dispatch_recovery['result']}; "
            f"owner={dispatch_recovery.get('expired_owner', '')}; role={dispatch_recovery.get('role', '')}; "
            f"action={dispatch_recovery.get('action', '')}",
        )
    payload = {
        "classification": classification,
        "action": "resume_execution",
        "current_state": "Existing execution run is validated and hooks are installed.",
        "evidence": str(state_path(run_root)),
        "blocked_on": "",
        "next": "Worker should continue the approved execution unit." if state.get("owner") == "worker" and state.get("next_action") == "worker_update" else f"Continue with {state.get('owner')} action {state.get('next_action')}.",
        "hook_install_changed": hook_install_changed(settings),
        "run_root": str(run_root),
        "state_status": state.get("status"),
        "owner": state.get("owner"),
        "next_action": state.get("next_action"),
        "runtime_entrypoint": runtime["entrypoint"],
        "skip_permissions_verified": runtime["skip_permissions_verified"],
        "runtime_warnings": runtime["warnings"],
        "agent_isolation": state.get("agent_isolation", "none"),
        "dispatch_recovery": dispatch_recovery,
    }
    print(json.dumps(payload, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
