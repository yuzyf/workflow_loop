# 【穿刺】穿刺结论汇总

- 工作流编号：2026-12-25-0254-from_scratch

<a id="sp-001"></a>
## SP-001

- 真实场景：在 macOS 本机真实安装的五大宿主（Antigravity 1.6.1、Claude Code 2.1.295、Codex 0.166.0、OpenCode 1.19.0、DeepSeek Harness 0.2.2-rc.1）中部署项目级受管角色权限、原生 PreToolUse/Stop Hooks 物理墙，并探测与引导 drawio MCP 配置
- 要验证的不确定性：五大宿主当前已装版本各自是否原生支持项目级 PreToolUse/Stop Hooks（确切路径、顶层结构与阻断返回契约）、只读子代理精确字段、以及 drawio MCP 真实配置路径与结构
- 验证结果用于决定什么：直接决定 L2 adapters/hosts/ 五个宿主适配器的受管文件清单、Hooks 协议输出格式、各宿主是否支持原生 Hooks 或走通用账本兜底，以及 drawio MCP 的精准写入片段
- 验证方法与命令：python3 .workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/五大宿主权限与配置契约实测/probe_hosts.py
- 实际观察结果：1) 五宿主版本实测：agy 1.6.1、claude 2.1.295、codex 0.166.0、opencode 1.19.0、dsh 0.2.2-rc.1；2) Antigravity 原生支持 .agents/hooks.json（顶层按命名对象分组、protojson camelCase、PreToolUse 阻断返回 decision=deny、Stop 拦截返回 decision=continue 并读 continuationActive 防死循环），MCP 仅在全局 ~/.gemini/config/mcp_config.json 与插件级配置，无项目根 .mcp.json；3) Claude Code 原生支持 .claude/settings.json 顶层 hooks 对象与 .claude/agents/wf-*.md 及 .mcp.json；4) Codex features list 实测 hooks=stable true、multi_agent=stable true，支持 .codex/hooks.json（需 trusted 项目）与 .codex/config.toml 中 mcp_servers 配置块；5) OpenCode 1.19.0 在 /tmp 隔离 OPENCODE_CONFIG_DIR 下跑 opencode agent list --pure 返回 rc=0，发现 wf-reviewer(subagent) 且解析 permission 中星号 deny 与 read allow；实测真实 opencode.json 顶层结构为 mcp.drawio(type=local, command=list, enabled=bool)，非 mcp.servers；不加 --pure 在非 git 目录曾超时 20s；6) dsh 0.2.2-rc.1 支持 --permission-mode read-only 与 ~/.dsh/skills/，无免改主配置的独立项目级 Hooks 目录
- 结论：五宿主适配契约已全部通过本机实测确认：Antigravity/Claude Code/Codex 三家部署原生 PreToolUse+Stop Hooks（注意三家顶层 JSON 形态与返回契约各不相同）；OpenCode 靠声明式只读代理 permission 规则 + 必须带 --pure 探测且写入顶层 mcp.drawio；dsh 靠 AGENTS.md + 技能入口 + L4 事后目录指纹兜底
- 结果状态：已确认
- 是否阻塞后续：否
- 产品设计影响：无需修改
- 代码设计影响：需要修改
- 剩余风险：Windows 与 Linux 平台下各宿主用户目录路径与命令行封装需在对应平台复核
- 后续处理阶段：impl
- 后续需要检查什么：在代码计划和 L2 adapters/hosts/ 实现及单测中严格按本项实测的三套 Hooks 顶层结构、OpenCode 顶层 mcp 字段与 --pure 参数、Antigravity 全局 MCP 引导口径落地

<a id="sp-002"></a>
## SP-002

