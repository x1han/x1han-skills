---
name: rep2me
description: Generate a tri-audience work report covering recent agent activity (current session history plus git/PR changes since the last report). Use when the user asks for a status report, weekly recap, "what did I do", "汇报最近的工作", "汇报本周", "给老板/PM/开发主管各写一份", progress report, multi-audience update, or wants the same work summarized for multiple audiences at once (engineering lead / project manager / executive). Produces three parallel reports in a single response, never picks just one.
---

# rep2me — 三受众工作汇报

把 agent 最近做的工作（会话上下文 + git 提交/PR 变更）一次性翻译成 3 份不同视角的报告：

- **开发主管版（Engineering Lead）**：偏代码层 — 文件/模块、技术决策、PR 链接、blockers
- **PM 版（Project Manager）**：偏应用层 — 功能/特性、用户影响、依赖、timeline
- **老板版（Executive）**：偏宏观 — 链路各环节完成度、关键风险、里程碑、ask

永远同时输出 3 份。如果用户只点了其中 1 个受众，仍要输出完整 3 份并把对应视角在版式上突出。

## When to Use This Skill

触发场景：
- 用户说"汇报 / 报告 / 总结 / report / status / update / recap"
- 用户问"我最近做了什么 / 这周干了啥 / 上周进度"
- 用户说"给开发主管 / PM / 老板 / 投资人 写份报告"
- 用户提到"三受众 / 多视角 / 同时给几个人看 / 一份多用"

不要触发：纯文档写作（不带"最近的工作"语义）、纯代码 review、单点 bug 复盘。

## Workflow

### Step 1：解析时间窗口

#### 1a. 读取 `$ARGUMENTS`

Claude Code 中调用 `/rep2me 本周` 时，`本周` 会作为 `$ARGUMENTS` 传入 body；ZCode 中由用户在 prompt 里直接写明。把 `$ARGUMENTS` 解析成下面 5 类之一：

| `$ARGUMENTS` 形态 | 窗口起点 | 备注 |
|---|---|---|
| 空字符串 / "默认" | `state.json.last_reported_at` | 首次运行无状态时跳到 1c |
| "本周" / "this week" | 本周一 00:00 (本地时区) | |
| "今天" / "today" | 今天 00:00 | |
| "最近 N 个 commit" / "last N commits" | `git log -N` 取最早 commit 时间 | |
| "YYYY-MM-DD 以来" / "since YYYY-MM-DD" | 该日 00:00 | |
| 自由文本（含日期/commit SHA/自然语言） | 由模型自行判断 + 让用户确认 | |

解析失败 / 模糊 → 列出已识别的 5 类让用户选一个，不要瞎猜。

#### 1b. 读取状态文件

