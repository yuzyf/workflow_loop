# Python 3.11+ 专项设计与自动门禁规范

在遵守 `code_general.md` 基础上，适用于所有 Python 3.11+ 工程。

## 1. Python 原生模式选型

- **多实现分发（Strategy）**：使用一等函数 `Callable` 或轻量 `typing.Protocol` + 显式字典注册表，禁止抽象基类深继承树与超长 `if/elif`。
- **多条同构规则（表驱动）**：用 `dataclass(frozen=True, slots=True)` 声明规则表或状态转移表配单一求值函数，压平 4 层以上分支嵌套。
- **跨层解耦（Ports & Adapters）**：调用方定义 `typing.Protocol`，外层通过参数或构造注入具体实现，禁止全局可变单例与核心直接调 `subprocess`。
- **不可变值对象与显式结果**：默认使用 `dataclass(frozen=True, slots=True)` 与 `StrEnum`，禁止满屏无结构裸 `dict[str, Any]` 或拿 `None` 混充缺失与失败。
- **资源成对管理（Context Manager）**：原子写盘、文件锁、临时目录与进程树清理统一用 `with` / `@contextmanager` 封装。
- **组合优于继承**：优先纯函数组合，禁止为复用几行代码建 2 层以上类继承树。

## 2. 类型标注与文档字符串

- 全部公共函数、方法、端口与非平凡内部函数补全参数和返回类型，通过 `mypy --strict`。
- 使用早返回将嵌套压平至 ≤ 3 层，不写多层嵌套推导式或嵌套三元表达式。
- 公共模块、类、函数使用 PEP 257 + Google 风格三双引号 docstring，首行一句话说清职责。

## 3. 八项集中自动质量门禁（全绿才放行只读代码审查）

1. `uv run ruff format --check .`（统一格式）
2. `uv run ruff check .`（PEP 8 / PEP 257 / 导入排序 / 复杂度 `C901 ≤ 10` / `SIM` / `ARG` / `ERA`）
3. `uv run python tests/arch/check_code_hygiene.py`（单函数 ≤ 50 行、最大嵌套 ≤ 3 层、单文件 ≤ 400 行、跨文件 ≥ 12 行重复、坏复用 > 2 布尔开关）
4. `uv run mypy --strict src/`（零隐式 Any 与接口漂移）
5. `uv run vulture src tests`（联合扫描防公开入口误报与清理死代码）
6. `uv run lint-imports` + `tests/arch/test_layer_boundaries.py`（单向分层架构硬门禁）
7. `uv run python tests/prompt_evals/prompt_lint.py`（提示词清单、预算与无硬编码门禁）
8. `uv run pytest -v`（构建配 `hatchling` 与 `pythonpath=["src"]`，JUnit XML 5 项硬判据全绿且零跳过）
