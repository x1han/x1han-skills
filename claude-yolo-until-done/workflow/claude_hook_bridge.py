#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lifecycle import ACTIVE_STATUSES, completion_certification_problem, is_completed_cleanup_state
from orchestrator import (
    ABANDONED_STATUS,
    CLAIMED_STATUS,
    COMPLETED_STATUS,
    DISPATCHED_STATUS,
    IDLE_STATUS,
    PENDING_STATUS,
    RUNNING_STATUS,
    TIMED_OUT_STATUS,
    dispatch_requires_intent,
    is_dispatch_claim_live,
    mark_dispatch_pending,
    parse_timestamp,
)
from hook_settings import write_json_if_changed
from state import StaleStateVersionError, atomic_write_text, build_resume_target, hold_run_lock, load_state, transition_state, utc_now, write_state

HOOKS_DIR = Path(__file__).resolve().parents[1] / "hooks"
if str(HOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(HOOKS_DIR))


VALID_DISPATCH_STATUSES = {
    IDLE_STATUS,
    PENDING_STATUS,
    CLAIMED_STATUS,
    RUNNING_STATUS,
    DISPATCHED_STATUS,
    COMPLETED_STATUS,
    TIMED_OUT_STATUS,
    ABANDONED_STATUS,
}
CONTINUE_CHOICES = {"继续 yolo", "continue yolo"}
PROMPT_FIELDS = ("prompt", "text", "userPrompt")


def dialogue_language_code(state: dict | None) -> str:
    if not isinstance(state, dict):
        return "en"
    dialogue_language = state.get("dialogue_language")
    if not isinstance(dialogue_language, dict):
        return "en"
    language = str(dialogue_language.get("language", "")).strip()
    if language.startswith("zh"):
        return "zh-CN"
    return "en"


def three_way_gate_reason(state: dict) -> str:
    if dialogue_language_code(state) == "zh-CN":
        return (
            "claude-yolo 运行仍挂载在当前项目。"
            "继续前请选择一个安全路径："
            "1) 暂停并保留中间文件，同时清理钩子（hooks）；"
            "2) 取消本次运行并清理中间文件和钩子（hooks）；"
            "3) 输入“继续 yolo”继续当前目标。"
        )
    return (
        "A claude-yolo run is still mounted for this project. "
        "Choose before continuing: "
        "1) pause and keep intermediate files while cleaning hooks; "
        "2) cancel this run and clean intermediate files plus hooks; "
        "3) type “continue yolo” to continue the current goal."
    )


def session_artifact_paths(run_root: Path) -> dict[str, Path]:
    workspace_dir = run_root / "workspace"
    return {
        "session_brief": workspace_dir / "session-brief.md",
        "next_action": workspace_dir / "next-action.md",
        "active_artifacts": workspace_dir / "active-artifacts.json",
    }


def session_artifact_pointer_payload(run_root: Path) -> dict[str, str]:
    paths = session_artifact_paths(run_root)
    return {
        "state_path": str(run_root / "state.json"),
        "session_brief": str(paths["session_brief"]),
        "next_action_path": str(paths["next_action"]),
        "active_artifacts": str(paths["active_artifacts"]),
    }


def write_text_if_changed(path: Path, text: str) -> None:
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return
    atomic_write_text(path, text)


def refresh_session_artifacts(run_root: Path, state: dict) -> None:
    paths = session_artifact_paths(run_root)
    resume_target = build_resume_target(state)
    write_text_if_changed(
        paths["session_brief"],
        "\n".join(
            [
                "# claude-yolo session brief",
                "",
                f"Status: {state.get('status', '')}",
                f"Owner: {state.get('owner', '')}",
                f"Task: {state.get('task_id', '')} {state.get('task_title', '')}".rstrip(),
                f"State version: {state.get('state_version', '')}",
                "",
            ]
        ),
    )
    write_text_if_changed(
        paths["next_action"],
        "\n".join(
            [
                "# claude-yolo next action",
                "",
                f"Next action: {state.get('next_action', '')}",
                f"Requested role: {state.get('requested_role', '')}",
                f"Dispatch status: {state.get('dispatch_status', '')}",
                f"Resume target: {resume_target.get('role', '')} / {resume_target.get('action', '')}" if resume_target else "Resume target: ",
                "",
            ]
        ),
    )
    write_json_if_changed(
        paths["active_artifacts"],
        {
            "state": str(run_root / "state.json"),
            "trace": str(run_root / "trace.md"),
            "plan": state.get("plan_path", ""),
            "spec": state.get("spec_path", ""),
            "task_id": state.get("task_id", ""),
            "state_version": state.get("state_version", ""),
            "generated_at": state.get("updated_at", ""),
        },
    )


