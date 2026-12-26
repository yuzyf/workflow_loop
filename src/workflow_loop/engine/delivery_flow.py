"""Post-review delivery drivers: test_plan, test_run, regression, doc_sync, and report.md."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import read_json_object
from workflow_loop.core.errors import CheckReport
from workflow_loop.core.models import (
    DispatchTicket,
    FailureClass,
    PermissionTier,
    RoleId,
    SessionState,
)
from workflow_loop.core.ports import OsRuntimePort, ProcessPort, VcsPort
from workflow_loop.domains.ledger.closure import verify_doc_sync, verify_full_closure
from workflow_loop.domains.report.generator import generate_delivery_report
from workflow_loop.domains.test_runner.planner import verify_test_only_changes, verify_test_plan
from workflow_loop.domains.test_runner.regression import run_final_regression
from workflow_loop.domains.test_runner.runner import run_registered_test
from workflow_loop.engine.dispatcher import WorkOrderRequest, issue_subagent_work_order
from workflow_loop.engine.impl_flow import trigger_bounded_repair
from workflow_loop.engine.repair import (
    classify_failure,
    clear_wait_fix_error,
    record_wait_fix_failure,
)
from workflow_loop.engine.session import save_session


def step_test_plan(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
) -> DispatchTicket:
    """Drive independent readonly QA test review before stop-3 (test_plan)."""
    if state.sub_phase == "wait_confirm_test_plan":
        return _stop_ticket(state, "test_plan", "独立 QA 测试审视方案校验通过，请确认停车③。")
    out_rel = f".workflow_loop/runs/{state.run_id}/test_plan.json"
    if state.active_ticket is None:
        req = WorkOrderRequest(
            prompt_id="role.qa.review_tests",
            role=RoleId.QA,
            permission=PermissionTier.READONLY,
            variables={
                "ac_path": f".workflow_loop/runs/{state.run_id}/acceptance.json",
                "changes_path": f".workflow_loop/runs/{state.run_id}/changes.json",
                "existing_tests_dir": "tests/",
                "output_path": out_rel,
            },
            expected_output_path=out_rel,
            retry_error_log=f".workflow_loop/runs/{state.run_id}/errors/test_plan.log",
        )
        _, ticket = issue_subagent_work_order(root, state, req, vcs)
        return ticket
    after = vcs.compute_tree_digest(root)
    rep = verify_test_plan(
        run_dir / "acceptance.json",
        run_dir / "test_plan.json",
        state.active_ticket.ticket_id,
        state.active_ticket.before_tree_digest,
        after,
    )
    if not rep.passed:
        return _write_diag_and_reset(root, state, "test_plan.log", rep, "dispatch_review_tests")
    cleaned = clear_wait_fix_error(root, state, "test_plan.log")
    updated = replace(cleaned, sub_phase="wait_confirm_test_plan", active_ticket=None)
    save_session(root, updated)
    return _stop_ticket(updated, "test_plan", "独立测试方案覆盖全部自动化 AC，请确认停车③。")


def step_test_run(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
    process_port: ProcessPort,
    os_rt: OsRuntimePort | None,
) -> DispatchTicket:
    """Drive isolated QA test authoring and real shell-free argv test execution."""
    if state.sub_phase == "execute_tests":
        return _execute_registered_tests(root, run_dir, state, vcs, process_port, os_rt)
    out_rel = f".workflow_loop/runs/{state.run_id}/test_registration.json"
    if state.active_ticket is None:
        vcs.save_checkpoint(root, run_dir / "checkpoints/_before_qa_write")
        req = WorkOrderRequest(
            prompt_id="role.qa.write_tests",
            role=RoleId.QA,
            permission=PermissionTier.WRITE_TESTS_ONLY,
            variables={
                "test_plan_path": f".workflow_loop/runs/{state.run_id}/test_plan.json",
                "tests_dir": "tests/",
                "output_path": out_rel,
            },
            expected_output_path=out_rel,
        )
        _, ticket = issue_subagent_work_order(root, state, req, vcs)
        return ticket
    diff = vcs.diff_since_baseline(root, run_dir / "checkpoints/_before_qa_write")
    guard = verify_test_only_changes(diff.all_changed)
    if not guard.passed:
        return trigger_bounded_repair(
            root, run_dir, state, vcs, FailureClass.RULE_C, str(guard.to_dict()), diff.code_digest
        )
    reg_path = run_dir / "test_registration.json"
    if not reg_path.is_file() or (
        str(read_json_object(reg_path).get("ticket_id", "")) != state.active_ticket.ticket_id
    ):
        return _error_ticket(state, "缺少合法 test_registration.json 或编号不匹配。", "")
    moved = replace(state, sub_phase="execute_tests", active_ticket=None)
    save_session(root, moved)
    return _execute_registered_tests(root, run_dir, moved, vcs, process_port, os_rt)


def _execute_registered_tests(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
    process_port: ProcessPort,
    os_rt: OsRuntimePort | None,
) -> DispatchTicket:
    plan = read_json_object(run_dir / "test_plan.json")
    cases = cast(list[dict[str, object]], plan.get("test_cases", []))
    code_digest = state.code_digest or vcs.compute_tree_digest(root)
    test_digest = vcs.compute_tree_digest(root)
    failures: list[str] = []
    for tc in cases:
        rec = run_registered_test(
            root,
            run_dir,
            str(tc["tc_id"]),
            str(tc["adapter"]),
            tuple(str(x) for x in cast(list[object], tc["argv"])),
            tuple(str(x) for x in cast(list[object], tc["targets"])),
            code_digest,
            test_digest,
            process_port,
        )
        if not rec.passed:
            failures.append(f"{rec.tc_id}: {rec.raw_output[:300]}")
    if failures:
        joined = "\n".join(failures)
        cls = classify_failure(joined)
        return trigger_bounded_repair(
            root, run_dir, replace(state, current_node="impl"), vcs, cls, joined, code_digest
        )
    moved = replace(
        state, current_node="regression", sub_phase="run_regression", active_ticket=None
    )
    save_session(root, moved)
    return step_regression_and_doc_sync(root, run_dir, moved, vcs, process_port, os_rt)


def step_regression_and_doc_sync(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
    process_port: ProcessPort,
    os_rt: OsRuntimePort | None,
) -> DispatchTicket:
    """Execute final regression, doc sync verification, full closure, and report.md generation."""
    if state.current_node != "regression":
        return _step_doc_sync(root, run_dir, state, vcs)
    base_dir = run_dir / "baseline" / (state.impl_entry_baseline_id or "impl_entry_baseline")
    raw_diff = vcs.diff_since_baseline(root, base_dir)
    prod_digest = vcs.compute_tree_digest(root, exclude_prefixes=("tests/", "spec/"))
    diff = replace(raw_diff, code_digest=prod_digest)
    plat = os_rt.platform_key() if os_rt is not None else "default"
    reg = run_final_regression(root, run_dir, diff, plat, process_port)
    if not reg.passed:
        raw = reg.raw_output or reg.reason
        cls = classify_failure(raw)
        return trigger_bounded_repair(
            root, run_dir, replace(state, current_node="impl"), vcs, cls, raw, prod_digest
        )
    moved = replace(
        state,
        current_node="doc_sync",
        sub_phase="dispatch_doc_sync",
        code_digest=prod_digest,
        active_ticket=None,
    )
    save_session(root, moved)
    return _step_doc_sync(root, run_dir, moved, vcs)


def _step_doc_sync(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
) -> DispatchTicket:
    out_rel = f".workflow_loop/runs/{state.run_id}/doc_sync_summary.json"
    if state.active_ticket is None:
        vcs.save_checkpoint(root, run_dir / "checkpoints/_before_doc_sync")
        req = WorkOrderRequest(
            prompt_id="role.doc_sync.update",
            role=RoleId.DOC_SYNC,
            permission=PermissionTier.WRITE_SPEC_ONLY,
            variables={
                "changes_path": f".workflow_loop/runs/{state.run_id}/changes.json",
                "tech_deviations": "按真实落地代码回填路径并清除过时计划性表述",
                "spec_tech_dir": "spec/tech/",
                "output_path": out_rel,
            },
            expected_output_path=out_rel,
            retry_error_log=f".workflow_loop/runs/{state.run_id}/errors/doc_sync.log",
        )
        _, ticket = issue_subagent_work_order(root, state, req, vcs)
        return ticket
    diff = vcs.diff_since_baseline(root, run_dir / "checkpoints/_before_doc_sync")
    sync_rep = verify_doc_sync(root, diff.all_changed)
    if not sync_rep.passed:
        return _write_diag_and_reset(root, state, "doc_sync.log", sync_rep, "dispatch_doc_sync")
    prod_digest = vcs.compute_tree_digest(root, exclude_prefixes=("tests/", "spec/"))
    closure_rep = verify_full_closure(run_dir, prod_digest)
    if not closure_rep.passed:
        return _write_diag_and_reset(root, state, "doc_sync.log", closure_rep, "dispatch_doc_sync")
    cleaned = clear_wait_fix_error(root, state, "doc_sync.log")
    generate_delivery_report(run_dir, state.run_id, f"{state.strategy.value} 交付")
    moved = replace(
        cleaned, current_node="final_accept", sub_phase="wait_confirm_final", active_ticket=None
    )
    save_session(root, moved)
    return _stop_ticket(
        moved, "final", "文档同步、全账本编号闭合与单页 report.md 已就绪，请审阅停车④。"
    )


def _write_diag_and_reset(
    root: Path,
    state: SessionState,
    log_name: str,
    report: CheckReport,
    reset_sub: str,
) -> DispatchTicket:
    updated, ticket = record_wait_fix_failure(
        root, state, log_name, report, reset_sub_phase=reset_sub
    )
    save_session(root, updated)
    return ticket


def _error_ticket(state: SessionState, summary: str, log_rel: str) -> DispatchTicket:
    return DispatchTicket(
        action="wait_fix",
        run_id=state.run_id,
        current_node=state.current_node,
        sub_phase=state.sub_phase,
        summary=summary,
        next_cli="workflow next --json",
        handoff_path=f".workflow_loop/runs/{state.run_id}/handoff.md",
        error_log_path=log_rel,
    )


def _stop_ticket(state: SessionState, stop_id: str, summary: str) -> DispatchTicket:
    return DispatchTicket(
        action="wait_confirm",
        run_id=state.run_id,
        current_node=state.current_node,
        sub_phase=state.sub_phase,
        summary=summary,
        next_cli=f"workflow confirm --gate {stop_id} --json",
        stop_id=stop_id,
        handoff_path=f".workflow_loop/runs/{state.run_id}/handoff.md",
    )


def sync_test_entry_from_plan(root: Path, run_dir: Path, os_rt: OsRuntimePort) -> None:
    """Persist confirmed full_test_entry from test_plan.json back into project.json."""
    from workflow_loop.domains.test_runner.planner import write_back_test_entry

    plan_path = run_dir / "test_plan.json"
    if not plan_path.is_file():
        return
    raw_entry = cast(list[object], read_json_object(plan_path).get("full_test_entry", []))
    entry = tuple(str(x) for x in raw_entry)
    if entry:
        write_back_test_entry(root / ".workflow_loop/project.json", os_rt.platform_key(), entry)


def describe_terminal_or_light_step(state: SessionState) -> DispatchTicket:
    """Return wait-confirm ticket for final_accept or light_task checkpoints."""
    stop_map = {
        "final_accept": ("final", "请审阅单页交付验收报告并完成最终验收确认。"),
        "light_discuss": ("light_discuss", "请确认无需开发任务目标与结果核对方式。"),
        "light_exec": ("light_done", "请确认轻任务真实执行结果并收工。"),
    }
    if state.current_node in stop_map:
        gate_id, msg = stop_map[state.current_node]
        return _stop_ticket(state, gate_id, msg)
    return DispatchTicket(
        action="continue",
        run_id=state.run_id,
        current_node=state.current_node,
        sub_phase=state.sub_phase,
        summary=f"当前处于 {state.current_node}/{state.sub_phase}，按派活单推进下一步。",
        next_cli="workflow next --json",
        handoff_path=f".workflow_loop/runs/{state.run_id}/handoff.md",
    )
