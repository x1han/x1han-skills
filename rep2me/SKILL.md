---
name: rep2me
description: Generate a tri-audience work report covering recent agent activity (current session history plus git/PR changes since the last report). Use when the user asks for a status report, weekly recap, "what did I do", "汇报最近的工作", "汇报本周", "给老板/PM/开发主管各写一份", progress report, multi-audience update, or wants the same work summarized for multiple audiences at once (Coding Leader / project manager / BOSS). Produces three parallel reports in a single response, never picks just one.
---

# rep2me — Tri-Audience Work Report

Translate the agent's recent work (session context + git commits/PR changes) into three reports from different perspectives, in a single response:

- **Coding Leader version**: code-level — files/modules, technical decisions, PR links, blockers
- **Project Manager version**: application-level — features, user impact, dependencies, timeline
- **BOSS version**: high-level — pipeline completion, key risks, milestones, asks

Always output all three. If the user names only one audience, still output all three and visually mark the requested one.

## When to Use This Skill

Trigger on:
- User says "report / status / update / recap / summary"
- User asks "what did I do / what's been done this week / progress last week"
- User says "write a report for Coding Leader / PM / boss / investor"
- User mentions "tri-audience / multi-view / one report for several people / multi-purpose"

Do NOT trigger for: pure documentation writing (no "recent work" semantics), pure code review, single-bug postmortems.

## Workflow

### Step 1: Resolve the Time Window

#### 1a. Parse `$ARGUMENTS`

In Claude Code, `/rep2me this week` passes `this week` as `$ARGUMENTS`. In ZCode, the user writes it directly in the prompt. Map `$ARGUMENTS` to one of these five shapes:

| `$ARGUMENTS` form | Window start | Notes |
|---|---|---|
| empty / "default" | `state.json.last_reported_at` | first-run with no state jumps to 1c |
| "this week" / "本周" | Monday 00:00 of current week (local TZ) | |
| "today" / "今天" | Today 00:00 | |
| "last N commits" / "最近 N 个 commit" | time of earliest `git log -N` commit | |
| "since YYYY-MM-DD" / "YYYY-MM-DD 以来" | that date 00:00 | |
| free text (date / SHA / natural language) | model interprets + asks user to confirm | |

Unparseable / ambiguous → list the five categories above and ask the user to pick. Do NOT guess.

#### 1b. Read State File

