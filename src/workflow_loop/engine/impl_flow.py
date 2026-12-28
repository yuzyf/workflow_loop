"""Sliced implementation, 8 quality gates, readonly code review, and bounded repair driver."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import atomic_write_json, atomic_write_text, read_json_object
from workflow_loop.core.errors import CheckReport
from workflow_loop.core.models import (
    DispatchTicket,
    FailureClass,
    PermissionTier,
    RepairTracker,
    RoleId,
    RunStatus,
    SessionState,
)
from workflow_loop.core.ports import ProcessPort, VcsPort
from workflow_loop.core.project_rules import (
    describe_test_dirs,
    load_quality_gates,
    resolve_role_standards,
)
from workflow_loop.domains.ledger.artifacts import verify_ticketed_json_artifact
from workflow_loop.domains.ledger.impl_gate import (
    collect_changes,
    run_quality_gates,
    save_slice_checkpoint,
    verify_code_review,
    verify_impl_plan,
)
from workflow_loop.engine.dispatcher import WorkOrderRequest, issue_subagent_work_order
from workflow_loop.engine.repair import (
    classify_failure,
    clear_wait_fix_error,
    decide_repair_transition,
    record_wait_fix_failure,
)
from workflow_loop.engine.session import save_session


def step_impl(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
    process_port: ProcessPort,
) -> DispatchTicket:
    """Drive sliced implementation, 8 quality gates, readonly code review, and bounded repair."""
    if state.sub_phase == "dispatch_repair":
        return _step_repair(root, run_dir, state, vcs, process_port)
    if state.sub_phase == "run_quality_gates":
        return _step_quality_gates(root, run_dir, state, vcs, process_port)
    if state.sub_phase == "verify_review":
        return _step_verify_review(root, run_dir, state, vcs)
    return _step_impl_slice(root, run_dir, state, vcs, process_port)


def trigger_bounded_repair(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
    failure_class: FailureClass,
    raw_error: str,
    code_digest: str,
) -> DispatchTicket:
    """Classify and dispatch bounded repair or halt to WAITING_ENV / HANDOVER."""
    next_state, message, log_path = decide_repair_transition(
        state, run_dir, failure_class, raw_error, code_digest
    )
    log_rel = log_path.relative_to(root).as_posix()
    if next_state.status in {RunStatus.WAITING_ENV, RunStatus.HANDOVER}:
        save_session(root, replace(next_state, active_ticket=None))
        return DispatchTicket(
            action=next_state.status.value,
            run_id=next_state.run_id,
            current_node=next_state.current_node,
            sub_phase=next_state.sub_phase,
            summary=message,
            next_cli="workflow next --resume --json",
            handoff_path=f".workflow_loop/runs/{next_state.run_id}/handoff.md",
            error_log_path=log_rel,
        )
    repair_state = replace(
        next_state, current_node="impl", sub_phase="dispatch_repair", active_ticket=None
    )
    return _dispatch_repair_order(root, repair_state, vcs, message, log_rel)


def _step_impl_slice(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
    process_port: ProcessPort,
) -> DispatchTicket:
    slices = _load_task_slices(run_dir)
    current_id = state.current_slice_id or (str(slices[0]["slice_id"]) if slices else "S01")
    slice_files = _files_for_slice(slices, current_id)
    plan_rel = f".workflow_loop/runs/{state.run_id}/impl_plan.json"
    if state.active_ticket is None:
        req = WorkOrderRequest(
            prompt_id="role.implementer.build",
            role=RoleId.IMPLEMENTER,
            permission=PermissionTier.WRITE_IMPL,
            variables={
                "slice_id": current_id,
                "slice_files": ", ".join(slice_files) or "按设计实施",
                "spec_links": "spec/产品总说明.md, spec/tech/总架构.md",
                "ac_path": f".workflow_loop/runs/{state.run_id}/acceptance.json",
                "plan_output_path": plan_rel,
            },
            expected_output_path=plan_rel,
            extra_standards=resolve_role_standards(
                "role.implementer.build", root, slice_files=slice_files
            ),
            retry_error_log=f".workflow_loop/runs/{state.run_id}/errors/impl_plan.log",
        )
        _, ticket = issue_subagent_work_order(root, state, req, vcs)
        return ticket
    rep = verify_impl_plan(run_dir / "impl_plan.json", state.active_ticket.ticket_id, current_id)
    if not rep.passed:
        return _persist_wait_fix(root, state, "impl_plan.log", rep, "dispatch_impl")
    cleaned = clear_wait_fix_error(root, state, "impl_plan.log")
    if len(slices) > 1:
        plan_data = read_json_object(run_dir / "impl_plan.json")
        atomic_write_json(run_dir / "impl_plans" / f"{current_id}.json", plan_data)
    save_slice_checkpoint(root, run_dir, current_id, vcs)
    next_slice = _next_slice_id(slices, current_id)
    if next_slice:
        moved = replace(cleaned, current_slice_id=next_slice, active_ticket=None)
        save_session(root, moved)
        return _step_impl_slice(root, run_dir, moved, vcs, process_port)
    moved = replace(cleaned, sub_phase="run_quality_gates", active_ticket=None)
    save_session(root, moved)
    return _step_quality_gates(root, run_dir, moved, vcs, process_port)


def _step_quality_gates(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
    process_port: ProcessPort,
) -> DispatchTicket:
    base_dir = run_dir / "baseline" / (state.impl_entry_baseline_id or "impl_entry_baseline")
    _, lock_rep = collect_changes(
        root, base_dir, run_dir / "changes.json", vcs, state.hard_locked_paths
    )
    prod_digest = vcs.compute_tree_digest(root, exclude_prefixes=("spec/",), exclude_tests=True)
    if not lock_rep.passed:
        return trigger_bounded_repair(
            root, run_dir, state, vcs, FailureClass.RULE_C, str(lock_rep.to_dict()), prod_digest
        )
    gates = tuple((gate.name, gate.argv) for gate in load_quality_gates(root))
    outcome = run_quality_gates(root, process_port, prod_digest, gates=gates)
    if not outcome.report.passed:
        cls = classify_failure(outcome.raw_output)
        return trigger_bounded_repair(
            root, run_dir, state, vcs, cls, outcome.raw_output, prod_digest
        )
    prod_digest = vcs.compute_tree_digest(root, exclude_prefixes=("spec/",), exclude_tests=True)
    changes_data = read_json_object(run_dir / "changes.json")
    changes_data["code_digest"] = prod_digest
    atomic_write_json(run_dir / "changes.json", changes_data)
    updated = replace(state, sub_phase="verify_review", code_digest=prod_digest, active_ticket=None)
    relevant_files = _collect_relevant_slice_files(run_dir, state.current_slice_id)
    req = WorkOrderRequest(
        prompt_id="role.reviewer.audit",
        role=RoleId.REVIEWER,
        permission=PermissionTier.READONLY,
        variables={
            "code_digest": prod_digest,
            "changes_path": f".workflow_loop/runs/{state.run_id}/changes.json",
            "spec_dir": "spec/",
            "ac_path": f".workflow_loop/runs/{state.run_id}/acceptance.json",
            "output_path": f".workflow_loop/runs/{state.run_id}/review.json",
        },
        expected_output_path=f".workflow_loop/runs/{state.run_id}/review.json",
        extra_standards=resolve_role_standards(
            "role.reviewer.audit", root, slice_files=relevant_files
        ),
    )
    _, ticket = issue_subagent_work_order(root, updated, req, vcs)
    return ticket


def _step_verify_review(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
) -> DispatchTicket:
    ticket = state.active_ticket
    assert ticket is not None
    after = vcs.compute_tree_digest(root)
    rep = verify_code_review(
        run_dir / "review.json",
        ticket.ticket_id,
        state.code_digest,
        ticket.before_tree_digest,
        after,
    )
    if not rep.passed:
        hard = any(i.code == "REVIEW_REPO_MUTATED" for i in rep.items)
        cls = FailureClass.RULE_C if hard else FailureClass.CODE_B
        raw = json.dumps(rep.to_dict(), ensure_ascii=False)
        return trigger_bounded_repair(root, run_dir, state, vcs, cls, raw, state.code_digest)
    moved = replace(
        state,
        current_node="test_plan",
        sub_phase="dispatch_review_tests",
        active_ticket=None,
        repair=RepairTracker(),
    )
    save_session(root, moved)
    out_rel = f".workflow_loop/runs/{moved.run_id}/test_plan.json"
    req = WorkOrderRequest(
        prompt_id="role.qa.review_tests",
        role=RoleId.QA,
        permission=PermissionTier.READONLY,
        variables={
            "ac_path": f".workflow_loop/runs/{moved.run_id}/acceptance.json",
            "changes_path": f".workflow_loop/runs/{moved.run_id}/changes.json",
            "existing_tests_dir": describe_test_dirs(root),
            "output_path": out_rel,
        },
        expected_output_path=out_rel,
    )
    _, next_ticket = issue_subagent_work_order(root, moved, req, vcs)
    return next_ticket


def _step_repair(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
    process_port: ProcessPort,
) -> DispatchTicket:
    if state.active_ticket is None:
        log_rel = _latest_repair_log_rel(root, state)
        return _dispatch_repair_order(
            root, state, vcs, "请先阅读错误日志并按根因定向修补缺陷", log_rel
        )
    rep = verify_ticketed_json_artifact(
        run_dir / "repair_report.json",
        "repair_report.schema.json",
        state.active_ticket.ticket_id,
        check_name="repair_report",
        missing_code="REPAIR_REPORT_MISSING",
        impact="返修报告核验未通过，阻断进入质量门禁",
        next_action="按当前返修派活单重新核对 ticket_id 与必填字段后落盘",
    )
    if not rep.passed:
        return _persist_wait_fix(root, state, "repair_check.log", rep, "dispatch_repair")
    cleaned = clear_wait_fix_error(root, state, "repair_check.log")
    moved = replace(cleaned, sub_phase="run_quality_gates", active_ticket=None)
    save_session(root, moved)
    return _step_quality_gates(root, run_dir, moved, vcs, process_port)


def _latest_repair_log_rel(root: Path, state: SessionState) -> str:
    check_rel = f".workflow_loop/runs/{state.run_id}/errors/repair_check.log"
    if (root / check_rel).is_file():
        return check_rel
    for entry in reversed(state.repair.history):
        raw = str(entry.get("log_path", "")).strip()
        if not raw:
            continue
        candidate = Path(raw)
        rel = _to_rel_if_exists(root, candidate)
        if rel:
            return rel
    atomic_write_text(root / check_rel, "待修补缺陷：请检查最近门禁、审查或测试失败输出。\n")
    return check_rel


def _to_rel_if_exists(root: Path, candidate: Path) -> str:
    resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    if not resolved.is_file():
        return ""
    try:
        return resolved.relative_to(root.resolve()).as_posix()
    except ValueError:
        return ""


def _dispatch_repair_order(
    root: Path,
    state: SessionState,
    vcs: VcsPort,
    defect_summary: str,
    log_rel: str,
) -> DispatchTicket:
    run_dir = root / ".workflow_loop/runs" / state.run_id
    relevant_files = _collect_relevant_slice_files(run_dir, state.current_slice_id)
    out_rel = f".workflow_loop/runs/{state.run_id}/repair_report.json"
    req = WorkOrderRequest(
        prompt_id="role.implementer.repair",
        role=RoleId.IMPLEMENTER,
        permission=PermissionTier.WRITE_IMPL,
        variables={
            "slice_id": state.current_slice_id or "S01",
            "error_log_path": log_rel,
            "defect_summary": defect_summary,
            "output_path": out_rel,
        },
        expected_output_path=out_rel,
        extra_standards=resolve_role_standards(
            "role.implementer.repair", root, slice_files=relevant_files
        ),
    )
    _, ticket = issue_subagent_work_order(root, state, req, vcs)
    return replace(ticket, error_log_path=log_rel)


def _collect_relevant_slice_files(run_dir: Path, slice_id: str) -> tuple[str, ...]:
    collected: list[str] = []
    slices = _load_task_slices(run_dir)
    if slice_id:
        collected.extend(_files_for_slice(slices, slice_id))
    else:
        for item in slices:
            collected.extend(str(x) for x in cast(list[object], item.get("files", [])))
    changes_path = run_dir / "changes.json"
    if changes_path.is_file():
        data = read_json_object(changes_path)
        for key in ("added", "modified", "deleted"):
            collected.extend(str(x) for x in cast(list[object], data.get(key, [])))
    return tuple(dict.fromkeys(collected))


def _load_task_slices(run_dir: Path) -> list[dict[str, object]]:
    tasks_path = run_dir / "tasks.json"
    if not tasks_path.is_file():
        return []
    return cast(list[dict[str, object]], read_json_object(tasks_path).get("slices", []))


def _files_for_slice(slices: list[dict[str, object]], slice_id: str) -> tuple[str, ...]:
    for item in slices:
        if str(item.get("slice_id", "")) == slice_id:
            return tuple(str(x) for x in cast(list[object], item.get("files", [])))
    return ()


def _next_slice_id(slices: list[dict[str, object]], current_id: str) -> str:
    ids = [str(item.get("slice_id", "")) for item in slices]
    if current_id not in ids:
        return ""
    idx = ids.index(current_id) + 1
    return ids[idx] if idx < len(ids) else ""


def _persist_wait_fix(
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
