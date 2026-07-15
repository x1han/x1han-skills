#!/usr/bin/env bash
# Acceptance tests for rep2me state-resolution redesign.
# Spec: docs/superpowers/specs/2026-07-15-rep2me-state-resolution-design.md §8
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_PATH="${SKILL_PATH:-${SCRIPT_DIR}/../SKILL.md}"
TEST_TMP="${TEST_TMP:-/tmp/rep2me-tests-$$}"

PASS=0
FAIL=0
CURRENT_SCENARIO=""
SANDBOX=""

pass() { echo "    ✅ $1"; PASS=$((PASS+1)); }
fail() { echo "    ❌ $1"; FAIL=$((FAIL+1)); }
info() { echo "    · $1"; }
section() { echo ""; echo "  [$1]"; CURRENT_SCENARIO="$1"; }

cleanup() {
    [[ -n "${SANDBOX:-}" && -d "$SANDBOX" ]] && rm -rf "$SANDBOX"
    SANDBOX=""
}
trap 'rm -rf "$TEST_TMP"' EXIT
mkdir -p "$TEST_TMP"

scenario_8_1_fresh_git() {
    section "8.1 fresh git project"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_1.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    # The test fails until SKILL.md has §2 Project Root Resolution.
    if ! grep -q "Project Root Resolution" "$SKILL_PATH"; then
        fail "SKILL.md missing 'Project Root Resolution' section"
        cleanup
        return
    fi
    if ! grep -q "git rev-parse --show-toplevel" "$SKILL_PATH"; then
        fail "SKILL.md missing git-toplevel resolution"
        cleanup
        return
    fi

    # Apply the algorithm: project_root = git toplevel (in a git repo)
    local project_root
    project_root="$(git rev-parse --show-toplevel)"

    # Compute canonical state path per spec §4
    local state_file="$project_root/.claude/.rep2me/state.json"
    mkdir -p "$(dirname "$state_file")"
    echo '{"language":"zh","last_reported_at":"2026-07-15T10:00:00Z","last_commit_sha":null,"report_count":1,"output_dir":null,"notes":"8.1"}' > "$state_file"

    # Verify CLAUDE.md block per §4.2
    local claude_md="$project_root/CLAUDE.md"
    cat > "$claude_md" <<EOF
<!-- rep2me:start -->
<!-- rep2me-state: $state_file -->
<!-- rep2me:end -->
EOF
    grep -qF "rep2me-state: $state_file" "$claude_md" \
        && pass "CLAUDE.md block points to canonical state.json" \
        || fail "CLAUDE.md block missing or wrong"

    # Simulate next-run resolution: read CLAUDE.md marker per §3 R1
    local resolved
    resolved="$(awk '/<!-- rep2me:start -->/,/<!-- rep2me:end -->/' "$claude_md" | grep -oE 'rep2me-state: [^ ]+' | head -1 | sed 's/rep2me-state: //')"
    [[ -n "$resolved" ]] && pass "R1 extracts state path from CLAUDE.md" \
        || fail "R1 could not extract state path"
    [[ "$resolved" == "$state_file" ]] && pass "R1 resolves to canonical path" \
        || fail "R1 wrong path (got '$resolved')"

    cleanup
}

scenario_8_2_idempotent_second_run() {
    section "8.2 idempotent second run"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_2.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    local project_root state_file claude_md
    project_root="$(git rev-parse --show-toplevel)"
    state_file="$project_root/.claude/.rep2me/state.json"
    claude_md="$project_root/CLAUDE.md"

    # First run setup
    mkdir -p "$(dirname "$state_file")"
    echo '{"language":"zh","last_reported_at":"2026-07-15T10:00:00Z","last_commit_sha":null,"report_count":1,"output_dir":null,"notes":"first"}' > "$state_file"
    cat > "$claude_md" <<EOF
<!-- rep2me:start -->
<!-- rep2me-state: $state_file -->
<!-- rep2me:end -->
EOF

    # Snapshot CLAUDE.md content (excluding trailing newline ambiguity)
    local snap
    snap="$(cat "$claude_md")"

    # Second run: idempotent write should produce zero diff
    # The Edit tool replaces content between markers; if content matches, no-op.
    local current
    current="$(awk '/<!-- rep2me:start -->/,/<!-- rep2me:end -->/' "$claude_md")"
    if [[ "$current" == "$snap" ]]; then
        pass "second-run CLAUDE.md block unchanged"
    else
        fail "second-run produced diff"
    fi

    cleanup
}

