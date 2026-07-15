# rep2me State Resolution Redesign

> **For agentic workers:** This is a Claude Code skill (`rep2me`) redesign that replaces the current `<cwd>/.claude/.rep2me/state.json` path rule with a deterministic three-source resolution order (CLAUDE.md marker → MEMORY.md fact → git toplevel bootstrap). The change is scoped to the state-location/lifecycle logic in SKILL.md + a small README.md touch-up; the report templates and other behavior are untouched.

**Goal:** Eliminate the recurring "找不到 state.json" and "去其他文件夹找" failures by making the state path absolute and recorded in two project-scoped locations on first run. Subsequent runs resolve the path by reading those markers first, falling back to git toplevel only as a bootstrap step.

**Non-goals:** This design does not change report templates (BOSS / Project Manager / Coding Leader), does not introduce a new CLI tool, does not modify `install.sh`, and does not weaken the existing "no skill_dir fallback" rule.

---

## 1. Problem

The current SKILL.md (commit `ca568ea`, the locally-installed extended version) declares a hard rule:

> state.json must live ONLY in `<cwd>/.claude/.rep2me/state.json`

`<cwd>` resolves at runtime to whatever directory the agent's Bash shell reports as `$PWD`. In practice this produces three failure modes:

1. **Subdirectory invocation** — running `/rep2me` from a project subdirectory writes state to `<subdir>/.claude/.rep2me/` instead of the project root.
2. **Session PWD drift** — different sessions launched from different working directories place state at different paths for the same project.
3. **Step 1d scan pollution** — the output-directory scan (Step 1d) finds existing report files in unrelated folders and the agent has been observed associating state with those folders.

The user observed this in production: "上次的commit我规定了，/rep2me先找最近文件夹的 .rep2me/state.json，但是还是经常出现找不到的情况，以及去其他文件夹找的情况。"

The user proposed: on first run, write the state's **absolute path** into both the project's `CLAUDE.md` and the project memory (`MEMORY.md`), so subsequent runs read the path from those documents instead of searching.

---

## 2. Resolution Order (Step 1b replacement)

State path resolution is a strict ordered chain. Each step either yields an absolute path or falls through.

| Priority | Source | Failure mode |
|---|---|---|
| 1 | `<project_root>/CLAUDE.md` `<!-- rep2me-state:` marker | block absent → step 2 |
| 2 | Project `MEMORY.md` `[[rep2me-state-path]]` fact (already loaded into context by Claude Code) | fact absent → step 3 |
| 3 | `git rev-parse --show-toplevel` output + `.claude/.rep2me/state.json` suffix | not in a git repo **and** steps 1–2 missed → fail with actionable error |
| ❌ | `$PWD` fallback | **removed** — this is the bug source |

**Step 3 failure handling (no abort):** When steps 1, 2, 3 all miss, the skill does **not** hard-abort. It outputs an actionable error and exits the run:

```
❌ 找不到 rep2me state 配置。请二选一：
  1. 在 <pwd>/CLAUDE.md 中加入 rep2me block（推荐）
  2. 在 MEMORY.md 中加入 [[rep2me-state-path]] fact
初始化完成后重跑 /rep2me。
```

Git status is not used as a gating condition for steps 1 or 2 — those work in both git and non-git projects. Git is only relevant for the step 3 bootstrap.

**Worktree handling:** Step 3 uses `git rev-parse --show-toplevel` unconditionally, which always returns the main repository root even when invoked from a worktree. State therefore lives in the main repo regardless of worktree location. The user accepted this trade-off.

---

## 3. First-Run Write Logic (Step 1c addition)

State.json remains the single source of truth for runtime fields (`language`, `last_reported_at`, `last_commit_sha`, `report_count`, `output_dir`, `notes`). CLAUDE.md and MEMORY.md only record the absolute state file path.

### 3.1 CLAUDE.md block

A four-line HTML-comment block at the end of `<project_root>/CLAUDE.md`:

```markdown
<!-- rep2me:start -->
<!-- rep2me-state: /abs/path/to/.claude/.rep2me/state.json -->
<!-- rep2me:do-not-edit-this-block -->
<!-- rep2me:end -->
```

Write rules:

| Current state | Action |
|---|---|
| File does not exist | Create the file containing only this 4-line block |
| File exists, no `rep2me:start` block | Append the block at end of file, preserving prior content |
| File exists with block, path equals new path | Skip (idempotent) |
| File exists with block, path differs | Replace content between `rep2me:start` and `rep2me:end` |

Manual uninstall: delete the four lines (between `rep2me:start` and `rep2me:end`). Next `/rep2me` re-runs first-run logic.

### 3.2 MEMORY.md fact

Append a memory fact following the user's existing memory format:

```markdown
---
name: rep2me-state-path
description: Absolute path to the rep2me state.json for this project
metadata:
  type: project
---

/abs/path/to/.claude/.rep2me/state.json
```

Update `MEMORY.md`'s one-line index entry to:

```
- [rep2me state path](rep2me-state-path.md) — /abs/path/to/state.json
```

The skill tells the agent to use Claude Code's standard memory write mechanism — the agent already knows its current project memory path, so the skill does not hard-code `~/.claude/projects/<hash>/memory/`.

Update rules mirror §3.1: idempotent if path unchanged; replace fact body if path differs.

### 3.3 Write order

1. **state.json** at resolved path P (must succeed, abort otherwise)
2. **CLAUDE.md** block (warn on failure, do not block)
3. **MEMORY.md** fact (warn on failure, do not block)

CLAUDE.md / MEMORY.md failures degrade cross-machine recovery and project-shared visibility but do not affect the current report.

---

## 4. Edge Cases

### 4.1 Path stale

| Condition | Action |
|---|---|
| Resolved path P has parent dir but no `state.json` | Treat as first run; re-init state.json at P; rewrite CLAUDE.md / MEMORY.md with P |
| Resolved path P has no parent dir | Output: `路径 P 失效（父目录缺失），可能项目被移动。请删除 CLAUDE.md 的 rep2me block 和 MEMORY.md 的 rep2me-state-path fact 后重跑 /rep2me 重新初始化` |

### 4.2 state.json corruption

| Condition | Action |
|---|---|
| File exists, not valid JSON | Abort: `P 处 state.json 损坏：<error>。请备份后 rm -rf 重跑 /rep2me 重新初始化` |
| Valid JSON, missing `last_reported_at` / `report_count` | Abort: `state.json 字段缺失 X，需手动处理` (do not auto-fill) |

### 4.3 Configuration drift (R1/R2 disagree)

When CLAUDE.md and MEMORY.md point to different paths (P1 vs P2) and at least one of those state.json files exists:

1. Collect mtimes of all candidate state.json files: `stat -c %Y <path>`
2. Pick the candidate with the newest mtime as the **winner**
   - **Tie-break**: if mtimes are equal, prefer the candidate already at `<project_root>/.claude/.rep2me/state.json`; if no candidate is there, prefer the candidate matching CLAUDE.md's `rep2me-state:` line; if still tied, prefer MEMORY.md's path; final tie → prefer shorter path
3. **Unify all three** (CLAUDE.md, MEMORY.md, canonical-path state.json) to point to / be the winner
4. If winner is not already at `<project_root>/.claude/.rep2me/state.json`, move it there (mkdir parent if needed); delete losers

The rule: most recently updated state wins, never "CLAUDE.md beats MEMORY.md" silently.

### 4.4 Write failure tolerance

| Source | Behavior |
|---|---|
| state.json write fails | Abort (cannot lose report record) |
| CLAUDE.md write fails | Warn: `⚠️ CLAUDE.md 写入失败（<error>），下次 /rep2me 可能需要重新初始化`. Continue. |
| MEMORY.md write fails | Warn: `⚠️ MEMORY.md 写入失败（<error>），跨机器恢复能力受限`. Continue. |

