"""Single atomic persistence gateway for session.json, active_run.json, journal, and handoff.md."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import (
    atomic_write_json,
    atomic_write_text,
    file_lock,
    read_json_object,
)
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import (
    ActiveTicket,
    PermissionTier,
    RepairTracker,
    RoleId,
    RunStatus,
    SessionState,
    StrategyId,
)

MAX_HANDOFF_LINES = 30


@dataclass(frozen=True, slots=True)
class StatusSnapshot:
    """Strictly read-only project and active-run status snapshot."""

    install_state: str
    installed_version: str
    design_initialized: bool
    active_run_id: str | None
    run_status: str
    strategy: str
    current_node: str
    sub_phase: str
    handoff_summary: str
    next_cli: str

    def to_dict(self) -> dict[str, object]:
        """Serialize status snapshot to compact JSON mapping."""
        return {
            "install_state": self.install_state,
            "installed_version": self.installed_version,
            "design_initialized": self.design_initialized,
            "active_run_id": self.active_run_id,
            "run_status": self.run_status,
            "strategy": self.strategy,
            "current_node": self.current_node,
            "sub_phase": self.sub_phase,
            "handoff_summary": self.handoff_summary,
            "next_cli": self.next_cli,
        }


def inspect_status(project_root: Path) -> StatusSnapshot:
    """Inspect install and run status strictly read-only without touching disk or transactions."""
    root = project_root.resolve()
    wf_dir = root / ".workflow_loop"
    project_path = wf_dir / "project.json"
    if not project_path.is_file():
        return StatusSnapshot(
            install_state="not_installed",
            installed_version="",
            design_initialized=False,
            active_run_id=None,
            run_status="idle",
            strategy="",
            current_node="",
            sub_phase="",
            handoff_summary="当前项目尚未安装 Workflow Loop v2.0。",
            next_cli="workflow maintain doctor --json",
        )
    project_data = read_json_object(project_path)
    if project_data.get("schema_version") != 2:
        ver = str(project_data.get("installer_version", "0.4.x"))
        return StatusSnapshot(
            install_state="legacy_v04",
            installed_version=ver,
            design_initialized=bool(project_data.get("project_design_initialized", False)),
            active_run_id=None,
            run_status="legacy",
            strategy="",
            current_node="",
            sub_phase="",
            handoff_summary=f"检测到旧版 {ver} 安装骨架，升级前请先确认旧轮次已收口。",
            next_cli="workflow maintain update --check --json",
        )
    return _inspect_v2_active_run(root, project_data)


def _inspect_v2_active_run(root: Path, project_data: dict[str, object]) -> StatusSnapshot:
    wf_dir = root / ".workflow_loop"
    active_path = wf_dir / "active_run.json"
    active_id: str | None = None
    if active_path.is_file():
        active_data = read_json_object(active_path)
        raw_id = active_data.get("active_run_id")
        active_id = str(raw_id) if raw_id else None
    ver = str(project_data.get("installed_version", "2.0.0"))
    design_init = bool(project_data.get("design_initialized", False))
    if not active_id:
        return StatusSnapshot(
            install_state="ok",
            installed_version=ver,
            design_initialized=design_init,
            active_run_id=None,
            run_status="idle",
            strategy="",
            current_node="",
            sub_phase="",
            handoff_summary="当前无进行中轮次，可直接提出需求进入路由。",
            next_cli='workflow route "<用户原话>" --json',
        )
    run_dir = wf_dir / "runs" / active_id
    state = load_session(run_dir)
    handoff_file = run_dir / "handoff.md"
    handoff_text = (
        handoff_file.read_text(encoding="utf-8").strip()
        if handoff_file.is_file()
        else render_handoff_markdown(state)
    )
    next_cmd = (
        "workflow next --resume --json"
        if state.status in {RunStatus.WAITING_ENV, RunStatus.HANDOVER}
        else "workflow next --json"
    )
    return StatusSnapshot(
        install_state="ok",
        installed_version=ver,
        design_initialized=design_init,
        active_run_id=active_id,
        run_status=state.status.value,
        strategy=state.strategy.value,
        current_node=state.current_node,
        sub_phase=state.sub_phase,
        handoff_summary=handoff_text,
        next_cli=next_cmd,
    )


def load_session(run_dir: Path) -> SessionState:
    """Read and parse `session.json` into an immutable SessionState; fail fast on corruption."""
    session_path = run_dir / "session.json"
    data = read_json_object(session_path)
    try:
        return _parse_session_dict(data)
    except (KeyError, ValueError, TypeError) as exc:
        raise WorkflowError(
            "SESSION_CORRUPT",
            f"轮次状态文件字段损坏：{session_path} ({exc})",
            "请核对或修复该轮次 session.json，绝不误判为空闲状态",
        ) from exc


def _parse_session_dict(data: dict[str, object]) -> SessionState:
    ticket_raw = data.get("active_ticket")
    ticket = (
        _parse_ticket(cast(dict[str, object], ticket_raw)) if isinstance(ticket_raw, dict) else None
    )
    repair_raw = cast(dict[str, object], data.get("repair", {}))
    repair = RepairTracker(
        error_signature=str(repair_raw.get("error_signature", "")),
        same_error_count=int(str(repair_raw.get("same_error_count", 0))),
        no_progress_rounds=int(str(repair_raw.get("no_progress_rounds", 0))),
        last_code_digest=str(repair_raw.get("last_code_digest", "")),
        history=tuple(
            {str(k): str(v) for k, v in item.items()}
            for item in cast(list[dict[str, object]], repair_raw.get("history", []))
        ),
    )
    return SessionState(
        run_id=str(data["run_id"]),
        strategy=StrategyId(str(data["strategy"])),
        status=RunStatus(str(data["status"])),
        current_node=str(data["current_node"]),
        sub_phase=str(data["sub_phase"]),
        progress_seq=int(str(data.get("progress_seq", 0))),
        confirmed_gates=tuple(str(x) for x in cast(list[object], data.get("confirmed_gates", []))),
        current_slice_id=str(data.get("current_slice_id", "")),
        code_digest=str(data.get("code_digest", "")),
        impl_entry_baseline_id=str(data.get("impl_entry_baseline_id", "")),
        start_baseline_id=str(data.get("start_baseline_id", "")),
        active_ticket=ticket,
        repair=repair,
        bug_ids=tuple(str(x) for x in cast(list[object], data.get("bug_ids", []))),
        hard_locked_paths=tuple(
            str(x) for x in cast(list[object], data.get("hard_locked_paths", []))
        ),
        approved_actions=tuple(
            str(x) for x in cast(list[object], data.get("approved_actions", []))
        ),
        closing_prepared=bool(data.get("closing_prepared", False)),
        manual_close_reason=str(data.get("manual_close_reason", "")),
        skipped_stages=tuple(str(x) for x in cast(list[object], data.get("skipped_stages", []))),
        stop_hook_reentry=int(str(data.get("stop_hook_reentry", 0))),
    )


def _parse_ticket(raw: dict[str, object]) -> ActiveTicket:
    return ActiveTicket(
        ticket_id=str(raw["ticket_id"]),
        prompt_id=str(raw["prompt_id"]),
        role=RoleId(str(raw["role"])),
        permission=PermissionTier(str(raw["permission"])),
        work_order_path=str(raw["work_order_path"]),
        prompt_sha256=str(raw["prompt_sha256"]),
        before_tree_digest=str(raw["before_tree_digest"]),
        expected_output_path=str(raw["expected_output_path"]),
    )


def save_session(project_root: Path, state: SessionState) -> Path:
    """Atomically save session.json, update active_run.json, and refresh <=30-line handoff.md."""
    wf_dir = project_root.resolve() / ".workflow_loop"
    run_dir = wf_dir / "runs" / state.run_id
    lock_path = wf_dir / ".state.lock"
    with file_lock(lock_path):
        atomic_write_json(run_dir / "session.json", state.to_dict())
        is_terminal = state.status in {RunStatus.DONE, RunStatus.ABORTED, RunStatus.CLOSED_MANUALLY}
        active_id = None if is_terminal else state.run_id
        atomic_write_json(wf_dir / "active_run.json", {"active_run_id": active_id})
        atomic_write_text(run_dir / "handoff.md", render_handoff_markdown(state) + "\n")
    return run_dir / "session.json"


def append_journal(run_dir: Path, event: str, payload: dict[str, object]) -> None:
    """Append a structured JSON line to `journal.jsonl`."""
    run_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": datetime.now(UTC).isoformat(),
        "event": event,
        **payload,
    }
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    with (run_dir / "journal.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(line)


def render_handoff_markdown(state: SessionState) -> str:
    """Render concise <=30-line handoff card for instant zero-loss chat-window reset."""
    gates_text = "、".join(state.confirmed_gates) if state.confirmed_gates else "无"
    ticket_line = state.active_ticket.ticket_id if state.active_ticket else "无"
    next_cmd = (
        "workflow next --resume --json"
        if state.status in {RunStatus.WAITING_ENV, RunStatus.HANDOVER}
        else "workflow next --json"
    )
    lines = [
        f"# 极简交接卡（{state.run_id}）",
        f"- 策略：{state.strategy.value}",
        f"- 当前状态：{state.status.value}",
        f"- 当前环节：{state.current_node} / {state.sub_phase}",
        f"- 已确认关卡：{gates_text}",
        f"- 当前切片：{state.current_slice_id or '无'}",
        f"- 最新代码指纹：{state.code_digest[:12] if state.code_digest else '尚未采集'}",
        f"- 进行中派单编号：{ticket_line}",
        f"- 返修计数：同错 {state.repair.same_error_count}/3，"
        f"无进展 {state.repair.no_progress_rounds}/2",
        f"- 下一条精确命令：`{next_cmd}`",
        "- 续跑方式：随时新开空白聊天窗回复“继续”，主控执行 `workflow status --json` 即可秒接续。",
    ]
    return "\n".join(lines[:MAX_HANDOFF_LINES])


def load_active_session(project_root: Path) -> SessionState:
    """Load the currently active session or raise an explicit error when idle."""
    wf_dir = project_root.resolve() / ".workflow_loop"
    active_path = wf_dir / "active_run.json"
    if not active_path.is_file():
        raise WorkflowError("NO_ACTIVE_RUN", "当前没有进行中的工作流轮次", "请先启动一轮工作")
    active_id = read_json_object(active_path).get("active_run_id")
    if not active_id:
        raise WorkflowError("NO_ACTIVE_RUN", "当前没有进行中的工作流轮次", "请先启动一轮工作")
    return load_session(wf_dir / "runs" / str(active_id))