def session_start_lines(run_root: Path, state: dict | None = None, broken_reason: str | None = None) -> list[str]:
    language = dialogue_language_code(state)
    if broken_reason:
        if language == "zh-CN":
            return [
                "这个 claude-yolo 运行暂时无法恢复。",
                f"运行包：{run_root}",
                f"问题：{broken_reason}",
                "请先修复状态或清理运行包，然后再继续。",
            ]
        return [
            "This claude-yolo run cannot resume yet.",
            f"Run root: {run_root}",
            f"Issue: {broken_reason}",
            "Repair the state or clean up the run before continuing.",
        ]
    resume_target = build_resume_target(state)
    resume_target_line = ""
    if resume_target:
        resume_target_line = f"Resume target: {resume_target['role']} / {resume_target['action']}"
    pointers = session_artifact_pointer_payload(run_root)
    if language == "zh-CN":
        lines = [
            "当前项目有一个正在进行的 claude-yolo 运行。",
            f"运行包：{run_root}",
            f"状态：{state.get('status')}",
            f"负责人：{state.get('owner')}",
            f"下一步：{state.get('next_action')}",
            f"Session brief: {pointers['session_brief']}",
            f"Active artifacts: {pointers['active_artifacts']}",
        ]
        if resume_target_line:
            lines.append(resume_target_line)
        lines.extend([
            "从 state.json 恢复。只用 trace.md 确认证据。",
            "不要把聊天摘要、compact handoff 或 TaskList 当作运行状态。",
            "继续执行直到 ready_for_cleanup 或 human_handoff。",
        ])
        return lines
    lines = [
        "A claude-yolo run is active for this project.",
        f"Run root: {run_root}",
        f"Status: {state.get('status')}",
        f"Owner: {state.get('owner')}",
        f"Next action: {state.get('next_action')}",
        f"Session brief: {pointers['session_brief']}",
        f"Active artifacts: {pointers['active_artifacts']}",
    ]
    if resume_target_line:
        lines.append(resume_target_line)
    lines.extend([
        "Resume from state.json. Use trace.md only to confirm evidence.",
        "Ignore chat summaries, compact handoffs, and TaskList for run state.",
        "Continue until ready_for_cleanup or human_handoff.",
    ])
    return lines


