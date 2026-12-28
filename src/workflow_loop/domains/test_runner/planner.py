"""Test plan coverage verifier, project test_entry write-back, and test-only edit guard."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity
from workflow_loop.core.models import AcceptanceMode
from workflow_loop.core.project_rules import TestPathPolicy, is_test_path, load_test_path_policy
from workflow_loop.core.schema_validator import load_builtin_schema, validate_json_schema


def verify_test_plan(
    ac_path: Path,
    test_plan_path: Path,
    expected_ticket_id: str,
    before_tree_digest: str,
    after_tree_digest: str,
) -> CheckReport:
    """Ensure every auto/mixed AC has >=1 TC and manual-only ACs are explicitly declared."""
    items: list[DiagnosticItem] = []
    if before_tree_digest != after_tree_digest:
        items.append(
            _plan_err(
                "TEST_PLAN_REPO_MUTATED",
                str(test_plan_path),
                "出测试方案期间仓库零改动",
                "检测到改仓",
            )
        )
    if not test_plan_path.is_file():
        items.append(
            _plan_err("TEST_PLAN_MISSING", str(test_plan_path), "存在 test_plan.json", "文件缺失")
        )
        return CheckReport(check_name="test_plan", items=tuple(items))
    plan_data = read_json_object(test_plan_path)
    items.extend(
        validate_json_schema(plan_data, load_builtin_schema("test_plan.schema.json")).items
    )
    if str(plan_data.get("ticket_id", "")) != expected_ticket_id:
        items.append(
            _plan_err(
                "TICKET_MISMATCH",
                str(test_plan_path),
                expected_ticket_id,
                str(plan_data.get("ticket_id", "")),
            )
        )
    ac_data = read_json_object(ac_path)
    _verify_ac_to_tc_coverage(ac_data, plan_data, items)
    return CheckReport(check_name="test_plan", items=tuple(items))


def _verify_ac_to_tc_coverage(
    ac_data: dict[str, object],
    plan_data: dict[str, object],
    items: list[DiagnosticItem],
) -> None:
    covered_auto: set[str] = set()
    for tc in cast(list[dict[str, object]], plan_data.get("test_cases", [])):
        for ac_id in cast(list[object], tc.get("ac_ids", [])):
            covered_auto.add(str(ac_id))
    manual_declared = {str(x) for x in cast(list[object], plan_data.get("manual_only_ac_ids", []))}
    for row in cast(list[dict[str, object]], ac_data.get("criteria", [])):
        ac_id = str(row.get("ac_id", ""))
        mode = str(row.get("mode", AcceptanceMode.AUTO.value))
        auto_modes = {AcceptanceMode.AUTO.value, AcceptanceMode.MIXED.value}
        if mode in auto_modes and ac_id not in covered_auto:
            items.append(
                _plan_err(
                    "AC_UNCOVERED_BY_TC", ac_id, "自动化与混合 AC 至少由 1 条 TC 覆盖", "未覆盖"
                )
            )
        elif mode == AcceptanceMode.MANUAL.value and ac_id not in manual_declared:
            items.append(
                _plan_err(
                    "MANUAL_AC_UNDECLARED",
                    ac_id,
                    "纯人工 AC 必须在 manual_only_ac_ids 中明示待最终验收",
                    "未登记",
                )
            )


def write_back_test_entry(
    project_json_path: Path,
    platform_key: str,
    full_test_entry: tuple[str, ...],
) -> None:
    """Persist confirmed full test entry argv back into `.workflow_loop/project.json`."""
    data = read_json_object(project_json_path)
    raw_entry = data.get("test_entry")
    entry_map = dict(cast(dict[str, object], raw_entry)) if isinstance(raw_entry, dict) else {}
    entry_map[platform_key] = list(full_test_entry)
    entry_map.setdefault("default", list(full_test_entry))
    data["test_entry"] = entry_map
    atomic_write_json(project_json_path, data)


def verify_test_only_changes(
    changed_paths: tuple[str, ...],
    allowed_test_prefixes: tuple[str, ...] = (),
    *,
    project_root: Path | None = None,
    policy: TestPathPolicy | None = None,
) -> CheckReport:
    """Reject any product source modification during independent QA test authoring."""
    base_policy = (
        policy
        if policy is not None
        else (load_test_path_policy(project_root) if project_root is not None else TestPathPolicy())
    )
    effective_policy = TestPathPolicy(
        test_paths=(*base_policy.test_paths, *allowed_test_prefixes),
        test_globs=base_policy.test_globs,
    )
    items: list[DiagnosticItem] = []
    for path in changed_paths:
        if not is_test_path(path, effective_policy):
            items.append(
                _plan_err(
                    "QA_MODIFIED_PRODUCT_CODE",
                    path,
                    "补测阶段仅允许修改跨语言或项目配置的测试文件路径",
                    f"越权修改非测试文件：{path}",
                )
            )
    return CheckReport(check_name="qa_test_only_changes", items=tuple(items))


def _plan_err(code: str, location: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location}: {actual}",
        impact="测试审视或补测边界校验未通过，无法继续真跑测试",
        next_action="补齐缺失覆盖或还原越权修改后重试",
    )
