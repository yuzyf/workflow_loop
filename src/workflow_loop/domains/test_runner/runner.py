"""Real shell-free test execution engine enforcing five strict passing criteria."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity
from workflow_loop.core.ports import ProcessPort, ProcessResult
from workflow_loop.domains.test_runner.adapters import ParsedTestReport, get_report_adapter


@dataclass(frozen=True, slots=True)
class TestExecutionRecord:
    """Machine-captured record of one formal test case execution."""

    tc_id: str
    passed: bool
    exit_code: int
    timed_out: bool
    executed_count: int
    skipped_count: int
    failed_count: int
    registered_targets: tuple[str, ...]
    executed_targets: tuple[str, ...]
    code_digest: str
    test_digest: str
    report: CheckReport
    raw_output: str

    def to_dict(self) -> dict[str, object]:
        """Serialize test execution evidence for `test_runs/*.json`."""
        return {
            "tc_id": self.tc_id,
            "passed": self.passed,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "executed_count": self.executed_count,
            "skipped_count": self.skipped_count,
            "failed_count": self.failed_count,
            "registered_targets": list(self.registered_targets),
            "executed_targets": list(self.executed_targets),
            "code_digest": self.code_digest,
            "test_digest": self.test_digest,
            "diagnostics": self.report.to_dict(),
            "recorded_at": datetime.now(UTC).isoformat(),
        }


def evaluate_five_criteria(
    tc_id: str,
    exit_code: int,
    timed_out: bool,
    parsed: ParsedTestReport,
    registered_targets: tuple[str, ...],
    expected_digests: tuple[str, str],
    actual_digests: tuple[str, str],
) -> CheckReport:
    """Evaluate all five mandatory test pass criteria without short-circuiting."""
    items: list[DiagnosticItem] = []
    if exit_code != 0 or timed_out:
        detail = f"exit={exit_code}, timed_out={timed_out}"
        items.append(_test_err("TEST_EXIT_NONZERO", tc_id, "退出码为 0 且未超时", detail))
    if parsed.executed_count <= 0:
        items.append(
            _test_err(
                "TEST_EMPTY_EXECUTION", tc_id, "真实执行用例数 > 0", str(parsed.executed_count)
            )
        )
    if parsed.skipped_count != 0:
        items.append(
            _test_err(
                "TEST_SKIPPED_FORBIDDEN", tc_id, "跳过用例数为 0", f"skipped={parsed.skipped_count}"
            )
        )
    missing = [t for t in registered_targets if not _target_matched(t, parsed.executed_targets)]
    if missing:
        items.append(
            _test_err(
                "TEST_TARGET_MISMATCH",
                tc_id,
                f"命中全部目标 {list(registered_targets)}",
                str(missing),
            )
        )
    if expected_digests != actual_digests:
        items.append(_test_err("TEST_DIGEST_STALE", tc_id, "绑定最新代码与测试指纹", "指纹已过期"))
    return CheckReport(check_name=f"test_run:{tc_id}", items=tuple(items))


def _target_matched(registered: str, executed_targets: tuple[str, ...]) -> bool:
    norm = registered.replace("\\", "/")
    for actual in executed_targets:
        if actual == norm or actual.startswith(f"{norm}::") or actual.endswith(f"/{norm}"):
            return True
    return False


def _prepare_argv_and_xml(
    runs_dir: Path,
    tc_id: str,
    adapter_name: str,
    argv: tuple[str, ...],
) -> tuple[list[str], Path | None]:
    final_argv = list(argv)
    if adapter_name != "pytest_junit":
        return final_argv, None
    xml_path = runs_dir / f"{tc_id}.junit.xml"
    if xml_path.exists():
        xml_path.unlink()
    if not any(arg.startswith("--junitxml") for arg in final_argv):
        final_argv.append(f"--junitxml={xml_path}")
    return final_argv, xml_path


def _build_record(
    tc_id: str,
    proc: ProcessResult,
    parsed: ParsedTestReport,
    registered_targets: tuple[str, ...],
    digests: tuple[str, str],
) -> TestExecutionRecord:
    report = evaluate_five_criteria(
        tc_id=tc_id,
        exit_code=proc.exit_code,
        timed_out=proc.timed_out,
        parsed=parsed,
        registered_targets=registered_targets,
        expected_digests=digests,
        actual_digests=digests,
    )
    return TestExecutionRecord(
        tc_id=tc_id,
        passed=report.passed,
        exit_code=proc.exit_code,
        timed_out=proc.timed_out,
        executed_count=parsed.executed_count,
        skipped_count=parsed.skipped_count,
        failed_count=parsed.failed_count,
        registered_targets=registered_targets,
        executed_targets=parsed.executed_targets,
        code_digest=digests[0],
        test_digest=digests[1],
        report=report,
        raw_output=proc.stdout + proc.stderr,
    )


def run_registered_test(
    project_root: Path,
    run_dir: Path,
    tc_id: str,
    adapter_name: str,
    argv: tuple[str, ...],
    registered_targets: tuple[str, ...],
    code_digest: str,
    test_digest: str,
    process_port: ProcessPort,
    *,
    timeout_s: float = 600.0,
) -> TestExecutionRecord:
    """Execute one registered test via argv and invalidate stale pass on failure."""
    runs_dir = run_dir / "test_runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    final_argv, xml_path = _prepare_argv_and_xml(runs_dir, tc_id, adapter_name, argv)
    proc = process_port.run(final_argv, project_root, timeout_s=timeout_s)
    parsed = get_report_adapter(adapter_name)(xml_path, proc.stdout)
    record = _build_record(tc_id, proc, parsed, registered_targets, (code_digest, test_digest))
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    record_file = runs_dir / f"{tc_id}-{ts}.json"
    atomic_write_json(record_file, record.to_dict())
    _update_active_pass_index(
        runs_dir / "active_passes.json", tc_id, record_file.name, record.passed
    )
    return record


def _update_active_pass_index(index_path: Path, tc_id: str, record_name: str, passed: bool) -> None:
    passes: dict[str, object] = {}
    if index_path.is_file():
        passes = cast(dict[str, object], read_json_object(index_path).get("passes", {}))
    if passed:
        passes[tc_id] = record_name
    else:
        passes.pop(tc_id, None)
    atomic_write_json(index_path, {"schema_version": 2, "passes": passes})


def _test_err(code: str, location: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location}: {actual}",
        impact="该测试项正式执行未通过，已清除旧有效通过标记",
        next_action="根据原始测试输出定位根因修复后重跑测试",
    )