def load_stdin_json() -> dict:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def validate_stop_state(state: dict, run_root: Path) -> str | None:
    required_fields = (
        "state_version",
        "status",
        "cleanup_required",
        "owner",
        "next_action",
        "requested_role",
        "gate_attempt",
        "gate_max_attempts",
        "blocked_for_human",
    )
    for field in required_fields:
        if field not in state:
            return (
                f"Run root exists at {run_root} but state.json is missing required field {field!r}; "
                "the durable run bundle must be repaired before continuing."
            )
    state_version = state.get("state_version")
    if not isinstance(state_version, int) or state_version < 1:
        return (
            f"Run root exists at {run_root} but state_version is invalid; "
            "the durable run bundle must be repaired before continuing."
        )
    try:
        gate_attempt = int(state["gate_attempt"])
        gate_max_attempts = int(state["gate_max_attempts"])
    except (TypeError, ValueError):
        return (
            f"Run root exists at {run_root} but gate counters are unreadable; "
            "the durable run bundle must be repaired before continuing."
        )
    if gate_attempt < 0 or gate_max_attempts <= 0:
        return (
            f"Run root exists at {run_root} but gate counters are invalid; "
            "the durable run bundle must be repaired before continuing."
        )

    status = state["status"]
    if status not in ACTIVE_STATUSES:
        return None

    dispatch_fields = ("dispatch_status", "dispatch_intent", "dispatch_claim", "last_dispatch")
    for field in dispatch_fields:
        if field not in state:
            return (
                f"Run root exists at {run_root} but active state.json is missing required dispatch field {field!r}; "
                "the durable run bundle must be repaired before continuing."
            )

    dispatch_status = state["dispatch_status"]
    if not isinstance(dispatch_status, str) or dispatch_status not in VALID_DISPATCH_STATUSES:
        return (
            f"Run root exists at {run_root} but dispatch_status is invalid for active work; "
            "the durable run bundle must be repaired before continuing."
        )

    dispatch_intent = state["dispatch_intent"]
    dispatch_claim = state["dispatch_claim"]
    last_dispatch = state["last_dispatch"]
    if not isinstance(dispatch_intent, dict) or not isinstance(dispatch_claim, dict) or not isinstance(last_dispatch, dict):
        return (
            f"Run root exists at {run_root} but persisted dispatch metadata is malformed for active work; "
            "the durable run bundle must be repaired before continuing."
        )

    if dispatch_status in {"pending", "claimed", "running"}:
        role = dispatch_intent.get("role")
        action = dispatch_intent.get("action")
        if not isinstance(role, str) or not role.strip() or not isinstance(action, str) or not action.strip():
            return (
                f"Run root exists at {run_root} but dispatch_intent is invalid for active work; "
                "the durable run bundle must be repaired before continuing."
            )

    if dispatch_status in {"claimed", "running"}:
        owner = dispatch_claim.get("owner")
        if not isinstance(owner, str) or not owner.strip():
            return (
                f"Run root exists at {run_root} but dispatch_claim.owner is invalid for active work; "
                "the durable run bundle must be repaired before continuing."
            )
        claimed_at = parse_timestamp(dispatch_claim.get("claimed_at"))
        if claimed_at is None:
            return (
                f"Run root exists at {run_root} but dispatch_claim.claimed_at is invalid for active work; "
                "the durable run bundle must be repaired before continuing."
            )
        lease_expires_at = parse_timestamp(dispatch_claim.get("lease_expires_at"))
        if lease_expires_at is None:
            return (
                f"Run root exists at {run_root} but dispatch_claim.lease_expires_at is invalid for active work; "
                "the durable run bundle must be repaired before continuing."
            )

    return None


def resolve_run_root(project_dir: Path, run_root_arg: str) -> Path:
    candidate = Path(run_root_arg)
    if candidate.is_absolute():
        return candidate
    return project_dir / candidate


def extract_prompt_text(hook_input: dict) -> str:
    for field in PROMPT_FIELDS:
        value = hook_input.get(field)
        if isinstance(value, str):
            return value.strip()
    return ""


def is_explicit_continue_choice(hook_input: dict) -> bool:
    prompt_text = extract_prompt_text(hook_input).lower()
    return prompt_text in CONTINUE_CHOICES


def is_human_helper_mode(state: dict) -> bool:
    if state.get("allow_need_human") is not True or not bool(state.get("blocked_for_human")):
        return False
    if state.get("worker_request") == "need_human":
        return True
    handoff = state.get("human_handoff") if isinstance(state.get("human_handoff"), dict) else {}
    return handoff.get("reason") == "stop_gate_limit"


def build_user_prompt_submit_payload(state: dict, hook_input: dict | None = None, run_root: Path | None = None) -> dict:
    status = state.get("status")
    cleanup_required = bool(state.get("cleanup_required"))
    prompt_input = hook_input or {}

    if is_human_helper_mode(state):
        payload = {
            "decision": "human_helper",
            "mode": "human_helper",
            "worker_question": state.get("worker_question", ""),
            "task_id": state.get("task_id", ""),
            "task_title": state.get("task_title", ""),
        }
        if run_root is not None:
            payload.update(session_artifact_pointer_payload(run_root))
        return payload

    if status in ACTIVE_STATUSES or cleanup_required:
        if is_explicit_continue_choice(prompt_input):
            return {}
        return {
            "decision": "block",
            "reason": three_way_gate_reason(state),
        }
    return {}


def emit_session_start_context(run_root: Path, state: dict | None = None, broken_reason: str | None = None) -> int:
    additional_context = "\n".join(session_start_lines(run_root, state, broken_reason))
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": additional_context,
        }
    }
    print(json.dumps(payload, ensure_ascii=True))
    return 0


