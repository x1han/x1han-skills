# rep2me

> Tri-audience work report skill for AI coding agents.

Generate three parallel reports of agent's recent activity in a single response:

- **Engineering Lead view** — code-level: files changed, technical decisions, PR links, blockers
- **Project Manager view** — product-level: features delivered, user impact, dependencies, timeline
- **Executive view** — macro-level: workflow chain health, completion status, risks, milestones

Always all three. Even when the user names just one audience, the skill produces all three and visually highlights the requested one.

## Quick start (Claude Code)

```bash
# From this directory
./install.sh --target claude
```

Restart Claude Code, then in any conversation:

```
/rep2me              # cover since last report
/rep2me 本周         # cover since Monday 00:00 (this week)
/rep2me today        # cover since today 00:00
```

The first run will prompt you to pick a starting window (since the state file is empty).

## Supported agents

| Agent | Skill root | Slash command | Status |
|---|---|---|---|
| Claude Code | `~/.claude/skills/rep2me/` | `/rep2me` | Verified |
| ZCode | `~/.agents/skills/rep2me/` | prompt-driven (description triggers) | **Unsupported in this version** |
| OpenCode | `~/.config/opencode/skills/rep2me/` | (per OpenCode docs) | **Unsupported in this version** |
| Cursor | `~/.cursor/skills/rep2me/` | (per Cursor docs) | **Unsupported in this version** |
| Codex | `~/.codex/skills/rep2me/` | (per Codex docs) | **Unsupported in this version** |

> **Note:** This version's state-resolution redesign uses Claude Code-specific conventions (`CLAUDE.md` markers, project memory via `~/.claude/projects/<hash>/memory/MEMORY.md`). Porting to other agents requires per-agent adapters and is out of scope. Only Claude Code is verified.

## Installation methods

### Method 1: Use `install.sh` (cross-platform bash)

Works on Linux, macOS, Git Bash on Windows, WSL.

```bash
# Make executable (first time only)
chmod +x install.sh

# Install for one agent
./install.sh --target claude

# Install for all agents whose skill directory already exists
./install.sh --all

# Force copy mode (skip symlink attempt; use when Developer Mode is off)
./install.sh --target claude --copy

# Force symlink mode (fail if symlink cannot be created)
./install.sh --target claude --symlink

# Custom source location (if running install.sh from elsewhere)
./install.sh --target claude --source /path/to/rep2me
```

Modes:
- **auto** (default): try symlink first, fall back to copy if symlink fails (e.g. Windows without Developer Mode / admin)
- **symlink**: only create symlinks; fail loudly if not possible. Single source of truth — edits to SKILL.md propagate instantly.
- **copy**: always copy. Two independent files; re-run `./install.sh --target <agent> --copy` after editing SKILL.md to sync.

### Method 2: Use `install.ps1` (Windows native PowerShell)

For users running cmd or Windows PowerShell directly:

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
powershell -ExecutionPolicy Bypass -File install.ps1 -Force
powershell -ExecutionPolicy Bypass -File install.ps1 -Source C:\path\to\rep2me
```

Same semantics as `install.sh`. The `.ps1` version is provided for Windows users who don't have Git Bash.

### Method 3: Manual install

Just copy `SKILL.md` into the target directory:

```bash
# Claude Code
mkdir -p ~/.claude/skills/rep2me
cp SKILL.md ~/.claude/skills/rep2me/SKILL.md

# ZCode (this is where the source already lives; no copy needed)
# The source path is ~/.agents/skills/rep2me/SKILL.md by convention

