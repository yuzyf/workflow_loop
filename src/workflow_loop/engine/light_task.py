"""Minimal 4-step light_task lifecycle with per-action irreversible approval and zero rollback."""

from __future__ import annotations

import secrets
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import RunStatus, SessionState, StrategyId
from workflow_loop.engine.session import append_journal, load_active_session, save_session


def start_light_task(project_root: Path, goal: str) -> SessionState:
    """Start a minimal non-dev run without heavy baselines or dev gates."""
    if not goal.strip():
        raise WorkflowError("LIGHT_GOAL_EMPTY", "轻任务必须写明具体任务目标")
    ts = datetime.now(UTC).strftime("%Y-%m-%d-%H%M%S")
    run_id = f"{ts}-{secrets.token_hex(2)}-light_task"
    state = SessionState(
        run_id=run_id,
        strategy=StrategyId.LIGHT_TASK,
        status=RunStatus.ACTIVE,
        current_node="light_discuss",
        sub_phase="wait_confirm_light_discuss",
    )
    save_session(project_root, state)
    run_dir = project_root.resolve() / ".workflow_loop/runs" / run_id
    append_journal(run_dir, "light_task_started", {"goal": goal.strip()})
    return state


def approve_irreversible_action(project_root: Path, exact_action: str) -> SessionState:
    """Record explicit single-action user approval for commit, push, release, or delete."""
    cleaned = exact_action.strip()
    if not cleaned:
        raise WorkflowError("ACTION_EMPTY", "必须写出经用户单独批准的准确难撤销操作")
    state = load_active_session(project_root)
    if state.strategy != StrategyId.LIGHT_TASK:
        raise WorkflowError("NOT_LIGHT_TASK", "当前轮次不是无需开发轻任务")
    updated = replace(
        state,
        approved_actions=(*state.approved_actions, cleaned),
        progress_seq=state.progress_seq + 1,
    )
    save_session(project_root, updated)
    run_dir = project_root.resolve() / ".workflow_loop/runs" / state.run_id
    append_journal(run_dir, "irreversible_action_approved", {"action": cleaned})
    return updated


def escalate_light_task_to_dev(
    project_root: Path,
    reason: str,
    recommended_strategy: StrategyId = StrategyId.PRODUCT_CHANGE,
) -> tuple[SessionState, dict[str, str]]:
    """Close current light task immediately without rollback when dev work is discovered."""
    state = load_active_session(project_root)
    if state.strategy != StrategyId.LIGHT_TASK:
        raise WorkflowError("NOT_LIGHT_TASK", "当前轮次不是轻任务")
    closed = replace(
        state, status=RunStatus.ABORTED, current_node="escalated_to_dev", sub_phase="done"
    )
    save_session(project_root, closed)
    run_dir = project_root.resolve() / ".workflow_loop/runs" / state.run_id
    append_journal(
        run_dir,
        "light_task_escalated",
        {"reason": reason, "recommended_strategy": recommended_strategy.value},
    )
    return closed, {
        "reason": reason,
        "recommended_strategy": recommended_strategy.value,
        "next_cli": f"workflow route --strategy {recommended_strategy.value} --json",
    }


def record_light_task_failure(
    project_root: Path,
    completed: tuple[str, ...],
    pending: tuple[str, ...],
    failed: tuple[str, ...],
) -> SessionState:
    """Mark light task aborted preserving all local/external side effects without rollback."""
    state = load_active_session(project_root)
    aborted = replace(
        state, status=RunStatus.ABORTED, current_node="light_failed", sub_phase="aborted"
    )
    save_session(project_root, aborted)
    run_dir = project_root.resolve() / ".workflow_loop/runs" / state.run_id
    append_journal(
        run_dir,
        "light_task_failed_preserve_state",
        {"completed": list(completed), "pending": list(pending), "failed": list(failed)},
    )
    return aborted