def completion_certification_reason(run_root: Path, state: dict) -> str | None:
    if state.get("status") not in {"ready_for_cleanup", "complete"}:
        return None
    problem = completion_certification_problem(state)
    if problem == "status_invalid":
        return (
            f"Run root exists at {run_root} but persisted completion certification is missing or invalid; "
            "the durable run bundle must be repaired or cleaned up before continuing."
        )
    if problem == "cleanup_state_invalid":
        return (
            f"Run root exists at {run_root} but persisted completion certification has the wrong cleanup_state; "
            "the durable run bundle must be repaired or cleaned up before continuing."
        )
    if problem == "cleanup_ready_state_hash_missing":
        return (
            f"Run root exists at {run_root} but persisted completion certification is missing cleanup-ready state proof; "
            "the durable run bundle must be repaired or cleaned up before continuing."
        )
    if problem == "cleanup_ready_state_hash_mismatch":
        return (
            f"Run root exists at {run_root} but persisted completion certification no longer matches the cleanup-ready state snapshot; "
            "the durable run bundle must be repaired or cleaned up before continuing."
        )
    if problem == "hash_missing":
        return (
            f"Run root exists at {run_root} but certification_hash is missing for persisted completion certification; "
            "the durable run bundle must be repaired or cleaned up before continuing."
        )
    if problem == "hash_mismatch":
        return (
            f"Run root exists at {run_root} but certification_hash does not match persisted completion certification; "
            "the durable run bundle must be repaired or cleaned up before continuing."
        )
    return None



def invalid_complete_bundle_reason(run_root: Path, state: dict) -> str | None:
    certification_reason = completion_certification_reason(run_root, state)
    if certification_reason:
        return certification_reason
    if state.get("status") != "complete" or state.get("cleanup_required") is not False:
        return None
    if not is_completed_cleanup_state(state):
        return (
            f"Run root exists at {run_root} but complete-state terminal cleanup contract is invalid; "
            "the durable run bundle must be repaired or cleaned up before continuing."
        )
    return None



def session_start(project_dir: Path, run_root: Path) -> int:
    state, broken_reason = load_stop_state(run_root)
    if broken_reason:
        return emit_session_start_context(run_root, broken_reason=broken_reason)
    if state is None:
        return 0
    invalid_complete_reason = invalid_complete_bundle_reason(run_root, state)
    if invalid_complete_reason:
        return emit_session_start_context(run_root, state=state, broken_reason=invalid_complete_reason)
    if state.get("status") == "complete" and not state.get("cleanup_required"):
        return 0
    refresh_session_artifacts(run_root, state)
    return emit_session_start_context(run_root, state=state)


def emit_block(reason: str, orchestration: dict | None = None) -> int:
    payload = {"decision": "block", "reason": reason}
    if orchestration:
        payload["orchestration"] = orchestration
    print(json.dumps(payload, ensure_ascii=True))
    return 0