# OpenCode
mkdir -p ~/.config/opencode/skills/rep2me
cp SKILL.md ~/.config/opencode/skills/rep2me/SKILL.md
```

Or symlink (single source of truth, requires write permission to parent dir):

```bash
ln -s "$(pwd)" ~/.claude/skills/rep2me
```

## Usage

After installation, invoke the skill from any conversation:

```
/rep2me                   # default: cover since last report
/rep2me 本周              # this week
/rep2me today             # today only
/rep2me 6月1日以来        # since a specific date (natural language)
/rep2me 最近 3 个 commit   # by commit count
```

The `$ARGUMENTS` placeholder receives whatever you type after `/rep2me` and gets resolved in Step 1a of the workflow.

First-run behavior: when `state.json` is missing, the skill prompts you to pick a starting window. Choose one; subsequent runs use that as the "since last report" anchor.

## How it works

1. Read state file from the resolved `<project_root>` (per [Project State Resolution](#project-state-resolution)) — not from `<skill_dir>/state.json`.
2. Pull data:
   - **Git evidence**: `git log`, `git diff --stat`, merged PRs since marker
   - **Session context**: decisions, blockers, artifacts from the current conversation
3. Normalize into a unified fact table (`shipped`, `decisions`, `blockers`, `impact`, `asks`, etc.)
4. Fill three audience templates simultaneously, dropping/keeping fields per audience
5. Output: header line → horizontal summary table → three sections → footer
6. Update `state.json` with new marker

## Hard writing rules (must follow)

The skill enforces two non-negotiable rules across all three reports. See `SKILL.md` "Writing Rules" for full detail:

1. **No unexplained jargon**: every technical term gets a plain-language gloss the first time it appears in a given report (audience-specific tolerance: executive = zero jargon, PM = product terms OK with explanation, eng lead = tech terms OK but cross-team acronyms need gloss).
2. **No opaque references**: ticket IDs, code names (`A1`, `BUG-123`, `PR#789`) must include the actual referent in the same sentence. Cross-section reuse must repeat the gloss to support skim readers.

## Uninstall

```bash
./install.sh --uninstall --target claude
./install.sh --uninstall --all
```

Or manually:

```bash
rm -rf ~/.claude/skills/rep2me
```

## Project State Resolution

State lives at `<project_root>/.claude/.rep2me/state.json` and is independent of the skill install location. The path is recorded in `<project_root>/CLAUDE.md` and project memory (`MEMORY.md`) so it survives skill reinstalls and cross-machine clones.

**Resolution order** on each `/rep2me` invocation:

1. Read `<!-- rep2me-state: ... -->` marker from `<project_root>/CLAUDE.md`
2. If absent, read `- [rep2me state path](rep2me-state-path.md) — ...` line from project `MEMORY.md`
3. If absent, check `<project_root>/.claude/.rep2me/state.json` directly
4. If absent, scan for legacy `state.json` candidates (`<project_root>/.rep2me/state.json`, subdir-orphan under `$PWD`) and migrate the winner

`<project_root>` itself is computed via `git rev-parse --show-toplevel` (with explicit worktree detection so worktree runs target the main repo, not the worktree dir). For non-git projects, falls back to walking up from `$PWD` to find `CLAUDE.md`, or `$PWD` itself as last resort.

See [SKILL.md](SKILL.md) §2 Project Root Resolution and §3 State Resolution Chain for the full algorithm.

## File layout

```
rep2me/
├── SKILL.md                      # required: the skill definition (what the agent reads)
├── README.md                     # this file
├── install.sh                    # cross-platform installer (bash, recommended)
├── install.ps1                   # Windows-native installer (PowerShell)
├── state.json                    # created on first run; tracks "last reported" marker
└── references/                   # design references (read-only; for maintainers)
    ├── stakeholder-update.SKILL.md
    └── specstory-session-summary.SKILL.md
```

## Requirements

- **bash 3.2+** (any Linux/macOS shell, Git Bash on Windows, WSL)
- **Write access** to the target agent's skill directory parent

Optional:
- `realpath` (used if available; falls back to a portable alternative otherwise)
- For symlink mode: ability to create symlinks (Windows requires Developer Mode or admin)

## Known limitations

- **Restart required**: skills are loaded at agent startup. After running `install.sh`, restart your agent (Claude Code, ZCode, etc.) for the skill to appear.
- **Copy mode drift**: if `--copy` was used, edits to the source `SKILL.md` are NOT propagated. Re-run `./install.sh --target <agent> --copy` to sync.
- **First-run prompt**: agents that don't auto-create `state.json` will prompt for a starting window the first time you invoke `/rep2me`.
- **Cross-agent paths**: only Claude Code's path was verified against official docs. Other agents' paths in `install.sh` may need adjustment.

## License

Use freely. No warranty.