# Workflow Loop v2.0

[![GitHub 正式版本](https://img.shields.io/github/v/release/yuzyf/workflow_loop?label=GitHub%20%E6%AD%A3%E5%BC%8F%E7%89%88%E6%9C%AC)](https://github.com/yuzyf/workflow_loop/releases)
[![PyPI 包版本](https://img.shields.io/pypi/v/workflow-loop?label=PyPI%20%E5%8C%85%E7%89%88%E6%9C%AC)](https://pypi.org/project/workflow-loop/)
[![Python 版本](https://img.shields.io/badge/Python-%3E%3D3.11-3776AB)](https://www.python.org/downloads/)
[![MIT 许可证](https://img.shields.io/badge/%E8%AE%B8%E5%8F%AF%E8%AF%81-MIT-green)](LICENSE)

为 AI 驱动的软件开发提供**确定性状态机管理、单职责多智能体分工、双层设计与流程图硬校验、以及真跑测试取证**的本地命令行工具。

Workflow Loop v2.0 把流程控制权 100% 交给本地 Python 程序，把用户沟通和单层派活交给当前编辑器里的主 AI，把具体调研、挑刺、写码、审查、测试和同步拆给 6 类各干各的独立子 AI（Subagent）。所有详细派活单、原始报错、代码差异和机器证据都落在 `.workflow_loop/runs/<轮次>/` 硬盘目录，子 AI 干完只回 3 行摘要就散场，从机制上避免主聊天窗上下文撑爆、AI 自写自评、越权改文件和空跑测试混过关。

## 核心架构

```mermaid
flowchart LR
    U["你（用户）<br/>提需求 · 审图 · 4次关键拍板"] <-->|"大白话沟通与确认"| M["聊天窗主 AI（沟通员）<br/>只跑 7 组 CLI 与派单，不写业务码"]
    M -->|"原样运行 workflow 命令"| P["Python 确定性状态机<br/>管状态 · 写派活单 · 跑门禁与测试 · 验指纹"]
    P -->|"短 JSON 指引与文件路径"| M
    M -->|"递派活单路径 + 权限墙"| S["6 类单职责子 AI（独立新窗）<br/>调研实验 / 设计挑刺 / 写码 / 独立QA / 代码审查 / 文档同步"]
    S -->|"固定 3 行回执，干完即销毁"| M
    P <-->|"派活单 · 原始报错 · 账本 JSON"| D[("硬盘中转站<br/>.workflow_loop/runs/<轮次>/")]
    S <-->|"读派活单与报错 · 写代码或结构化结论"| D
```

这套分工解决四个实际问题：

1. **流程不靠 AI 记忆**：状态转移、前置核验、文件差异、测试通过判定全由 0 Token Python 程序执行，并每次推进自动刷新 ≤30 行的接班卡 `handoff.md`，新开空白聊天窗说“继续”即可无损接手。
2. **绝不自写自评**：设计写完由独立只读“设计挑刺员”找毛病，代码写完由独立只读“代码审查员”按 6 条反坏代码红线体检，测审和补测由只允许改 `tests/` 的“独立测试员”负责。
3. **防造假与防越权**：每次派单生成一次性 `ticket_id` 和派前目录快照 `before_tree_digest`，结合编辑器原生 `PreToolUse`/`Stop` Hooks 与事后产品代码指纹 `code_digest` 双重校验——只读角色改 1 个字节立刻拒收，验收完改一行产品源码旧结论立刻失效。
4. **失败不死循环**：写码、测试以及文档/AC/测审/同步校验失败时，原始报错自动落盘并在下次重派新子 AI 时自动写入新派活单正文；同一错误连错 3 次或连 2 轮无进展自动熔断停机交给人接手。

## 能力与边界

### 能做什么

- **10 种明确策略与两阶段路由**：覆盖查进度、局部退回、整轮作废、工具维护、从零做、改产品、修缺陷（支持同轮多 Bug 独立隔离）、实施后授权提前收工、无需开发轻任务、以及老项目只补设计基线。
- **先图后文与双层设计校验**：默认先画 `.drawio` 多页流程图并通过 5 项 XML 与零重叠检查（未装 `drawio` MCP 时自动走网格模板降级），再产出纯用户视角产品文档（带 `R` 锚点）与模块化技术文档（`spec/tech/`）；程序硬查产品层禁混源码、本地链接与锚点覆盖、背景/目标/场景/边界/异常核心必含章节，以及收尾 AST 级 `文件::符号` 真实性核验。
- **分小块写码与 8 项自动质量门禁**：大任务按 3～6 个文件拆分切片，每块换新写码员；写前要求提交复用清单、双方案接口比选与文件预算；随工单注入 5 份内置标准规范（通用反坏代码、Python 专项、提示词工程、直白写作、双层设计模板）；切片通过存内部无痕快照（绝不私自 `git commit`）。
- **无 Shell 参数数组真跑测试**：禁止 `shell=True` 与命令拼接，通过 JUnit XML（内置 `workflow_loop.test_report` 精确 `workflow_loop_nodeid` 插件）或自定义脚本解析报告；必须同时满足退出码 0、执行数 > 0、跳过数 = 0、执行目标 100% 匹配、绑定最新代码指纹 5 项硬判据才算通过。
- **跨三端操作系统策略调度**：内置 L2 操作系统策略调度器，按 `darwin` / `linux`（遵守 `XDG_DATA_HOME`） / `windows`（遵守 `APPDATA`、`workflow.exe`、`CREATE_NEW_PROCESS_GROUP` 与 `taskkill /T /F`）统一管理路径、启动策略和超时整棵进程树清理。
- **五大编码宿主原生适配**：按实测契约内置 Antigravity、Claude Code、OpenAI Codex、OpenCode 与 DeepSeek Harness 适配器，支持受管只读角色配置、原生 Hooks 物理墙部署与透明 `drawio` MCP 引导；用户原配置文件损坏时绝不覆写，输出手工补配片段。

### 明确不做什么

- 不启动常驻浏览器 Web 看板，不内置大模型 API 直连代理，不在子目录套娃拉起独立无头 CLI 后台进程。
- 不自动安装 Python 或 Node.js，不私自执行 `git commit`、`git push`、发布或删除等难撤销操作。
- 不允许 `light_task`（无需开发任务）修改产品规则、业务代码、测试代码或运行/构建/依赖配置；中途发现需要开发必须结束轻任务并升级回完整研发路线。

## 10 种工作策略与确认节奏

正式研发流程把旧版每个阶段反复三道门收拢为 **4 个强制停车确认点**（修缺陷 3 个），其余机械校验、派单与真跑段一路自动推进：

| 策略标识 | 中文场景 | 确认停车点 | 说明 |
|---|---|---|---|
| `status_query` | 查进度 | 0 次 | 纯只读核对安装与活跃轮次，绝不写盘 |
| `return_upstream` | 退回重做 | 1 次 | 先 `--dry-run` 展示 6 项影响清单，仅作废受影响范围，永久保留首次写码前基线 |
| `abort_run` | 整轮作废 | 1 次 | 先冻结 4 张恢复清单，逐文件幂等还原且支持断点续还与 `--exclude` 排除 |
| `maintain_tool` | 工具维护 | 0～1 次 | 环境体检、双源升级、旧单体架构拆分 `migrate-spec`、项目/全局独立卸载 |
| `from_scratch` | 从零做 | 4 次 | 停车①定设计 → 停车②定 AC 并硬锁拆块 → 停车③定测试方案 → 停车④看单页报告收工 |
| `product_change` | 改产品 | 4 次（老仓缺文档 +2） | 严格增量边界；老项目缺少设计基线时自动前置补基线 |
| `bugfix` | 修缺陷 | 3 次 | 多 Bug 独立留证复现与隔离验收；查明需改产品规则立即停机转 `product_change` |
| `close_manual` | 授权提前收工 | 1 次 | 仅限写码完成后经用户原话授权，两阶段清理临时副本，未跑项如实标 `skipped_by_user` |
| `light_task` | 无需开发轻任务 | 讨论 + 难撤销单问 + 收工 | 极简 4 步、零代码回退备份，失败保现场绝不自动回滚 |
| `init_design_only` | 老仓只补基线 | 2 次 | 并发只读摸底补齐双层设计基线与流程图，业务代码 1 字不改 |

## 质量保障机制

### 设计质量 5 道硬卡子

1. **内置模板与直白写作红线**：随包内置 `spec_templates.md` 与 `writing_plain.md`，规定产品/技术文档核心结构与 11 条对抗自检。
2. **流程图 5 项程序硬查**：`drawio_checker.py` 直接解析 `.drawio` XML，拦悬空边、孤立节点、节点重叠、重复 ID 与废弃术语。
3. **双层文档 4 项硬查**：产品层零源码泄露检查、链接与 `<a id="r-N">` 锚点覆盖检查、核心必含章节检查，以及收尾终态去计划词 + AST 级 `文件::符号` 真实性检查（附拼写建议）。
4. **独立只读设计挑刺**：程序查过后再派全新只读子 AI 找逻辑矛盾、漏异常与越层，核验 `ticket_id`、0 阻断且仓库 1 字未改。
5. **停车②硬锁基线**：独立 QA 起草 AC 并过 5 类违规检查后，停车②确认立即硬锁产品文档与 `acceptance.json`。

### 代码质量 6 道硬卡子

1. **切片隔离 + 写前设计闸门**：每块 3～6 文件，写前校验 `impl_plan.json` 必须含复用清单、核心双方案接口比选与文件预算。
2. **6 条反坏代码红线随工单注入**：三次法则与禁多布尔开关错复用、入口一次解析不乱判空、先搜后写统一词表、查改严格分离、写后减法清理、禁废话注释与测私有的假测试。
3. **8 项自动机械门禁全绿**：`ruff format`、`ruff check`（复杂度 ≤10）、AST 代码卫生（单文件 ≤400 行 / 单函数 ≤50 行 / 最大嵌套 ≤3 层 / 跨文件 ≥12 行重复告警）、`mypy --strict`、`vulture` 死代码扫描、`lint-imports` 五层单向依赖、`prompt_lint` 与行为单元测试。
4. **独立只读代码审查双验**：核对 `ticket_id` + 排除 `tests/`/`spec/` 的最新产品代码指纹 + 审查期间零改仓 + 0 阻断。
5. **三宿主原生 Hooks + 有界返修熔断**：写码期拦硬锁文件、补测期拦产品源码；A 类环境问题停 `waiting_env` 不扣次数，C 类规则冲突直转 `handover`，B 类缺陷与文档校验失败均执行同错 3 次（或连 2 轮无进展）熔断交人。
6. **独立补测 + 五项判据真跑与全量回归**：只改测试目录补测，参数数组真跑并做最终全量回归（纯文档改动自动记录 `skipped_no_code_change`），收尾自动生成单页无黑话 `report.md`。

## 环境要求

- **Python 3.11 或更高版本**（安装脚本只检查版本，不代替用户安装 Python）。
- **macOS 或 Linux**：Bash、`curl`、`tar`，以及 `sha256sum` 或 `shasum`。
- **原生 Windows**：Windows PowerShell 5.1 或 PowerShell 7。
- **网络访问**：安装与升级时可访问 GitHub 和 PyPI。
- **可选 `drawio` MCP**：本机具备 Node.js / `npx` 时可直连 `drawio` MCP 绘图；缺少时自动切换内置合法网格模板降级，不影响核心工作流安装与校验。

## 安装 v2.0.0

请先进入要管理的项目根目录，再执行对应系统的安装命令。安装器会先做只读体检并列出电脑侧、项目侧与可选 `drawio` MCP 补丁预览清单，经你一次确认后再原子写入并执行 4 项自检（任一步失败完整回滚）。

### macOS / Linux

```bash
curl -fsSL https://github.com/yuzyf/workflow_loop/releases/download/v2.0.0/install.sh | bash
```

### 原生 Windows（PowerShell 5.1 / 7）

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/yuzyf/workflow_loop/releases/download/v2.0.0/install.ps1 | iex"
```

## 已安装旧版（v0.4.x）如何升级并使用 v2.0

如果你的项目之前已经装过旧版 Workflow Loop（如 `0.4.1`），不需要先卸载，按下面 4 步原地升级即可：

### 第 1 步：先把旧版正在进行中的轮次收口

v2.0 移除了旧版的 9 阶段填空表引擎，**不会在运行中强行接管未结束的旧轮次**。
- 在项目根目录先看一眼旧版状态（`workflow status`）；
- 如果还有没结束的旧轮次，先在旧版里完成收工（`workflow done`）或作废（`workflow abort`）；如果忘记收口直接升级，v2.0 升级守卫会自动拦停并指出未结轮次位置，不会破坏原现场。

### 第 2 步：从项目根目录执行 v2.0.0 升级脚本（无需先卸载）

旧版 `0.4.x` 尚未内置 v2.0 宿主适配与 `workflow maintain` 子命令，跨大版本请直接运行下面 `v2.0.0` 的升级脚本（不要用旧版自带的 `workflow update`）。脚本会自动兼容旧版 CLI 完成只读前置检查，升级全局命令后再由新版刷新当前项目骨架：

```bash
# macOS / Linux（在已安装项目的根目录执行）
curl -fsSL https://github.com/yuzyf/workflow_loop/releases/download/v2.0.0/update.sh | bash
```

```powershell
# 原生 Windows PowerShell 5.1 / 7（在已安装项目的根目录执行）
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/yuzyf/workflow_loop/releases/download/v2.0.0/update.ps1 | iex"
```

升级前会先展示准确改动预览，经你确认一次后才执行：
- **会更新与清理的内容**：电脑全局 `workflow` 命令升级到 `2.0.0`、重写极薄 `AGENTS.md`、写入所选编码宿主的原生只读代理与 Hooks 配置（可选引导 `drawio` MCP）、升级 `.workflow_loop/project.json`（保留原 `test_entry` 与初始化状态）、生成受管清单 `managed_files.json`，并自动清理旧版遗留的 `.workflow_loop/Template_Repository/` 与 `Standardized_Repository/` 静态目录（v2.0 已全部随包内置）。
- **完整保留的内容**：你原有的业务代码、测试代码、历史 `spec/` 文档、历史流水日志与已登记穿刺资产全部原样保留，不会删除或覆盖。

### 第 3 步：体检并按需迁移旧版单体架构文档（可选）

```bash
# 1. 核对环境、版本（应为 2.0.0）与宿主接入状态
workflow maintain doctor

# 2. 如果项目之前只有旧版单份 spec/代码架构设计.md，可渐进拆分为 spec/tech/ 与流程图
workflow maintain migrate-spec --dry-run
workflow maintain migrate-spec --apply
```

`migrate-spec` 会先把原 `spec/代码架构设计.md` 保持只读保留，拆分并校验通过后再交给后续轮次使用。

### 第 4 步：直接在编辑器里用新版开工

升级完成后，在支持的编码宿主（Antigravity、Claude Code、Codex、OpenCode、DeepSeek Harness）中直接用大白话提新需求即可，例如：
- 想给老项目补设计基线不动代码：直接说“帮我摸底补齐当前项目的设计基线”；
- 想改功能或修缺陷：直接提需求，主 AI 会自动调 `workflow status` 和 `workflow route` 确认路线，并在 4 个关键停车点请你拍板，不需要再手工敲日常命令。
- **多个已安装项目的注意**：第 2 步把电脑全局命令升到 `2.0.0` 后，其他还在用 `0.4.x` 的项目根目录只需同样进入该目录跑一次第 2 步（或直接跑 `workflow maintain update --version 2.0.0`）把该项目骨架同步到 v2.0 即可。

## 维护、升级与独立卸载

日常维护全部收口到 `workflow maintain` 命令组：

```bash
# 只读环境体检（Python / uv / git / npx / pytest / test_entry）
workflow maintain doctor

# 检查更新并升级（从 v0.4.x 升级前若存在未完结旧轮次会自动阻断并指出位置，保护历史资产）
workflow maintain update --check
workflow maintain update --version 2.0.0

# 将老项目旧版单体 spec/代码架构设计.md 渐进拆分为 spec/tech/ 与流程图（先预览，原文档只读保留）
workflow maintain migrate-spec --dry-run
workflow maintain migrate-spec --apply

# 预览并按哈希受控修复 spec/ 锚点断链
workflow maintain repair-links

# 配置当前操作系统的统一全量测试入口（使用 -- 隔开尾参防止选项冲突）
workflow maintain set-test-entry -- .venv/bin/python -m pytest -q

# 项目卸载与电脑全局卸载相互独立（先预览再确认，保留业务代码与设计文档）
workflow maintain uninstall
workflow maintain uninstall --confirm
workflow maintain uninstall --global --confirm
```

旧版本尚未包含 `workflow maintain` 时，可直接从项目根执行发布脚本升级或卸载：

```bash
# macOS / Linux
curl -fsSL https://github.com/yuzyf/workflow_loop/releases/latest/download/update.sh | bash
curl -fsSL https://github.com/yuzyf/workflow_loop/releases/latest/download/uninstall.sh | bash
```

```powershell
# Windows PowerShell 5.1 / 7
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/yuzyf/workflow_loop/releases/latest/download/update.ps1 | iex"
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/yuzyf/workflow_loop/releases/latest/download/uninstall.ps1 | iex"
```

## 最小使用示例与 7 组统一命令

安装完成后，在支持读取 `AGENTS.md` 或宿主受管代理的编辑器（Antigravity、Claude Code、Codex、OpenCode、DeepSeek Harness）中直接用大白话提需求即可，日常 `workflow` 命令全部由主 AI 执行：

```text
你：给导出模块增加 CSV 导出，不能破坏原有 JSON 导出行为。
```

主 AI 会依次只读查状态、和你确认策略与关键边界、在 4 个停车点把流程图/设计/验收标准/测试方案/单页交付报告交给你拍板，并在每次运行命令前用直白中文说明目的、动作、边界和是否需要你操作。

下表供查阅或排查使用（所有命令均支持 `--json` 机器格式与全中文逐行直白输出）：

| 命令组 | 精确命令行 | 作用 |
|---|---|---|
| **01. 只读查态** | `workflow status [--json]` | 只读检查安装状态与活跃轮次，展示 ≤30 行接班摘要 |
| **02. 两阶段路由** | `workflow route ["<原话>" \| --strategy <id> ...] [--json]` | 识别快捷指令或复核结构化策略参数，返回确定性路线单 |
| **03. 事务建账** | `workflow start --intent <id> [--confirm-clean \| --keep-spec] [--json]` | 防双开、清理崩溃残留、留开工基线、继承可复用穿刺并建账 |
| **04. 总管推进** | `workflow next [--resume \| --spike-id <id> \| --rerun-spike <id> \| --record-accept ... \| --approve-action ... \| --escalate-dev \| --record-failure ...] [--json]` | 执行静态检查、派发 6 类单层子 AI、真跑测试、分类返修、生成单页报告 |
| **05. 关卡确认** | `workflow confirm --gate <stop_id> [--slice-file <path> ...] [--note "<原话>"] [--json]` | 幂等确认当前停车点（`design`/`ac`/`test_plan`/`final`/`init_entries`/`init_baseline`/`light_discuss`/`light_done`） |
| **06. 退回/作废/提前收工** | `workflow return --to <node> --scope <ids> --reason "<原因>" [--dry-run]`<br>`workflow abort [--dry-run \| --confirm] [--exclude <path>]`<br>`workflow close-manual --reason "<用户原话>" [--code-design-note "<说明>"]` | 局部失效退回、双基线断点续还作废、实施后两阶段授权提前收工 |
| **07. 工具维护** | `workflow maintain <doctor \| install \| update \| migrate-spec \| repair-links \| set-test-entry \| uninstall>` | 体检、三端宿主接入安装、升级门槛、旧文档拆分、链接修复、测试入口配置与独立卸载 |

## 源码开发与 8 项自动门禁

本项目采用标准 `src/` 布局与 `uv` 管理开发依赖，对外暴露唯一顶层包 `src/workflow_loop/`（5 层严格单向依赖：`L5 interfaces → L4 engine → L3 domains → L2 adapters → L1 core`）：

```bash
git clone https://github.com/yuzyf/workflow_loop.git
cd workflow_loop
uv sync

# 完整运行全部 8 项自动质量门禁与测试套件
uv run ruff format --check .
uv run ruff check .
uv run python tests/arch/check_code_hygiene.py
uv run mypy --strict src/
uv run lint-imports
uv run vulture src tests
uv run python tests/prompt_evals/prompt_lint.py
./scripts/test_all.sh
```

## 发布正式版本

项目维护者确认当前仓库可以直接发布后，在仓库根目录执行（将版本号替换为目标正式版本）：

```bash
uv run python scripts/release.py 2.0.0
```

脚本内置发布版本校验与禁覆盖已有标签守卫：依次更新版本身份并运行 `uv lock`、暂存提交、推送 `main`、创建并推送 `v<版本号>` 标签以触发 GitHub Actions 完成构建与发布。任一步失败立即止损并如实打印已完成与未执行清单，绝不强推或自动回滚已发生的提交与推送。

## 仓库结构

```text
workflow_loop/
├── pyproject.toml                         # Python >=3.11、ruff/mypy/vulture/import-linter/pytest 统一配置
├── src/workflow_loop/                     # 唯一顶层包（71 个 .py 模块，5 层严格单向依赖）
│   ├── test_report.py                     # 零跨层依赖 pytest JUnit XML nodeid 钩子插件
│   ├── core/                              # [L1] 模型、诊断、外部端口 Protocol、路径防线、原子 IO/锁、11 份 Schema、提示词渲染
│   ├── adapters/                          # [L2] 三端 OS 策略调度器、无 Shell 进程控制、原位双基线 VCS、五大宿主适配器
│   ├── domains/                           # [L3] Spec/Drawio/AST 符号校验、穿刺管理、账本门禁、真跑测试引擎、单页报告
│   ├── engine/                            # [L4] 10 策略路由、状态机与阶段流转、派单、有界返修熔断、局部失效、作废、轻任务
│   ├── interfaces/                        # [L5] 7 组 CLI 命令、三宿主 Hooks 响应、安装/升级/卸载/体检/发布守卫
│   └── prompts/                           # 内置 23 份资产：4 份公共护栏、5 份标准规范、2 份宿主入口、11 份角色模板与清册
├── tests/
│   ├── arch/                              # 5 层单向依赖断言与 AST 代码卫生守卫
│   ├── prompt_evals/                      # 0 Token 提示词静态门禁 prompt_lint.py
│   ├── qa/                                # 5 个验收主题共 27 项正式验收测试
│   └── unit/                              # 单元、跨端 OS 调度器与纯 CLI 全链路端到端测试
├── spec/                                  # 双层产品/技术设计与 9 页总流程图
├── scripts/                               # test_all.sh 统一全量测试入口与 release.py 发布脚本
├── install.sh / install.ps1               # macOS/Linux 与原生 Windows 正式安装脚本
├── update.sh / update.ps1                 # 旧版本升级脚本
├── uninstall.sh / uninstall.ps1           # 旧版本卸载脚本
└── docs/adr/                              # 历史架构决策记录
```

## 详细文档

- **产品层（纯用户视角）**
  - [产品总说明](spec/产品总说明.md)：产品定位、能力边界、通用规则与 8 大功能总表
  - [安装更新与宿主接入](spec/功能_安装更新与宿主接入.md)
  - [开始与管理工作轮次](spec/功能_开始与管理工作轮次.md)
  - [设计共创与流程图对齐](spec/功能_设计共创与流程图对齐.md)
  - [定义验收标准](spec/功能_定义验收标准.md)
  - [多智能体实施与代码审查](spec/功能_多智能体实施与代码审查.md)
  - [独立审视与执行测试](spec/功能_独立审视与执行测试.md)
  - [最终验收与设计同步](spec/功能_最终验收与设计同步.md)
  - [处理无需开发任务](spec/功能_处理无需开发任务.md)
- **流程可视化与技术架构层**
  - [Workflow Loop v2.0 多页总流程图（9 页）](spec/flows/workflow-loop-v2-master.drawio)
  - [代码架构设计（总映射入口）](spec/代码架构设计.md)
  - [技术总架构](spec/tech/总架构.md) 与专题细则：[技01 宿主适配与安装升级](spec/tech/技01_宿主适配与安装升级架构.md)、[技02 多智能体编排与有界返修](spec/tech/技02_多智能体编排状态机与有界返修.md)、[技03 提示词分层与质量门禁](spec/tech/技03_提示词分层工程与质量门禁.md)、[技04 双层 Spec 与 Drawio 校验](spec/tech/技04_双层Spec与Drawio流程图校验.md)、[技05 精简运行账本与真跑测试](spec/tech/技05_精简运行账本与真跑测试引擎.md)、[技06 代码架构与实施规范](spec/tech/技06_代码架构与实施规范.md)
- **实测穿刺、决策与追踪**
  - [穿刺清单](spec/穿刺清单.md)：[SP-001 五大宿主契约实测](spec/穿刺_五大宿主权限与配置契约实测.md)、[SP-002 Python 3.15 与 8 项门禁实测](spec/穿刺_Python_3_15_与_8_项代码门禁实测.md)
  - [原生 Windows PowerShell 决策](docs/adr/0001-support-native-windows-powershell.md)、[首版版本策略决策](docs/adr/0002-fix-product-version-at-0-1-0.md)
  - [需求交付追踪表](需求交付追踪表.md)

## 许可证

本项目使用 [MIT 许可证](LICENSE)。
