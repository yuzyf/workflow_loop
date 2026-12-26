"""Implementation plan gate, machine diff collector, 8 quality gates, and readonly review check."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity
from workflow_loop.core.ports import ProcessPort, TreeDiff, VcsPort
from workflow_loop.core.schema_validator import load_builtin_schema, validate_json_schema

DEFAULT_QUALITY_GATES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("ruff_format", ("uv", "run", "ruff", "format", "--check", ".")),
    ("ruff_lint", ("uv", "run", "ruff", "check", ".")),
    ("code_hygiene", ("uv", "run", "python", "tests/arch/check_code_hygiene.py")),
    ("mypy_strict", ("uv", "run", "mypy", "--strict", "src/")),
    ("vulture_dead_code", ("uv", "run", "vulture", "src", "tests")),
    ("import_linter", ("uv", "run", "lint-imports")),
    ("prompt_lint", ("uv", "run", "python", "tests/prompt_evals/prompt_lint.py")),
    ("pytest_unit", ("uv", "run", "pytest", "-q")),
)


@dataclass(frozen=True, slots=True)
class GateRunOutcome:
    """Result of executing the configured static and behavior quality gates."""

    report: CheckReport
    code_digest: str
    raw_output: str


def verify_impl_plan(
    plan_path: Path,
    expected_ticket_id: str,
    expected_slice_id: str,
) -> CheckReport:
    """Validate pre-code plan: reuse inventory, dual-option interface choice, and file budget."""
    if not plan_path.is_file():
        return CheckReport(
            check_name="impl_plan",
            items=(
                _impl_err("IMPL_PLAN_MISSING", str(plan_path), "存在 impl_plan.json", "文件缺失"),
            ),
        )
    data = read_json_object(plan_path)
    items = list(validate_json_schema(data, load_builtin_schema("impl_plan.schema.json")).items)
    if str(data.get("ticket_id", "")) != expected_ticket_id:
        items.append(
            _impl_err(
                "TICKET_MISMATCH",
                str(plan_path),
                expected_ticket_id,
                str(data.get("ticket_id", "")),
            )
        )
    if str(data.get("slice_id", "")) != expected_slice_id:
        items.append(
            _impl_err(
                "SLICE_MISMATCH", str(plan_path), expected_slice_id, str(data.get("slice_id", ""))
            )
        )
    reuse = cast(list[object], data.get("reuse_inventory", []))
    if not reuse:
        items.append(
            _impl_err("REUSE_INVENTORY_EMPTY", str(plan_path), "先搜仓列复用清单", "清单为空")
        )
    comp = cast(dict[str, object], data.get("interface_comparison", {}))
    if not comp.get("option_a") or not comp.get("option_b") or not comp.get("reason"):
        items.append(
            _impl_err(
                "INTERFACE_COMPARE_INCOMPLETE",
                str(plan_path),
                "提供双方案接口比选及理由",
                "字段不全",
            )
        )
    return CheckReport(check_name="impl_plan", items=tuple(items))


def collect_changes(
    project_root: Path,
    impl_baseline_dir: Path,
    changes_output_path: Path,
    vcs: VcsPort,
    hard_locked_paths: tuple[str, ...] = (),
) -> tuple[TreeDiff, CheckReport]:
    """Collect real workspace diff from baseline, persist changes.json, and check hard locks."""
    diff = vcs.diff_since_baseline(project_root, impl_baseline_dir)
    payload: dict[str, object] = {
        "schema_version": 2,
        "code_digest": diff.code_digest,
        "added": list(diff.added),
        "modified": list(diff.modified),
        "deleted": list(diff.deleted),
    }
    atomic_write_json(changes_output_path, payload)
    locked_set = set(hard_locked_paths)
    items: list[DiagnosticItem] = []
    for changed in diff.all_changed:
        if changed in locked_set or _matches_hard_lock_prefix(changed, hard_locked_paths):
            items.append(
                _impl_err(
                    "HARD_LOCK_VIOLATED",
                    changed,
                    "硬锁产品文档、验收标准与分层红线零改动",
                    f"检测到越权修改：{changed}",
                )
            )
    return diff, CheckReport(check_name="collect_changes", items=tuple(items))


def _matches_hard_lock_prefix(rel_path: str, locked_patterns: tuple[str, ...]) -> bool:
    for pattern in locked_patterns:
        if pattern.endswith("*") and rel_path.startswith(pattern[:-1]):
            return True
    return False


def save_slice_checkpoint(
    project_root: Path,
    run_dir: Path,
    slice_id: str,
    vcs: VcsPort,
) -> str:
    """Save traceless internal slice snapshot under `.workflow_loop/runs/` with zero git commits."""
    checkpoint_dir = run_dir / "checkpoints" / slice_id
    return vcs.save_checkpoint(project_root, checkpoint_dir)


def run_quality_gates(
    project_root: Path,
    process_port: ProcessPort,
    code_digest: str,
    gates: tuple[tuple[str, tuple[str, ...]], ...] = DEFAULT_QUALITY_GATES,
) -> GateRunOutcome:
    """Run all configured quality gates independently and report every failure at once."""
    items: list[DiagnosticItem] = []
    logs: list[str] = []
    for gate_name, argv in gates:
        result = process_port.run(argv, project_root, timeout_s=300.0)
        logs.append(f"=== {gate_name} (rc={result.exit_code}) ===\n{result.stdout}{result.stderr}")
        if result.exit_code != 0 or result.timed_out:
            snippet = (result.stderr or result.stdout).strip()[:400]
            items.append(
                _impl_err(
                    f"GATE_{gate_name.upper()}_FAILED",
                    gate_name,
                    "退出码为 0 且零违规项",
                    f"exit_code={result.exit_code}, timed_out={result.timed_out}: {snippet}",
                )
            )
    return GateRunOutcome(
        report=CheckReport(check_name="quality_gates", items=tuple(items)),
        code_digest=code_digest,
        raw_output="\n".join(logs),
    )


def verify_code_review(
    review_path: Path,
    expected_ticket_id: str,
    expected_code_digest: str,
    before_tree_digest: str,
    after_tree_digest: str,
) -> CheckReport:
    """Verify readonly review ticket, latest code digest, zero blocking issues, and zero edits."""
    items: list[DiagnosticItem] = []
    if before_tree_digest != after_tree_digest:
        items.append(
            _impl_err(
                "REVIEW_REPO_MUTATED",
                str(review_path),
                "只读代码审查期间仓库一字未改",
                f"目录指纹变更：{before_tree_digest[:12]} -> {after_tree_digest[:12]}",
            )
        )
    if not review_path.is_file():
        items.append(_impl_err("REVIEW_MISSING", str(review_path), "存在 review.json", "文件缺失"))
        return CheckReport(check_name="code_review", items=tuple(items))
    data = read_json_object(review_path)
    items.extend(validate_json_schema(data, load_builtin_schema("review.schema.json")).items)
    _check_review_payload_fields(
        data, str(review_path), expected_ticket_id, expected_code_digest, items
    )
    return CheckReport(check_name="code_review", items=tuple(items))


def _check_review_payload_fields(
    data: dict[str, object],
    location: str,
    expected_ticket_id: str,
    expected_code_digest: str,
    items: list[DiagnosticItem],
) -> None:
    if str(data.get("ticket_id", "")) != expected_ticket_id:
        items.append(
            _impl_err(
                "TICKET_MISMATCH", location, expected_ticket_id, str(data.get("ticket_id", ""))
            )
        )
    actual_digest = str(data.get("code_digest", ""))
    if actual_digest != expected_code_digest:
        items.append(
            _impl_err(
                "REVIEW_STALE_CODE_DIGEST",
                location,
                f"绑定最新代码指纹 {expected_code_digest[:12]}",
                f"实际指纹 {actual_digest[:12]}（代码已变动，旧审查失效）",
            )
        )
    blocking = cast(list[object], data.get("blocking_issues", []))
    if blocking:
        items.append(
            _impl_err(
                "REVIEW_BLOCKING_ISSUES",
                location,
                "阻断问题数量为 0",
                f"存在 {len(blocking)} 项代码审查阻断缺陷",
            )
        )


def _impl_err(code: str, location: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location}: {actual}",
        impact="实施或代码审查门禁未通过，阻断推进至测试阶段",
        next_action="按诊断明细修正后重跑校验",
    )
