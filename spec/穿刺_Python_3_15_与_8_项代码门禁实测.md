# 【穿刺】Python 3.15 与 8 项代码门禁实测

- 工作流编号：2026-12-25-0254-from_scratch
- 穿刺项编号：SP-002

## 1. 真实场景与不确定性

Workflow Loop v2.0 自身重写及面向 Python 接入项目强制执行 8 项自动代码质量门禁（`ruff` 格式与圈复杂度 `C90 ≤ 10`、单函数 ≤ 50 行 / 最大嵌套 ≤ 3 层 / 单文件 ≤ 400 行 / 跨文件 ≥ 12 行重复代码与多布尔开关坏复用扫描、`mypy --strict`、`vulture`、`import-linter` 5 层单向依赖、`prompt_lint`、`pytest`）以及 L3 `domains/test_runner/` 的 JUnit XML 5 项通过硬判据（退出码 0、执行数大于 0、0 跳过、目标精确匹配、最新代码指纹）。而本机默认 Python 是极新的 `Python 3.15.2`。

当前具体不知道：
1. `ruff`、`mypy --strict`、`vulture`、`import-linter`、`pytest` 在 `Python 3.15.2` + `uv 0.11.3` 下能否全部原生安装并正常运行，还是必须锁定到 Python 3.12/3.13；
2. `src/workflow_loop/` 布局下 `import-linter` 5 层单向依赖合约、轻量 AST 规模与跨文件重复代码扫描、以及 `pytest --junitxml` 拒收 `@pytest.mark.skip` 的实际配置要求、拦截准确率与运行耗时。

## 2. 验证结果用于决定什么

- 直接决定本仓 `pyproject.toml` 的 `requires-python`、构建后端、工具依赖版本策略与命令参数；
- 直接决定 `tests/arch/check_code_hygiene.py`、`import-linter` 合约与 L3 `domains/test_runner/` JUnit XML 解析器的真实实现方式；
- 影响实现的结论进入后续代码计划，最终真实结构在 `update_code_design` 同步。

## 3. 已知事实与验证范围

### 3.1 已知事实

- [技06_代码架构与实施规范.md](./tech/技06_代码架构与实施规范.md) 第 2.3 节与 [技05_精简运行账本与真跑测试引擎.md](./tech/技05_精简运行账本与真跑测试引擎.md) 第 3.1 节定义了 8 项自动门禁与 JUnit XML 5 项硬判据。
- 本机已安装 `Python 3.15.2` 与 `uv 0.11.3`，全局尚未预装上述静态分析与测试工具。

### 3.2 本次验证范围

- 在系统 `/tmp` 隔离目录构建包含 `core/adapters/domains/engine/interfaces` 5 层真实 `src/workflow_loop/` 样本包，分别运行“绿灯合规样本”与“注入 7 类典型 AI 坏代码的红灯样本”，实测安装与全套拦截；
- 不在本次验证范围：完整项目数万行代码下的压测以及 Windows 端工具安装；
- 取得 Python 3.15.2 全套工具安装成功证据、绿灯耗时、以及 7 类坏代码 + 跳过测试全部精准拦停证据后停止。

## 4. 验证方法

- 使用的方法：编写可复用探测脚本 `probe_quality_gates.py`，在系统 `/tmp` 自动创建样本工程并运行 `uv sync` 与全套检查，运行结束后自动清理临时目录。
- 临时内容位置：`.workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/Python_3_15_与_8_项代码门禁实测/`
- 执行步骤：`python3 .workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/Python_3_15_与_8_项代码门禁实测/probe_quality_gates.py`
- 外部影响：仅在系统 `/tmp` 内经 `uv` 从公开 PyPI 拉取开源 Python 检查工具并自动销毁临时环境，零扣费、不改项目正式文件。

## 5. 实际执行记录

- 执行时间：2026-12-25
- 运行环境：macOS arm64、Python 3.15.2、uv 0.11.3、实装工具版本：`ruff 0.17.8`、`mypy 2.5.0 (compiled: yes)`、`vulture 2.16`、`import-linter 2.18`（`grimp 3.21`）、`pytest 9.2.0`
- 实际命令：`python3 .workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/Python_3_15_与_8_项代码门禁实测/probe_quality_gates.py`
- 真实输入或样本：脚本在 `/tmp` 自动生成的 5 层 `src/workflow_loop/` 最小包（11 个干净文件；红灯阶段注入含 L1 逆导 L2、`C90=17`、58 行函数、4 层嵌套、3 个布尔开关、漏返回类型、死函数、`dup_a.py`/`dup_b.py` 13 行跨文件重复代码及 `@pytest.mark.skip` 用例的 3 个违规文件）
- 执行失败：首次样本 `pyproject.toml` 省略了 `[build-system]`，导致 `uv sync` 未将 `src/workflow_loop` 可编辑安装进虚拟环境，`lint-imports` 报 `Could not find package 'workflow_loop' in your Python path`、`pytest` 报 `ImportError`；补全 `[build-system]`（`hatchling`）与 `[tool.pytest.ini_options] pythonpath = ["src"]` 后全套门禁全部正常运行。