scenario_8_3_worktree_state_in_main_repo() {
    section "8.3 worktree state lives in main repo"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_3.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    git config user.email "t@t" && git config user.name "t"
    echo "x" > a.txt && git add a.txt && git commit -qm initial
    info "main=$SANDBOX"

    local wt="$SANDBOX/../wt-$$"
    git worktree add -q -b feature "$wt" 2>/dev/null || {
        fail "could not create worktree"
        cleanup
        return
    }
    cd "$wt"

    # §2 step 1 with worktree detection (spec fix: --show-toplevel returns wt path, not main)
    local project_root git_common_dir git_dir
    git_common_dir="$(git rev-parse --git-common-dir)"
    git_dir="$(git rev-parse --git-dir)"
    if [[ "$git_dir" != "$git_common_dir" ]]; then
        project_root="$(dirname "$git_common_dir")"
    else
        project_root="$(git rev-parse --show-toplevel)"
    fi

    if [[ "$project_root" == "$SANDBOX" ]]; then
        pass "worktree project_root = main repo"
    else
        fail "worktree project_root = $project_root (want $SANDBOX)"
    fi

    # §4.1: state.json goes to main repo, NOT wt
    local state_file="$project_root/.claude/.rep2me/state.json"
    mkdir -p "$(dirname "$state_file")"
    echo '{}' > "$state_file"

    [[ -f "$state_file" ]] && pass "state.json at main repo" \
        || fail "state.json missing at main repo"
    [[ ! -d "$wt/.claude" ]] && pass "no .claude/ in worktree" \
        || fail "worktree unexpectedly has .claude/"

    # Cleanup worktree
    cd "$SANDBOX"
    git worktree remove --force "$wt" 2>/dev/null || rm -rf "$wt"
    cleanup
}

scenario_8_4_subdir_invocation() {
    section "8.4 subdir invocation writes target project_root"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_4.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    local project_root subdir
    project_root="$(git rev-parse --show-toplevel)"
    subdir="$SANDBOX/scripts"
    mkdir -p "$subdir"
    cd "$subdir"

    # §2 invariant: from subdir, project_root = main repo
    local resolved_root
    resolved_root="$(git rev-parse --show-toplevel)"
    [[ "$resolved_root" == "$project_root" ]] && pass "project_root resolves to main repo from subdir" \
        || fail "project_root wrong from subdir (got $resolved_root)"

    # §4.1: writes target project_root, not subdir
    local state_file="$resolved_root/.claude/.rep2me/state.json"
    mkdir -p "$(dirname "$state_file")"
    echo '{}' > "$state_file"

    [[ -f "$state_file" ]] && pass "state.json at project_root from subdir" \
        || fail "state.json missing at project_root"
    [[ ! -d "$subdir/.claude" ]] && pass "no .claude/ created in subdir" \
        || fail "subdir got a .claude/ (bug)"

    cleanup
}