def load_stop_state(run_root: Path) -> tuple[dict | None, str | None]:
    if not run_root.exists():
        return None, None
    if not run_root.is_dir():
        return None, f"Run root exists at {run_root} but is not a directory; the run bundle must be repaired or removed before continuing."

    state_path = run_root / "state.json"
    if not state_path.exists():
        return None, f"Run root exists at {run_root} but state.json is missing; the durable run bundle must be repaired or cleaned up before continuing."

    try:
        state = load_json(state_path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, f"Run root exists at {run_root} but state.json is unreadable; the durable run bundle must be repaired before continuing."

    invalid_reason = validate_stop_state(state, run_root)
    if invalid_reason:
        return None, invalid_reason
    return state, None


def should_persist_worker_return_gate(state: dict) -> bool:
    if state.get("owner") != "worker":
        return False
    if state.get("blocked_for_human"):
        return False
    if state.get("requested_role", "worker") != "worker":
        return False
    if state.get("dispatch_status", "idle") in {"pending", "claimed", "running"}:
        return False
    next_action = state.get("next_action", "")
    return isinstance(next_action, str) and next_action.startswith("worker_")


def persist_stop_gate(state: dict, run_root: Path) -> tuple[int, int, bool]:
    expected_version = int(state.get("state_version", 1))

    def apply(current_state: dict, _: str) -> None:
        attempts = int(current_state.get("gate_attempt", 0)) + 1
        max_attempts = int(current_state.get("gate_max_attempts", 5))
        current_state["gate_attempt"] = attempts
        current_state["gate_reason"] = "worker_return_stop_block"

        reached_limit = attempts >= max_attempts
        if reached_limit:
            current_state["resume_target"] = build_resume_target(current_state)
            current_state["blocked_for_human"] = True
            current_state["owner"] = "human"
            current_state["next_action"] = "human_handoff"
            current_state["worker_request"] = "need_human"
            current_state["worker_question"] = "Stop gate limit reached; human guidance is required before the run can resume."
            mark_dispatch_pending(current_state, "human")
            current_state["human_handoff"] = {"reason": "stop_gate_limit"}

    updated_state = transition_state(
        run_root,
        actor="stop_hook",
        action="persist_stop_gate",
        expected_version=expected_version,
        apply_transition=apply,
    )
    attempts = int(updated_state.get("gate_attempt", 0))
    max_attempts = int(updated_state.get("gate_max_attempts", 5))
    return attempts, max_attempts, attempts >= max_attempts


def stop(project_dir: Path, run_root: Path, hook_input: dict) -> int:
    state, broken_reason = load_stop_state(run_root)
    if broken_reason:
        return emit_block(broken_reason)
    if state is None:
        return 0

    status = state["status"]
    if state["blocked_for_human"]:
        handoff_reason = state.get("human_handoff", {}).get("reason")
        if handoff_reason == "stop_gate_limit":
            return emit_block(
                "Workflow is blocked for human handoff because the stop gate limit was reached; record guidance or cancel the run before stopping.",
            )
        return emit_block("Workflow is blocked for human handoff; record guidance or cancel the run before stopping.")

    if status in ACTIVE_STATUSES and dispatch_requires_intent(state):
        return emit_block(
            "Workflow dispatch still needs durable dispatch_intent metadata before stop can continue; repair the run state and resume.",
        )

    if status in ACTIVE_STATUSES and is_dispatch_claim_live(state):
        claim = state.get("dispatch_claim", {})
        owner = claim.get("owner", "unknown")
        return emit_block(
            f"Workflow has a live dispatch claim owned by {owner}; let that consumer finish or wait for the lease to expire before stopping.",
        )

    if status in ACTIVE_STATUSES:
        reason = f"Workflow status is {status}; continue the current goal instead of stopping."
        if should_persist_worker_return_gate(state):
            try:
                attempts, max_attempts, reached_limit = persist_stop_gate(state, run_root)
            except StaleStateVersionError as error:
                return emit_block(str(error))
            if reached_limit:
                reason = (
                    f"Workflow status is {status}; stop gate hit worker return limit "
                    f"({attempts}/{max_attempts}) and now requires human handoff."
                )
            else:
                reason = f"{reason} Worker return stop gate attempt {attempts}/{max_attempts}."
        return emit_block(reason)

    certification_reason = completion_certification_reason(run_root, state)
    if certification_reason:
        return emit_block(certification_reason)

    invalid_complete_reason = invalid_complete_bundle_reason(run_root, state)
    if invalid_complete_reason:
        return emit_block(invalid_complete_reason)

    if state.get("cleanup_required"):
        return emit_block("Workflow completion still requires claude-yolo cleanup before stopping.")

    if status == "complete":
        return 0

    return emit_block(f"Workflow status is {status!r}; stop stays blocked until the durable run state is repaired or completed.")


def user_prompt_submit(project_dir: Path, run_root: Path, hook_input: dict) -> int:
    state, broken_reason = load_stop_state(run_root)
    if broken_reason:
        return emit_block(broken_reason)
    if state is None:
        return 0

    invalid_complete_reason = invalid_complete_bundle_reason(run_root, state)
    if invalid_complete_reason:
        return emit_block(invalid_complete_reason)

    if is_human_helper_mode(state):
        refresh_session_artifacts(run_root, state)
    payload = build_user_prompt_submit_payload(state, hook_input, run_root)
    if payload:
        print(json.dumps(payload, ensure_ascii=False))
    return 0


def live_worker_dispatch(state: dict) -> bool:
    if state.get("requested_role") != "worker":
        return False
    if state.get("owner") != "worker":
        return False
    return is_dispatch_claim_live(state)


def bash_command(hook_input: dict) -> str:
    tool_input = hook_input.get("tool_input") if isinstance(hook_input.get("tool_input"), dict) else {}
    return str(tool_input.get("command", "")).strip()


def exact_worker_escape_command(state: dict, hook_input: dict) -> bool:
    if str(hook_input.get("tool_name", "")).strip() != "Bash":
        return False
    budget = state.get("worker_budget") if isinstance(state.get("worker_budget"), dict) else {}
    allowed = budget.get("allowed_escape_commands") if isinstance(budget.get("allowed_escape_commands"), list) else []
    return bash_command(hook_input) in {str(command) for command in allowed}


def worker_tool_budget_exhausted(state: dict) -> bool:
    budget = state.get("worker_budget") if isinstance(state.get("worker_budget"), dict) else {}
    try:
        max_tool_calls = int(budget.get("max_tool_calls", 0))
        tool_calls = int(budget.get("tool_calls", 0))
    except (TypeError, ValueError):
        return False
    return max_tool_calls > 0 and tool_calls >= max_tool_calls


def worker_budget_block_reason(state: dict) -> str:
    budget = state.get("worker_budget") if isinstance(state.get("worker_budget"), dict) else {}
    allowed = budget.get("allowed_escape_commands") if isinstance(budget.get("allowed_escape_commands"), list) else []
    allowed_text = ", ".join(str(command) for command in allowed)
    return f"Worker tool budget exhausted; use one exact escape command: {allowed_text}."


def pre_tool_use(project_dir: Path, run_root: Path, hook_input: dict) -> int:
    state, broken_reason = load_stop_state(run_root)
    if broken_reason:
        return emit_block(broken_reason)
    if state is None:
        return 0

    invalid_complete_reason = invalid_complete_bundle_reason(run_root, state)
    if invalid_complete_reason:
        return emit_block(invalid_complete_reason)

    if state.get("status") == "complete" and state.get("cleanup_required") is False:
        return 0

    if live_worker_dispatch(state):
        if worker_tool_budget_exhausted(state) and not exact_worker_escape_command(state, hook_input):
            return emit_block(worker_budget_block_reason(state))
        return 0

    status = state.get("status")
    if status in ACTIVE_STATUSES or state.get("cleanup_required"):
        tool_name = str(hook_input.get("tool_name", "tool")).strip() or "tool"
        return emit_block(
            f"Direct {tool_name} use is blocked because an active claude-yolo run is mounted; continue through claude-yolo durable state or explicitly pause/cancel/cleanup the run first. Do not bypass with direct tool use."
        )

    return emit_block(f"Workflow status is {status!r}; direct tool use stays blocked until the durable run state is repaired or completed.")


def post_tool_use(project_dir: Path, run_root: Path, hook_input: dict) -> int:
    with hold_run_lock(run_root):
        try:
            state = load_state(run_root)
        except (FileNotFoundError, json.JSONDecodeError):
            return 0
        if not live_worker_dispatch(state):
            return 0
        budget = state.get("worker_budget") if isinstance(state.get("worker_budget"), dict) else {}
        if not budget:
            return 0
        try:
            tool_calls = int(budget.get("tool_calls", 0))
        except (TypeError, ValueError):
            tool_calls = 0
        budget["tool_calls"] = tool_calls + 1
        state["worker_budget"] = budget
        write_state(run_root, state)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Claude Code hook bridge for claude-yolo-until-done.")
    parser.add_argument("--event", required=True, choices=["session-start", "stop", "user-prompt-submit", "pre-tool-use", "post-tool-use"])
    parser.add_argument("--project-dir", required=True, help="Claude project directory")
    parser.add_argument("--run-root", default=".yolo", help="Run bundle root relative to the project dir unless absolute")
    args = parser.parse_args()

    project_dir = Path(args.project_dir).resolve()
    run_root = resolve_run_root(project_dir, args.run_root)
    hook_input = load_stdin_json()

    if args.event == "session-start":
        return session_start(project_dir, run_root)
    if args.event == "stop":
        return stop(project_dir, run_root, hook_input)
    if args.event == "user-prompt-submit":
        return user_prompt_submit(project_dir, run_root, hook_input)
    if args.event == "pre-tool-use":
        return pre_tool_use(project_dir, run_root, hook_input)
    if args.event == "post-tool-use":
        return post_tool_use(project_dir, run_root, hook_input)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