## 6. 实际观察结果

1. **Python 3.15.2 原生兼容性**：`uv sync --python 3.15` 耗时 `1696.3ms`，返回 `rc=0`，5 个核心工具全部直接安装并兼容运行，无需降级 Python 版本。
2. **绿灯合规样本实测（全项 0 报错）**：
   - 绿灯 `ruff check src tests`：`rc=0`（`676.9ms`，`All checks passed!`）
   - 绿灯 `mypy --strict src`：`rc=0`（`3206.5ms`，`Success: no issues found in 11 source files`）
   - 绿灯 `vulture src tests`：`rc=0`（`435.9ms`）
   - 绿灯 `lint-imports`：`rc=0`（`926.7ms`，`Five-layer unidirectional architecture KEPT`，`Contracts: 1 kept, 0 broken.`）
   - 绿灯 `pytest -q --junitxml=...`：`rc=0`（`635.4ms`，`1 passed in 0.01s`），JUnit 5 项硬判据 `passed: true`
   - 绿灯轻量 AST 卫生守卫：`issues: []`
3. **红灯 7 类 AI 坏代码拦截实测（全部精准命中）**：
   - 红灯 `ruff check src`：`rc=1`（`23.2ms`），精准报 `C901 bad_bloated is too complex (17 超过 10)` 与 `SIM102`；
   - 红灯 `mypy --strict src`：`rc=1`（`83.3ms`），精准报 `Function is missing a return type annotation [no-untyped-def]`；
   - 红灯 `vulture src`：`rc=3`（`36.3ms`），精准报 `unused function 'unused_dead_helper'`（同时观察到若只扫 `src` 不带 `tests`，CLI 入口 `main` 也会被误报为 unused；带 `src tests` 联合扫描则消除入口误报）；
   - 红灯 `lint-imports`：`rc=1`（`75.1ms`），精准报 `Five-layer unidirectional architecture BROKEN`；
   - 红灯轻量 AST 卫生守卫一次报全 4 项：`FUNC_TOO_LONG(58 行超 50 行)`、`NESTING_TOO_DEEP(4 层超 3 层)`、`BAD_REUSE_BOOL_FLAGS(3 个布尔开关超 2 个)`、`DUPLICATE_12L(dup_a.py 与 dup_b.py 跨文件重复)`；
   - 红灯含 `@pytest.mark.skip` 用例：`pytest` 自身返回 `rc=0`（`1 passed, 1 skipped`），但 JUnit XML 5 项硬判据精准拒收，返回 `passed: false, reasons: ["skipped=1"]`。

## 7. 结论

- 结果状态：已确认
- 是否阻塞后续：否
- 已确认内容：本机 Python 3.15.2 与 `uv 0.11.3` 可原生运行全套 8 项自动代码门禁与 JUnit XML 5 项硬判据，绿灯全跑仅约 6 秒、红灯单项拦截均为毫秒级；同时确认两项必配工程细节——① `pyproject.toml` 必须配置 `[build-system]`（`hatchling`）与 `[tool.pytest.ini_options] pythonpath = ["src"]`，确保 `lint-imports` 与 `pytest` 稳定解析 `src/workflow_loop`；② `vulture` 应配置为 `uv run vulture src tests` 联合扫描（或配白名单）以避免公开 CLI 入口误报。
- 仍未确认内容：无。

## 8. 对后续工作的影响

- 产品设计影响：无需修改
- 产品设计更新位置：无
- 代码设计影响：需要修改
- 代码设计更新位置：后续代码计划的 `pyproject.toml`、`tests/arch/check_code_hygiene.py` 与 `domains/test_runner/` 主题（已同步修正 `spec/tech/技06_代码架构与实施规范.md` 中 `vulture` 命令为 `uv run vulture src tests`），并在 `update_code_design` 同步真实实现
- 剩余风险：无。
- 后续处理阶段：impl
- 后续需要检查什么：在代码实施中落实 `hatchling` 构建配置、`vulture src tests`、轻量 AST 卫生守卫与 JUnit XML 5 项通过硬判据的单测及全量门禁执行。

## 9. 可复用资产

| 资产目录 | 用途 | 运行方法 | 依赖与非敏感输入 | 不保留内容 | 支撑验收条件 |
|---|---|---|---|---|---|
| `.workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/Python_3_15_与_8_项代码门禁实测/` | 在系统 `/tmp` 隔离重建 5 层样本工程，重新验证当前 Python + uv 环境下 8 项自动门禁绿灯耗时、7 类 AI 坏代码红灯拦截与 JUnit XML 5 项硬判据 | `python3 .workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/Python_3_15_与_8_项代码门禁实测/probe_quality_gates.py` | 依赖本机 Python 3.11+（实测 3.15.2）与 uv 0.11.3（联网从公开 PyPI 拉取 ruff/mypy/vulture/import-linter/pytest 到 `/tmp` 并自动销毁）；无敏感输入 | 不保留敏感数据、缓存、日志和纯结果输出 | 待验收计划关联 |
