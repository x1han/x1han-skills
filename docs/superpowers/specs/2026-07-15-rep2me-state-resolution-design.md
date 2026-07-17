# rep2me State Resolution Redesign

> **For agentic workers:** This is a Claude Code skill (`rep2me`) redesign that replaces the current `<cwd>/.claude/.rep2me/state.json` path rule with a deterministic project-root resolution + three-source state path resolution chain. The change is scoped to state-location/lifecycle logic in SKILL.md + a small README.md touch-up; report templates and other behavior are untouched. **Claude Code only** in this version (other agents listed in README are marked unsupported — see §8.2).

**Goal:** Eliminate the recurring "state.json not found" and "searching wrong folder" failures by making the state path absolute and recorded in two project-scoped locations on first run. Subsequent runs resolve the path by reading those markers first, falling back to git-toplevel only as a bootstrap step.

**Non-goals:** Report templates (BOSS / Project Manager / Coding Leader); install.sh; new CLI tool; weakening the existing "no `<skill_dir>` fallback" rule.

---

## 1. Problem

The current SKILL.md (commit `ca568ea`, locally-installed extended version) declares:

> state.json must live ONLY in `<cwd>/.claude/.rep2me/state.json`

`<cwd>` resolves to whatever directory the agent's Bash shell reports as `$PWD`. In practice this produces three failure modes:

1. **Subdirectory invocation** — `/rep2me` from a project subdirectory writes state to `<subdir>/.claude/.rep2me/` instead of the project root.
2. **Session PWD drift** — different sessions launched from different working directories place state at different paths for the same project.
3. **Step 1d scan pollution** — the output-directory scan finds existing report files in unrelated folders; the agent has been observed associating state with those folders.

The user reported this in production: "My last commit specified that /rep2me first looks for .rep2me/state.json in the nearest folder, but it still often fails to find it, or looks in other folders."

The user's proposed fix: on first run, write the state's **absolute path** into both the project's `CLAUDE.md` and project memory (`MEMORY.md`), so subsequent runs read the path from those documents instead of searching.

---

## 2. Project Root Resolution

`<project_root>` is the single anchor for all state resolution and writes. It is computed **once** at the start of every `/rep2me` run via this strict ordered chain (each step either yields an absolute path or falls through):

