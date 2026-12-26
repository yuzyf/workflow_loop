"""Single-use ticket and disk work-order dispatcher for isolated single-layer subagents."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, replace
from pathlib import Path

from workflow_loop.core.atomic_io import atomic_write_text, sha256_text
from workflow_loop.core.models import (
    ActiveTicket,
    DispatchTicket,
    PermissionTier,
    RoleId,
    SessionState,
)
from workflow_loop.core.ports import VcsPort
from workflow_loop.core.prompting import render_work_order
from workflow_loop.engine.session import append_journal, save_session


@dataclass(frozen=True, slots=True)
class WorkOrderRequest:
    """Parameters needed to render and issue one isolated subagent work order."""

    prompt_id: str
    role: RoleId
    permission: PermissionTier
    variables: dict[str, str]
    expected_output_path: str
    extra_standards: tuple[str, ...] = ()
    retry_error_log: str = ""


def issue_subagent_work_order(
    project_root: Path,
    state: SessionState,
    request: WorkOrderRequest,
    vcs: VcsPort,
) -> tuple[SessionState, DispatchTicket]:
    """Capture pre-dispatch tree digest, mint single-use ticket_id, and persist work order."""
    root = project_root.resolve()
    run_dir = root / ".workflow_loop/runs" / state.run_id
    ticket_id = f"tk-{secrets.token_hex(6)}"
    before_digest = vcs.compute_tree_digest(root)
    merged_vars = {"run_id": state.run_id, "ticket_id": ticket_id, **request.variables}
    rendered = render_work_order(
        request.prompt_id,
        merged_vars,
        extra_standards=request.extra_standards,
    )
    content, prompt_sha256, attached_log = _append_retry_error_section(
        root, rendered.content, rendered.prompt_sha256, request.retry_error_log
    )
    order_rel = f".workflow_loop/runs/{state.run_id}/work_orders/{ticket_id}.md"
    atomic_write_text(root / order_rel, content)
    active_ticket = ActiveTicket(
        ticket_id=ticket_id,
        prompt_id=request.prompt_id,
        role=request.role,
        permission=request.permission,
        work_order_path=order_rel,
        prompt_sha256=prompt_sha256,
        before_tree_digest=before_digest,
        expected_output_path=request.expected_output_path,
    )
    updated = replace(state, active_ticket=active_ticket, progress_seq=state.progress_seq + 1)
    save_session(root, updated)
    append_journal(
        run_dir,
        "work_order_dispatched",
        {
            "ticket_id": ticket_id,
            "prompt_id": request.prompt_id,
            "prompt_sha256": prompt_sha256,
            "retry_error_log": attached_log,
        },
    )
    return updated, _build_dispatch_ticket(state, request, ticket_id, order_rel, attached_log)


def _append_retry_error_section(
    root: Path,
    content: str,
    prompt_sha256: str,
    retry_error_log: str,
) -> tuple[str, str, str]:
    if not retry_error_log or not (root / retry_error_log).is_file():
        return content, prompt_sha256, ""
    enriched = (
        f"{content.rstrip()}\n\n"
        "## 上一轮校验失败记录（本次返工必读）\n\n"
        f"- 完整错误日志路径：`{retry_error_log}`\n"
        "- 请先读取上述错误日志中的全部报错条目，逐项修复后再写出产出文件；"
        "严禁忽略日志盲目重做。\n"
    )
    return enriched, sha256_text(enriched), retry_error_log


def _build_dispatch_ticket(
    state: SessionState,
    request: WorkOrderRequest,
    ticket_id: str,
    order_rel: str,
    attached_log: str = "",
) -> DispatchTicket:
    summary = (
        f"已生成 {request.role.value} 派活单（{ticket_id}），请拉起单层子代理并只收 3 行回执。"
    )
    return DispatchTicket(
        action="dispatch_subagent",
        run_id=state.run_id,
        current_node=state.current_node,
        sub_phase=state.sub_phase,
        summary=summary,
        next_cli="workflow next --json",
        role=request.role.value,
        permissions=request.permission.value,
        work_order_path=order_rel,
        ticket_id=ticket_id,
        handoff_path=f".workflow_loop/runs/{state.run_id}/handoff.md",
        error_log_path=attached_log,
    )