- 真实场景：在本机默认 Python 3.15.2 与 uv 0.11.3 环境下，面向 src/workflow_loop/ 五层单向依赖包布局安装并真跑全套 8 项自动代码门禁与 pytest JUnit XML 5 项通过硬判据
- 要验证的不确定性：ruff、mypy --strict、vulture、import-linter、pytest 在 Python 3.15.2 下能否原生安装运行；src/ 布局与 5 层单向依赖合约、单函数 ≤50 行 / 嵌套 ≤3 层 / 单文件 ≤400 行 / 跨文件 ≥12 行重复 / 坏复用多布尔开关检测，以及 JUnit XML 拒收跳过用例的实际拦截效果与耗时
- 验证结果用于决定什么：直接决定 pyproject.toml 的 Python 版本策略、构建后端、工具依赖清单，以及 L3 test_runner 和 技06 第 2.3 节 8 项自动门禁的真实执行命令
- 验证方法与命令：python3 .workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/Python_3_15_与_8_项代码门禁实测/probe_quality_gates.py
- 实际观察结果：1) Python 3.15.2 + uv 0.11.3 在 1.7s 内原生装齐 ruff 0.17.8、mypy 2.5.0、vulture 2.16、import-linter 2.18(grimp 3.21)、pytest 9.2.0，无需降级 Python；2) 首次未配 build-system 时 lint-imports 报找不到 workflow_loop 包、pytest 报 ImportError，补齐 hatchling 构建后端与 pythonpath=[src] 后绿灯样本全部 0 报错（ruff 676.9ms、mypy 3206.5ms、vulture 435.9ms、lint-imports 926.7ms、pytest 635.4ms，hygiene_ast 为空，JUnit 5 项规则通过）；3) 注入 7 类 AI 坏代码后全部精准拦停：ruff C901 报 17 超 10(23.2ms)、mypy 报 no-untyped-def(83.3ms)、vulture 报 unused_dead_helper(36.3ms，且证实需同时扫描 src 与 tests 以防入口函数误报)、lint-imports 报 Five-layer unidirectional architecture BROKEN(75.1ms)、hygiene_ast 同时抓出 FUNC_TOO_LONG(58行)/NESTING_TOO_DEEP(4层)/BAD_REUSE_BOOL_FLAGS(3开关)/DUPLICATE_12L、pytest 含 skip 时虽自身 rc=0 但 JUnit 5 项硬判据返回 passed=false(skipped=1)
- 结论：Python 3.15.2 与全套 8 项自动质量门禁及 JUnit XML 5 项硬判据 100% 兼容且毫秒级精准拦截全部预设坏代码；确认 pyproject.toml 必须声明 hatchling 构建后端与 src 布局，vulture 须联合扫描 src 与 tests
- 结果状态：已确认
- 是否阻塞后续：否
- 产品设计影响：无需修改
- 代码设计影响：需要修改
- 剩余风险：无
- 后续处理阶段：impl
- 后续需要检查什么：在 pyproject.toml、tests/arch/check_code_hygiene.py 与 L3 domains/test_runner/ 中按实测配置落地构建后端、vulture 双目录扫描与 JUnit XML 5 项判据

<a id="可复用资产"></a>
## 可复用资产

| 资产目录 | 用途 | 运行方法 | 依赖与非敏感输入 | 不保留内容 | 支撑验收条件 |
|---|---|---|---|---|---|
| .workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/五大宿主权限与配置契约实测/ | 随时重新核实本机五大宿主版本、Antigravity 内置 Hooks/MCP 契约、Codex 特性开关、OpenCode 隔离只读子代理规则解析及各宿主脱敏配置骨架 | python3 .workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/五大宿主权限与配置契约实测/probe_hosts.py | 仅依赖 Python 3.11+ 标准库及本机已安装的 agy/claude/codex/opencode/dsh；运行时仅在系统 /tmp 临时生成非敏感示例 wf-reviewer.md 与 opencode.json，结束自动销毁，不修改用户全局配置 | 不保留敏感数据、缓存、日志和纯结果输出 | 待验收计划关联 |
| .workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/Python_3_15_与_8_项代码门禁实测/ | 随时在系统 /tmp 隔离重建 5 层样本工程，重新验证当前 Python + uv 环境下 8 项自动门禁的绿灯耗时、7 类 AI 坏代码红灯拦截与 JUnit XML 5 项硬判据 | python3 .workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/Python_3_15_与_8_项代码门禁实测/probe_quality_gates.py | 依赖本机 Python 3.11+（实测 3.15.2）与 uv 0.11.3（联网从公开 PyPI 拉取 ruff/mypy/vulture/import-linter/pytest 到 /tmp 临时虚拟环境并自动销毁）；无敏感输入 | 不保留敏感数据、缓存、日志和纯结果输出 | 待验收计划关联 |

<a id="结论说明"></a>
## 结论说明

- SP-001 证实本机五大宿主版本与配置差异显著：Antigravity（.agents/hooks.json 命名对象 + protojson camelCase）、Claude Code（.claude/settings.json 顶层 hooks）与 Codex（.codex/hooks.json，hooks=stable true）三家可直接部署原生 PreToolUse/Stop Hooks 物理墙；OpenCode 1.19.0 的 MCP 位于顶层 mcp 键下而非 mcp.servers，CLI 探测必须带 --pure 防卡死，只读防线依托声明式 permission 规则与 L4 目录快照；dsh 0.2.2-rc.1 无独立项目级 Hooks 目录，依托 AGENTS.md、技能入口与 L4 事后目录快照兜底。
- SP-002 证实本机 Python 3.15.2 + uv 0.11.3 无需降级即可 1.7 秒装齐最新全套静态与测试门禁工具（ruff 0.17.8、mypy 2.5.0、vulture 2.16、import-linter 2.18、pytest 9.2.0），同时暴露并验证了两项关键工程细节：src/ 布局必须配置 hatchling 构建后端供 lint-imports 与 pytest 识别包，且 vulture 需联合扫描 src 与 tests 避免入口函数误报。