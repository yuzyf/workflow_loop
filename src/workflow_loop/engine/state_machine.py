"""Core workflow state machine: start_run, idempotent confirm_gate, and 6-step advance_next."""

from __future__ import annotations

import secrets
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import (
    DispatchTicket,
    GateId,
    RunStatus,
    SessionState,
    StrategyId,
)
from workflow_loop.core.ports import OsRuntimePort, ProcessPort, VcsPort
from workflow_loop.domains.ledger.acceptance import plan_implementation_slices, write_tasks_plan
from workflow_loop.domains.ledger.closure import (
    check_human_acceptance_ready,
    finalize_and_cleanup,
    record_human_acceptance,
    verify_full_closure,
)
from workflow_loop.domains.ledger.impl_gate import capture_hard_lock_snapshot
from workflow_loop.domains.spike.manager import load_spike_ledger, register_reusable_spikes
from workflow_loop.engine.delivery_flow import (
    describe_terminal_or_light_step,
    step_regression_and_doc_sync,
    step_test_plan,
    step_test_run,
    sync_test_entry_from_plan,
)
from workflow_loop.engine.design_flow import (
    step_ac,
    step_init_design,
    step_spec,
    verify_gate_preconditions,
)
from workflow_loop.engine.impl_flow import step_impl
from workflow_loop.engine.light_task import start_light_task
from workflow_loop.engine.repair import resume_from_wait
from workflow_loop.engine.rollback import guard_from_scratch_clean
from workflow_loop.engine.session import (
    append_journal,
    inspect_status,
    load_active_session,
    save_session,
)
from workflow_loop.engine.spike_flow import verify_active_spike_ticket

_HARD_LOCK_DEFAULT_PATTERNS = (
    "spec/产品总说明.md",
    "spec/功能_*",
    "spec/tech/总架构.md",
)

_GATE_TRANSITIONS: dict[GateId, tuple[str, str, str]] = {
    GateId.INIT_ENTRIES: ("init_design", "init_design", "draft_baseline"),
    GateId.INIT_BASELINE: ("init_design", "done", "done"),
    GateId.DESIGN: ("spec", "ac", "dispatch_draft_ac"),
    GateId.AC: ("ac", "impl", "dispatch_impl"),
    GateId.TEST_PLAN: ("test_plan", "test_run", "dispatch_write_tests"),
    GateId.FINAL: ("final_accept", "done", "done"),
    GateId.LIGHT_DISCUSS: ("light_discuss", "light_exec", "wait_confirm_light_done"),
    GateId.LIGHT_DONE: ("light_exec", "done", "done"),
}


def start_run(
    project_root: Path,
    strategy: StrategyId,
    vcs: VcsPort,
    *,
    confirm_clean: bool = False,
    keep_spec: bool = False,
    bug_ids: tuple[str, ...] = (),
    goal: str = "",
) -> SessionState:
    """Start a workflow run with residual cleanup, baseline snapshot, and spike inheritance."""
    root = project_root.resolve()
    status = inspect_status(root)
    if status.active_run_id:
        raise WorkflowError(
            "ACTIVE_RUN_EXISTS",
            f"已有进行中轮次 {status.active_run_id}，严禁双开",
            "请继续原轮次或先作废/收工",
        )
    _cleanup_residual_start_tx(root)
    if strategy == StrategyId.LIGHT_TASK:
        return start_light_task(root, goal or "无需开发轻任务")
    if confirm_clean and keep_spec:
        raise WorkflowError("START_CONFLICT", "--confirm-clean 与 --keep-spec 不能同时传入")
    if strategy == StrategyId.FROM_SCRATCH:
        guard_from_scratch_clean(root, confirm_clean=confirm_clean, keep_spec=keep_spec)
    return _create_dev_session(root, strategy, vcs, status.design_initialized, bug_ids)


def _cleanup_residual_start_tx(root: Path) -> None:
    tx_marker = root / ".workflow_loop/.start_tx.tmp"
    if tx_marker.exists():
        tx_marker.unlink()


def _create_dev_session(
    root: Path,
    strategy: StrategyId,
    vcs: VcsPort,
    design_initialized: bool,
    bug_ids: tuple[str, ...],
) -> SessionState:
    ts = datetime.now(UTC).strftime("%Y-%m-%d-%H%M%S")
    run_id = f"{ts}-{secrets.token_hex(2)}-{strategy.value}"
    run_dir = root / ".workflow_loop/runs" / run_id
    vcs.capture_baseline(root, run_dir / "baseline/start_baseline")
    global_spikes = load_spike_ledger(root / ".workflow_loop/spikes_registry.json")
    if global_spikes:
        register_reusable_spikes(run_dir / "spikes.json", list(global_spikes))
    start_node, start_sub = _initial_node_for_strategy(strategy, design_initialized)
    state = SessionState(
        run_id=run_id,
        strategy=strategy,
        status=RunStatus.ACTIVE,
        current_node=start_node,
        sub_phase=start_sub,
        start_baseline_id="start_baseline",
        bug_ids=bug_ids if bug_ids else (("BUG-01",) if strategy == StrategyId.BUGFIX else ()),
        hard_locked_paths=_HARD_LOCK_DEFAULT_PATTERNS,
    )
    save_session(root, state)
    append_journal(run_dir, "run_started", {"strategy": strategy.value, "start_node": start_node})
    return state


