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

Read the state file at `<cwd>/.claude/.rep2me/state.json` (see [State File Resolution](#project-root-resolution)). Extract:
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

Write both answers to state.json immediately via the bash command in [State File Resolution](#project-root-resolution) so the next run doesn't re-ask.

#### 1d. Locate the Report Output Directory

When `state.json.output_dir` is unset, scan the project for previously-written reports. Default location is `<project_root>/.claude/.rep2me/reports/` (created on first run if missing). The scan is bounded and skips common noise dirs (but NOT `.claude/.rep2me/reports`, which is the canonical location):

```bash
find "<project_root>" -maxdepth 5 \( \
    -path "*/node_modules" -o -path "*/.git" \
    -o -path "*/.claude/.rep2me/state.json" \
    -o -path "*/.claude/.rep2me/notes" \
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
| 0 dirs | Default to `<project_root>/.claude/.rep2me/reports/` (create it) and tell the user once: "Saving future reports to `<project_root>/.claude/.rep2me/reports/`. Move them with `state.json.output_dir`." |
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

After the report, write the window's cutoff back to state.json (see [State File Resolution](#project-root-resolution)):

```json
{
  "language": "<BCP-47 code from Q1>",
  "last_reported_at": "2026-07-10T20:52:00+08:00",
  "last_commit_sha": "abc1234",
  "report_count": 4,
  "output_dir": "<resolved by §1d or null>",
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
| 1 | Git main repo working tree (worktree-aware) | see bash block below | → step 2 |
| 2 | Git superproject (submodule case) | `git rev-parse --show-superproject-working-tree 2>/dev/null` (only if step 1 returned a value AND we're inside that repo) | → step 3 |
| 3 | Walk up from `$PWD` to nearest `CLAUDE.md` | loop `cd ..` and `test -f CLAUDE.md` | → step 4 |
| 4 | `$PWD` itself | `pwd -P` (realpath, no symlinks) | — (final fallback) |

**Step 1 detail (worktree detection):**

```bash
GIT_COMMON_DIR="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)"
if [[ -n "$GIT_COMMON_DIR" ]]; then
    GIT_DIR="$(git rev-parse --path-format=absolute --git-dir 2>/dev/null)"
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

**Invariant**: all reads and writes target `<project_root>`; `$PWD` is consulted only when computing it (Step 4 fallback). `<project_root>` is computed once at run start.

## State Resolution Chain (Step 1b)

Once `<project_root>` is known, the skill resolves the absolute state file path P:

| Priority | Source | Failure mode |
|---|---|---|
| 1 | `<project_root>/CLAUDE.md` — `<!-- rep2me-state: /abs/path -->` marker | absent → step 2 |
| 2 | Project `MEMORY.md` — line beginning with `- [rep2me state path](rep2me-state-path.md) — ` | absent → step 3 |
| 3 | `<project_root>/.claude/.rep2me/state.json` (does it exist on disk?) | exists → use + **self-heal missing markers** (see §3a); absent → step 4 |
| 4 | **Migration scan** (see Migration section) — search legacy paths under `<project_root>` and `$PWD` | found candidate(s) → migrate + use; none found → first-run flow |

After P is found, validate it (see Edge Cases). If the file is corrupt or missing required fields, abort with actionable error (do not silently re-init).

### §3a. Marker self-heal (every successful resolution)

> **If state.json exists at canonical path but the CLAUDE.md marker (R1) and/or MEMORY.md fact (R2) is missing, the skill MUST write the missing marker pointing to P.** This is not "first-run only" — every `/rep2me` invocation self-heals so the project stays portable across reinstalls, machine clones, and CLAUDE.md / MEMORY.md deletions.

```bash
# After P resolves from any source (R1/R2/R3/R4):

# Self-heal CLAUDE.md if R1 marker missing
if ! grep -qF "<!-- rep2me-state: $P -->" "<project_root>/CLAUDE.md" 2>/dev/null; then
    # Invoke the §4.2 bash to write/update CLAUDE.md block (idempotent)
    echo "🔧 CLAUDE.md missing rep2me-state marker; repairing..."
    # [the §4.2 bash block runs here]
fi

# Self-heal MEMORY.md if R2 fact missing
if ! grep -qrF "rep2me state path](rep2me-state-path.md) — $P" ~/.claude/projects/*/memory/ 2>/dev/null; then
    echo "🔧 MEMORY.md missing rep2me state path fact; repairing..."
    # [the §4.3 Write/Edit calls run here]
fi
```

Self-heal failures warn but do not block report generation (consistent with §4.2/§4.3 behavior). Self-heal success is logged as `🔧 Repaired <file>` so the user can audit it.

**Cross-cutting parser rules:**
- If `<project_root>/CLAUDE.md` exists but the `<!-- rep2me:start -->` marker is present without `<!-- rep2me:end -->` (partial write, corruption), treat as "marker absent" → fall through to step 2. Log `⚠️ CLAUDE.md rep2me block corrupted (start without end); ignoring.`. Do **not** rewrite at a partial path.
- If `MEMORY.md` has multiple lines matching `- [rep2me state path](`, pick the first. Log a warning so the user can clean up duplicates.

## First-Run Write Logic

> ⚠️ **You MUST complete all three writes below.** Writing only `state.json` is insufficient — without the CLAUDE.md marker, the next run cannot resolve the state path and falls back to re-initialization. Without the MEMORY.md fact, cross-machine recovery is lost. **Do not stop after writing state.json.**

Triggered when State Resolution Chain yields no usable P. The skill computes canonical path:

```
P = <project_root>/.claude/.rep2me/state.json
```

Three writes follow. Each uses atomic-rename (write to `<file>.tmp.$$`, then `mv` over original). Do NOT skip any of them. After all three, run the verification in §4.4.

### 4.1 state.json (must succeed; abort otherwise)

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

If the `mv` fails, output and exit:

```
❌ state.json 写入失败（<stderr>）。请确认 <dirname P>/ 目录可写后重试。CLAUDE.md / MEMORY.md 未写入。
```

CLAUDE.md / MEMORY.md must not be written if state.json failed.

### 4.2 CLAUDE.md block (must attempt; warn if fails)

A three-line HTML-comment block at `<project_root>/CLAUDE.md`:

```markdown
<!-- rep2me:start -->
<!-- rep2me-state: /abs/path/to/state.json -->
<!-- rep2me:end -->
```

**Concrete bash** (use the `Bash` tool with this heredoc):

```bash
CLAUDE_MD="<project_root>/CLAUDE_md"
BLOCK="<!-- rep2me:start -->
<!-- rep2me-state: $P -->
<!-- rep2me:end -->"

if [[ ! -f "$CLAUDE_MD" ]]; then
    # File does not exist: create with only the block
    printf '%s\n' "$BLOCK" > "$CLAUDE_MD"
elif ! grep -q '<!-- rep2me:start -->' "$CLAUDE_MD"; then
    # No existing block: append (preserves prior content)
    printf '\n%s\n' "$BLOCK" >> "$CLAUDE_MD"
elif grep -qF "<!-- rep2me-state: $P -->" "$CLAUDE_MD"; then
    # Idempotent: exact path already present, no-op
    :
else
    # Replace content between markers with new path (single pair assumed)
    TMP="$CLAUDE_MD.tmp.$$"
    awk -v new_path="$P" '
        /<!-- rep2me:start -->/ {print; in_block=1; next}
        /<!-- rep2me:end -->/   {print "<!-- rep2me-state: " new_path " -->"; in_block=0; print; next}
        in_block==1 {next}
        {print}
    ' "$CLAUDE_MD" > "$TMP" && mv "$TMP" "$CLAUDE_MD"
fi
```

If the `Write`/`Bash` invocation fails (permission denied, disk full): output `⚠️ CLAUDE.md 写入失败（<error>），下次 /rep2me 可能需要重新初始化` and continue.

Edge cases:

| Current state | Behavior |
|---|---|
| File does not exist | Create with block only |
| File exists, no `rep2me:start` block | Append block at end |
| File exists, block with same path | No-op (idempotent) |
| File exists, block with different path | Replace path inside block |
| File exists, ≥2 blocks | Log `⚠️ Multiple rep2me blocks in CLAUDE.md; keeping first`; update first; tell user to remove duplicates |

### 4.3 MEMORY.md fact (must attempt; warn if fails)

The Claude Code session exposes its project memory directory via the standard memory interface (the `Read`/`Write`/`Edit` tools targeting `MEMORY.md` resolve to the correct `~/.claude/projects/<hash>/memory/` automatically). Two writes:

(a) **Fact file** `rep2me-state-path.md` — create with the `Write` tool:

```markdown
---
name: rep2me-state-path
description: Absolute path to the rep2me state.json for this project
metadata:
  type: project
---

<P absolute path>
```

If the file already exists with the same content, no-op. If it exists with a different path, overwrite.

(b) **Index line in MEMORY.md** — append or replace using the `Edit` tool. Edit rule:

```
- old_string: a line beginning with `- [rep2me state path](` (any such line)
- new_string: `- [rep2me state path](rep2me-state-path.md) — <P>`
- If old_string not found: append at end of MEMORY.md (one-line append)
```

Edge cases:

| Current state | Behavior |
|---|---|
| MEMORY.md has no `rep2me state path` line | Append the index line |
| MEMORY.md has one line, path = P | No-op |
| MEMORY.md has one line, path ≠ P | Edit: replace the path portion |
| MEMORY.md has multiple lines | Edit: replace the first; log `⚠️ Multiple rep2me index lines in MEMORY.md; please remove duplicates` |

If the `Write`/`Edit` fails: output `⚠️ MEMORY.md 写入失败（<error>），跨机器恢复能力受限` and continue.

**Retry on every run:** Even when §3 resolved P from CLAUDE.md (not first-run), still attempt the MEMORY.md write idempotently. A transient failure on run N is repaired on run N+1.

### 4.4 Post-write verification

After all three writes complete, verify each one landed. If verification fails, the skill must NOT proceed to report generation:

```bash
ok=true

# 4.4a: state.json exists and is valid JSON
if [[ ! -s "$P" ]] || ! jq -e . "$P" >/dev/null 2>&1; then
    echo "❌ state.json missing or invalid: $P"
    ok=false
fi

# 4.4b: CLAUDE.md block points to the canonical state path
CLAUDE_MD="<project_root>/CLAUDE.md"
if ! grep -qF "<!-- rep2me-state: $P -->" "$CLAUDE_MD" 2>/dev/null; then
    echo "⚠️ CLAUDE.md missing rep2me-state block pointing to $P"
    ok=false
fi

# 4.4c: MEMORY.md index line present (only required on first run)
if [[ -n "${first_run:-}" ]]; then
    if ! grep -qF "rep2me state path](rep2me-state-path.md) — $P" ~/.claude/memory/MEMORY.md 2>/dev/null        && ! grep -qrF "rep2me state path](rep2me-state-path.md) — $P" ~/.claude/projects/*/memory/MEMORY.md 2>/dev/null; then
        echo "⚠️ MEMORY.md missing rep2me state path index line"
        ok=false
    fi
fi

# 4.4d: if any check failed, attempt repair
if [[ "$ok" != "true" ]]; then
    echo "🔧 Attempting repair: re-running writes that did not land..."
    # Re-run §4.2 CLAUDE.md block write (idempotent — won't duplicate)
    # Re-run §4.3 MEMORY.md fact write (idempotent — Edit replace)
    # If still fails after repair: ABORT, do not generate the report
fi
```

If post-write verification still fails after the repair attempt, **abort the run** with:

```
❌ rep2me state configuration incomplete. state.json written to <P>, but
CLAUDE.md marker and/or MEMORY.md index could not be created. Run `ls -la <project_root>/CLAUDE.md ~/.claude/memory/MEMORY.md` to diagnose, fix manually, then re-run /rep2me.
```

A successful state configuration (all three writes verified) is required before report generation proceeds.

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

When CLAUDE.md and MEMORY.md point to different paths, run §7 Migration. The winner is the candidate with the newest `last_reported_at` (vi/touch cannot fake this); tie-break by source trust: canonical disk > CLAUDE.md > MEMORY.md > legacy paths.

### User-initiated uninstall

If the user manually deletes any of the three state anchors, the next `/rep2me` re-bootstraps via §3 fallback chain.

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

- **Concurrent runs**: do not run `/rep2me` in two Claude Code sessions against the same project simultaneously — last-writer-wins will overwrite one session's `last_reported_at`. Atomic-rename prevents partial corruption but not overwrite.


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