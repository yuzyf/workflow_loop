"""Three-host native PreToolUse and Stop hook physical guard with anti-deadlock protection."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import RunStatus, SessionState, StrategyId
from workflow_loop.core.path_guard import normalize_rel_path
from workflow_loop.core.project_rules import is_test_path
from workflow_loop.engine.session import inspect_status, load_active_session, save_session

MAX_STOP_HOOK_REENTRY = 2
_STOP_ALLOW_NODES = frozenset(
    {
        "spec",
        "ac",
        "test_plan",
        "final_accept",
        "light_discuss",
        "light_exec",
        "init_design",
        "done",
    }
)


@dataclass(frozen=True, slots=True)
class HookDecision:
    """Host-formatted hook exit code and stdout JSON response."""

    exit_code: int
    stdout_json: str
    allowed: bool
    reason: str


def handle_pre_tool_hook(
    project_root: Path,
    host: str,
    target_path: str,
) -> HookDecision:
    """Block unauthorized edits to hard-locked files or product code during QA test writing."""
    status = inspect_status(project_root)
    if not status.active_run_id:
        return _allow_decision(host, "无活跃工作流轮次，默认放行")
    state = load_active_session(project_root)
    if state.strategy == StrategyId.LIGHT_TASK or state.status != RunStatus.ACTIVE:
        return _allow_decision(host, "轻任务或停机态，默认放行")
    if not target_path.strip():
        return _allow_decision(host, "未携带写路径参数，放行")
    try:
        norm = _safe_norm(target_path, project_root)
    except WorkflowError as exc:
        return _deny_pre_tool(host, exc.message)
    reason = _check_write_violation(state, norm, project_root)
    if not reason:
        return _allow_decision(host, "路径在当前阶段合法写范围内")
    return _deny_pre_tool(host, reason)


def handle_stop_hook(
    project_root: Path,
    host: str,
    *,
    continuation_active: bool = False,
) -> HookDecision:
    """Prevent early stop during automated green segments while preventing infinite deadlocks."""
    status = inspect_status(project_root)
    if not status.active_run_id:
        return _allow_decision(host, "无活跃工作流轮次，允许结束回复")
    state = load_active_session(project_root)
    if state.strategy == StrategyId.LIGHT_TASK:
        return _allow_decision(host, "无需开发轻任务，允许结束回复")
    if state.status in {
        RunStatus.WAITING_ENV,
        RunStatus.HANDOVER,
        RunStatus.DONE,
        RunStatus.ABORTED,
    }:
        return _allow_decision(host, f"当前处于 {state.status.value} 停机或终态，放行")
    if state.current_node in _STOP_ALLOW_NODES or state.sub_phase.startswith("wait_confirm"):
        return _allow_decision(host, f"当前处于停车确认点 {state.current_node}，放行等待用户")
    if continuation_active or state.stop_hook_reentry >= MAX_STOP_HOOK_REENTRY:
        return _allow_decision(host, "已触发续跑标记或达到重入上限，放行防死循环")
    updated = replace(state, stop_hook_reentry=state.stop_hook_reentry + 1)
    save_session(project_root, updated)
    return _block_stop(
        host,
        f"当前处于绿灯自动推进段（{state.current_node}/{state.sub_phase}），"
        "请先执行 `workflow next --json` 完成程序核验再汇报。",
    )


def _safe_norm(raw_path: str, project_root: Path) -> str:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(project_root.resolve()).as_posix()
        except ValueError:
            return raw_path
    return normalize_rel_path(raw_path)


def _check_write_violation(state: SessionState, rel_path: str, project_root: Path) -> str:
    for pattern in state.hard_locked_paths:
        if pattern.endswith("*") and rel_path.startswith(pattern[:-1]):
            return f"禁止在 {state.current_node} 阶段修改硬锁文件：{rel_path}"
        if rel_path == pattern:
            return f"禁止在 {state.current_node} 阶段修改硬锁文件：{rel_path}"
    if rel_path.endswith("/session.json"):
        return f"禁止直接手改状态账本：{rel_path}"
    is_qa_write = state.current_node == "test_run" and state.sub_phase == "dispatch_write_tests"
    if (
        is_qa_write
        and not rel_path.startswith(".workflow_loop/runs/")
        and not is_test_path(rel_path, project_root=project_root)
    ):
        return f"独立 QA 补测阶段严禁修改产品业务代码：{rel_path}"
    return ""


def _allow_decision(host: str, reason: str) -> HookDecision:
    if host == "antigravity":
        payload = json.dumps({"decision": "allow", "reason": reason}, ensure_ascii=False)
    else:
        payload = json.dumps({"continue": True, "reason": reason}, ensure_ascii=False)
    return HookDecision(exit_code=0, stdout_json=payload, allowed=True, reason=reason)


def _deny_pre_tool(host: str, reason: str) -> HookDecision:
    if host == "antigravity":
        payload = json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False)
        return HookDecision(exit_code=0, stdout_json=payload, allowed=False, reason=reason)
    if host == "claude_code":
        payload = json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False)
        return HookDecision(exit_code=2, stdout_json=payload, allowed=False, reason=reason)
    payload = json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False)
    return HookDecision(exit_code=2, stdout_json=payload, allowed=False, reason=reason)


def _block_stop(host: str, reason: str) -> HookDecision:
    if host == "antigravity":
        payload = json.dumps({"decision": "continue", "reason": reason}, ensure_ascii=False)
        return HookDecision(exit_code=0, stdout_json=payload, allowed=False, reason=reason)
    payload = json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False)
    return HookDecision(exit_code=2, stdout_json=payload, allowed=False, reason=reason)
