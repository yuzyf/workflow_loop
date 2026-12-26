"""Final full regression runner with deterministic no-code-change skip support."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.ports import ProcessPort, TreeDiff

_DOC_ONLY_EXTENSIONS = frozenset({".md", ".drawio", ".txt", ".png", ".svg", ".jpg", ".jpeg"})


@dataclass(frozen=True, slots=True)
class RegressionOutcome:
    """Result of final regression check (real execution or verified no-code-change skip)."""

    status: str
    passed: bool
    exit_code: int
    argv: tuple[str, ...]
    reason: str
    code_digest: str
    raw_output: str = ""

    def to_dict(self) -> dict[str, object]:
        """Serialize regression result for `regression.json`."""
        return {
            "schema_version": 2,
            "status": self.status,
            "passed": self.passed,
            "exit_code": self.exit_code,
            "argv": list(self.argv),
            "reason": self.reason,
            "code_digest": self.code_digest,
            "recorded_at": datetime.now(UTC).isoformat(),
        }


def has_code_or_config_changes(
    diff: TreeDiff,
    extra_code_extensions: tuple[str, ...] = (),
) -> bool:
    """Return True if any changed path is code, test, or runtime/build config (non-doc)."""
    extra_exts = {ext.lower() for ext in extra_code_extensions}
    for rel_path in diff.all_changed:
        suffix = Path(rel_path).suffix.lower()
        if suffix in extra_exts:
            return True
        if suffix not in _DOC_ONLY_EXTENSIONS:
            return True
    return False


def run_final_regression(
    project_root: Path,
    run_dir: Path,
    diff: TreeDiff,
    platform_key: str,
    process_port: ProcessPort,
    *,
    timeout_s: float = 900.0,
) -> RegressionOutcome:
    """Skip regression strictly on verified doc-only diff; otherwise run unified test_entry."""
    project_data = read_json_object(project_root / ".workflow_loop/project.json")
    extra_exts = tuple(
        str(x) for x in cast(list[object], project_data.get("extra_code_extensions", []))
    )
    reg_path = run_dir / "regression.json"
    if not has_code_or_config_changes(diff, extra_exts):
        outcome = RegressionOutcome(
            status="skipped_no_code_change",
            passed=True,
            exit_code=0,
            argv=(),
            reason="本轮仅改动文档与流程图，无产品代码、测试代码或运行配置差异，自动跳过全量回归",
            code_digest=diff.code_digest,
        )
        atomic_write_json(reg_path, outcome.to_dict())
        return outcome
    argv = _resolve_test_entry(project_data, platform_key)
    proc = process_port.run(argv, project_root, timeout_s=timeout_s)
    passed = proc.exit_code == 0 and not proc.timed_out
    outcome = RegressionOutcome(
        status="passed" if passed else "failed",
        passed=passed,
        exit_code=proc.exit_code,
        argv=argv,
        reason="统一全量回归通过" if passed else f"统一全量回归失败（exit={proc.exit_code}）",
        code_digest=diff.code_digest,
        raw_output=proc.stdout + proc.stderr,
    )
    atomic_write_json(reg_path, outcome.to_dict())
    return outcome


def _resolve_test_entry(project_data: dict[str, object], platform_key: str) -> tuple[str, ...]:
    raw_map = project_data.get("test_entry")
    if not isinstance(raw_map, dict):
        raise WorkflowError(
            "TEST_ENTRY_MISSING", "项目未配置统一全量测试入口 project.json.test_entry"
        )
    typed_map = cast(dict[str, object], raw_map)
    chosen = typed_map.get(platform_key) or typed_map.get("default")
    if not isinstance(chosen, list) or not chosen:
        raise WorkflowError(
            "TEST_ENTRY_PLATFORM_MISSING",
            f"未找到平台 {platform_key} 的全量测试参数数组",
            "请先在停车三确认测试方案以回写 project.json.test_entry",
        )
    return tuple(str(item) for item in chosen)
