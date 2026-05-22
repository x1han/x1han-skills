from __future__ import annotations

from pathlib import Path

from lifecycle import ACTIVE_STATUSES, READY_FOR_CLEANUP_STATUS
from state import TRACE_FILE_NAME, load_json, serialize_path

IGNORED_SCAN_DIRS = {".git", "__pycache__", ".mypy_cache", ".pytest_cache", ".tox", ".venv", "venv", "node_modules", "dist", "build"}
UNFINISHED_RUN_STATUSES = ACTIVE_STATUSES | {READY_FOR_CLEANUP_STATUS}
YOLO_RUN_STATE_KEYS = {"state_version", "cleanup_required", "owner", "next_action", "task_id", "worker_claim"}


def possible_state_paths(project_dir: Path) -> list[Path]:
    paths: list[Path] = []
    stack = [project_dir]
    while stack:
        directory = stack.pop()
        try:
            children = list(directory.iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_dir():
                if child.name not in IGNORED_SCAN_DIRS:
                    stack.append(child)
            elif child.name == "state.json":
                paths.append(child)
    return sorted(paths)


def is_plausible_run_root(path: Path, state: dict | None = None) -> bool:
    return (path.parent / TRACE_FILE_NAME).exists() or (state is not None and any(key in state for key in YOLO_RUN_STATE_KEYS))


def unfinished_run_state_paths(project_dir: Path) -> list[Path]:
    paths: list[Path] = []
    for path in possible_state_paths(project_dir):
        try:
            state = load_json(path)
        except (OSError, ValueError):
            if (path.parent / TRACE_FILE_NAME).exists():
                paths.append(path)
            continue
        if not is_plausible_run_root(path, state):
            continue
        status = str(state.get("status", ""))
        if state.get("cleanup_required") is True or status in UNFINISHED_RUN_STATUSES:
            paths.append(path)
    return sorted(paths)


def unfinished_run_guard_payload(project_dir: Path) -> dict:
    state_paths = unfinished_run_state_paths(project_dir)
    if not state_paths:
        return {}
    blocked_on = [serialize_path(path.parent, project_dir) for path in state_paths]
    return {
        "status": "blocked_by_unfinished_run",
        "action": "cleanup_existing_run",
        "blocked_on": blocked_on,
        "reason": "Workspace contains an unfinished claude-yolo run.",
        "next": "Run workflow/cleanup_claude_yolo.py --project-dir <project> --run-root <blocked run root> --mode complete, pause, or cancel before starting new planning.",
        "human_required": True,
    }


def unfinished_run_guard_error(project_dir: Path) -> str:
    payload = unfinished_run_guard_payload(project_dir)
    if not payload:
        return ""
    return f"unfinished claude-yolo run: {', '.join(payload['blocked_on'])}. {payload['next']}"