| Priority | Source | Command | Fallback |
|---|---|---|---|
| 1 | Git main repo working tree (worktree-aware) | detect via `--git-common-dir` vs `--git-dir`; if different, `dirname $(git rev-parse --git-common-dir)`; else `git rev-parse --show-toplevel` | → step 2 |
| 2 | Git superproject (submodule case) | `git rev-parse --show-superproject-working-tree 2>/dev/null` (only if step 1 returned a value AND we're inside that repo) | → step 3 |
| 3 | Walk up from `$PWD` to nearest `CLAUDE.md` | loop `cd ..` and `test -f CLAUDE.md` | → step 4 |
| 4 | `$PWD` itself | `pwd -P` (realpath, no symlinks) | — (final fallback) |

**Step 1 detail (worktree detection):**

```bash
GIT_COMMON_DIR="$(git rev-parse --git-common-dir 2>/dev/null)"
if [[ -n "$GIT_COMMON_DIR" ]]; then
    GIT_DIR="$(git rev-parse --git-dir 2>/dev/null)"
    if [[ "$GIT_DIR" != "$GIT_COMMON_DIR" ]]; then
        # We're in a worktree; project_root = main repo's working tree
        PROJECT_ROOT="$(dirname "$GIT_COMMON_DIR")"
    else
        # Main repo
        PROJECT_ROOT="$(git rev-parse --show-toplevel)"
    fi
fi
```

This handles the user's stated requirement: "worktrees should also follow git toplevel (let the user realize themselves that running in a worktree will write to the main repo)". Without this detection, `git rev-parse --show-toplevel` from a worktree returns the worktree's own path (not main's), which would silently misplace state in worktrees.

**Key invariants:**
- This is the **only** place `$PWD` appears in the entire spec. Every other step uses `<project_root>`.
- `<project_root>` is computed once at run start; all subsequent reads and writes target it.
- Step 2 only runs if step 1 succeeded (we're in a git repo); it returns the parent project's working tree for submodule scenarios.
- Step 3 handles non-git projects where the user has placed a `CLAUDE.md` somewhere up the tree.
- Step 4 is the last-resort anchor for non-git projects with no CLAUDE.md anywhere up the tree.

**`<project_root>` is what the agent writes to, never `$PWD`.** When invoked from `/proj/scripts/`, every file (state.json, CLAUDE.md block, MEMORY.md fact) lands under `/proj/`, not `/proj/scripts/`.

---

## 3. State Resolution Chain (Step 1b)

Once `<project_root>` is known, the agent resolves the absolute state file path P:

| Priority | Source | Failure mode |
|---|---|---|
| 1 | `<project_root>/CLAUDE.md` — `<!-- rep2me-state: /abs/path -->` marker | absent → step 2 |
| 2 | Project `MEMORY.md` — line beginning with `- [rep2me state path](rep2me-state-path.md) — ` | absent → step 3 |
| 3 | `<project_root>/.claude/.rep2me/state.json` (does it exist on disk?) | exists → use; absent → step 4 |
| 4 | **Migration scan** (see §7) — search legacy paths under `<project_root>` and `$PWD` | found candidate(s) → migrate + use; none found → first-run flow (§4) |

After P is found, validate it (see §5.2). If the file is corrupt or missing required fields, abort with actionable error (do not silently re-init).

**Cross-cutting parser rules:**
- If `<project_root>/CLAUDE.md` exists but the `<!-- rep2me:start -->` marker is present without `<!-- rep2me:end -->` (partial write, corruption), treat as "marker absent" → fall through to step 2. Log `⚠️ CLAUDE.md rep2me block corrupted (start without end); ignoring.`. Do **not** rewrite at a partial path.
- If `MEMORY.md` has multiple lines matching `- [rep2me state path](`, pick the first. Log a warning so the user can clean up duplicates.
- All bash examples in SKILL.md must quote path variables: `stat -c %Y "$P"`, `mv "$winner" "$canonical_path"`, `rm -- "$loser"`. State this as a hard rule in §8.1.

---

## 4. First-Run Write Logic

Triggered when §3 resolution yields no usable P. The agent computes canonical path:

```
P = <project_root>/.claude/.rep2me/state.json
```

Then performs three writes in order. **All three use atomic-rename** (write to `<file>.tmp.<pid>`, fsync if available, `mv` over original) to prevent partial-write corruption.

### 4.1 state.json (must succeed; abort otherwise)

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

### 4.2 CLAUDE.md block (warn on failure, do not block)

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

### 4.3 MEMORY.md fact (warn on failure, do not block)

**Path discovery:** The agent locates its current project's `MEMORY.md` by enumerating `~/.claude/projects/*/memory/MEMORY.md` and matching the active session's project hash. The hash is internal to Claude Code; the agent reads it from its session metadata (the same mechanism Claude Code uses to load MEMORY.md into context).

**Why a one-line markdown index, not a `[[wikilink]]`:** Claude Code does not have a `[[wikilink]]` convention. The user's existing memory format is regular markdown links, e.g. `[RTK-first workflow](feedback_rtk_first_workflow.md)`. The fact we append follows the same shape.

**Write mechanism:** Use the `Edit` tool (preserves the rest of the file). Two files to write:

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
- Else:    if no such line exists, append at end of MEMORY.md (Edit append = no-op if anchor not found, then fall back to Write to append, or use Edit with insert_at_end)
```

| Current state of MEMORY.md | Action |
|---|---|
| No `- [rep2me state path](` line | Append a new index line at end |
| One such line, path equals P | No-op (idempotent) |
| One such line, path differs | Edit: replace the line's path portion |
| Multiple such lines | Edit: replace the first; log `⚠️ Multiple rep2me index lines in MEMORY.md; please remove duplicates` |

Write failure handling: warn `⚠️ MEMORY.md write failed (<error>); cross-machine recovery is limited`. Continue.

**Retry on every run (M4):** Even when §3 resolved P from CLAUDE.md (i.e., not first-run), the agent still attempts the MEMORY.md write idempotently. A transient MEMORY.md failure on run N is repaired on run N+1 if conditions have improved. This costs one Edit per run (idempotent no-op when already correct).

### 4.4 Write order

1. **state.json** (must succeed)
2. **CLAUDE.md** (warn on failure, do not block)
3. **MEMORY.md** (warn on failure, do not block)

All three use atomic-rename / Edit (no append-heredoc).

### 4.5 First-run prompts (Step 1c)

Q1 (language) and Q2 (window start) prompts fire **only** when state.json was just freshly written from scratch (no prior state). Specifically:

- §3 resolved no P AND migration (§7) found no candidates → Q1 + Q2 fire, then writes
- §3 resolved P but file was corrupt (bad JSON / missing required fields) → Q1 + Q2 do NOT re-fire; state.json is rebuilt from existing valid fields where possible, or aborted if too broken (see §5.2)
- §7 migration moved a valid existing state.json to canonical path → Q1 + Q2 do NOT re-fire; the existing `language` and `last_reported_at` are preserved

---

## 5. Edge Cases

### 5.1 Path stale

| Condition | Pre-check | Action |
|---|---|---|
| P's parent dir exists, no `state.json` | Validate P is under `<project_root>/` | Re-init at P (write state.json via §4.1, then CLAUDE.md + MEMORY.md) |
| P's parent dir exists, no `state.json` | P is NOT under `<project_root>/` (user typo or wrong project) | Abort: `❌ P=<P> is outside <project_root>/; the CLAUDE.md marker likely has a wrong path. Manually repair the marker or delete the block, then re-run /rep2me` |
| P's parent dir does not exist | — | Abort: `❌ Path P is invalid (parent directory missing); the project may have been moved. Delete the rep2me block in CLAUDE.md and the rep2me state path line in MEMORY.md, then re-run /rep2me to re-initialize` |
| `output_dir` recorded in state.json does not exist | — | Reset `output_dir` to null; re-run Step 1d scan |

### 5.2 state.json corruption

| Condition | Action |
|---|---|
| File exists, not valid JSON | Abort: `❌ state.json at P is corrupt: <error>. Back it up, then rm it and re-run /rep2me to re-initialize` |
| Valid JSON, missing `last_reported_at` / `report_count` | Abort: `❌ state.json is missing field X; manual handling required` (do not auto-fill) |
| Valid JSON, all required fields present | Proceed normally |
| Valid JSON, optional `output_dir` missing | Set `output_dir` to null; Step 1d will re-scan |

### 5.3 Configuration drift (R1/R2 disagree)

When CLAUDE.md and MEMORY.md point to different paths (P1 vs P2) and at least one of those `state.json` files exists:

1. Collect candidate state.json files. **Exclude:**
   - `~/.claude/skills/rep2me/state.json` (forbidden by hard rule)
   - Any candidate whose JSON fails to parse or lacks `last_reported_at` + `report_count` + `language`
2. Compare each candidate's parsed `last_reported_at` field (ISO8601 string compare; tie-break by mtime). Pick the **winner** as the candidate with the newest `last_reported_at`.
   - **Tie-break** (when `last_reported_at` is equal or missing): prefer candidate already at `<project_root>/.claude/.rep2me/state.json`; else prefer candidate matching CLAUDE.md's path; else prefer MEMORY.md's path; final tie → prefer shorter path.
3. **Unify all three** (CLAUDE.md block, MEMORY.md fact, physical state.json) to the winner.
4. If winner is not already at `<project_root>/.claude/.rep2me/state.json`, atomic-move it there (`mv "$winner.tmp" "$canonical"`); delete losers via `rm -- "$loser"`.

**Worktree cross-checkout note (M15):** drift-induced moves may relocate state across a worktree boundary (e.g., from a worktree dir to main repo). This is consistent with §2's stated trade-off (state always lives in main repo) and is expected behavior.

**Why `last_reported_at` and not file mtime (M12):** Mtime can be bumped by `vi` or `touch` without changing actual state content. `last_reported_at` is set by the agent at write time and reflects the genuine "most recent report" semantic the user asked for. This avoids promoting a vi-touched legacy file over a genuinely-recent canonical.

### 5.4 Write failure tolerance

| Source | Behavior |
|---|---|
| state.json write fails | Abort with §4.1 message |
| CLAUDE.md write fails | Warn (§4.2 message). Continue. |
| MEMORY.md write fails | Warn (§4.3 message). Continue. |
| §7 migration `mv` fails | Warn: `⚠️ state.json migration from <old> to <canonical> failed: <error>. Continuing on the old path`. Continue. |
| §7 migration `rm --` of loser fails | Warn: `⚠️ Failed to delete old state.json <loser>: <error>. Next /rep2me will detect drift again`. Continue. |

### 5.5 Concurrent runs

Document in user-facing error / SKILL.md tips: "Do not run /rep2me in two Claude Code sessions for the same project simultaneously. The state of sessions A and B will overwrite each other in last-writer-wins fashion."

Even with this warning, all writes use atomic-rename so partial corruption cannot occur. Last-writer-wins overwrite of the *whole file* is the documented failure mode.

### 5.6 User-initiated uninstall

| Action | Effect on next run |
|---|---|
| Delete CLAUDE.md `rep2me:start … rep2me:end` block | Next `/rep2me` resolves via step 2 → step 3 → bootstrap |
| Delete MEMORY.md `- [rep2me state path](...)` line | Same as above |
| `rm -rf <project_root>/.claude/.rep2me/` | state.json gone → first-run flow if CLAUDE.md / MEMORY.md also gone, else bootstrap via markers |
| Delete all three | Clean first-run state |

---

## 6. Step 1d (output-dir scan) Update

The current `find "$PWD"` (lines 80–92 of installed SKILL.md) is replaced with `find "<project_root>"`. The skip patterns remain:

```bash
find "<project_root>" -maxdepth 5 \( \
    -path "*/node_modules" -o -path "*/.git" -o -path "*/.claude/.rep2me" \
    -o -path "*/venv" -o -path "*/.venv" \
    -o -path "*/__pycache__" -o -path "*/build" -o -path "*/dist" \
  \) -prune -o -type f \( \
    -iname "*report*" -o -iname "*weekly*" -o -iname "*status*" -o -iname "*recap*" \
    -o -iname "*周报*" -o -iname "*月报*" \
  \) -mtime -180 -printf '%h\n' 2>/dev/null \
  | sort -u
```

If the resolved `state.json.output_dir` is set but the directory does not exist, reset to null before the scan (see §5.1).

---

## 7. Migration (one-time)

Triggered when §3 step 3 misses (no `<project_root>/.claude/.rep2me/state.json` exists). The agent scans for legacy `state.json` candidates **at four locations**:

| Path | Source | Migration behavior |
|---|---|---|
| `<project_root>/.claude/.rep2me/state.json` | `ca568ea` (current rule) | Already at canonical location — should be found by §3 step 3; if not, treat as §5.1 path-stale |
| `<project_root>/.rep2me/state.json` | `0ce0b16` (older rule) | Candidate |
| `<$PWD>/.claude/.rep2me/state.json` | subdir-orphan from pre-redesign | **Candidate** (addresses the bug class the redesign is meant to fix) |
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
9. Continue to CLAUDE.md + MEMORY.md writes (§4.2, §4.3).
```

Report line on successful migration: `🔧 Migrated state.json from <old_path> to <canonical_path>`. Report line on validation-skip: `⚠️ Legacy state.json <path> skipped (invalid JSON or missing fields)`.

**Non-git projects (m6):** If `<project_root>` was resolved via §2 step 4 (PWD fallback — no git, no CLAUDE.md ancestor), and the user is invoking from inside a project that has legacy state under `$PWD`, the migration still runs. The agent scans under `$PWD` exactly as for git projects. After migration, the project's `CLAUDE.md` (if one gets created at first-run prompt) lands at `$PWD/CLAUDE.md`, which is also `<project_root>/CLAUDE.md` in the non-git case.

---

## 8. Acceptance Criteria

Implementation must pass these checks (run as `bash tests/rep2me-state-resolution.sh` against scratch dirs):

### 8.1 Fresh git project

- Create `/tmp/test_proj/` with `git init`
- Run mock `/rep2me` flow (just the state-resolution + writes, no report generation)
- Verify: `<project_root>/.claude/.rep2me/state.json` exists with required fields
- Verify: `<project_root>/CLAUDE.md` exists with 3-line rep2me block containing correct absolute path
- Verify: `~/.claude/projects/<hash>/memory/rep2me-state-path.md` exists
- Verify: `~/.claude/projects/<hash>/memory/MEMORY.md` has a `- [rep2me state path](rep2me-state-path.md) — ...` line

### 8.2 Idempotent second run

- Re-run mock flow on the same `/tmp/test_proj/`
- Verify: zero diff in CLAUDE.md, MEMORY.md, rep2me-state-path.md
- Verify: state.json's `report_count` incremented by 1, `last_reported_at` updated

### 8.3 Worktree state lives in main repo

- Create `/tmp/test_proj/` with `git init`, do first-run mock
- `git worktree add /tmp/test_proj_wt -b feature`
- Run mock `/rep2me` from `/tmp/test_proj_wt/`
- Verify: state.json still at `/tmp/test_proj/.claude/.rep2me/state.json` (NOT in wt dir)
- Verify: CLAUDE.md written to `/tmp/test_proj/CLAUDE.md` (NOT to wt's CLAUDE.md)

### 8.4 Subdir invocation

- Existing initialized project at `/tmp/test_proj/`
- `cd /tmp/test_proj/scripts/ && touch foo.py` (create subdir, cd into it)
- Run mock flow from subdir
- Verify: state.json, CLAUDE.md, MEMORY.md unchanged (all in project_root, not subdir)

### 8.5 Legacy subdir-orphan migration

- Pre-create `/tmp/test_proj/scripts/.claude/.rep2me/state.json` with valid content
- No CLAUDE.md block, no MEMORY.md fact
- Run mock `/rep2me` from `/tmp/test_proj/scripts/`
- Verify: state.json moved to `/tmp/test_proj/.claude/.rep2me/state.json`
- Verify: legacy path removed
- Verify: `🔧 Migrated state.json from ...` reported
- Verify: report window continues from existing `last_reported_at` (no re-prompt)

### 8.6 Stale parent dir

- CLAUDE.md marker points to `<project_root>/.claude/.rep2me/state.json`
- `<project_root>/.claude/.rep2me/` does not exist (parent gone, project moved)
- Verify: error message references "parent directory missing" and "delete the rep2me block in CLAUDE.md"

### 8.7 Path typo outside project_root

- CLAUDE.md marker points to `/some/other/project/.claude/.rep2me/state.json`
- Verify: abort with "P is outside <project_root>/; the CLAUDE.md marker likely has a wrong path"

### 8.8 Drift unification (newer wins)

- CLAUDE.md points to `/proj/.claude/.rep2me/state.json` (old)
- MEMORY.md points to `/proj/.rep2me/state.json` (newer mtime, valid JSON)
- Run mock flow
- Verify: `/proj/.rep2me/state.json` (newer) moved to `/proj/.claude/.rep2me/state.json`
- Verify: old canonical deleted
- Verify: CLAUDE.md + MEMORY.md updated to point to winner

### 8.9 Non-git project (PWD fallback)

- `/tmp/test_proj_nogit/` (no `git init`, no CLAUDE.md)
- Pre-create `/tmp/test_proj_nogit/.claude/.rep2me/state.json` with valid content
- Run mock flow from `/tmp/test_proj_nogit/scripts/`
- Verify: state.json found via legacy scan, moved to `/tmp/test_proj_nogit/.claude/.rep2me/state.json` (already there), no migration message
- Verify: CLAUDE.md created at `/tmp/test_proj_nogit/CLAUDE.md` (the project_root)

### 8.10 vi-touched legacy is rejected

- `/proj/.claude/.rep2me/state.json` exists with `last_reported_at: "2026-07-15T10:00:00Z"`
- `/proj/.rep2me/state.json` exists with `last_reported_at: "2026-07-10T08:00:00Z"` (older content, but mtime newer because user just `vi`-touched it)
- Run mock flow
- Verify: canonical wins (because its `last_reported_at` is later than legacy's, despite vi's mtime bump); `/proj/.rep2me/state.json` deleted as loser; CLAUDE.md + MEMORY.md point to canonical

---

## 9. Documentation Changes

### 9.1 SKILL.md

| Section | Change |
|---|---|
| Step 1b Read | Replace `<cwd>/.claude/.rep2me` with the §3 resolution chain + §2 project-root resolution |
| Step 1c First Run | Add sub-steps 4.1 / 4.2 / 4.3 (state.json / CLAUDE.md / MEMORY.md) with atomic-write semantics; reference §4.5 for Q1/Q2 re-prompt rules |
| Step 1d Output Dir | Replace `find "$PWD"` with `find "<project_root>"`; reset stale output_dir to null before scan |
| Step 5 Output | Append `🔧 State configuration change` sub-section on migration / drift events |
| Step 6 Write | Replace bash `cat > EOF` block with the §4.1 atomic-rename; add CLAUDE.md Edit (§4.2) + MEMORY.md Edit (§4.3) |
| "State File Location" | Rename to "Project State Resolution", rewrite per §2 + §3 + §5 |
| "Field Definition" | Preserve `output_dir` (back-compat, written by Step 1d); no new fields; no `state_file_mtime` |
| Tips §4 (No-git) | Rewrite: "Non-git projects bootstrap via §2 step 3 (CLAUDE.md ancestor) or §2 step 4 (PWD). For state, if §3 misses, migration §7 scans legacy paths under both `<project_root>` and `$PWD`." |
| New "Atomic Writes" | Explain `.tmp.$$` + atomic `mv` pattern; mandate for state.json, optional-but-recommended for CLAUDE.md (Edit is already atomic). Add the shell-quoting rule (`"$P"`, `rm --`). |
| New "Concurrent Runs" | §5.5 warning text |
| New "Acceptance Criteria" | Pointer to §8 of this spec |

### 9.2 README.md

| Section | Change |
|---|---|
| "How it works" item 1 | Rewrite: "Read state file from the resolved `<project_root>` (per [Project State Resolution](#project-state-resolution)) — not from `<skill_dir>/state.json`." |
| "Move / re-install" | Replace with: "State resolution: First run in a project writes the absolute state path into the project's `CLAUDE.md` (as `<!-- rep2me-state: ... -->`) and project memory (`MEMORY.md` as `- [rep2me state path](rep2me-state-path.md) — ...`). Subsequent runs read these markers first, falling back to `git rev-parse --show-toplevel` for bootstrap. The state file itself lives at `<project_root>/.claude/.rep2me/state.json`." |
| "Supported agents" table | Mark ZCode, OpenCode, Cursor, Codex as **unsupported in this version**; verified only Claude Code. State explicitly that this is a Claude-Code-only design. |

### 9.3 install.sh

**No changes.** install.sh copies/links `SKILL.md` to the target location; state bootstrap is runtime behavior described inside SKILL.md.

---

## 10. Out of Scope

- Report templates (BOSS / PM / Coding Leader): untouched
- `install.sh` cross-platform logic: untouched
- Adding a `rep2me init` CLI command: future work
- Cross-agent support beyond Claude Code: explicitly out of scope (§9.2 marks others as unsupported)
- Storing state file mtime inside state.json: derived via `stat` at runtime, no schema change
- Field changes to state.json schema: `language`, `last_reported_at`, `last_commit_sha`, `report_count`, `output_dir`, `notes` all unchanged