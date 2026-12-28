"""Three-host native PreToolUse and Stop hook physical guard with anti-deadlock protection."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import RunStatus, SessionState, StrategyId
from workflow_loop.core.path_guard import is_path_within, normalize_rel_path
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
_HARD_LOCK_ENFORCED_NODES = frozenset(
    {"impl", "test_plan", "test_run", "regression", "final_accept"}
)
_HOST_HOOK_SUBDIRS = frozenset({".agents", ".claude", ".codex"})
_READONLY_TOOL_NAMES = frozenset(
    {
        "read_file",
        "view_file",
        "view_file_outline",
        "view_code_item",
        "read",
        "grep",
        "grep_search",
        "glob",
        "list_dir",
        "find_by_name",
    }
)
_PATH_ARG_KEYS: tuple[str, ...] = (
    "file_path",
    "filePath",
    "Path",
    "path",
    "TargetFile",
    "target_file",
    "target_path",
    "AbsolutePath",
    "absolute_path",
    "destination",
)
_CONTINUATION_KEYS: tuple[str, ...] = (
    "continuationActive",
    "stop_hook_active",
    "continuation_active",
    "stopHookActive",
)


@dataclass(frozen=True, slots=True)
class HookDecision:
    """Host-formatted hook exit code and stdout JSON response."""

    exit_code: int
    stdout_json: str
    allowed: bool
    reason: str


@dataclass(frozen=True, slots=True)
class HookStdinPayload:
    """Parsed three-host stdin event payload for PreToolUse and Stop hooks."""

    target_path: str = ""
    continuation_active: bool = False
    cwd: str = ""
    workspace_paths: tuple[str, ...] = ()


def parse_hook_stdin(raw_stdin: str) -> HookStdinPayload:
    """Parse Antigravity, Claude Code, and Codex hook stdin JSON without raising on bad input."""
    text = raw_stdin.strip()
    if not text:
        return HookStdinPayload()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return HookStdinPayload()
    if not isinstance(parsed, dict):
        return HookStdinPayload()
    payload = {str(k): v for k, v in parsed.items()}
    cwd = payload["cwd"].strip() if isinstance(payload.get("cwd"), str) else ""
    workspace_paths = _extract_workspace_paths(payload)
    continuation = any(payload.get(key) is True for key in _CONTINUATION_KEYS)
    target_path = _extract_write_path(payload)
    return HookStdinPayload(
        target_path=target_path,
        continuation_active=continuation,
        cwd=cwd,
        workspace_paths=workspace_paths,
    )


def _extract_workspace_paths(payload: dict[str, object]) -> tuple[str, ...]:
    raw = payload.get("workspacePaths") or payload.get("workspace_paths")
    if not isinstance(raw, list):
        return ()
    return tuple(item.strip() for item in raw if isinstance(item, str) and item.strip())


def _extract_tool_name(payload: dict[str, object]) -> str:
    for key in ("tool_name", "toolName"):
        if isinstance(payload.get(key), str):
            return str(payload[key]).strip().lower()
    tool_call = payload.get("toolCall")
    if isinstance(tool_call, dict) and isinstance(tool_call.get("name"), str):
        return str(tool_call["name"]).strip().lower()
    return ""


def _extract_write_path(payload: dict[str, object]) -> str:
    if _extract_tool_name(payload) in _READONLY_TOOL_NAMES:
        return ""
    containers: list[dict[str, object]] = []
    for key in ("tool_input", "toolInput"):
        val = payload.get(key)
        if isinstance(val, dict):
            containers.append(cast(dict[str, object], val))
    tool_call = payload.get("toolCall")
    if isinstance(tool_call, dict) and isinstance(tool_call.get("args"), dict):
        containers.append(cast(dict[str, object], tool_call["args"]))
    containers.append(payload)
    for container in containers:
        found = _pick_path_value(container)
        if found:
            return found
    return ""


def _pick_path_value(container: dict[str, object]) -> str:
    for key in _PATH_ARG_KEYS:
        val = container.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _has_workflow_dir(candidate: Path) -> bool:
    wf = candidate / ".workflow_loop"
    return (wf / "active_run.json").is_file() or (wf / "project.json").is_file()


def resolve_hook_project_root(
    explicit_root: Path,
    *,
    root_explicit: bool,
    stdin_payload: HookStdinPayload,
) -> Path:
    """Resolve real project root when hooks execute inside host subdirectories like `.agents/`."""
    resolved = explicit_root.resolve()
    if _has_workflow_dir(resolved):
        return resolved
    for raw_dir in (stdin_payload.cwd, *stdin_payload.workspace_paths):
        if not raw_dir:
            continue
        cand = Path(raw_dir)
        if cand.is_dir() and _has_workflow_dir(cand.resolve()):
            return cand.resolve()
    if (
        not root_explicit
        and resolved.name in _HOST_HOOK_SUBDIRS
        and _has_workflow_dir(resolved.parent)
    ):
        return resolved.parent
    return resolved


def dispatch_hook_cli(
    explicit_root: Path,
    event: str,
    host: str,
    *,
    root_explicit: bool,
    cli_path: str,
    cli_continuation: bool,
    raw_stdin: str,
) -> HookDecision:
    """Resolve stdin payload and project root, then dispatch PreToolUse or Stop hook."""
    stdin_payload = parse_hook_stdin(raw_stdin)
    project_root = resolve_hook_project_root(
        explicit_root,
        root_explicit=root_explicit,
        stdin_payload=stdin_payload,
    )
    if event == "pre-tool":
        target = _resolve_effective_target(cli_path, stdin_payload, project_root)
        return handle_pre_tool_hook(project_root, host, target)
    effective_cont = cli_continuation or stdin_payload.continuation_active
    return handle_stop_hook(project_root, host, continuation_active=effective_cont)


def _resolve_effective_target(
    cli_path: str,
    stdin_payload: HookStdinPayload,
    project_root: Path,
) -> str:
    raw = cli_path.strip() or stdin_payload.target_path
    if not raw or Path(raw).is_absolute() or not stdin_payload.cwd:
        return raw
    cwd_path = Path(stdin_payload.cwd)
    if not cwd_path.is_dir():
        return raw
    joined = (cwd_path / raw).resolve()
    if is_path_within(project_root, joined):
        return str(joined)
    return raw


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


def _matches_locked_pattern(rel_path: str, pattern: str) -> bool:
    if pattern.endswith("*"):
        return rel_path.startswith(pattern[:-1])
    return rel_path == pattern


def _check_write_violation(state: SessionState, rel_path: str, project_root: Path) -> str:
    if rel_path == "session.json" or rel_path.endswith("/session.json"):
        return f"禁止直接手改状态账本：{rel_path}"
    spec_locked = state.current_node in _HARD_LOCK_ENFORCED_NODES
    for pattern in state.hard_locked_paths:
        if pattern.startswith("spec/") and not spec_locked:
            continue
        if _matches_locked_pattern(rel_path, pattern):
            return f"禁止在 {state.current_node} 阶段修改硬锁文件：{rel_path}"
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