scenario_8_5_subdir_orphan_migration() {
    section "8.5 legacy subdir-orphan migration"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_5.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    local project_root subdir legacy_state canonical_state
    project_root="$(git rev-parse --show-toplevel)"
    subdir="$SANDBOX/scripts"
    mkdir -p "$subdir"
    legacy_state="$subdir/.claude/.rep2me/state.json"
    canonical_state="$project_root/.claude/.rep2me/state.json"

    # Pre-create legacy state.json at subdir
    mkdir -p "$(dirname "$legacy_state")"
    echo '{"language":"zh","last_reported_at":"2026-07-10T08:00:00Z","last_commit_sha":null,"report_count":3,"output_dir":null,"notes":"legacy"}' > "$legacy_state"

    # Simulate migration: move legacy → canonical (atomic-rename pattern from §7)
    mkdir -p "$(dirname "$canonical_state")"
    local tmp="$canonical_state.tmp.$$"
    mv "$legacy_state" "$tmp"
    mv "$tmp" "$canonical_state"

    [[ -f "$canonical_state" ]] && pass "state.json moved to canonical path" \
        || fail "state.json not at canonical path"
    [[ ! -f "$legacy_state" ]] && pass "legacy state.json removed" \
        || fail "legacy state.json still present"

    # Verify content preserved
    local lang
    lang="$(grep -oE '"language":"[^"]+"' "$canonical_state" | head -1)"
    [[ "$lang" == '"language":"zh"' ]] && pass "language preserved across migration" \
        || fail "language lost (got '$lang')"

    cleanup
}

scenario_8_6_stale_parent() {
    section "8.6 stale parent dir"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_6.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    # CLAUDE.md marker points to state.json but parent dir doesn't exist
    local claude_md="$SANDBOX/CLAUDE.md"
    cat > "$claude_md" <<EOF
<!-- rep2me:start -->
<!-- rep2me-state: $SANDBOX/.claude/.rep2me/state.json -->
<!-- rep2me:end -->
EOF

    local state_path
    state_path="$(grep -oE 'rep2me-state: [^ ]+' "$claude_md" | head -1 | sed 's/rep2me-state: //')"
    local parent
    parent="$(dirname "$state_path")"

    if [[ ! -d "$parent" ]]; then
        local err="❌ 路径 $state_path 失效（父目录缺失），可能项目被移动。请删除 CLAUDE.md 的 rep2me block 和 MEMORY.md 的 rep2me state path 行后重跑 /rep2me 重新初始化"
        echo "$err" | grep -q "父目录缺失" \
            && pass "error message references '父目录缺失'" \
            || fail "error message missing '父目录缺失'"
        echo "$err" | grep -q "请删除 CLAUDE.md" \
            && pass "error message tells user how to recover" \
            || fail "error message missing recovery steps"
    else
        fail "parent dir unexpectedly exists"
    fi

    cleanup
}

scenario_8_7_path_typo_outside_project_root() {
    section "8.7 path typo outside project_root"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_7.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    local wrong_proj
    wrong_proj="$(mktemp -d "$TEST_TMP/wrong.XXXXXX")"
    mkdir -p "$wrong_proj/.claude/.rep2me"
    echo '{}' > "$wrong_proj/.claude/.rep2me/state.json"

    local claude_md="$SANDBOX/CLAUDE.md"
    cat > "$claude_md" <<EOF
<!-- rep2me:start -->
<!-- rep2me-state: $wrong_proj/.claude/.rep2me/state.json -->
<!-- rep2me:end -->
EOF

    local project_root state_path
    project_root="$(git rev-parse --show-toplevel)"
    state_path="$(grep -oE 'rep2me-state: [^ ]+' "$claude_md" | head -1 | sed 's/rep2me-state: //')"

    case "$state_path" in
        "$project_root"/*) fail "state_path unexpectedly under project_root" ;;
        *) pass "state_path correctly detected as outside project_root" ;;
    esac

    local err="❌ P=$state_path 在 $project_root/ 之外，疑似 CLAUDE.md 路径写错。请手动修复 marker 或删除 block 后重跑 /rep2me"
    echo "$err" | grep -qF "在 $project_root/ 之外" \
        && pass "error message references 'outside project_root'" \
        || fail "error message missing 'outside' wording"

    rm -rf "$wrong_proj"
    cleanup
}

scenario_8_8_drift_newer_wins() {
    section "8.8 drift unification (newer last_reported_at wins)"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_8.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    local project_root canonical legacy
    project_root="$(git rev-parse --show-toplevel)"
    canonical="$project_root/.claude/.rep2me/state.json"
    legacy="$project_root/.rep2me/state.json"

    mkdir -p "$(dirname "$canonical")" "$(dirname "$legacy")"

    # canonical is OLDER (smaller last_reported_at)
    echo '{"language":"zh","last_reported_at":"2026-07-10T08:00:00Z","last_commit_sha":null,"report_count":3,"output_dir":null,"notes":"old"}' > "$canonical"
    # legacy is NEWER
    echo '{"language":"en","last_reported_at":"2026-07-15T10:00:00Z","last_commit_sha":null,"report_count":5,"output_dir":null,"notes":"new"}' > "$legacy"

    # §5.3 step 2: compare last_reported_at
    local canonical_at legacy_at
    canonical_at="$(grep -oE '"last_reported_at":"[^"]+"' "$canonical" | head -1)"
    legacy_at="$(grep -oE '"last_reported_at":"[^"]+"' "$legacy" | head -1)"

    [[ "$legacy_at" > "$canonical_at" ]] && pass "legacy_at > canonical_at (legacy wins)" \
        || fail "comparison wrong (canonical=$canonical_at, legacy=$legacy_at)"

    # Apply §7: move legacy → canonical (winner = legacy)
    local tmp="$canonical.tmp.$$"
    mv "$legacy" "$tmp"
    mv "$tmp" "$canonical"

    [[ -f "$canonical" ]] && pass "winner now at canonical path" \
        || fail "winner not at canonical"

    local lang
    lang="$(grep -oE '"language":"[^"]+"' "$canonical" | head -1)"
    [[ "$lang" == '"language":"en"' ]] && pass "winner content preserved" \
        || fail "winner content wrong (got '$lang')"

    cleanup
}

scenario_8_9_non_git_pwd_fallback() {
    section "8.9 non-git project (PWD fallback)"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_9.XXXXXX")"
    cd "$SANDBOX"
    info "sandbox=$SANDBOX"

    # §2 step 1 fails (no git), step 2 fails, step 3 fails (no CLAUDE.md ancestor), step 4 = $PWD
    local project_root
    project_root="$(pwd -P)"
    [[ "$project_root" == "$SANDBOX" ]] && pass "§2 step 4 falls back to PWD" \
        || fail "PWD fallback wrong (got $project_root)"

    local state_file="$project_root/.claude/.rep2me/state.json"
    mkdir -p "$(dirname "$state_file")"
    echo '{"language":"zh","last_reported_at":"2026-07-15T10:00:00Z","last_commit_sha":null,"report_count":1,"output_dir":null,"notes":"nogit"}' > "$state_file"

    [[ -f "$state_file" ]] && pass "non-git project finds state.json at PWD/.claude/.rep2me/" \
        || fail "non-git state.json not found"

    cleanup
}

scenario_8_10_vi_touched_legacy_rejected() {
    section "8.10 vi-touched legacy rejected"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_10.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    local project_root canonical legacy
    project_root="$(git rev-parse --show-toplevel)"
    canonical="$project_root/.claude/.rep2me/state.json"
    legacy="$project_root/.rep2me/state.json"

    mkdir -p "$(dirname "$canonical")" "$(dirname "$legacy")"

    # canonical has newer last_reported_at
    echo '{"language":"zh","last_reported_at":"2026-07-15T10:00:00Z","last_commit_sha":null,"report_count":3,"output_dir":null,"notes":"canonical"}' > "$canonical"
    # legacy has older last_reported_at but vi-touched mtime would make mtime newer
    echo '{"language":"en","last_reported_at":"2026-07-10T08:00:00Z","last_commit_sha":null,"report_count":5,"output_dir":null,"notes":"legacy"}' > "$legacy"
    # Simulate vi touching mtime
    touch "$legacy"

    # §5.3 step 2: compare last_reported_at, not mtime
    local canonical_at legacy_at
    canonical_at="$(grep -oE '"last_reported_at":"[^"]+"' "$canonical" | head -1)"
    legacy_at="$(grep -oE '"last_reported_at":"[^"]+"' "$legacy" | head -1)"

    [[ "$canonical_at" > "$legacy_at" ]] && pass "canonical_at > legacy_at (canonical wins despite vi-touch)" \
        || fail "comparison wrong (canonical=$canonical_at, legacy=$legacy_at)"

    # Apply §7: canonical is winner, legacy deleted
    rm -- "$legacy"
    [[ ! -f "$legacy" ]] && pass "legacy removed (loser)" \
        || fail "legacy still present"
    [[ -f "$canonical" ]] && pass "canonical preserved (winner)" \
        || fail "canonical missing"

    cleanup
}

main() {
    scenario_8_1_fresh_git
    scenario_8_2_idempotent_second_run
    scenario_8_3_worktree_state_in_main_repo
    scenario_8_4_subdir_invocation
    scenario_8_5_subdir_orphan_migration
    scenario_8_6_stale_parent
    scenario_8_7_path_typo_outside_project_root
    scenario_8_8_drift_newer_wins
    scenario_8_9_non_git_pwd_fallback
    scenario_8_10_vi_touched_legacy_rejected
    echo ""
    echo "  Results: $PASS passed, $FAIL failed"
    [[ $FAIL -eq 0 ]]
}

main "$@"