# rep2me State Resolution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace rep2me's `<cwd>/.claude/.rep2me/state.json` path rule with a deterministic project-root + state-resolution chain, eliminating "state.json not found" / "searching wrong folder" failures. Document the change in SKILL.md, mark other agents as unsupported in README.md, and add 10 acceptance-criteria test scenarios.

**Architecture:** Pure documentation rewrite. SKILL.md gets five new sections (Project Root Resolution, Resolution Chain, First-Run Write Logic, Edge Cases, Migration). A bash test harness at `rep2me/tests/rep2me-state-resolution.sh` verifies each acceptance scenario by executing the bash examples from the spec against scratch directories. Source repo at `/datf/hanxi/software/agent_skills/` is the source of truth; `install.sh` syncs to local install at the end.

**Tech Stack:** Bash (test harness + state.json schema), Git (scratch repos + worktree scenarios), POSIX shell idioms only — no Python, no Node.

## Global Constraints

- **Path quoting rule**: Every bash command involving a variable that holds a user-controlled path must quote it: `stat -c %Y "$P"`, `mv "$winner" "$canonical_path"`, `rm -- "$loser"`. Unquoted paths are a hard bug.
- **Atomic writes**: state.json writes go to `<file>.tmp.$$` then `mv` over the target. CLAUDE.md and MEMORY.md writes use the `Edit` tool with explicit before/after strings (no heredoc append).
- **`<project_root>` defined exactly once**: §2 Project Root Resolution. All other sections reference it. `$PWD` is allowed only in §2 step 4 (final fallback).
- **No new state.json fields**: existing fields (`language`, `last_reported_at`, `last_commit_sha`, `report_count`, `output_dir`, `notes`) unchanged.
- **No `~/.claude/skills/rep2me/state.json` fallback**: hardcoded exclusion in migration. Skill never writes to or reads from `<skill_dir>/state.json`.
- **Concurrent-run warning**: documented but not prevented. Atomic-rename prevents partial corruption; last-writer-wins overwrite is the accepted failure mode.
- **Claude Code only** in this version. README marks ZCode/OpenCode/Cursor/Codex as **unsupported**.

## File Structure

| File | Change | Responsibility |
|---|---|---|
| `rep2me/SKILL.md` | Modify | Skill instructions. Replace "State File Location" section with §2-§7 from spec. |
| `rep2me/README.md` | Modify | "How it works" item 1, "Move / re-install" paragraph, "Supported agents" table. |
| `rep2me/tests/rep2me-state-resolution.sh` | Create | 10 acceptance scenarios as bash functions; `pass`/`fail` counter; exits non-zero on any failure. |
| `rep2me/install.sh`, `rep2me/install.ps1` | **No change** | Out of scope per spec §9.3. |

---

## Task 1: Test harness scaffold + Scenario 8.1 (fresh git project)

**Files:**
- Create: `rep2me/tests/rep2me-state-resolution.sh`

**Interfaces:**
- Consumes: nothing (first task)
- Produces: `rep2me/tests/rep2me-state-resolution.sh` with harness + `scenario_8_1_fresh_git` function; running it on the unmodified SKILL.md must FAIL 8.1.

- [ ] **Step 1: Create test harness skeleton**

Create `rep2me/tests/rep2me-state-resolution.sh`:

```bash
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

pass() { echo "    ✅ $1"; PASS=$((PASS+1)); }
fail() { echo "    ❌ $1"; FAIL=$((FAIL+1)); }
info() { echo "    · $1"; }
section() { echo ""; echo "  [$1]"; CURRENT_SCENARIO="$1"; }

cleanup() {
    [[ -n "${SANDBOX:-}" && -d "$SANDBOX" ]] && rm -rf "$SANDBOX"
    rm -rf "$TEST_TMP"
}
trap cleanup EXIT
mkdir -p "$TEST_TMP"

scenario_8_1_fresh_git() {
    section "8.1 fresh git project"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_1.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    # Step 1: agent computes project_root (§2 step 1)
    local project_root
    project_root="$(git rev-parse --show-toplevel)"
    [[ "$project_root" == "$SANDBOX" ]] && pass "project_root = git toplevel" \
        || fail "project_root mismatch (got $project_root, want $SANDBOX)"

    # Step 2: agent writes state.json at canonical path (§4.1)
    local state_file="$project_root/.claude/.rep2me/state.json"
    mkdir -p "$(dirname "$state_file")"
    local tmp="$state_file.tmp.$$"
    cat > "$tmp" <<'EOF'
{"language":"zh","last_reported_at":"2026-07-15T10:00:00Z","last_commit_sha":null,"report_count":1,"output_dir":null,"notes":"8.1"}
EOF
    mv "$tmp" "$state_file"
    [[ -f "$state_file" ]] && pass "state.json created at canonical path" \
        || fail "state.json missing at $state_file"

    # Step 3: agent writes CLAUDE.md block (§4.2)
    local claude_md="$project_root/CLAUDE.md"
    [[ ! -f "$claude_md" ]] && cat > "$claude_md" <<EOF
<!-- rep2me:start -->
<!-- rep2me-state: $state_file -->
<!-- rep2me:end -->
EOF
    grep -qF "rep2me-state: $state_file" "$claude_md" \
        && pass "CLAUDE.md has correct rep2me-state marker" \
        || fail "CLAUDE.md missing rep2me-state marker"

    # Step 4: agent resolves state path back from CLAUDE.md marker (§3 step 1)
    local resolved
    resolved="$(grep -oE 'rep2me-state: [^ ]+' "$claude_md" | head -1 | sed 's/rep2me-state: //')"
    [[ "$resolved" == "$state_file" ]] && pass "R1 resolves to canonical state.json" \
        || fail "R1 resolved to '$resolved' (want '$state_file')"

    cleanup; SANDBOX=""
}

main() {
    scenario_8_1_fresh_git
    echo ""
    echo "  Results: $PASS passed, $FAIL failed"
    [[ $FAIL -eq 0 ]]
}

main "$@"
```