def _initial_node_for_strategy(strategy: StrategyId, design_initialized: bool) -> tuple[str, str]:
    if strategy == StrategyId.INIT_DESIGN_ONLY:
        return "init_design", "dispatch_explore"
    if strategy in {StrategyId.PRODUCT_CHANGE, StrategyId.BUGFIX} and not design_initialized:
        return "init_design", "dispatch_explore"
    if strategy == StrategyId.BUGFIX:
        return "ac", "dispatch_reproduce_bug"
    return "spec", "co_create_spec"


def confirm_gate(
    project_root: Path,
    gate: GateId,
    vcs: VcsPort,
    os_rt: OsRuntimePort,
    *,
    note: str = "",
    slice_files: tuple[str, ...] = (),
    simulate_cleanup_error: bool = False,
    enforce_verified: bool = False,
) -> tuple[SessionState, str]:
    """Confirm one explicit stop gate idempotently, preventing double-click skip across gates."""
    root = project_root.resolve()
    state = load_active_session(root)
    if gate.value in state.confirmed_gates:
        return state, f"关卡 {gate.value} 已确认，本次重复调用保持幂等不跨越下一关卡。"
    expected_node, next_node, next_sub = _resolve_gate_transition(state, gate)
    if state.current_node != expected_node:
        raise WorkflowError(
            "GATE_MISMATCH",
            f"当前环节是 {state.current_node}，不能确认关卡 {gate.value}"
            f"（期望环节 {expected_node}）",
            "请按 workflow next --json 返回的准确关卡名确认",
        )
    run_dir = root / ".workflow_loop/runs" / state.run_id
    if enforce_verified:
        verify_gate_preconditions(root, run_dir, state, gate)
    updated = _apply_gate_side_effects(
        root, run_dir, state, gate, vcs, os_rt, slice_files, simulate_cleanup_error
    )
    is_done = next_node == "done"
    final_state = replace(
        updated,
        current_node=next_node,
        sub_phase=next_sub,
        status=RunStatus.DONE if is_done else RunStatus.ACTIVE,
        confirmed_gates=(*updated.confirmed_gates, gate.value),
        progress_seq=updated.progress_seq + 1,
        active_ticket=None,
    )
    save_session(root, final_state)
    append_journal(run_dir, "gate_confirmed", {"gate": gate.value, "note": note})
    return final_state, f"关卡 {gate.value} 确认通过，进入 {next_node}/{next_sub}。"


def _resolve_gate_transition(state: SessionState, gate: GateId) -> tuple[str, str, str]:
    if gate == GateId.INIT_BASELINE:
        if state.strategy == StrategyId.PRODUCT_CHANGE:
            return ("init_design", "spec", "co_create_spec")
        if state.strategy == StrategyId.BUGFIX:
            return ("init_design", "ac", "dispatch_reproduce_bug")
    return _GATE_TRANSITIONS[gate]


def _apply_gate_side_effects(
    root: Path,
    run_dir: Path,
    state: SessionState,
    gate: GateId,
    vcs: VcsPort,
    os_rt: OsRuntimePort,
    slice_files: tuple[str, ...],
    simulate_cleanup_error: bool,
) -> SessionState:
    if gate == GateId.AC:
        return _lock_ac_and_capture_first_impl_baseline(root, run_dir, state, vcs, slice_files)
    if gate == GateId.TEST_PLAN:
        sync_test_entry_from_plan(root, run_dir, os_rt)
        return state
    if gate == GateId.INIT_BASELINE:
        _mark_design_initialized(root)
        return state
    if gate == GateId.FINAL:
        current_digest = vcs.compute_tree_digest(
            root, exclude_prefixes=("spec/",), exclude_tests=True
        )
        closure = verify_full_closure(run_dir, current_digest)
        if not closure.passed:
            raise WorkflowError(
                "FINAL_CLOSURE_BLOCKED", f"终验闭合校验未通过或源码已变动：{closure.to_dict()}"
            )
        check = check_human_acceptance_ready(run_dir, current_digest)
        if not check.passed:
            raise WorkflowError(
                "FINAL_ACCEPT_BLOCKED", f"人工验收未齐备或源码已变动：{check.to_dict()}"
            )
        finalize_and_cleanup(root, state.run_id, simulate_cleanup_error=simulate_cleanup_error)
    return state


