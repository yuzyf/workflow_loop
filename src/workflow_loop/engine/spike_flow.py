"""Isolated spike dispatch, conclusion verification, and controlled historical spike rerun."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from workflow_loop.core.atomic_io import atomic_write_text
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import (
    DispatchTicket,
    PermissionTier,
    RoleId,
    SessionState,
)
from workflow_loop.core.ports import ProcessPort, VcsPort
from workflow_loop.domains.spike.manager import (
    execute_spike_rerun,
    plan_spike_rerun,
    verify_spike_conclusion,
)
from workflow_loop.engine.dispatcher import WorkOrderRequest, issue_subagent_work_order
from workflow_loop.engine.session import append_journal, load_active_session, save_session

_ALLOWED_SPIKE_NODES = frozenset({"init_design", "spec", "ac"})


def dispatch_spike_task(
    project_root: Path,
    spike_id: str,
    question: str,
    vcs: VcsPort,
) -> DispatchTicket:
    """Issue a `role.spiker.verify` work order isolated inside `.workflow_loop/spike_tmp/`."""
    root = project_root.resolve()
    state = load_active_session(root)
    if state.current_node not in _ALLOWED_SPIKE_NODES:
        raise WorkflowError(
            "SPIKE_WINDOW_CLOSED",
            f"当前环节 {state.current_node} 已进入实施后阶段，不能新建技术穿刺",
            "仅允许在 init_design、spec 或 ac 阶段发起隔离穿刺",
        )
    cleaned_id = spike_id.strip()
    cleaned_q = question.strip()
    if not cleaned_id or not cleaned_q:
        raise WorkflowError(
            "SPIKE_ARGS_EMPTY", "发起穿刺必须同时提供 --spike-id 和 --spike-question"
        )
    spike_rel = f".workflow_loop/spike_tmp/{state.run_id}/{cleaned_id}"
    (root / spike_rel).mkdir(parents=True, exist_ok=True)
    out_rel = f".workflow_loop/runs/{state.run_id}/spike_conclusion_{cleaned_id}.json"
    req = WorkOrderRequest(
        prompt_id="role.spiker.verify",
        role=RoleId.SPIKER,
        permission=PermissionTier.WRITE_SPIKE_ONLY,
        variables={
            "spike_id": cleaned_id,
            "spike_dir": spike_rel,
            "question": cleaned_q,
            "output_path": out_rel,
        },
        expected_output_path=out_rel,
    )
    _, ticket = issue_subagent_work_order(root, state, req, vcs)
    return ticket


def verify_active_spike_ticket(root: Path, run_dir: Path, state: SessionState) -> DispatchTicket:
    """Verify active `role.spiker.verify` output and hygiene, registering reusable spikes."""
    ticket = state.active_ticket
    assert ticket is not None
    conclusion_path = root / ticket.expected_output_path
    spike_id = conclusion_path.stem.removeprefix("spike_conclusion_")
    spike_dir = root / ".workflow_loop/spike_tmp" / state.run_id / spike_id
    rep, data = verify_spike_conclusion(root, run_dir, conclusion_path, ticket.ticket_id, spike_dir)
    if not rep.passed:
        log_rel = f".workflow_loop/runs/{state.run_id}/errors/spike_{spike_id}.log"
        atomic_write_text(root / log_rel, json.dumps(rep.to_dict(), ensure_ascii=False, indent=2))
        return DispatchTicket(
            action="wait_fix",
            run_id=state.run_id,
            current_node=state.current_node,
            sub_phase=state.sub_phase,
            summary=f"穿刺 {spike_id} 核验发现 {len(rep.items)} 项问题，请按错误日志修正。",
            next_cli="workflow next --json",
            handoff_path=f".workflow_loop/runs/{state.run_id}/handoff.md",
            error_log_path=log_rel,
        )
    cleared = replace(state, active_ticket=None, progress_seq=state.progress_seq + 1)
    save_session(root, cleared)
    append_journal(
        run_dir, "spike_verified", {"spike_id": spike_id, "reusable": bool(data.get("reusable"))}
    )
    return DispatchTicket(
        action="continue",
        run_id=cleared.run_id,
        current_node=cleared.current_node,
        sub_phase=cleared.sub_phase,
        summary=f"穿刺 {spike_id} 洁净度与结论核验通过，可继续当前设计或验收流程。",
        next_cli="workflow next --json",
        handoff_path=f".workflow_loop/runs/{cleared.run_id}/handoff.md",
    )


def rerun_historical_spike(
    project_root: Path,
    spike_id: str,
    argv: tuple[str, ...],
    process_port: ProcessPort,
    *,
    confirm: bool = False,
) -> dict[str, object]:
    """Preview or execute a historical reusable spike asset under strict window checks."""
    root = project_root.resolve()
    state = load_active_session(root)
    if state.current_node not in _ALLOWED_SPIKE_NODES:
        raise WorkflowError(
            "SPIKE_RERUN_WINDOW_CLOSED",
            f"当前环节 {state.current_node} 不允许重跑历史穿刺资产",
            "请先退回 spec 或 ac 阶段再执行历史穿刺重跑",
        )
    run_dir = root / ".workflow_loop/runs" / state.run_id
    if not confirm:
        return plan_spike_rerun(root, run_dir, spike_id, argv)
    record = execute_spike_rerun(root, run_dir, spike_id, argv, process_port)
    append_journal(
        run_dir, "spike_rerun_executed", {"spike_id": spike_id, "passed": record["passed"]}
    )
    return record