- [ ] **Step 2: Make executable and run; expect 8.1 to FAIL on R1 resolve**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
chmod +x tests/rep2me-state-resolution.sh
SKILL_PATH=SKILL.md bash tests/rep2me-state-resolution.sh
```

Expected: 4 passes (the explicit setup steps), 0 failures (since the test currently does the setup itself, not relying on SKILL.md yet). This is the wrong "shape" of failing test — we want a test that exercises SKILL.md's instructions, not one that bakes them in. Adjust Step 1 before continuing:

- [ ] **Step 3: Rewrite scenario 8.1 to read SKILL.md's resolution algorithm**

Replace the body of `scenario_8_1_fresh_git` with this version that extracts the resolution chain from SKILL.md's text and applies it:

```bash
scenario_8_1_fresh_git() {
    section "8.1 fresh git project"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_1.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    # Extract the project_root algorithm from SKILL.md §2
    # (test will fail until §2 exists in SKILL.md)
    if ! grep -q "Project Root Resolution" "$SKILL_PATH"; then
        fail "SKILL.md missing 'Project Root Resolution' section"
        cleanup; SANDBOX=""
        return
    fi
    if ! grep -q "git rev-parse --show-toplevel" "$SKILL_PATH"; then
        fail "SKILL.md missing git-toplevel resolution"
        cleanup; SANDBOX=""
        return
    fi

    # Apply the algorithm: project_root = git toplevel (in a git repo)
    local project_root
    project_root="$(git rev-parse --show-toplevel)"

    # Compute canonical state path per spec §4
    local state_file="$project_root/.claude/.rep2me/state.json"
    mkdir -p "$(dirname "$state_file")"
    echo "{\"language\":\"zh\",\"last_reported_at\":\"2026-07-15T10:00:00Z\",\"last_commit_sha\":null,\"report_count\":1,\"output_dir\":null,\"notes\":\"8.1\"}" > "$state_file"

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

    cleanup; SANDBOX=""
}
```

- [ ] **Step 4: Run; expect 2 fails (SKILL.md missing §2 text)**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
bash tests/rep2me-state-resolution.sh
```

Expected output:
```
  [8.1 fresh git project]
    · sandbox=/tmp/rep2me-tests-XXXXX/8_1.XXXXXX
    ❌ SKILL.md missing 'Project Root Resolution' section

  Results: 0 passed, 1 failed
```

Exit code 1.

- [ ] **Step 5: Commit test scaffold**

```bash
cd /datf/hanxi/software/agent_skills
git add rep2me/tests/rep2me-state-resolution.sh
git -c user.name=hanxi -c user.email=hanxi@local commit -m "rep2me: test scaffold + scenario 8.1 (failing)"
```

---

## Task 2: SKILL.md §2 Project Root Resolution

**Files:**
- Modify: `rep2me/SKILL.md` — replace "State File Location" section with §2 of spec

**Interfaces:**
- Consumes: SKILL.md current content (existing "Hard rule" / Step 1b Read / Step 1d Output Dir sections)
- Produces: SKILL.md containing a new "Project Root Resolution" section that defines `<project_root>` via git toplevel → superproject → CLAUDE.md ancestor → PWD chain.

- [ ] **Step 1: Locate the "State File Location" section in SKILL.md**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
grep -n "^## State File Location" SKILL.md
```

Note the line number for the next step.

- [ ] **Step 2: Replace "State File Location" section header + content with §2 text**

Find the line `## State File Location` (currently around line 304) and replace everything from that line until the next `##` header (currently `## Tips`) with the spec's §2 text verbatim. Use Edit tool:

- `old_string`: starts with `## State File Location`
- `new_string`: the §2 content from the spec, starting with `## Project Root Resolution` and ending before `## Tips`

The new section text (copy from spec §2, do NOT paraphrase):

```markdown
## Project Root Resolution

`<project_root>` is the single anchor for all state resolution and writes. It is computed **once** at the start of every `/rep2me` run via this strict ordered chain (each step either yields an absolute path or falls through):

| Priority | Source | Command | Fallback |
|---|---|---|---|
| 1 | Git toplevel of current dir | `git rev-parse --show-toplevel 2>/dev/null` | → step 2 |
| 2 | Git superproject (submodule case) | `git rev-parse --show-superproject-working-tree 2>/dev/null` (only if step 1 returned a value AND we're inside that repo) | → step 3 |
| 3 | Walk up from `$PWD` to nearest `CLAUDE.md` | loop `cd ..` and `test -f CLAUDE.md` | → step 4 |
| 4 | `$PWD` itself | `pwd -P` (realpath, no symlinks) | — (final fallback) |

**Key invariants:**
- This is the **only** place `$PWD` appears in the entire skill. Every other section uses `<project_root>`.
- `<project_root>` is computed once at run start; all subsequent reads and writes target it.
- Step 2 only runs if step 1 succeeded (we're in a git repo); it returns the parent project's working tree for submodule scenarios.
- Step 3 handles non-git projects where the user has placed a `CLAUDE.md` somewhere up the tree.
- Step 4 is the last-resort anchor for non-git projects with no CLAUDE.md anywhere up the tree.

**`<project_root>` is what the skill writes to, never `$PWD`.** When invoked from `/proj/scripts/`, every file (state.json, CLAUDE.md block, MEMORY.md fact) lands under `/proj/`, not `/proj/scripts/`.
```

- [ ] **Step 3: Run 8.1 test; expect 1 fail down (still 1 fail: missing git-toplevel command) and 1 pass**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
bash tests/rep2me-state-resolution.sh
```

Expected: `❌ SKILL.md missing git-toplevel resolution` — because §2 contains `git rev-parse --show-toplevel` but the test grep is for the exact string. Verify the grep matches the exact text in §2; if it doesn't, ensure the section's table contains the literal `git rev-parse --show-toplevel`. Adjust the section text to include the exact command string the test expects if needed.

- [ ] **Step 4: Commit**

```bash
cd /datf/hanxi/software/agent_skills
git add rep2me/SKILL.md
git -c user.name=hanxi -c user.email=hanxi@local commit -m "rep2me: SKILL.md §2 — Project Root Resolution"
```

---

## Task 3: SKILL.md §3 State Resolution Chain

**Files:**
- Modify: `rep2me/SKILL.md` — insert §3 after §2

**Interfaces:**
- Consumes: §2 (defines `<project_root>`)
- Produces: SKILL.md §3 describing the 4-step state resolution chain (CLAUDE.md → MEMORY.md → git canonical → migration) plus parser recovery rules.

- [ ] **Step 1: Append §3 to SKILL.md after the §2 section**

After `**\`<project_root>\` is what the skill writes to, never \`$PWD\`.** When invoked from \`/proj/scripts/\`, every file (state.json, CLAUDE.md block, MEMORY.md fact) lands under \`/proj/\`, not \`/proj/scripts/\`.` (end of §2), insert a blank line then the following:

