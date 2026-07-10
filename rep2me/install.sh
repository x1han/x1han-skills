#!/usr/bin/env bash
# install.sh - cross-platform installer for rep2me
#
# Usage:
#   ./install.sh                          # auto-detect (symlink if possible, else copy) to claude
#   ./install.sh --target <agent>         # install for one agent (claude|zcode|opencode|cursor|codex)
#   ./install.sh --all                    # install for all detected agents
#   ./install.sh --copy                   # force copy mode (skip symlink attempt)
#   ./install.sh --symlink                # force symlink mode (fail if cannot)
#   ./install.sh --uninstall              # remove from specified agents
#   ./install.sh --source <dir>           # source dir (default: this script's dir)
#
# Examples:
#   ./install.sh --target claude
#   ./install.sh --all --copy
#   ./install.sh --uninstall --target claude
#
# Notes:
#   - This script MUST be runnable from any POSIX shell (Linux, macOS, Git Bash on Windows).
#   - It auto-detects the OS but does not depend on platform-specific tools.

set -euo pipefail

# Resolve script's own directory (works with bash and POSIX sh)
SCRIPT_PATH="$0"
if command -v realpath >/dev/null 2>&1; then
    SCRIPT_DIR="$(realpath "$(dirname "$SCRIPT_PATH")")"
else
    # Portable fallback (handles relative paths too)
    SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
fi

# Defaults
SOURCE_DIR="$SCRIPT_DIR"
MODE="auto"           # auto | symlink | copy
ACTION="install"      # install | uninstall
TARGETS=("claude")    # default: install for Claude Code (where slash command works)
EXPLICIT_TARGETS=0

# Agent -> skill root directory mapping
# Verified for Claude Code via official docs; others are best-effort common locations.
agent_path() {
    case "$1" in
        claude)    echo "$HOME/.claude/skills" ;;
        zcode)     echo "$HOME/.agents/skills" ;;
        opencode)  echo "$HOME/.config/opencode/skills" ;;
        cursor)    echo "$HOME/.cursor/skills" ;;
        codex)     echo "$HOME/.codex/skills" ;;
        *)
            echo "[FAIL] Unknown agent: $1" >&2
            echo "        Known: claude, zcode, opencode, cursor, codex" >&2
            return 1
            ;;
    esac
}

list_known_agents() {
    echo "claude zcode opencode cursor codex"
}

usage() {
    cat <<EOF
Usage: $(basename "$0") [options]

Options:
  --target <agent>     Install for one agent. Repeatable. Default: claude
  --all                Install for all detected agents (those whose dir exists)
  --copy               Force copy mode (skip symlink attempt)
  --symlink            Force symlink mode (fail if cannot)
  --uninstall          Remove rep2me from specified (or all) agents
  --source <dir>       Source dir containing SKILL.md (default: this script's dir)
  -h, --help           Show this help

Known agents: $(list_known_agents)

Examples:
  $(basename "$0") --target claude
  $(basename "$0") --all
  $(basename "$0") --uninstall --target claude
EOF
}

# Argument parsing
while [[ $# -gt 0 ]]; do
    case "$1" in
        --target)   if [[ $EXPLICIT_TARGETS -eq 0 ]]; then TARGETS=(); fi; TARGETS+=("$2"); EXPLICIT_TARGETS=1; shift 2 ;;
        --all)      TARGETS=(claude zcode opencode cursor codex); EXPLICIT_TARGETS=1; shift ;;
        --copy)     MODE="copy"; shift ;;
        --symlink)  MODE="symlink"; shift ;;
        --uninstall) ACTION="uninstall"; shift ;;
        --source)   SOURCE_DIR="$2"; shift 2 ;;
        -h|--help)  usage; exit 0 ;;
        *)
            echo "[FAIL] Unknown arg: $1" >&2
            usage >&2
            exit 1
            ;;
    esac
done