读状态文件（路径解析规则见 [State File Location](#state-file-location)），取：
- `last_reported_at`（上次汇报的 ISO 时间戳）
- `last_commit_sha`（上次汇报覆盖到的 commit SHA）

如果文件不存在 / 字段缺失 / 损坏 → 视为首次运行，进入 1c。

#### 1c. 首次运行（无状态文件时）

提示用户从下列选项中选起点（**不要默认猜**）：
- 本周一 00:00
- 本月 1 号 00:00
- 指定 commit SHA（执行 `git log --oneline -1 <sha>` 验证存在）
- 指定日期（YYYY-MM-DD）

选定后立即把状态写进状态文件（路径解析规则见 [State File Location](#state-file-location)），避免下次再问。

### Step 2：抓取数据

**A. Git 物理证据**（在 git 仓库内时执行）：
- `git log --since="<last_reported_at>" --pretty=format:"%h|%ai|%s|%an"` — commit 列表
- `git log --merges --since="<last_reported_at>" --pretty=format:"%h|%s"` — 已合 PR
- `git diff --stat <last_commit_sha>..HEAD` — 改动文件分布
- `git diff --name-only <last_commit_sha>..HEAD` — 改动文件清单
- 若当前目录不在 git 仓库中 → 跳过整个 A 部分并在 Step 5 的总结表里标注 "no-git"

**B. 会话上下文**（永远可用）：
从当前会话历史里提炼：
- 用户提出的需求（user prompt 里的具体请求）
- 关键决策点（assistant 在多方案中做的选择、拒绝的方案）
- 遇到的 blocker（失败的命令、用户否决、缺失依赖、未解决的报错）
- 具体产出物（创建/修改的文件、跑过的命令、修过的 bug、生成的 skill）
- 引用过的外部资源（URL、文档、commit）

### Step 3：提炼事实表

把 Step 2 的原始数据归一化成统一事实条目，每条带一个字段集：

| 字段 | 含义 | 谁用 |
|---|---|---|
| `goal` | 这一段工作的目标 | 三方都看 |
| `shipped` | 已完成产出（含 commit SHA / 文件路径） | 主管 + PM |
| `in_progress` | 正在进行未完成 | 主管 + PM |
| `decisions` | 做了哪些技术决策 + 备选 + 理由 | 主管 + 老板 |
| `files` | 改动文件清单 | 主管 |
| `impact` | 对应用层/用户的影响 | PM + 老板 |
| `blockers` | 卡点 + 谁来解 | 三方都看 |
| `dependencies` | 需要别的团队/人做的 | PM + 老板 |
| `coming_next` | 下一阶段计划 | 三方都看 |
| `risks` | 风险 + 缓解 | 老板 + 主管 |
| `asks` | 需要上层拍板的事 | 老板 |

不要的事实：过程性聊天、失败重试的细节、与本段时间窗口无关的旧事。

### Step 4：按 3 套模板填充

用 Step 3 的事实表同时填 3 份。每份的取舍：

- **开发主管**：保留 `shipped` / `decisions` / `files` / `blockers` / `in_progress`，技术细节可贴代码片段
- **PM**：保留 `shipped`（转译为用户视角）/ `impact` / `dependencies` / `coming_next` + 时间窗，砍技术黑话
- **老板**：保留 `goal` / `blockers` / `asks` / `risks` / 链路完成度，砍一切 commit/file/技术名词

### Step 5：输出

输出顺序固定：

1. **顶部 1 行**：本次窗口（"本期：2026-07-07 → 2026-07-10"）
2. **横向 summary table**：3 行 × 5 列，把 3 份的核心信息压到一张表里便于对比
3. **3 段分别展开**：
   - 老板版 ≤ 250 字
   - PM 版 ≤ 400 字
   - 主管版 ≤ 600 字（可贴代码片段）
4. **底部 1 行**：下次提醒"下次调用 rep2me 时将自动覆盖：2026-07-10 → 现在"

如果用户提示里点了某个具体受众 → 在那段标题前加 `>>>` 视觉标记突出，但仍输出完整 3 份。

### Step 6：更新状态

汇报完成后，把这次窗口的截止写回状态文件（路径解析规则见 [State File Location](#state-file-location)）：

```json
{
  "last_reported_at": "2026-07-10T20:52:00+08:00",
  "last_commit_sha": "abc1234",
  "report_count": 3
}
```

如果窗口里 git 部分被跳过 → `last_commit_sha` 写 `null`。
如果用户显式说"这次别更新状态" → 不写。

## Writing Rules (硬约束)

无论填哪一份模板，下列两条是硬约束，违反必须重写。

### Rule 1: 减少黑话 / 行话，说了就要解释

技术术语第一次出现时必须**当场给一句白话解释**，不能假定读者懂。

正确示例：
- "改了一个 P0 阻塞（最高优先级，会卡住后续所有工作）"
- "用 deadlock detection（死锁检测，识别互相等待的循环）排查"

错误示例：
- "改了一个 P0"（老板版里 P0 没解释）
- "用 deadlock detection 排查"（PM 版里死锁检测没解释）

不同受众的黑话容忍度不同：
- 老板版：0 黑话，全用业务语言
- PM 版：可以有产品/项目术语（如 OKR、SLA），技术黑话必须解释
- 主管版：技术术语可以保留，但跨团队/新造缩写第一次仍要解释

### Rule 2: 禁止完全指代 (代号 / 缩写单独出现)

任何 `A1`、`B2`、`BUG-123`、`TICKET-456`、`PR#789` 之类的代号、缩写、ticket 号**单独出现时，必须把代号代表的具体内容也写出来**。

正确示例：
- "修了 BUG-123（用户登录态在多 tab 下丢失）"
- "完成 A1 调查（订单金额计算错误的 5 个场景）"
- "推动 PR#789（迁移配置中心到 Nacos）合并"

错误示例：
- "修了 BUG-123"（不知道是什么 bug）
- "完成 A1 调查"（前面提过 A1–A10 但读者要翻上下文）
- "推动 PR#789 合并"（不知道这个 PR 是干嘛的）

注意：
- 代号解释放在**第一次出现的句子里**，不要单开"代号表"附录（用户懒得看附录）
- 如果某个代号贯穿全文（如同一个 ticket），**每段首次提到时仍要重复解释一次**，确保读者跳读也能看懂
- 用户提示里若已经给了"代号 → 含义"映射 → **直接复用**，不要再让读者去翻用户原话

## Templates

### 老板版（Executive）— ≤ 250 字

```
## Executive 视角

**Status**: 🟢 / 🟡 / 🔴
**TL;DR**: <1 句最重要的进展>

**整体链路状态**:
- 需求 → 设计 → 实现 → 验证 → 部署: <各环节 1 词>
- 阻塞后续工作的硬问题: <无 / 有 + 一句话>

**关键 ask**:
- <决策>: <背景> — <建议> — by <日期>

**里程碑**:
- ✅ <日期> — <事项>
- 🎯 <日期> — <事项>

**风险**: <风险>: <缓解方案>
```

### PM 版（Project Manager）— ≤ 400 字

```
## Project Manager 视角

**本期目标**: <这一段要交付的应用能力，1 句>

**已交付（用户能做什么）**:
- <特性>: <用户视角描述> — <何时可用>
- ...

**对用户/业务的影响**:
- <指标 / 受众 / 时机>

**依赖与协作（需要谁做什么）**:
- <团队/人>: <X> by <日期>
- ...

**Coming Next（对外可承诺）**:
- <特性> — <大致时间窗>
- ...

**已知问题**:
- <issue> — <workaround 或 ETA>
```

### 开发主管版（Engineering Lead）— ≤ 600 字

```
## Engineering Lead 视角

**Goal**: <技术目标 1 句>

**Shipped**:
- <commit sha> <改动文件> — <做了什么 / 为什么> — <链接到 PR/commit>
- ...

**In Progress**:
- <事项> — <owner> — <预计完成> — <风险>

**技术决策**:
- <决策>: <理由> / 弃用方案: <被拒的原因>
- ...

**Blockers / 风险**:
- <blocker>: <影响范围> — <需要谁来解>
- ...

**改动文件清单**:
- `<path>` (+x, -y)
- ...

**下一阶段技术重点**:
- ...
```

## State File Location

**硬性规则**：状态文件**只能**写在 `<cwd>/.rep2me/state.json`。禁止写到 `<skill_dir>/state.json` 或任何 skill 安装目录下 — 那是跨项目共享路径，会污染源仓且让窗口起点跨项目错位。

`<cwd>` = 当前工作目录。执行时用 `pwd` 解析。

### 读取（Step 1b）

```bash
STATE_DIR="$PWD/.rep2me"
STATE_FILE="$STATE_DIR/state.json"
mkdir -p "$STATE_DIR"
```

如果 `$STATE_FILE` 不存在 → 视为首次运行（进入 Step 1c），**不要**去 `<skill_dir>` 找 fallback。

### 写入（Step 6）

汇报完成后：

```bash
STATE_DIR="$PWD/.rep2me"
STATE_FILE="$STATE_DIR/state.json"
mkdir -p "$STATE_DIR"
cat > "$STATE_FILE" <<EOF
{
  "last_reported_at": "<ISO8601>",
  "last_commit_sha": "<short SHA or null>",
  "report_count": <N>,
  "notes": "<one-line summary>"
}
EOF
```

**禁止**用 Write/Edit 工具写到 `~/.claude/skills/rep2me/state.json` 或任何含 `skills/` 的路径。如果 `<cwd>/.rep2me` 不可写 → 提示用户而不是回退到 skill_dir。

### 字段定义

```json
{
  "last_reported_at": "ISO8601 timestamp",
  "last_commit_sha": "git short SHA or null",
  "report_count": 3,
  "notes": "可选,最近一次窗口的简短描述"
}
```

### 首次运行（Step 1c）

state.json 不存在时提示用户从下列选项选起点（**不要默认猜**）：
- 本周一 00:00
- 本月 1 号 00:00
- 指定 commit SHA（执行 `git log --oneline -1 <sha>` 验证存在）
- 指定日期（YYYY-MM-DD）

选定后立即按"写入"段落的 bash 命令落盘，避免下次再问。

### 用户须知

- 把 `.rep2me/` 加进项目 `.gitignore`（推荐但非强制 — 团队共享时各自留自己的报告状态也行）
- 想重置状态：`rm .rep2me/state.json`，下次跑会重新问起点
- 搬家 / 换机：`.rep2me/` 跟项目走，不用管 skill 装在哪

## Tips

1. **3 份永不缺席**：用户说"给老板写一份" → 仍输出完整 3 份，老板那份加 `>>>` 标记。
2. **先表后段**：summary table 让用户 5 秒看懂 3 个视角的差异。
3. **状态可重置**：手动删 `state.json` 即可重新选起点。
4. **无 git 也能跑**：跳过 git 部分纯靠会话上下文，状态文件 `last_commit_sha` 写 `null`。
5. **跨窗口**：如果 git 部分跑出来 commit 列表为空但会话历史里有大量改动 → 提醒用户"git 状态显示无新 commit，但本次会话产生了 X 处变更，请检查是否忘记 commit"。
6. **避免空话**：3 份都必须基于 Step 3 事实表，禁止"做了大量工作 / 进展顺利"这种无信息描述。
7. **写作硬约束**：所有 3 份必须遵守 `Writing Rules` 章节里的 Rule 1（黑话行话当场解释）和 Rule 2（代号/缩写必须带具体含义），违反即重写。
8. **跨平台安装**（让 `/rep2me` 在 Claude Code 里也能直接触发）：Claude Code 扫描 `~/.claude/skills/<name>/SKILL.md`。仓库自带跨平台 `install.sh`（bash，覆盖 Linux / macOS / Git Bash on Windows / WSL）和 Windows native `install.ps1`：
   ```bash
   ./install.sh --target claude          # bash（推荐）
   ./install.sh --target claude --copy   # 强制 copy 模式
   ./install.sh --uninstall --target claude
   ```
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1 -Force   # Windows native
   ```
   脚本逻辑：默认优先创建目录 symlink（单源真相，编辑即时生效），失败回退到复制。Git Bash on Windows 通常能直接 symlink；cmd/PowerShell 通常需要 Developer Mode 或管理员权限。详见 `README.md`。
9. **安装后调用**：在 Claude Code 里直接 `/rep2me` 或 `/rep2me 本周`；`$ARGUMENTS` 会在 Step 1a 被自动解析成时间窗口。如果用户在 ZCode 里，prompt 中直接说 "rep2me 本周" 也能触发（description 驱动）。

## Example Trigger Prompts

- "rep2me"
- "rep2me 本周"
- "rep2me 6 月 1 日以来"
- "给老板、PM、开发主管各写一份"
- "汇报下我最近做的事"
- "这周给三个受众的 status report"
- "我干了啥，写个 multi-audience update"