# 【技术】技04 双层 Spec 与 Drawio 流程图校验

## 1. 支撑哪些产品功能

| 产品功能 | 对应规则 | 本模块怎么做 |
|---|---|---|
| [设计共创与流程图对齐](../功能_设计共创与流程图对齐.md) | [R4](../功能_设计共创与流程图对齐.md#r-4) 先图后文 `.drawio` 与降级、[R5](../功能_设计共创与流程图对齐.md#r-5) 产品层纯用户视角与 `R` 锚点、[R6](../功能_设计共创与流程图对齐.md#r-6) 技术层模块化双向锚点、[R7](../功能_设计共创与流程图对齐.md#r-7) 两段保真、[R8](../功能_设计共创与流程图对齐.md#r-8) 程序硬校验 | 在 L3 `src/workflow_loop/domains/spec_checker/` 实现 6 项 0 Token 确定性校验器：产品边界防泄露（`product_boundary.py`）、链接与 `R` 锚点及精简修复（`link_checker.py`）、双层核心必含章节（`section_checker.py`）、AST 符号核验（`symbol_checker.py`）、`.drawio` 多页 XML 校验与网格降级（`drawio_checker.py`/`drawio_template.py`）及两段保真检查（`sync_checker.py`） |
| [最终验收与设计同步](../功能_最终验收与设计同步.md) | [R4](../功能_最终验收与设计同步.md#r-4)～[R6](../功能_最终验收与设计同步.md#r-6) 终态回填与一致性复检 | 在停车④前重跑 `spec_checker`，确认受影响技术文档已清零未落地计划性表述、回填的真实代码路径与 `文件::符号` 经 AST 验证存在、核心章节齐全且 `.drawio` 与文档口径一致 |

---

## 2. 双层 Spec 与流程图目录结构约定

```text
spec/
├── 产品总说明.md                  # 产品层总入口（9 章，含功能表、通用规则与相关文档）
├── 功能_<中文稳定标识>.md         # 产品层功能文档（7 章，每条规则带 <a id="r-N"></a>RN 锚点，禁混代码定位）
├── flows/                         # 默认可视化流程图目录（.drawio 为默认主载体）
│   └── <项目>-master.drawio       # 多页总流程图：遵循“左：用户使用维度场景主线 → 右：一框一原子技术动作与精确 CLI + 异常下挂”
└── tech/                          # 技术层模块化设计（取代旧版 200 KB 单体 代码架构设计.md）
    ├── 总架构.md                  # 全局系统分层、依赖方向铁律、模块蓝图与双向映射总表
    └── 技XX_<模块或专题>.md        # 模块化技术设计（1:1 单功能实现 + N:1 公共横切机制，开头表锚链至 功能_*.md#r-N）
```

---

## 3. L3 `domains/spec_checker/` 四大硬校验规则

### 3.1 产品层纯用户视角校验（`product_boundary.py`）

- 仅作用于 `spec/产品总说明.md`（排除第 8 章相关文档、第 9 章修改记录及代码块）与 `spec/功能_*.md`。
- 统一引用 `src/workflow_loop/core/project_rules.py` 中的 `SOURCE_CODE_EXTENSIONS`（25 种跨语言源码后缀，含 `.py`/`.ts`/`.tsx`/`.js`/`.jsx`/`.mjs`/`.cjs`/`.go`/`.rs`/`.cpp`/`.cc`/`.cxx`/`.c`/`.h`/`.hpp`/`.hh`/`.hxx`/`.qml`/`.java`/`.kt`/`.kts`/`.swift`/`.cs`/`.rb`/`.php`）与跨语言根目录前缀（`src`/`lib`/`app`/`pkg`/`include`/`cmd`/`internal`），拦截高确定性内部实现定位（源码路径、接口路由、SQL 对象、程序符号调用 `foo()`、`Class.method`），同时保留用户可见文件格式（`.drawio`、`Markdown`、`JSON`、`YAML` 等），不按模糊单字误判。

### 3.2 本地链接、稳定锚点与精简修复（`link_checker.py`）

- 扫描 `spec/` 下全部 Markdown（含产品层与技术层）的本地相对链接：
  1. 目标文件必须真实存在且位于项目根内；
  2. 带 `#fragment` 的链接，目标文档中必须显式存在对应 `<a id="..."></a>` 稳定锚点（禁止依赖各阅读器不一致的自动标题锚点）；
  3. 尚未生成的未来产物只允许写反引号普通路径，不得写成死链。
- 校验双层覆盖：每份 `spec/功能_*.md` 必须被 `spec/产品总说明.md` 引用，且在 `spec/tech/总架构.md` 或对应 `spec/tech/技XX_*.md` 中具备至少一条有效技术承接映射。
- 提供 `plan_spec_anchor_repairs`（只读预览）与 `apply_spec_anchor_repairs`（按哈希防漂移落盘），对应 `workflow maintain repair-links [--apply-hash]`。

### 3.3 双层必含章节与跨语言路径 / AST 符号核验（`section_checker.py`、`symbol_checker.py`）

- `src/workflow_loop/domains/spec_checker/section_checker.py::check_spec_required_sections` 核对产品与技术文档是否覆盖背景/目的、场景、边界/异常等核心章节（配合内置规范 `prompts/standards/spec_templates.md`；旧单体架构迁出命令 `src/workflow_loop/interfaces/installer/upgrade.py::apply_migrate_spec` 生成的 `spec/tech/总架构.md` 与 `spec/tech/技01_历史架构迁出说明.md` 亦直接满足全部必填二级标题校验零报错，验证位置：`tests/unit/test_os_dispatcher_and_guards.py::test_spec_templates_and_required_sections_checker`、`tests/unit/test_bugfix_batch3_hooks_installer_release.py::test_ac05_migrate_spec_passes_required_sections_and_keeps_legacy_readonly`）。
- `src/workflow_loop/domains/spec_checker/symbol_checker.py`（`build_python_symbol_index`、`suggest_similar_symbols`、`check_tech_symbol_references`）统一基于 `SOURCE_CODE_EXTENSIONS` 识别全部跨语言 `文件::符号` 引用（支持 `src`/`lib`/`app`/`pkg`/`tests`/`test`/`autotests`/`include`/`cmd`/`internal` 前缀）：对所有语言先校验引用的源文件真实存在（报 `TECH_DOC_MISSING_CODE_REF`），对 `.py` 文件进一步使用纯标准库 AST 解析验证真实公开符号并结合 `difflib` 给出相近拼写建议。

### 3.4 `.drawio` 流程图 XML 完整性与规则一致性校验（`drawio_checker.py`）

借鉴智鸿 `scripts/check_flows_consistency.py`，使用纯 Python 标准库 `xml.etree.ElementTree` 对 `spec/flows/*.drawio` 执行 5 项确定性检查：

1. **XML 良构性与页面完整性**：可无错解析 `<mxfile>` 与全部 `<diagram>` 页，页数 `>= 1`，拒绝空页与非法 XML 注释残留。
2. **单元格 ID 全局唯一**：单页内所有 `<mxCell id="...">` 无重复 ID。
3. **连线引用完整性（0 悬空边）**：每条 `edge="1"` 的 `source` 与 `target` 均非空且命中同页已存在节点 ID。
4. **节点连通性（0 孤立节点）**：排除标题文本（`text;`）和泳道/容器框（`swimlane` / `container=1`）后，每个业务或技术节点至少有一条入边或出边。
5. **项目级规则一致性扩展（可选声明）**：支持项目在 `.workflow_loop/flow_rules.json` 中配置 `banned_terms`（已废弃旧术语黑名单）与 `required_phrases`（必现核心规则短语），自动扫描全部图元标签防止图与正文口径分裂。

### 3.5 两段保真终态检查（`sync_checker.py`）

- **设计期（停车①）**：允许且鼓励技术设计聚焦接口契约、分层与流程，**不检查**未来源码文件是否已存在。
- **收尾同步期（停车④前）**：`src/workflow_loop/domains/spec_checker/sync_checker.py::check_tech_sync_fidelity` 启用终态检查——① 拦截全部未落地计划性表述；② 基于 `SOURCE_CODE_EXTENSIONS` 核对跨语言反引号代码路径（`src`/`lib`/`app`/`pkg`/`tests`/`test`/`autotests`/`include`/`cmd`/`internal` 下 25 种源码扩展名）真实存在于当前仓库；③ 自动串联 `symbol_checker.py::check_tech_symbol_references` 验证全部跨语言 `文件::符号` 的文件存在性与 Python AST 真实符号（验证位置：`tests/qa/test_qa_theme3.py::test_t3_tc02_product_boundary_links_and_fidelity`、`tests/unit/test_e2e_cli_full_loop.py::test_spike_dispatch_rerun_ast_symbols_repair_links_doctor_and_clean`、`tests/unit/test_cross_language_and_standards_fixes.py::test_ac05_cross_language_tech_fidelity_and_seven_product_leak_extensions`）。

---

## 4. 未安装 `drawio` MCP 时的降级机制

- 当项目 `drawio_mcp_mode == "degraded_template"` 或当前环境未接通 `drawio` MCP 时：
  1. `domains/spec_checker/drawio_template.py` 提供基于固定网格坐标（左栏用户场景主线 → 右栏一框一原子技术动作与异常下挂）的合法 `<mxfile>` 生成器，从结构化 JSON 节点/边描述直接渲染出零重叠、配色统一的原生 `.drawio` 文件；
  2. 生成的 `.drawio` 与通过 `drawio` MCP 生成的文件遵循完全相同的 `drawio_checker.py` 5 项硬校验，可被 Draw.io 桌面端与 VS Code 插件无缝打开编辑。

---

## 5. 异常与恢复

- 任一项校验发现问题时，按全局诊断规范**一次输出全部可独立确认的错误**（文件、页码/行号、节点/锚点、期望、实际与修改动作），不首错即停；依赖前置失败的检查标“未检查”并注明依赖。

---

## 6. 修改记录

| 日期 | 工作流编号 | 修改类型 | 修改内容 |
|---|---|---|---|
| 2026-12-25 | 2026-12-25-0254-from_scratch | 新增 | 定义双层 Spec 边界、链接与锚点校验、`.drawio` XML 5 项硬校验、两段保真检查及无 MCP 模板降级机制 |
| 2026-12-26 | 2026-12-25-0254-from_scratch | 同步 | 回填 `section_checker.py`、`symbol_checker.py`（AST 符号核验与拼写建议）、`link_checker.py` 锚点修复及验证入口，清除过时计划词字面量 |
| 2026-12-28 | 2026-12-26-083321-e92b-bugfix | 同步 | 回填迁移保留的核心章节与内置模板单测入口 `tests/unit/test_os_dispatcher_and_guards.py::test_spec_templates_and_required_sections_checker` |
| 2026-12-28 | 2026-12-28-030233-71c9-bugfix | 同步 | 同步 `product_boundary.py`/`sync_checker.py`/`symbol_checker.py` 统一接入 `core/project_rules.py` 25 种跨语言源码扩展名与根目录前缀规则，补全非 Python 路径存在性终态校验与 `tests/unit/test_cross_language_and_standards_fixes.py` 验证入口 |
| 2026-12-28 | 2026-12-28-074227-bd12-bugfix | 同步 | 补充 `upgrade.py::apply_migrate_spec` 迁出骨架直接通过 `section_checker.py::check_spec_required_sections` 零报错校验及 `tests/unit/test_bugfix_batch3_hooks_installer_release.py::test_ac05_migrate_spec_passes_required_sections_and_keeps_legacy_readonly` 验证入口 |