def _mark_design_initialized(root: Path) -> None:
    project_path = root / ".workflow_loop/project.json"
    if project_path.is_file():
        pdata = read_json_object(project_path)
        pdata["design_initialized"] = True
        atomic_write_json(project_path, pdata)


def _lock_ac_and_capture_first_impl_baseline(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
    slice_files: tuple[str, ...],
) -> SessionState:
    baseline_id = state.impl_entry_baseline_id or "impl_entry_baseline"
    baseline_dir = run_dir / "baseline" / baseline_id
    if not (baseline_dir / "manifest.json").is_file():
        vcs.capture_baseline(root, baseline_dir)
    ac_ids: tuple[str, ...] = ("AC-01",)
    ac_path = run_dir / "acceptance.json"
    if ac_path.is_file():
        rows = cast(list[dict[str, object]], read_json_object(ac_path).get("criteria", []))
        extracted = tuple(str(r.get("ac_id", "")) for r in rows if r.get("ac_id"))
        if extracted:
            ac_ids = extracted
    slices = plan_implementation_slices(slice_files, ac_ids)
    report = write_tasks_plan(run_dir / "tasks.json", slices, ac_ids)
    if not report.passed:
        raise WorkflowError("SLICE_PLAN_INVALID", f"切片覆盖校验失败：{report.to_dict()}")
    locked = tuple(
        dict.fromkeys(
            (*state.hard_locked_paths, f".workflow_loop/runs/{state.run_id}/acceptance.json")
        )
    )
    capture_hard_lock_snapshot(root, locked, run_dir / "hard_lock_snapshot.json")
    return replace(
        state,
        impl_entry_baseline_id=baseline_id,
        current_slice_id=slices[0].slice_id,
        hard_locked_paths=locked,
    )


def advance_next(
    project_root: Path,
    vcs: VcsPort,
    process_port: ProcessPort,
    *,
    os_rt: OsRuntimePort | None = None,
    resume: bool = False,
    record_accept: tuple[str, str, str] | None = None,
) -> DispatchTicket:
    """Six-step deterministic state-machine advance orchestrating checks, dispatch, and runners."""
    root = project_root.resolve()
    state = load_active_session(root)
    run_dir = root / ".workflow_loop/runs" / state.run_id
    if record_accept is not None:
        return _handle_record_accept(root, run_dir, state, record_accept, vcs)
    if state.status in {RunStatus.WAITING_ENV, RunStatus.HANDOVER}:
        if not resume:
            return DispatchTicket(
                action=state.status.value,
                run_id=state.run_id,
                current_node=state.current_node,
                sub_phase=state.sub_phase,
                summary=f"当前处于 {state.status.value} 停机态，请先解决阻断后传 --resume 恢复。",
                next_cli="workflow next --resume --json",
                handoff_path=f".workflow_loop/runs/{state.run_id}/handoff.md",
            )
        state = resume_from_wait(state)
        save_session(root, state)
    if state.active_ticket is not None and state.active_ticket.prompt_id == "role.spiker.verify":
        return verify_active_spike_ticket(root, run_dir, state, vcs)
    return _dispatch_current_node(root, run_dir, state, vcs, process_port, os_rt)


def _dispatch_current_node(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
    process_port: ProcessPort,
    os_rt: OsRuntimePort | None,
) -> DispatchTicket:
    node = state.current_node
    if node == "init_design":
        return step_init_design(root, run_dir, state, vcs)
    if node == "spec":
        return step_spec(root, run_dir, state, vcs)
    if node == "ac":
        return step_ac(root, run_dir, state, vcs)
    if node == "impl":
        return step_impl(root, run_dir, state, vcs, process_port)
    if node == "test_plan":
        return step_test_plan(root, run_dir, state, vcs)
    if node == "test_run":
        return step_test_run(root, run_dir, state, vcs, process_port, os_rt)
    if node in {"regression", "doc_sync"}:
        return step_regression_and_doc_sync(root, run_dir, state, vcs, process_port, os_rt)
    return describe_terminal_or_light_step(state)


def _handle_record_accept(
    root: Path,
    run_dir: Path,
    state: SessionState,
    record_accept: tuple[str, str, str],
    vcs: VcsPort,
) -> DispatchTicket:
    ac_id, res, quote = record_accept
    prod_digest = vcs.compute_tree_digest(root, exclude_prefixes=("spec/",), exclude_tests=True)
    record_human_acceptance(run_dir, ac_id, res, quote, prod_digest)
    return DispatchTicket(
        action="wait_confirm" if res == "pass" else "handover",
        run_id=state.run_id,
        current_node=state.current_node,
        sub_phase=state.sub_phase,
        summary=f"已按用户原话记录 {ac_id} 验收结论：{res}。",
        next_cli="workflow confirm --gate final --json"
        if res == "pass"
        else "workflow next --json",
        stop_id="final" if res == "pass" else "",
        handoff_path=f".workflow_loop/runs/{state.run_id}/handoff.md",
    )