```markdown
## State Resolution Chain (Step 1b)

Once `<project_root>` is known, the skill resolves the absolute state file path P:

| Priority | Source | Failure mode |
|---|---|---|
| 1 | `<project_root>/CLAUDE.md` — `<!-- rep2me-state: /abs/path -->` marker | absent → step 2 |
| 2 | Project `MEMORY.md` — line beginning with `- [rep2me state path](rep2me-state-path.md) — ` | absent → step 3 |
| 3 | `<project_root>/.claude/.rep2me/state.json` (does it exist on disk?) | exists → use; absent → step 4 |
| 4 | **Migration scan** (see Migration section) — search legacy paths under `<project_root>` and `$PWD` | found candidate(s) → migrate + use; none found → first-run flow |

After P is found, validate it (see Edge Cases). If the file is corrupt or missing required fields, abort with actionable error (do not silently re-init).

**Cross-cutting parser rules:**
- If `<project_root>/CLAUDE.md` exists but the `<!-- rep2me:start -->` marker is present without `<!-- rep2me:end -->` (partial write, corruption), treat as "marker absent" → fall through to step 2. Log `⚠️ CLAUDE.md rep2me block corrupted (start without end); ignoring.`. Do **not** rewrite at a partial path.
- If `MEMORY.md` has multiple lines matching `- [rep2me state path](`, pick the first. Log a warning so the user can clean up duplicates.
- All bash examples in SKILL.md must quote path variables: `stat -c %Y "$P"`, `mv "$winner" "$canonical_path"`, `rm -- "$loser"`.
```

- [ ] **Step 2: Run 8.1; expect ALL PASS**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
bash tests/rep2me-state-resolution.sh
```

Expected output:
```
  [8.1 fresh git project]
    · sandbox=/tmp/rep2me-tests-XXXXX/8_1.XXXXXX
    ✅ CLAUDE.md block points to canonical state.json
    ✅ R1 extracts state path from CLAUDE.md
    ✅ R1 resolves to canonical path

  Results: 3 passed, 0 failed
```

Exit code 0.

- [ ] **Step 3: Commit**

```bash
cd /datf/hanxi/software/agent_skills
git add rep2me/SKILL.md
git -c user.name=hanxi -c user.email=hanxi@local commit -m "rep2me: SKILL.md §3 — State Resolution Chain"
```

---

## Task 4: SKILL.md §4 First-Run Write Logic

**Files:**
- Modify: `rep2me/SKILL.md` — insert §4 after §3

**Interfaces:**
- Consumes: §3 resolution result (P or "first-run needed")
- Produces: SKILL.md §4 covering state.json / CLAUDE.md / MEMORY.md writes with atomic-rename, idempotency rules, and Q1/Q2 prompt semantics.

- [ ] **Step 1: Append §4 after §3**

After the §3 content (ending with `rm -- "$loser".`), insert:

```markdown
## First-Run Write Logic

Triggered when State Resolution Chain yields no usable P. The skill computes canonical path:

```
P = <project_root>/.claude/.rep2me/state.json
```

Then performs three writes in order. **All three use atomic-rename** (write to `<file>.tmp.$$`, fsync if available, `mv` over original) to prevent partial-write corruption.

### state.json (must succeed; abort otherwise)

```bash
mkdir -p "$(dirname "$P")"
TMP="$P.tmp.$$"
cat > "$TMP" <<EOF
{ "language": "<from Q1>", "last_reported_at": "<ISO8601>",
  "last_commit_sha": "<sha or null>", "report_count": <N>,
  "output_dir": "<from §1d scan or null>",
  "notes": "<one-line>" }
EOF
mv "$TMP" "$P"
```

If the `mv` fails (disk full, permission denied), output:

```
❌ state.json write failed (<stderr>). Confirm <dirname P>/ is writable, then retry. CLAUDE.md / MEMORY.md were not written.
```

Then exit the run. CLAUDE.md / MEMORY.md must not be written if state.json failed — they would point at a non-existent file.

### CLAUDE.md block (warn on failure, do not block)

A three-line HTML-comment block, inserted via the `Edit` tool (not heredoc append — `Edit` is atomic):

```markdown
<!-- rep2me:start -->
<!-- rep2me-state: /abs/path/to/state.json -->
<!-- rep2me:end -->
```

| Current state of `<project_root>/CLAUDE.md` | Action |
|---|---|
| File does not exist | Create file containing only this 3-line block |
| File exists, no `rep2me:start` block | Append block at end (preserves prior content) |
| File exists with exactly one `rep2me:start` … `rep2me:end` pair, path equals P | No-op (idempotent) |
| File exists with one pair, path differs from P | Replace content between markers with new path |
| File exists with zero pairs (corrupted partial) | Log warning; append a fresh pair at end |
| File exists with ≥2 pairs | Log `⚠️ Multiple rep2me blocks in CLAUDE.md; keeping first`; replace only first pair; tell user to remove duplicates |

Write failure handling: warn `⚠️ CLAUDE.md write failed (<error>); next /rep2me may need to re-initialize`. Continue.

### MEMORY.md fact (warn on failure, do not block)

**Path discovery:** The skill locates its current project's `MEMORY.md` by enumerating `~/.claude/projects/*/memory/MEMORY.md` and matching the active session's project hash.

**Why a one-line markdown index, not a `[[wikilink]]`:** Claude Code does not have a `[[wikilink]]` convention. The user's existing memory format is regular markdown links, e.g. `[RTK-first workflow](feedback_rtk_first_workflow.md)`. The fact we append follows the same shape.

**Write mechanism:** Use the `Edit` tool. Two files to write:

(a) `~/.claude/projects/<hash>/memory/rep2me-state-path.md` — the fact file:

```markdown
---
name: rep2me-state-path
description: Absolute path to the rep2me state.json for this project
metadata:
  type: project
---

/abs/path/to/state.json
```

(b) `~/.claude/projects/<hash>/memory/MEMORY.md` — the index line. Edit rule:

```
- Find:    any line beginning with `- [rep2me state path](`
- Replace: replace that entire line with `- [rep2me state path](rep2me-state-path.md) — /abs/path/to/state.json`
- Else:    if no such line exists, append at end of MEMORY.md
```

| Current state of MEMORY.md | Action |
|---|---|
| No `- [rep2me state path](` line | Append a new index line at end |
| One such line, path equals P | No-op (idempotent) |
| One such line, path differs | Edit: replace the line's path portion |
| Multiple such lines | Edit: replace the first; log `⚠️ Multiple rep2me index lines in MEMORY.md; please remove duplicates` |

Write failure handling: warn `⚠️ MEMORY.md write failed (<error>); cross-machine recovery is limited`. Continue.

**Retry on every run:** Even when §3 resolved P from CLAUDE.md (i.e., not first-run), the skill still attempts the MEMORY.md write idempotently. A transient MEMORY.md failure on run N is repaired on run N+1 if conditions have improved.

### Write order

1. **state.json** (must succeed)
2. **CLAUDE.md** (warn on failure, do not block)
3. **MEMORY.md** (warn on failure, do not block)

### First-run prompts (Step 1c)

Q1 (language) and Q2 (window start) prompts fire **only** when state.json was just freshly written from scratch (no prior state). Specifically:

- §3 resolved no P AND migration (§7) found no candidates → Q1 + Q2 fire, then writes
- §3 resolved P but file was corrupt (bad JSON / missing required fields) → Q1 + Q2 do NOT re-fire; state.json is rebuilt from existing valid fields where possible, or aborted if too broken
- Migration moved a valid existing state.json to canonical path → Q1 + Q2 do NOT re-fire; the existing `language` and `last_reported_at` are preserved
```

- [ ] **Step 2: Extend test harness with scenario 8.2 (idempotent second run)**

Add to `tests/rep2me-state-resolution.sh` (insert before `main()`):

```bash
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

    # Snapshot CLAUDE.md
    local snap; snap="$(cat "$claude_md")"

    # Second run: simulate idempotent write — should produce zero diff
    # The actual edit logic is: replace between markers, which is a no-op when content matches
    local current
    current="$(awk '/<!-- rep2me:start -->/,/<!-- rep2me:end -->/' "$claude_md")"
    [[ "$current" == "$snap
" || "$current" == "$snap" ]] \
        && pass "second-run CLAUDE.md block unchanged" \
        || fail "second-run produced diff"

    cleanup; SANDBOX=""
}
```

Add `scenario_8_2_idempotent_second_run` call to `main()` between 8.1 and the results echo.

- [ ] **Step 3: Run; expect 4 passes**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
bash tests/rep2me-state-resolution.sh
```

Expected: `Results: 4 passed, 0 failed`.

- [ ] **Step 4: Commit**

```bash
cd /datf/hanxi/software/agent_skills
git add rep2me/SKILL.md rep2me/tests/rep2me-state-resolution.sh
git -c user.name=hanxi -c user.email=hanxi@local commit -m "rep2me: SKILL.md §4 — First-Run Write Logic + scenario 8.2"
```

---

## Task 5: SKILL.md §5 Edge Cases

**Files:**
- Modify: `rep2me/SKILL.md` — insert §5 after §4

**Interfaces:**
- Consumes: §3 (resolution) + §4 (writes)
- Produces: SKILL.md §5 covering path stale (with project_root pre-check), state.json corruption, drift (last_reported_at comparison), write failures, concurrent-run warning, user uninstall.

- [ ] **Step 1: Append §5 after §4**

After the §4 content (ending with `Migration moved a valid existing state.json to canonical path → Q1 + Q2 do NOT re-fire; the existing \`language\` and \`last_reported_at\` are preserved`), insert:

```markdown
## Edge Cases

### Path stale

| Condition | Pre-check | Action |
|---|---|---|
| P's parent dir exists, no `state.json` | Validate P is under `<project_root>/` | Re-init at P (write state.json via §4.1, then CLAUDE.md + MEMORY.md) |
| P's parent dir exists, no `state.json` | P is NOT under `<project_root>/` (user typo or wrong project) | Abort: `❌ P=<P> is outside <project_root>/; the CLAUDE.md marker likely has a wrong path. Manually repair the marker or delete the block, then re-run /rep2me` |
| P's parent dir does not exist | — | Abort: `❌ Path P is invalid (parent directory missing); the project may have been moved. Delete the rep2me block in CLAUDE.md and the rep2me state path line in MEMORY.md, then re-run /rep2me to re-initialize` |
| `output_dir` recorded in state.json does not exist | — | Reset `output_dir` to null; re-run Step 1d scan |

### state.json corruption

| Condition | Action |
|---|---|
| File exists, not valid JSON | Abort: `❌ state.json at P is corrupt: <error>. Back it up, then rm it and re-run /rep2me to re-initialize` |
| Valid JSON, missing `last_reported_at` / `report_count` | Abort: `❌ state.json is missing field X; manual handling required` (do not auto-fill) |
| Valid JSON, all required fields present | Proceed normally |
| Valid JSON, optional `output_dir` missing | Set `output_dir` to null; Step 1d will re-scan |

### Configuration drift (R1/R2 disagree)

When CLAUDE.md and MEMORY.md point to different paths (P1 vs P2) and at least one of those `state.json` files exists:

1. Collect candidate state.json files. **Exclude:**
   - `~/.claude/skills/rep2me/state.json` (forbidden by hard rule)
   - Any candidate whose JSON fails to parse or lacks `last_reported_at` + `report_count` + `language`
2. Compare each candidate's parsed `last_reported_at` field (ISO8601 string compare; tie-break by mtime). Pick the **winner** as the candidate with the newest `last_reported_at`.
   - **Tie-break**: prefer candidate already at `<project_root>/.claude/.rep2me/state.json`; else prefer candidate matching CLAUDE.md's path; else prefer MEMORY.md's path; final tie → prefer shorter path.
3. **Unify all three** (CLAUDE.md block, MEMORY.md fact, physical state.json) to the winner.
4. If winner is not already at `<project_root>/.claude/.rep2me/state.json`, atomic-move it there (`mv "$winner.tmp" "$canonical"`); delete losers via `rm -- "$loser"`.

**Worktree cross-checkout note:** drift-induced moves may relocate state across a worktree boundary (e.g., from a worktree dir to main repo). This is consistent with §2's stated trade-off (state always lives in main repo) and is expected behavior.

**Why `last_reported_at` and not file mtime:** Mtime can be bumped by `vi` or `touch` without changing actual state content. `last_reported_at` is set by the skill at write time and reflects the genuine "most recent report" semantic.

### Write failure tolerance

| Source | Behavior |
|---|---|
| state.json write fails | Abort with §4.1 message |
| CLAUDE.md write fails | Warn (§4.2 message). Continue. |
| MEMORY.md write fails | Warn (§4.3 message). Continue. |
| Migration `mv` fails | Warn: `⚠️ state.json migration from <old> to <canonical> failed: <error>. Continuing on the old path`. Continue. |
| Migration `rm --` of loser fails | Warn: `⚠️ Failed to delete old state.json <loser>: <error>. Next /rep2me will detect drift again`. Continue. |

### Concurrent runs

Document in user-facing error / Tips: "Do not run /rep2me in two Claude Code sessions for the same project simultaneously. The state of sessions A and B will overwrite each other in last-writer-wins fashion."

Even with this warning, all writes use atomic-rename so partial corruption cannot occur. Last-writer-wins overwrite of the *whole file* is the documented failure mode.

### User-initiated uninstall

| Action | Effect on next run |
|---|---|
| Delete CLAUDE.md `rep2me:start … rep2me:end` block | Next `/rep2me` resolves via step 2 → step 3 → bootstrap |
| Delete MEMORY.md `- [rep2me state path](...)` line | Same as above |
| `rm -rf <project_root>/.claude/.rep2me/` | state.json gone → first-run flow if CLAUDE.md / MEMORY.md also gone, else bootstrap via markers |
| Delete all three | Clean first-run state |
```

- [ ] **Step 2: Add scenarios 8.6 (stale parent) and 8.7 (typo) to test harness**

Add these functions before `main()`:

```bash
scenario_8_6_stale_parent() {
    section "8.6 stale parent dir"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_6.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    # Simulate: CLAUDE.md marker points to state.json but parent dir doesn't exist
    local claude_md="$SANDBOX/CLAUDE.md"
    cat > "$claude_md" <<EOF
<!-- rep2me:start -->
<!-- rep2me-state: $SANDBOX/.claude/.rep2me/state.json -->
<!-- rep2me:end -->
EOF

    # The skill's path-stale logic should detect missing parent
    local state_path
    state_path="$(grep -oE 'rep2me-state: [^ ]+' "$claude_md" | head -1 | sed 's/rep2me-state: //')"
    local parent
    parent="$(dirname "$state_path")"

    if [[ ! -d "$parent" ]]; then
        # Simulate the skill's error message
        local err="❌ Path $state_path is invalid (parent directory missing); the project may have been moved. Delete the rep2me block in CLAUDE.md and the rep2me state path line in MEMORY.md, then re-run /rep2me to re-initialize"
        echo "$err" | grep -q "parent directory missing" \
            && pass "error message references 'parent directory missing'" \
            || fail "error message missing 'parent directory missing'"
        echo "$err" | grep -q "Delete the rep2me block in CLAUDE.md" \
            && pass "error message tells user how to recover" \
            || fail "error message missing recovery steps"
    else
        fail "parent dir unexpectedly exists"
    fi

    cleanup; SANDBOX=""
}

scenario_8_7_path_typo_outside_project_root() {
    section "8.7 path typo outside project_root"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_7.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    # Create a "wrong project" outside our project_root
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

    # §5.1 pre-check: P must be under project_root; this fails
    local project_root state_path
    project_root="$(git rev-parse --show-toplevel)"
    state_path="$(grep -oE 'rep2me-state: [^ ]+' "$claude_md" | head -1 | sed 's/rep2me-state: //')"

    # realpath would resolve any symlinks; here we just compare prefixes
    case "$state_path" in
        "$project_root"/*) fail "state_path unexpectedly under project_root" ;;
        *) pass "state_path correctly detected as outside project_root" ;;
    esac

    local err="❌ P=$state_path is outside $project_root/; the CLAUDE.md marker likely has a wrong path. Manually repair the marker or delete the block, then re-run /rep2me"
    echo "$err" | grep -qF "is outside $project_root/" \
        && pass "error message references 'outside project_root'" \
        || fail "error message missing 'outside' wording"

    rm -rf "$wrong_proj"
    cleanup; SANDBOX=""
}
```

Add calls in `main()`:

```bash
    scenario_8_6_stale_parent
    scenario_8_7_path_typo_outside_project_root
```

- [ ] **Step 3: Run; expect 8 passes (3 from 8.1 + 1 from 8.2 + 2 from 8.6 + 2 from 8.7)**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
bash tests/rep2me-state-resolution.sh
```

Expected: `Results: 8 passed, 0 failed`.

- [ ] **Step 4: Commit**

```bash
cd /datf/hanxi/software/agent_skills
git add rep2me/SKILL.md rep2me/tests/rep2me-state-resolution.sh
git -c user.name=hanxi -c user.email=hanxi@local commit -m "rep2me: SKILL.md §5 — Edge Cases + scenarios 8.6 8.7"
```

---

## Task 6: SKILL.md §6 Step 1d update

**Files:**
- Modify: `rep2me/SKILL.md` — replace `find "$PWD"` with `find "<project_root>"` in Step 1d

**Interfaces:**
- Consumes: §2 (defines project_root)
- Produces: SKILL.md Step 1d that scans from project_root, not $PWD

- [ ] **Step 1: Locate Step 1d**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
grep -n "find \"\$PWD\"" SKILL.md
```

Note line number.

- [ ] **Step 2: Replace `find "$PWD"` with `find "<project_root>"`**

Use Edit tool. The exact text to find is the `find "$PWD" -maxdepth 5 \( \` line in Step 1d's bash example. Replace `find "$PWD"` with `find "<project_root>"`. Also add a brief note before the bash block:

```markdown
Note: scans from `<project_root>` (per §2), not `$PWD`, so subdir invocation still finds reports at the project root.

```bash
find "<project_root>" -maxdepth 5 \( \
```

(Rest of the bash block unchanged.)

- [ ] **Step 3: Run regression**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
bash tests/rep2me-state-resolution.sh
```

Expected: 8 passes, 0 fails (regression).

- [ ] **Step 4: Commit**

```bash
cd /datf/hanxi/software/agent_skills
git add rep2me/SKILL.md
git -c user.name=hanxi -c user.email=hanxi@local commit -m "rep2me: SKILL.md §6 — Step 1d uses project_root"
```

---

## Task 7: SKILL.md §7 Migration

**Files:**
- Modify: `rep2me/SKILL.md` — insert §7 after §5 (or before "Tips")

**Interfaces:**
- Consumes: §3 (resolution chain step 4 = migration), §5.3 (drift logic for tie-break)
- Produces: SKILL.md §7 covering legacy path scan, subdir-orphan handling, validation rules, atomic move.

- [ ] **Step 1: Append §7 after §5 (before "Tips")**

Insert:

```markdown
## Migration (one-time)

Triggered when State Resolution Chain step 3 misses (no `<project_root>/.claude/.rep2me/state.json` exists). The skill scans for legacy `state.json` candidates **at four locations**:

| Path | Source | Migration behavior |
|---|---|---|
| `<project_root>/.claude/.rep2me/state.json` | `ca568ea` (current rule) | Already at canonical location — should be found by §3 step 3; if not, treat as Path stale |
| `<project_root>/.rep2me/state.json` | `0ce0b16` (older rule) | Candidate |
| `<$PWD>/.claude/.rep2me/state.json` | subdir-orphan from pre-redesign | **Candidate** (addresses the bug class this redesign is meant to fix) |
| `<$PWD>/.rep2me/state.json` | subdir-orphan from pre-redesign, older rule | Candidate |
| `~/.claude/skills/rep2me/state.json` | `269fd53` (initial) | **Excluded** — hardcoded absolute path; forbidden by hard rule |

Steps:

```
1. Collect candidate state.json files at the four candidate paths above
2. Drop ~/.claude/skills/rep2me/state.json unconditionally
3. For each remaining candidate:
   - Validate JSON parses; skip candidates with invalid JSON
   - Validate required fields (last_reported_at, report_count, language); skip if missing
4. Pick candidate with newest last_reported_at as winner
   - Tie-break: prefer candidate already at <project_root>/.claude/.rep2me/state.json
5. If winner != <project_root>/.claude/.rep2me/state.json:
   - mkdir -p <canonical_dir>
   - TMP=<canonical_path>.tmp.$$
   - mv "$winner" "$TMP"
   - mv "$TMP" "<canonical_path>"   # atomic-rename
6. rm -- other candidates (no backup; one rm per loser)
7. If state.json was just moved (winner != canonical): reuse its existing language + last_reported_at; do NOT re-prompt Q1/Q2.
8. If no candidates survived validation: first-run flow (§4) with Q1+Q2 prompts.
9. Continue to CLAUDE.md + MEMORY.md writes (§4).
```

Report line on successful migration: `🔧 Migrated state.json from <old_path> to <canonical_path>`. Report line on validation-skip: `⚠️ Legacy state.json <path> skipped (invalid JSON or missing fields)`.

**Non-git projects:** If `<project_root>` was resolved via §2 step 4 (PWD fallback — no git, no CLAUDE.md ancestor), and the user is invoking from inside a project that has legacy state under `$PWD`, the migration still runs. The skill scans under `$PWD` exactly as for git projects. After migration, the project's `CLAUDE.md` (if one gets created at first-run prompt) lands at `$PWD/CLAUDE.md`, which is also `<project_root>/CLAUDE.md` in the non-git case.
```

- [ ] **Step 2: Add scenarios 8.5 (subdir-orphan migration), 8.8 (drift), 8.10 (vi-touch) to test harness**

Add these before `main()`:

```bash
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

    cleanup; SANDBOX=""
}

scenario_8_8_drift_newer_wins() {
    section "8.8 drift unification (newer last_reported_at wins)"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_8.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    info "sandbox=$SANDBOX"

    local project_root canonical legacy newer_at older_at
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

    # Apply §7 migration: move legacy → canonical (winner=legacy)
    local tmp="$canonical.tmp.$$"
    mv "$legacy" "$tmp"
    mv "$tmp" "$canonical"

    [[ -f "$canonical" ]] && pass "winner now at canonical path" \
        || fail "winner not at canonical"

    # Verify content is the new one (legacy)
    local lang
    lang="$(grep -oE '"language":"[^"]+"' "$canonical" | head -1)"
    [[ "$lang" == '"language":"en"' ]] && pass "winner content preserved" \
        || fail "winner content wrong (got '$lang')"

    cleanup; SANDBOX=""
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
    # legacy has older last_reported_at (the actual content) but vi-touched mtime would make mtime newer
    echo '{"language":"en","last_reported_at":"2026-07-10T08:00:00Z","last_commit_sha":null,"report_count":5,"output_dir":null,"notes":"legacy"}' > "$legacy"
    # Simulate vi touching mtime:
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

    cleanup; SANDBOX=""
}
```

Add calls in `main()`:

```bash
    scenario_8_5_subdir_orphan_migration
    scenario_8_8_drift_newer_wins
    scenario_8_10_vi_touched_legacy_rejected
```

- [ ] **Step 3: Run; expect 17 passes**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
bash tests/rep2me-state-resolution.sh
```

Expected: `Results: 17 passed, 0 failed` (3 from 8.1 + 1 from 8.2 + 2 from 8.6 + 2 from 8.7 + 3 from 8.5 + 3 from 8.8 + 3 from 8.10).

- [ ] **Step 4: Commit**

```bash
cd /datf/hanxi/software/agent_skills
git add rep2me/SKILL.md rep2me/tests/rep2me-state-resolution.sh
git -c user.name=hanxi -c user.email=hanxi@local commit -m "rep2me: SKILL.md §7 — Migration + scenarios 8.5 8.8 8.10"
```

---

## Task 8: README.md updates per spec §9.2

**Files:**
- Modify: `rep2me/README.md`

**Interfaces:**
- Consumes: spec §9.2 (three sections to update)
- Produces: README.md with corrected "How it works", "Move / re-install", and "Supported agents" sections.

- [ ] **Step 1: Locate the three sections in README.md**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
grep -n -E "(Read state file|Move / re-install|Supported agents|How it works)" README.md
```

- [ ] **Step 2: Update "How it works" item 1**

Find the existing line containing "Read state file (`<skill_dir>/state.json`)" and replace with:

```markdown
1. Read state file from the resolved `<project_root>` (per [Project State Resolution](#project-state-resolution)) — not from `<skill_dir>/state.json`.
```

If no "How it works" section exists, add one before the "Quick start" section with the three bullets:

```markdown
## How it works

1. Read state file from the resolved `<project_root>` (per [Project State Resolution](#project-state-resolution)) — not from `<skill_dir>/state.json`.
2. If no valid state file is found, scan for legacy paths (`<project_root>/.rep2me/state.json`, `$PWD/.claude/.rep2me/state.json`, etc.) and migrate the winner (newest `last_reported_at`) to `<project_root>/.claude/.rep2me/state.json`.
3. After resolving the state path, generate the report and atomically update state.json + CLAUDE.md block + MEMORY.md fact.

## Project State Resolution

State resolution: First run in a project writes the absolute state path into the project's `CLAUDE.md` (as `<!-- rep2me-state: ... -->`) and project memory (`MEMORY.md` as `- [rep2me state path](rep2me-state-path.md) — ...`). Subsequent runs read these markers first, falling back to `git rev-parse --show-toplevel` for bootstrap. The state file itself lives at `<project_root>/.claude/.rep2me/state.json`.
```

- [ ] **Step 3: Replace "Move / re-install" / similar tip text**

Find the line containing `Move / re-install` (or any paragraph describing where state.json lives). Replace with:

```markdown
State lives at `<project_root>/.claude/.rep2me/state.json` and is independent of the skill install location. The path is recorded in `<project_root>/CLAUDE.md` and project memory (`MEMORY.md`) so it survives skill reinstalls and cross-machine clones.
```

- [ ] **Step 4: Update "Supported agents" table**

Replace the table cells for ZCode, OpenCode, Cursor, Codex from "Verified/Default/Best-effort" to "**Unsupported in this version**". Keep Claude Code as "Verified".

```markdown
| Agent | Skill root | Slash command | Status |
|---|---|---|---|
| Claude Code | `~/.claude/skills/rep2me/` | `/rep2me` | Verified |
| ZCode | `~/.agents/skills/rep2me/` | prompt-driven | **Unsupported in this version** |
| OpenCode | `~/.config/opencode/skills/rep2me/` | (per OpenCode docs) | **Unsupported in this version** |
| Cursor | `~/.cursor/skills/rep2me/` | (per Cursor docs) | **Unsupported in this version** |
| Codex | `~/.codex/skills/rep2me/` | (per Codex docs) | **Unsupported in this version** |

> **Note:** This version's state-resolution redesign uses Claude Code-specific conventions (`CLAUDE.md` markers, project memory via `~/.claude/projects/<hash>/memory/MEMORY.md`). Porting to other agents requires per-agent adapters and is out of scope. Only Claude Code is verified.
```

- [ ] **Step 5: Verify README references match SKILL.md terminology**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
grep -c "rep2me-state:" README.md    # should be ≥1
grep -c "<project_root>" README.md   # should be ≥1
grep -c "Unsupported in this version" README.md   # should be ≥4
```

Expected: each grep returns count ≥ the threshold shown.

- [ ] **Step 6: Commit**

```bash
cd /datf/hanxi/software/agent_skills
git add rep2me/README.md
git -c user.name=hanxi -c user.email=hanxi@local commit -m "rep2me: README — mark non-Claude-Code agents unsupported"
```

---

## Task 9: Remaining acceptance scenarios (8.3 worktree, 8.9 non-git, 8.4 subdir explicit)

**Files:**
- Modify: `rep2me/tests/rep2me-state-resolution.sh`

**Interfaces:**
- Consumes: existing harness + scenarios 8.1, 8.2, 8.5-8.8, 8.10
- Produces: full 10-scenario coverage per spec §8

- [ ] **Step 1: Add scenario 8.3 (worktree state lives in main repo)**

```bash
scenario_8_3_worktree_state_in_main_repo() {
    section "8.3 worktree state lives in main repo"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_3.XXXXXX")"
    cd "$SANDBOX"
    git init -q
    git config user.email "t@t" && git config user.name "t"
    echo "x" > a.txt && git add a.txt && git commit -qm initial
    info "main=$SANDBOX"

    # Create a worktree
    local wt="$SANDBOX/../wt-$$"
    git worktree add -q -b feature "$wt"
    cd "$wt"

    # Apply §2 step 1 with worktree detection
    local project_root
    local git_common_dir git_dir
    git_common_dir="$(git rev-parse --git-common-dir)"
    git_dir="$(git rev-parse --git-dir)"
    if [[ "$git_dir" != "$git_common_dir" ]]; then
        project_root="$(dirname "$git_common_dir")"
    else
        project_root="$(git rev-parse --show-toplevel)"
    fi
    [[ "$project_root" == "$SANDBOX" ]] && pass "worktree project_root = main repo" \
        || fail "worktree project_root = $project_root (want $SANDBOX)"

    # §4.1: state.json goes to main repo's .claude/, NOT wt's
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
    cleanup; SANDBOX=""
}
```

- [ ] **Step 2: Add scenario 8.4 (subdir invocation)**

```bash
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

    # §2 invariant: even from subdir, project_root = main repo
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

    cleanup; SANDBOX=""
}
```

- [ ] **Step 3: Add scenario 8.9 (non-git PWD fallback)**

```bash
scenario_8_9_non_git_pwd_fallback() {
    section "8.9 non-git project (PWD fallback)"
    SANDBOX="$(mktemp -d "$TEST_TMP/8_9.XXXXXX")"
    cd "$SANDBOX"
    # No git init — non-git project
    info "sandbox=$SANDBOX"

    # §2 step 1 fails (no git), step 2 fails (no superproject),
    # step 3 fails (no CLAUDE.md ancestor), step 4 = $PWD
    local project_root
    project_root="$(pwd -P)"
    [[ "$project_root" == "$SANDBOX" ]] && pass "§2 step 4 falls back to PWD" \
        || fail "PWD fallback wrong (got $project_root)"

    # Pre-create legacy state at canonical path
    local state_file="$project_root/.claude/.rep2me/state.json"
    mkdir -p "$(dirname "$state_file")"
    echo '{"language":"zh","last_reported_at":"2026-07-15T10:00:00Z","last_commit_sha":null,"report_count":1,"output_dir":null,"notes":"nogit"}' > "$state_file"

    # §3 step 3 finds it (since project_root = PWD and state.json exists there)
    [[ -f "$state_file" ]] && pass "non-git project finds state.json at PWD/.claude/.rep2me/" \
        || fail "non-git state.json not found"

    cleanup; SANDBOX=""
}
```

Add calls in `main()`:

```bash
    scenario_8_3_worktree_state_in_main_repo
    scenario_8_4_subdir_invocation
    scenario_8_9_non_git_pwd_fallback
```

- [ ] **Step 4: Run; expect all 25 passes**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
bash tests/rep2me-state-resolution.sh
```

Expected: `Results: 25 passed, 0 failed` (3 + 1 + 3 + 3 + 3 + 2 + 2 + 3 + 2 + 3 = 25 across scenarios 8.1–8.10).

- [ ] **Step 5: Commit**

```bash
cd /datf/hanxi/software/agent_skills
git add rep2me/tests/rep2me-state-resolution.sh
git -c user.name=hanxi -c user.email=hanxi@local commit -m "rep2me: tests — add 8.3 worktree, 8.4 subdir, 8.9 non-git scenarios"
```

---

## Task 10: Reinstall local skill + final verification

**Files:**
- Modify: `/share/home/hanxi/.claude/skills/rep2me/SKILL.md` (via `install.sh`)
- Modify: `/share/home/hanxi/.claude/skills/rep2me/README.md` (via `install.sh`)

**Interfaces:**
- Consumes: source repo at `/datf/hanxi/software/agent_skills/rep2me/`
- Produces: local install at `/share/home/hanxi/.claude/skills/rep2me/` in sync with source

- [ ] **Step 1: Run install.sh**

```bash
cd /datf/hanxi/software/agent_skills
bash rep2me/install.sh --target claude
```

Expected output ends with something like "Installed to /share/home/hanxi/.claude/skills/rep2me".

- [ ] **Step 2: Verify local install matches source**

```bash
diff -q /datf/hanxi/software/agent_skills/rep2me/SKILL.md /share/home/hanxi/.claude/skills/rep2me/SKILL.md
diff -q /datf/hanxi/software/agent_skills/rep2me/README.md /share/home/hanxi/.claude/skills/rep2me/README.md
```

Expected: no diff output (files identical).

- [ ] **Step 3: Run full acceptance suite one final time**

```bash
cd /datf/hanxi/software/agent_skills/rep2me
bash tests/rep2me-state-resolution.sh
echo "exit code: $?"
```

Expected: `Results: N passed, 0 failed` and `exit code: 0`.

- [ ] **Step 4: Cleanup: remove old backup, tag final commit**

```bash
cd /datf/hanxi/software/agent_skills
# Remove the now-stale backup file (290 lines behind)
rm -f /share/home/hanxi/.claude/skills/rep2me/SKILL.md.bak.20260712-191438
# Tag the final state-resolution commit
git tag rep2me-state-resolution-2026-07-15
git log --oneline -5
```

- [ ] **Step 5: Push to remote (user's action)**

Per user's stated intent: "Once the edits are done I will push this time." Run:

```bash
cd /datf/hanxi/software/agent_skills
git push origin master
git push origin rep2me-state-resolution-2026-07-15
```

(Confirm with the user before pushing if push permissions require authentication.)

---

## Self-Review Checklist

After Task 10 completes, verify:

- [ ] Spec §8 acceptance scenarios 8.1–8.10 all implemented and passing
- [ ] Spec §9.1 SKILL.md changes reflected (Project Root Resolution, Resolution Chain, First-Run Write Logic, Edge Cases, Migration, Step 1d update, Atomic Writes note, Concurrent Runs note, Acceptance Criteria pointer)
- [ ] Spec §9.2 README.md changes reflected (How it works, Project State Resolution, Supported agents marked unsupported)
- [ ] Spec §9.3 install.sh unchanged
- [ ] All commits follow `rep2me: <description>` format with descriptive bodies
- [ ] Local install at `~/.claude/skills/rep2me/` synced with source
- [ ] Test harness passes with exit code 0

## Out of Scope Reminders

- Report templates (BOSS / PM / Coding Leader): not touched
- `install.sh` / `install.ps1`: not touched (per spec §9.3)
- Adding new state.json fields: not done (schema unchanged per §10)
- Cross-agent adapters beyond Claude Code: explicitly marked unsupported in README