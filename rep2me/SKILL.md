---
name: rep2me
description: Generate a tri-audience work report covering recent agent activity (current session history plus git/PR changes since the last report). Use when the user asks for a status report, weekly recap, "what did I do", "汇报最近的工作", "汇报本周", "给老板/PM/开发主管各写一份", progress report, multi-audience update, or wants the same work summarized for multiple audiences at once (engineering lead / project manager / executive). Produces three parallel reports in a single response, never picks just one.
---

# rep2me — Tri-Audience Work Report

Translate the agent's recent work (session context + git commits/PR changes) into three reports from different perspectives, in a single response:

- **Engineering Lead version**: code-level — files/modules, technical decisions, PR links, blockers
- **Project Manager version**: application-level — features, user impact, dependencies, timeline
- **Executive version**: high-level — pipeline completion, key risks, milestones, asks

Always output all three. If the user names only one audience, still output all three and visually mark the requested one.

## When to Use This Skill

Trigger on:
- User says "report / status / update / recap / summary"
- User asks "what did I do / what's been done this week / progress last week"
- User says "write a report for engineering lead / PM / boss / investor"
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
| `decisions` | technical decisions + alternatives + reasoning | lead + executive |
| `files` | changed-file list | lead |
| `impact` | application / user impact | PM + executive |
| `blockers` | what's stuck + who unblocks | all three |
| `dependencies` | what other teams/people must do | PM + executive |
| `coming_next` | next-phase plan | all three |
| `risks` | risks + mitigations | executive + lead |
| `asks` | decisions the user must escalate to leadership | executive |

Drop: process chatter, retry details, anything outside the current window.

### Step 4: Fill Three Templates

Use the Step 3 fact table to fill all three reports simultaneously. Per-report trim:

- **Engineering Lead**: keep `shipped` / `decisions` / `files` / `blockers` / `in_progress`; code snippets allowed
- **Project Manager**: keep `shipped` (translated to user view) / `impact` / `dependencies` / `coming_next` + window; drop tech jargon
- **Executive**: keep `goal` / `blockers` / `asks` / `risks` / pipeline completion; drop all commit/file/tech terms

### Step 5: Output

Fixed output order:

1. **Top line (1)**: this window (e.g. "Window: 2026-07-07 → 2026-07-10")
2. **Summary table**: 3 rows × 5 columns, compressing each report's core into one row for comparison
3. **Three full sections** (in this language — see `state.json.language`):
   - Executive ≤ 250 words
   - Project Manager ≤ 400 words
   - Engineering Lead ≤ 600 words (code snippets allowed)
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
- "Fixed a P0" (Executive version — P0 not explained)
- "Used deadlock detection" (PM version — deadlock detection not explained)

Jargon tolerance per audience:
- Executive: zero jargon, business language only
- Project Manager: product/project terms OK (OKR, SLA); tech jargon must be explained
- Engineering Lead: tech terms OK; cross-team / new acronyms still need a first-use explanation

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

### Executive — ≤ 250 words

```
## Executive View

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

### Engineering Lead — ≤ 600 words

```
## Engineering Lead View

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

## State File Location

**Hard rule**: state.json must live ONLY in `<cwd>/.claude/.rep2me/state.json`. Never write to `<skill_dir>/state.json` or any path under a `skills/` directory — those are cross-project paths that will corrupt the source repo and drift window start times between projects.

`<cwd>` = current working directory. Resolve at runtime with `pwd`.

### Read (Step 1b)

```bash
STATE_DIR="$PWD/.claude/.rep2me"
STATE_FILE="$STATE_DIR/state.json"
mkdir -p "$STATE_DIR"
```

If `$STATE_FILE` does not exist → first run (go to Step 1c). Do NOT look for a fallback anywhere else.

### Write (Step 6)

After the report:

```bash
STATE_DIR="$PWD/.claude/.rep2me"
STATE_FILE="$STATE_DIR/state.json"
mkdir -p "$STATE_DIR"
cat > "$STATE_FILE" <<EOF
{
  "language": "<BCP-47 from Q1>",
  "last_reported_at": "<ISO8601>",
  "last_commit_sha": "<short SHA or null>",
  "report_count": <N>,
  "notes": "<one-line summary>"
}
EOF
```

**Forbidden**: Write/Edit to `~/.claude/skills/rep2me/state.json` or any path containing `skills/`. If `<cwd>/.claude/.rep2me` is not writable → prompt the user; do NOT silently fall back to skill_dir.

### Field Definition

```json
{
  "language": "BCP-47 code (en, zh, ja, ko, fr, ...)",
  "last_reported_at": "ISO8601 timestamp",
  "last_commit_sha": "git short SHA or null",
  "report_count": 3,
  "notes": "optional, one-line description of the most recent window"
}
```

- `language` is set once in Q1 of the first run and reused for every subsequent report in this project. To change → edit the file or delete it to be re-prompted.
- `report_count` increments on each successful write.

### First Run (Step 1c)

When state.json is missing, prompt the user with two questions in order. **Do not guess either.**

1. **Output language** — `en` / `zh` / free-form BCP-47. Persist in `language` field.
2. **Window start** — this Monday / 1st of this month / a commit SHA / a YYYY-MM-DD date.

Write both answers to state.json via the Write bash block above so the next run skips both questions.

### User Notes

- Add `.claude/.rep2me/` to the project's `.gitignore` (recommended, not enforced — teams sharing a project may keep separate state files)
- Reset state: `rm .claude/.rep2me/state.json`. Next run will re-prompt language + window start.
- Move / re-install: `.claude/.rep2me/` lives with the project, independent of skill install location.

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
- "write one for boss, PM, and engineering lead"
- "report on what I've been doing"
- "this week's status report for three audiences"
- "what did I do, write a multi-audience update"