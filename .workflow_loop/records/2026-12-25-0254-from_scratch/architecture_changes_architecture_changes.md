# 【工作记录】架构正文变更

- 工作流编号：2026-12-25-0254-from_scratch

<a id="正文变更"></a>
## 正文变更

| 章节 | 原文 | 新文 | 依据 |
|---|---|---|---|
| 1.3 事实状态 | 本文记录的所有文件路径、类、函数、校验规则与验证位置均已通过代码实查、AST 符号核验、8 项自动质量门禁全绿、5 个主题 27 项正式 QA 测试及最终全量回归（60/60 通过）确认，无未确认猜测项。 | 本文记录的所有文件路径、类、函数、校验规则与验证位置均已通过代码实查、AST 符号核验、8 项自动质量门禁全绿、5 个主题 27 项正式 QA 测试及最终全量回归（62/62 通过）确认，无未确认猜测项。 | 最终全量回归 scripts/test_all.sh（REG-20261226T035019+0000-bb664022）实跑 62/62 全部通过 |
| 4.5 L4 · 编排状态层（`src/workflow_loop/engine/`） |   - `src/workflow_loop/engine/dispatcher.py`：`WorkOrderRequest`、`issue_subagent_work_order`（生成一次性 `ticket_id`、记录 `before_tree_digest` 与 `prompt_sha256`） |   - `src/workflow_loop/engine/dispatcher.py`：`WorkOrderRequest`（支持 `retry_error_log`）、`issue_subagent_work_order`（生成一次性 `ticket_id`、记录 `before_tree_digest` 与 `prompt_sha256`，重派时自动把上一轮错误日志路径写入派活单正文） | src/workflow_loop/engine/dispatcher.py 与 tests/unit/test_theme4_impl_hooks_and_repair.py::test_wait_fix_attaches_error_log_on_redispatch_and_breaks_at_three_retries |
| 4.5 L4 · 编排状态层（`src/workflow_loop/engine/`） |   - `src/workflow_loop/engine/repair.py`：`classify_failure`、`record_error_log`、`compute_error_signature`、`decide_repair_transition`（同类错 3 次或连 2 轮无进展熔断）、`resume_from_wait` |   - `src/workflow_loop/engine/repair.py`：`classify_failure`、`record_error_log`、`compute_error_signature`、`decide_repair_transition`、`resume_from_wait`、`record_wait_fix_failure`（统一文档/AC/测审/同步同错 3 次自动熔断转 `handover`）、`clear_wait_fix_error` | src/workflow_loop/engine/repair.py 与 tests/unit/test_theme4_impl_hooks_and_repair.py::test_wait_fix_attaches_error_log_on_redispatch_and_breaks_at_three_retries |
| 4.6 L5 · 对外入口层（`src/workflow_loop/interfaces/`）与三端外层脚本 |   - `src/workflow_loop/interfaces/installer/upgrade.py`：`UpgradeCheckResult`、`check_upgrade`（拦未结 v0.4.x 轮次与降级）、`apply_upgrade`、`MigrateSpecPlan`、`plan_migrate_spec`、`apply_migrate_spec` |   - `src/workflow_loop/interfaces/installer/upgrade.py`：`UpgradeCheckResult`、`check_upgrade`（兼容真实 v0.4.x `run_status`/`current_stage` 拦未结轮次与降级）、`apply_upgrade`（免卸载原地升级并清理旧静态模板目录，保留业务代码、设计、日志与穿刺）、`MigrateSpecPlan`、`plan_migrate_spec`、`apply_migrate_spec` | src/workflow_loop/interfaces/installer/upgrade.py 与 tests/unit/test_theme1_foundation_and_hosts.py::test_legacy_041_in_place_upgrade_without_uninstall |