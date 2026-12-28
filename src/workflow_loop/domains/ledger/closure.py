"""Doc-sync boundary verifier, rigid ID closure checker, human acceptance, and final cleanup."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity, WorkflowError
from workflow_loop.core.path_guard import resolve_in_root
from workflow_loop.domains.ledger.artifacts import verify_ticketed_json_artifact
from workflow_loop.domains.spec_checker.drawio_checker import check_drawio_directory
from workflow_loop.domains.spec_checker.link_checker import check_spec_links_and_coverage
from workflow_loop.domains.spec_checker.section_checker import check_spec_required_sections
from workflow_loop.domains.spec_checker.sync_checker import check_tech_sync_fidelity


def verify_doc_sync(
    project_root: Path,
    changed_during_sync: tuple[str, ...],
    target_tech_files: tuple[str, ...] = (),
) -> CheckReport:
    """Verify doc sync touched zero code/test files, removed future words, and kept links intact."""
    items: list[DiagnosticItem] = []
    for rel in changed_during_sync:
        if not rel.startswith("spec/"):
            items.append(
                _close_err(
                    "DOC_SYNC_TOUCHED_CODE",
                    rel,
                    "文档同步期仅允许改动 spec/ 文档与流程图，业务与测试代码一字未改",
                    f"越权修改：{rel}",
                )
            )
    items.extend(
        check_tech_sync_fidelity(
            project_root,
            is_final_sync=True,
            target_tech_files=target_tech_files,
        ).items
    )
    items.extend(check_spec_links_and_coverage(project_root).items)
    items.extend(check_spec_required_sections(project_root).items)
    items.extend(check_drawio_directory(project_root).items)
    return CheckReport(check_name="doc_sync", items=tuple(items))


def verify_doc_sync_summary(summary_path: Path, expected_ticket_id: str) -> CheckReport:
    """Validate doc_sync_summary.json against schema and match the active ticket_id."""
    return verify_ticketed_json_artifact(
        summary_path,
        "doc_sync_summary.schema.json",
        expected_ticket_id,
        check_name="doc_sync_summary",
        missing_code="DOC_SYNC_SUMMARY_MISSING",
        impact="终验闭合校验未通过，禁止收工",
        next_action="补齐或重跑对应环节证据后再执行确认",
    )


def verify_full_closure(
    run_dir: Path,
    current_code_digest: str,
) -> CheckReport:
    """Check rigid ID closure across AC -> TC -> test_runs -> review -> regression."""
    items: list[DiagnosticItem] = []
    required = ("acceptance.json", "test_plan.json", "review.json", "regression.json")
    loaded: dict[str, dict[str, object]] = {}
    for name in required:
        target = run_dir / name
        if not target.is_file():
            items.append(_close_err("CLOSURE_ARTIFACT_MISSING", name, f"存在 {name}", "文件缺失"))
            continue
        loaded[name] = read_json_object(target)
    if items:
        return CheckReport(check_name="ledger_closure", items=tuple(items))
    passes_path = run_dir / "test_runs/active_passes.json"
    passes = (
        cast(dict[str, object], read_json_object(passes_path).get("passes", {}))
        if passes_path.is_file()
        else {}
    )
    _check_review_and_regression(
        loaded["review.json"], loaded["regression.json"], current_code_digest, items
    )
    _check_ac_tc_pass_closure(
        run_dir,
        loaded["acceptance.json"],
        loaded["test_plan.json"],
        passes,
        current_code_digest,
        items,
    )
    return CheckReport(check_name="ledger_closure", items=tuple(items))


def _check_review_and_regression(
    review_data: dict[str, object],
    reg_data: dict[str, object],
    current_code_digest: str,
    items: list[DiagnosticItem],
) -> None:
    if cast(list[object], review_data.get("blocking_issues", [])):
        items.append(
            _close_err("CLOSURE_REVIEW_BLOCKED", "review.json", "阻断问题为 0", "仍有未解阻断项")
        )
    if str(review_data.get("code_digest", "")) != current_code_digest:
        items.append(
            _close_err(
                "CLOSURE_CODE_MUTATED", "review.json", "代码未在审查后被私改", "代码指纹已变"
            )
        )
    if not bool(reg_data.get("passed", False)):
        items.append(
            _close_err(
                "CLOSURE_REGRESSION_FAILED", "regression.json", "全量回归通过或合法跳过", "未通过"
            )
        )
    if str(reg_data.get("code_digest", "")) != current_code_digest:
        items.append(
            _close_err(
                "CLOSURE_REGRESSION_STALE", "regression.json", "回归绑定最新代码指纹", "指纹已过期"
            )
        )


def _check_ac_tc_pass_closure(
    run_dir: Path,
    ac_data: dict[str, object],
    plan_data: dict[str, object],
    passes: dict[str, object],
    current_code_digest: str,
    items: list[DiagnosticItem],
) -> None:
    ac_to_tcs: dict[str, list[str]] = {}
    for tc in cast(list[dict[str, object]], plan_data.get("test_cases", [])):
        tc_id = str(tc.get("tc_id", ""))
        for ac_id in cast(list[object], tc.get("ac_ids", [])):
            ac_to_tcs.setdefault(str(ac_id), []).append(tc_id)
    for row in cast(list[dict[str, object]], ac_data.get("criteria", [])):
        ac_id = str(row.get("ac_id", ""))
        if str(row.get("mode", "auto")) not in {"auto", "mixed"}:
            continue
        tcs = ac_to_tcs.get(ac_id, [])
        if not tcs:
            items.append(_close_err("CLOSURE_AC_NO_TC", ac_id, "至少绑定 1 条 TC", "无对应 TC"))
            continue
        for tc_id in tcs:
            _verify_single_tc_pass_record(run_dir, tc_id, passes, current_code_digest, items)


def _verify_single_tc_pass_record(
    run_dir: Path,
    tc_id: str,
    passes: dict[str, object],
    current_code_digest: str,
    items: list[DiagnosticItem],
) -> None:
    record_name = passes.get(tc_id)
    if not isinstance(record_name, str) or not record_name.strip():
        items.append(
            _close_err("CLOSURE_TC_NOT_PASSED", tc_id, "具备有效真跑通过记录", "缺失或已失效")
        )
        return
    try:
        record_path = resolve_in_root(run_dir / "test_runs", record_name)
    except WorkflowError as exc:
        items.append(
            _close_err(
                "CLOSURE_TC_RECORD_INVALID",
                tc_id,
                "测试记录路径必须位于 test_runs/ 内",
                f"非法测试记录路径 {record_name!r}：{exc.message}",
            )
        )
        return
    if not record_path.is_file():
        items.append(
            _close_err(
                "CLOSURE_TC_RECORD_MISSING",
                tc_id,
                f"存在真实测试记录 test_runs/{record_name}",
                "测试记录文件缺失",
            )
        )
        return
    rec = read_json_object(record_path)
    _check_tc_record_payload(tc_id, rec, current_code_digest, items)


def _check_tc_record_payload(
    tc_id: str,
    rec: dict[str, object],
    current_code_digest: str,
    items: list[DiagnosticItem],
) -> None:
    actual_tc_id = str(rec.get("tc_id", "")).strip()
    if actual_tc_id != tc_id:
        items.append(
            _close_err(
                "CLOSURE_TC_ID_MISMATCH",
                tc_id,
                f"测试记录 tc_id == {tc_id}",
                f"记录归属不匹配（实际为 {actual_tc_id or '缺失'}）",
            )
        )
    if not bool(rec.get("passed", False)):
        items.append(
            _close_err("CLOSURE_TC_NOT_PASSED", tc_id, "测试记录 passed == true", "记录未通过")
        )
    if str(rec.get("code_digest", "")) != current_code_digest:
        items.append(
            _close_err(
                "CLOSURE_TC_STALE_DIGEST",
                tc_id,
                f"绑定最新代码指纹 {current_code_digest[:12]}",
                f"记录指纹已过期（{str(rec.get('code_digest', ''))[:12]}）",
            )
        )


def record_human_acceptance(
    run_dir: Path,
    ac_id: str,
    result: str,
    user_quote: str,
    code_digest: str,
) -> dict[str, object]:
    """Record exact user words and timestamp without ever guessing user identity."""
    if result not in {"pass", "fail"}:
        raise WorkflowError("ACCEPT_RESULT_INVALID", f"人工验收结论只允许 pass 或 fail：{result}")
    if not user_quote.strip():
        raise WorkflowError("ACCEPT_NOTE_EMPTY", "必须记录用户验收原话，禁止留空或编造")
    records_path = run_dir / "acceptance_records.json"
    records: dict[str, object] = {}
    if records_path.is_file():
        records = cast(dict[str, object], read_json_object(records_path).get("records", {}))
    if result == "fail":
        records.pop(ac_id, None)
        entry: dict[str, object] = {
            "ac_id": ac_id,
            "result": "fail",
            "user_quote": user_quote.strip(),
            "code_digest": code_digest,
            "recorded_at": datetime.now(UTC).isoformat(),
        }
        atomic_write_json(
            records_path,
            {"schema_version": 2, "records": records, "last_failure": entry},
        )
        return entry
    entry = {
        "ac_id": ac_id,
        "result": "pass",
        "user_quote": user_quote.strip(),
        "code_digest": code_digest,
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    records[ac_id] = entry
    atomic_write_json(records_path, {"schema_version": 2, "records": records})
    return entry


def check_human_acceptance_ready(run_dir: Path, current_code_digest: str) -> CheckReport:
    """Verify all manual/mixed ACs passed against current code digest with zero post-edit drift."""
    ac_data = read_json_object(run_dir / "acceptance.json")
    rec_path = run_dir / "acceptance_records.json"
    records = (
        cast(dict[str, object], read_json_object(rec_path).get("records", {}))
        if rec_path.is_file()
        else {}
    )
    items: list[DiagnosticItem] = []
    for row in cast(list[dict[str, object]], ac_data.get("criteria", [])):
        ac_id = str(row.get("ac_id", ""))
        if str(row.get("mode", "auto")) not in {"manual", "mixed"}:
            continue
        rec_raw = records.get(ac_id)
        if not isinstance(rec_raw, dict):
            items.append(
                _close_err("MANUAL_AC_PENDING", ac_id, "记录用户人工验收通过原话", "尚未记录通过")
            )
            continue
        rec = cast(dict[str, object], rec_raw)
        if rec.get("result") != "pass":
            items.append(
                _close_err("MANUAL_AC_FAILED", ac_id, "人工验收通过", str(rec.get("result")))
            )
        if str(rec.get("code_digest", "")) != current_code_digest:
            items.append(
                _close_err(
                    "ACCEPT_STALE_AFTER_EDIT",
                    ac_id,
                    "验收后源码零改动",
                    "检测到源码被私改，旧验收失效",
                )
            )
    return CheckReport(check_name="human_acceptance", items=tuple(items))


def finalize_and_cleanup(
    project_root: Path,
    run_id: str,
    *,
    simulate_cleanup_error: bool = False,
) -> tuple[str, ...]:
    """Remove temporary baselines, checkpoints, and scratch; keep formal docs and spikes."""
    wf_dir = project_root / ".workflow_loop"
    run_dir = wf_dir / "runs" / run_id
    targets = (
        run_dir / "baseline",
        run_dir / "checkpoints",
        wf_dir / "scratch" / run_id,
    )
    if simulate_cleanup_error:
        raise WorkflowError(
            "CLEANUP_IO_FAILED", "模拟临时备份清理失败，轮次保持未结束状态，重试仅补清理"
        )
    cleaned: list[str] = []
    for path in targets:
        if path.exists():
            shutil.rmtree(path)
            cleaned.append(path.relative_to(project_root).as_posix())
    return tuple(cleaned)


def _close_err(code: str, location: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location}: {actual}",
        impact="终验闭合校验未通过，禁止收工",
        next_action="补齐或重跑对应环节证据后再执行确认",
    )