Read the state file at `<cwd>/.claude/.rep2me/state.json` (see [State File Location](#state-file-location)). Extract:
- `language` — output language for all three reports (e.g. `en`, `zh`)
- `last_reported_at` — ISO timestamp of the previous report
- `last_commit_sha` — commit SHA covered by the previous report
- `report_count` — total reports issued for this project

If the file is missing / fields missing / malformed → first run; jump to 1c.

#### 1c. First Run (No State File)

Two questions, in order. **Do NOT skip either. Do NOT guess.**

**Q1 — Output language.** Ask the user which language to use for all three reports for this project. Persisted in state.json; subsequent runs reuse it. Offer these options at minimum:

| Code | Language |
|---|---|
| `en` | English |
| `zh` | Chinese (中文) |

If the user wants another language (e.g. `ja`, `ko`, `fr`), accept a free-form answer and use the BCP-47 code in state.json.

**Q2 — Window start.** Ask the user to pick a start point:

- Monday 00:00 of current week
- 1st of current month at 00:00
- A specific commit SHA (verify with `git log --oneline -1 <sha>`)
- A specific date (YYYY-MM-DD)

Write both answers to state.json immediately via the bash command in [State File Location](#state-file-location) so the next run doesn't re-ask.

#### 1d. Locate the Report Output Directory

When `state.json.output_dir` is unset, scan the project for previously-written reports. The scan is bounded and skips common noise dirs:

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

Note: scans from `<project_root>` (per §2), not `$PWD`, so subdir invocation still finds reports at the project root.

| Match | Action |
|---|---|
| 0 dirs | Default to `./reports/` and tell the user once: "Saving future reports to `./reports/`. Move them with `state.json.output_dir`." |
| 1 dir | Use it. Persist as `state.json.output_dir`. |
| 2+ dirs | **Do NOT pick silently.** Show the list with last-modified timestamps; ask the user to pick one or consolidate. Persist the choice. |

If `state.json.output_dir` is set but the directory does not exist on disk, reset to null and run the scan above.

This skill outputs the rendered report inline in chat; `output_dir` records where the user downstream save workflow should write it (typical filename: `rep2me-<YYYY-MM-DD>.md`). Subsequent runs reuse the persisted value and skip the scan.

### Step 2: Gather Data

**A. Git evidence (run inside a git repo):**
- `git log --since="<last_reported_at>" --pretty=format:"%h|%ai|%s|%an"` — commit list
- `git log --merges --since="<last_reported_at>" --pretty=format:"%h|%s"` — merged PRs
- `git diff --stat <last_commit_sha>..HEAD` — file-level change distribution
- `git diff --name-only <last_commit_sha>..HEAD` — changed-file list
- If cwd is not a git repo → skip section A entirely; tag "no-git" in the Step 5 summary table

**B. Session context (always available):**
Extract from the current session history:
- User requests (specific asks in user prompts)
- Key decision points (multi-option choices the assistant made, options it rejected)
- Blockers (failed commands, user vetoes, missing deps, unresolved errors)
- Concrete artifacts (files created/modified, commands run, bugs fixed, skills generated)
- External resources referenced (URLs, docs, commits)

### Step 3: Distill Fact Table

Normalize the Step 2 raw data into uniform fact entries, each carrying:

| Field | Meaning | Used by |
|---|---|---|
| `goal` | the goal of this work slice | all three |
| `shipped` | completed artifacts (commit SHA / file path) | lead + PM |
| `in_progress` | ongoing, not done | lead + PM |
| `decisions` | technical decisions + alternatives + reasoning | lead + BOSS |
| `files` | changed-file list | lead |
| `impact` | application / user impact | PM + BOSS |
| `blockers` | what's stuck + who unblocks | all three |
| `dependencies` | what other teams/people must do | PM + BOSS |
| `coming_next` | next-phase plan | all three |
| `risks` | risks + mitigations | BOSS + lead |
| `asks` | decisions the user must escalate to leadership | BOSS |

Drop: process chatter, retry details, anything outside the current window.

### Step 4: Fill Three Templates

Use the Step 3 fact table to fill all three reports simultaneously. Per-report trim:

- **Coding Leader**: keep `shipped` / `decisions` / `files` / `blockers` / `in_progress`; code snippets allowed
- **Project Manager**: keep `shipped` (translated to user view) / `impact` / `dependencies` / `coming_next` + window; drop tech jargon
- **BOSS**: keep `goal` / `blockers` / `asks` / `risks` / pipeline completion; drop all commit/file/tech terms

### Step 5: Output

Fixed output order:

1. **Top line (1)**: this window (e.g. "Window: 2026-07-07 → 2026-07-10")
2. **Summary table**: 3 rows × 5 columns, compressing each report's core into one row for comparison
3. **Three full sections** (in this language — see `state.json.language`):
   - BOSS ≤ 250 words
   - Project Manager ≤ 400 words
   - Coding Leader ≤ 600 words (code snippets allowed)
4. **Bottom line (1)**: "Next /rep2me will auto-cover: <last_reported_at> → now"

If the user's prompt named a specific audience → prefix that section's heading with `>>>` to highlight it, but still output all three.

### Step 6: Update State

After the report, write the window's cutoff back to state.json (see [State File Location](#state-file-location)):

```json
{
  "language": "<BCP-47 code from Q1>",
  "last_reported_at": "2026-07-10T20:52:00+08:00",
  "last_commit_sha": "abc1234",
  "report_count": 4,
  "notes": "one-line summary"
}
```

- If the git portion was skipped → `last_commit_sha: null`
- If the user explicitly says "don't update state this time" → skip the write
- All three reports in this run and every future run for this project use `state.json.language`. Do NOT switch language mid-project unless the user asks.

## Writing Rules (Hard Constraints)

These two rules apply to every report. Violations must be rewritten.

### Rule 1: Minimize Jargon, Explain When Used

Technical terms must be explained **in the same sentence on first use**. Do not assume the reader knows them.

Correct examples:
- "Fixed a P0 blocker (highest priority, blocks all downstream work)"
- "Used deadlock detection (finding circular wait chains) to investigate"

Wrong examples:
- "Fixed a P0" (BOSS version — P0 not explained)
- "Used deadlock detection" (PM version — deadlock detection not explained)

Jargon tolerance per audience:
- BOSS: zero jargon, business language only
- Project Manager: product/project terms OK (OKR, SLA); tech jargon must be explained
- Coding Leader: tech terms OK; cross-team / new acronyms still need a first-use explanation

### Rule 2: No Bare References (Codes / Acronyms Standalone)

Any `A1`, `B2`, `BUG-123`, `TICKET-456`, `PR#789` etc. — when cited standalone, must include what the code refers to in the same sentence.

Correct examples:
- "Fixed BUG-123 (user login state lost across multiple tabs)"
- "Completed A1 investigation (5 scenarios where order amount was miscalculated)"
- "Pushed PR#789 (migrating config center to Nacos) to merge"

Wrong examples:
- "Fixed BUG-123" (reader doesn't know what bug)
- "Completed A1 investigation" (A1–A10 mentioned earlier; reader must flip back)
- "Pushed PR#789 to merge" (no idea what the PR does)

Notes:
- Code explanations go in the **first-use sentence**, not a separate "code legend" appendix (readers skip appendices)
- If a code recurs throughout (e.g. same ticket), re-explain on the first mention **in each report section** so skimmers can still understand
- If the user's prompt already provides a "code → meaning" map → reuse it directly; don't make the reader dig back

## Templates

### BOSS — ≤ 250 words

```
## BOSS View

**Status**: 🟢 / 🟡 / 🔴
**TL;DR**: <one-sentence biggest progress>

**Pipeline State**:
- Requirements → Design → Implementation → Verification → Deployment: <one word per stage>
- Hard blockers halting downstream work: <none / yes + one sentence>

**Key Asks**:
- <decision>: <context> — <recommendation> — by <date>

**Milestones**:
- ✅ <date> — <event>
- 🎯 <date> — <event>

**Risks**: <risk>: <mitigation>
```

### Project Manager — ≤ 400 words

```
## Project Manager View

**This Window's Goal**: <capability delivered to users, 1 sentence>

**Shipped (what users can now do)**:
- <feature>: <user-facing description> — <when available>
- ...

**Impact on Users / Business**:
- <metric / audience / timing>

**Dependencies & Coordination (who must do what)**:
- <team/person>: <X> by <date>
- ...

**Coming Next (committable externally)**:
- <feature> — <rough window>
- ...

**Known Issues**:
- <issue> — <workaround or ETA>
```

### Coding Leader — ≤ 600 words

```
## Coding Leader View

**Goal**: <technical goal, 1 sentence>

**Shipped**:
- <commit sha> <changed file> — <what / why> — <link to PR/commit>
- ...

**In Progress**:
- <item> — <owner> — <ETA> — <risk>

**Technical Decisions**:
- <decision>: <reasoning> / rejected alternative: <why rejected>
- ...

**Blockers / Risks**:
- <blocker>: <impact scope> — <who unblocks>
- ...

**Changed Files**:
- `<path>` (+x, -y)
- ...

**Next Phase Technical Focus**:
- ...
```

## Project Root Resolution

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
        # We are in a worktree; project_root = main repo working tree
        PROJECT_ROOT="$(dirname "$GIT_COMMON_DIR")"
    else
        # Main repo
        PROJECT_ROOT="$(git rev-parse --show-toplevel)"
    fi
fi
```

This handles worktrees correctly: without this detection, `git rev-parse --show-toplevel` from a worktree returns the worktree own path (not main), which would silently misplace state in worktrees.

**Key invariants:**
- This is the **only** place `$PWD` appears in the entire skill. Every other step uses `<project_root>`.
- `<project_root>` is computed once at run start; all subsequent reads and writes target it.
- Step 2 only runs if step 1 succeeded (we are in a git repo); it returns the parent project working tree for submodule scenarios.
- Step 3 handles non-git projects where the user has placed a `CLAUDE.md` somewhere up the tree.
- Step 4 is the last-resort anchor for non-git projects with no CLAUDE.md anywhere up the tree.

**`<project_root>` is what the skill writes to, never `$PWD`.** When invoked from `/proj/scripts/`, every file (state.json, CLAUDE.md block, MEMORY.md fact) lands under `/proj/`, not `/proj/scripts/`.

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
  "output_dir": "<from Step 1d scan or null>",
  "notes": "<one-line>" }
EOF
mv "$TMP" "$P"
```

If the `mv` fails (disk full, permission denied), output:

```
❌ state.json 写入失败（<stderr>）。请确认 <dirname P>/ 目录可写后重试。CLAUDE.md / MEMORY.md 未写入。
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

Write failure handling: warn `⚠️ CLAUDE.md 写入失败（<error>），下次 /rep2me 可能需要重新初始化`. Continue.

### MEMORY.md fact (warn on failure, do not block)

**Path discovery:** The skill locates its current project `MEMORY.md` by enumerating `~/.claude/projects/*/memory/MEMORY.md` and matching the active session project hash.

**Why a one-line markdown index, not a `[[wikilink]]`:** Claude Code does not have a `[[wikilink]]` convention. The user existing memory format is regular markdown links, e.g. `[RTK-first workflow](feedback_rtk_first_workflow.md)`. The fact we append follows the same shape.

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
| One such line, path differs | Edit: replace the line path portion |
| Multiple such lines | Edit: replace the first; log `⚠️ Multiple rep2me index lines in MEMORY.md; please remove duplicates` |

Write failure handling: warn `⚠️ MEMORY.md 写入失败（<error>），跨机器恢复能力受限`. Continue.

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

## Edge Cases

### Path stale

| Condition | Pre-check | Action |
|---|---|---|
| P parent dir exists, no `state.json` | Validate P is under `<project_root>/` | Re-init at P (write state.json via §4, then CLAUDE.md + MEMORY.md) |
| P parent dir exists, no `state.json` | P is NOT under `<project_root>/` (user typo or wrong project) | Abort: `❌ P=<P> 在 <project_root>/ 之外，疑似 CLAUDE.md 路径写错。请手动修复 marker 或删除 block 后重跑 /rep2me` |
| P parent dir does not exist | — | Abort: `❌ 路径 P 失效（父目录缺失），可能项目被移动。请删除 CLAUDE.md 的 rep2me block 和 MEMORY.md 的 rep2me state path 行后重跑 /rep2me 重新初始化` |
| `output_dir` recorded in state.json does not exist | — | Reset `output_dir` to null; re-run Step 1d scan |

### state.json corruption

| Condition | Action |
|---|---|
| File exists, not valid JSON | Abort: `❌ P 处 state.json 损坏：<error>。请备份后 rm 后重跑 /rep2me 重新初始化` |
| Valid JSON, missing `last_reported_at` / `report_count` | Abort: `❌ state.json 字段缺失 X，需手动处理` (do not auto-fill) |
| Valid JSON, all required fields present | Proceed normally |
| Valid JSON, optional `output_dir` missing | Set `output_dir` to null; Step 1d will re-scan |

### Configuration drift (R1/R2 disagree)

When CLAUDE.md and MEMORY.md point to different paths (P1 vs P2) and at least one of those `state.json` files exists:

1. Collect candidate state.json files. **Exclude:**
   - `~/.claude/skills/rep2me/state.json` (forbidden by hard rule)
   - Any candidate whose JSON fails to parse or lacks `last_reported_at` + `report_count` + `language`
2. Compare each candidate parsed `last_reported_at` field (ISO8601 string compare; tie-break by mtime). Pick the **winner** as the candidate with the newest `last_reported_at`.
   - **Tie-break**: prefer candidate already at `<project_root>/.claude/.rep2me/state.json`; else prefer candidate matching CLAUDE.md path; else prefer MEMORY.md path; final tie → prefer shorter path.
3. **Unify all three** (CLAUDE.md block, MEMORY.md fact, physical state.json) to the winner.
4. If winner is not already at `<project_root>/.claude/.rep2me/state.json`, atomic-move it there (`mv "$winner.tmp" "$canonical"`); delete losers via `rm -- "$loser"`.

**Worktree cross-checkout note:** drift-induced moves may relocate state across a worktree boundary (e.g., from a worktree dir to main repo). This is consistent with §2 stated trade-off (state always lives in main repo) and is expected behavior.

**Why `last_reported_at` and not file mtime:** Mtime can be bumped by `vi` or `touch` without changing actual state content. `last_reported_at` is set by the skill at write time and reflects the genuine "most recent report" semantic.

### Write failure tolerance

| Source | Behavior |
|---|---|
| state.json write fails | Abort with §4 message |
| CLAUDE.md write fails | Warn (§4 message). Continue. |
| MEMORY.md write fails | Warn (§4 message). Continue. |
| Migration `mv` fails | Warn: `⚠️ state.json 从 <old> 迁移到 <canonical> 失败：<error>. 仍按旧路径运行`. Continue. |
| Migration `rm --` of loser fails | Warn: `⚠️ 旧 state.json <loser> 删除失败：<error>. 下次 /rep2me 会再次检测到漂移`. Continue. |

### Concurrent runs

Document in user-facing error / Tips: "不要在同一个项目的两个 Claude Code session 中同时跑 /rep2me. 会话 A 和 B 的状态会以 last-writer-wins 互相覆盖."

Even with this warning, all writes use atomic-rename so partial corruption cannot occur. Last-writer-wins overwrite of the *whole file* is the documented failure mode.

### User-initiated uninstall

| Action | Effect on next run |
|---|---|
| Delete CLAUDE.md `rep2me:start … rep2me:end` block | Next `/rep2me` resolves via step 2 → step 3 → bootstrap |
| Delete MEMORY.md `- [rep2me state path](...)` line | Same as above |
| `rm -rf <project_root>/.claude/.rep2me/` | state.json gone → first-run flow if CLAUDE.md / MEMORY.md also gone, else bootstrap via markers |
| Delete all three | Clean first-run state |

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

**Non-git projects:** If `<project_root>` was resolved via §2 step 4 (PWD fallback — no git, no CLAUDE.md ancestor), and the user is invoking from inside a project that has legacy state under `$PWD`, the migration still runs. The skill scans under `$PWD` exactly as for git projects. After migration, the project `CLAUDE.md` (if one gets created at first-run prompt) lands at `$PWD/CLAUDE.md`, which is also `<project_root>/CLAUDE.md` in the non-git case.





## Tips

1. **All three always present**: user says "write one for the boss" → still output all three, mark the boss version with `>>>`.
2. **Table first, sections after**: summary table lets the user compare all three audiences in 5 seconds.
3. **State is resettable**: delete `state.json` to re-pick start point.
4. **No-git still works**: skip git section, rely on session context alone; `last_commit_sha: null`.
5. **Cross-window check**: if git returns zero commits but session history shows lots of changes → warn the user "git shows no new commits, but this session produced X changes — did you forget to commit?"
6. **No filler**: every section must come from the Step 3 fact table. Ban phrases like "did a lot of work / progressing well".
7. **Writing rules apply**: all three sections must obey Rule 1 (explain jargon) and Rule 2 (no bare codes/acronyms). Violations → rewrite.
8. **Cross-platform install** (so `/rep2me` triggers directly in Claude Code): Claude Code scans `~/.claude/skills/<name>/SKILL.md`. The repo ships with a cross-platform `install.sh` (bash; covers Linux / macOS / Git Bash on Windows / WSL) and a Windows-native `install.ps1`:
   ```bash
   ./install.sh --target claude          # bash (recommended)
   ./install.sh --target claude --copy   # force copy mode
   ./install.sh --uninstall --target claude
   ```
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1 -Force   # Windows native
   ```
   Script logic: default attempts a directory symlink first (single source of truth; edits take effect immediately), falls back to copy if symlink fails. Git Bash on Windows can usually symlink; cmd/PowerShell typically needs Developer Mode or admin. See `README.md`.
9. **Calling after install**: in Claude Code, `/rep2me` or `/rep2me this week`; `$ARGUMENTS` is auto-parsed in Step 1a. In ZCode, prompt with "rep2me this week" and the description drives triggering.

## Example Trigger Prompts

- "rep2me"
- "rep2me this week"
- "rep2me since June 1"
- "write one for boss, PM, and Coding Leader"
- "report on what I've been doing"
- "this week's status report for three audiences"
- "what did I do, write a multi-audience update"