# Validate source
SKILL_FILE="$SOURCE_DIR/SKILL.md"
if [[ ! -f "$SKILL_FILE" ]]; then
    echo "[FAIL] SKILL.md not found at: $SKILL_FILE" >&2
    echo "        Pass --source <dir> if running this script from elsewhere." >&2
    exit 1
fi

# Resolve absolute source path (needed for symlink target)
SOURCE_ABS="$(cd "$SOURCE_DIR" && pwd)"

# Per-agent install/uninstall
process_agent() {
    local agent="$1"
    local target_root
    target_root="$(agent_path "$agent")"
    local target_dir="$target_root/rep2me"
    local target_file="$target_dir/SKILL.md"

    if [[ "$ACTION" == "uninstall" ]]; then
        if [[ ! -e "$target_dir" ]]; then
            echo "[SKIP] $agent: not installed ($target_dir does not exist)"
            return 0
        fi
        rm -rf "$target_dir"
        echo "[OK]   $agent: removed $target_dir"
        return 0
    fi

    # install
    mkdir -p "$target_root"

    # Clean existing
    if [[ -e "$target_dir" ]]; then
        if [[ -L "$target_dir" ]]; then
            # existing symlink -> just remove the link
            rm "$target_dir"
        else
            # real directory -> wipe it
            rm -rf "$target_dir"
        fi
    fi

    # Try symlink unless copy mode
    # NOTE: Some Windows shells (notably Git Bash on certain Windows configs)
    # silently degrade `ln -s` into a copy-with-success-exit-code. We must
    # verify the actual filesystem state, not just trust the command exit code.
    if [[ "$MODE" != "copy" ]]; then
        ln -s "$SOURCE_ABS" "$target_dir" 2>/dev/null || true
        if [[ -L "$target_dir" ]]; then
            echo "[OK]   $agent: symlinked $target_dir -> $SOURCE_ABS"
            return 0
        fi
        # Real symlink not produced. Clean up the dir-copy that ln -s left behind.
        rm -rf "$target_dir"
        if [[ "$MODE" == "symlink" ]]; then
            echo "[FAIL] $agent: symlink not supported on this filesystem and --symlink was forced" >&2
            return 1
        fi
        echo "[INFO] $agent: symlink not supported on this filesystem, falling back to copy"
    fi

    # Copy mode
    mkdir -p "$target_dir"
    cp "$SKILL_FILE" "$target_file"
    echo "[OK]   $agent: copied SKILL.md to $target_file"
}

# If --all was passed, filter to agents whose parent dir exists or that we can create.
# For --target without --all, always process the named agent.
if [[ "${TARGETS[*]}" == *"claude"* ]] && [[ $EXPLICIT_TARGETS -eq 0 ]]; then
    TARGETS=("claude")
fi

# For --all, only include agents whose directory already exists (don't pre-create)
# unless we are specifically told to install for them. This avoids cluttering
# unknown agent directories.
if [[ "${TARGETS[*]}" == *"claude zcode opencode cursor codex"* ]]; then
    FILTERED=()
    for a in "${TARGETS[@]}"; do
        target_root="$(agent_path "$a")"
        # For install action, only include if dir exists OR is the source itself (zcode).
        if [[ "$a" == "zcode" ]]; then
            # Skip zcode if source IS zcode (avoid self-copy)
            if [[ "$SOURCE_ABS" == "$(agent_path zcode)/rep2me" ]]; then
                echo "[SKIP] zcode: source is itself (no copy needed)"
                continue
            fi
        fi
        FILTERED+=("$a")
    done
    TARGETS=("${FILTERED[@]}")
fi

# Run
echo "[INFO] Action: $ACTION | Mode: $MODE | Source: $SOURCE_ABS"
echo ""
for agent in "${TARGETS[@]}"; do
    process_agent "$agent" || exit 1
done
echo ""
echo "[DONE] $ACTION complete."