### 4.5 User-initiated uninstall

| Action | Effect on next run |
|---|---|
| Delete CLAUDE.md block | Next `/rep2me` resolves via step 2 → step 3 bootstrap (if MEMORY.md fact still present) or re-init |
| Delete MEMORY.md `[[rep2me-state-path]]` row | Same as above |
| `rm -rf <project_root>/.claude/.rep2me/` | state.json gone → re-init via first-run logic |
| Delete all three | Clean first-run state |

---

## 5. Migration (one-time)

Triggered when step 1 + step 2 + step 3 all miss. The agent scans for `state.json` at legacy paths:

| Legacy path | Source commit | Migration behavior |
|---|---|---|
| `<project_root>/.claude/.rep2me/state.json` | `ca568ea` (current rule) | Already at canonical location, use directly |
| `<project_root>/.rep2me/state.json` | `0ce0b16` (older rule) | Candidate |
| `<skill_dir>/state.json` (`~/.claude/skills/rep2me/state.json`) | `269fd53` (initial) | **Excluded** — already forbidden by hard rule |

Steps:

```
1. Collect candidate state.json files + mtimes via stat -c %Y
2. Drop <skill_dir>/state.json from candidates
3. Pick candidate with largest mtime as winner
   - Tie-break: prefer candidate already at <project_root>/.claude/.rep2me/state.json
4. If winner != <project_root>/.claude/.rep2me/state.json:
   - mkdir -p <canonical_dir>
   - mv winner <canonical_path>
   - rm other candidates (no backup)
5. Continue to first-run write logic (CLAUDE.md + MEMORY.md)
```

Report line on migration: `🔧 Migrated state.json from <old_path> to <canonical_path>`.

---

## 6. Documentation Changes

### 6.1 SKILL.md

| Section | Change |
|---|---|
| Step 1b Read | Replace `$PWD/.claude/.rep2me` chain with the 3-step resolution (CLAUDE.md → MEMORY.md → git toplevel) |
| Step 1c First Run | Add sub-steps 1c.i (write CLAUDE.md block), 1c.ii (write MEMORY.md fact) |
| Step 6 Write | Replace bash `cat > EOF` block: use resolved P; write CLAUDE.md; write MEMORY.md |
| Step 5 Output | Append `🔧 state 配置变更` sub-section when migration or drift unification occurs |
| "State File Location" | Rename to "Project State Resolution", rewrite to describe the 3-step chain |
| "Field Definition" | No new fields; `state_file_mtime` derived via `stat` instead of stored |
| Tips §4 (No-git) | Update wording: non-git projects bootstrap via CLAUDE.md or MEMORY.md; both missing → actionable error |
| New section | "Path Stale Handling" (§4.1) |
| New section | "State Migration" (§5) |

### 6.2 README.md

Replace the "Move / re-install" paragraph with:

> **State resolution**: First run in a project writes the absolute state path into the project's `CLAUDE.md` (as `<!-- rep2me-state: ... -->`) and project memory (`MEMORY.md` as `[[rep2me-state-path]]`). Subsequent runs read these markers first, falling back to `git rev-parse --show-toplevel` for bootstrap. The state file itself lives at `<project_root>/.claude/.rep2me/state.json`.

### 6.3 install.sh

**No changes.** install.sh copies/links `SKILL.md` to the target location; state bootstrap is a runtime behavior described inside SKILL.md. Future `rep2me init` CLI may be added as a separate tool, out of scope here.

---

## 7. Out of Scope

- Report templates (BOSS / PM / Coding Leader): untouched
- `install.sh` cross-platform logic: untouched
- Adding a `rep2me init` CLI command: future work
- Project memory hash algorithm: relies on Claude Code's internal routing; skill does not need to know the hash
- Storing state file mtime inside state.json: derived via `stat` at runtime, no schema change