"""A/B/C failure classification, raw error logging, and 3-retry / 2-no-progress circuit breaker."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from workflow_loop.core.atomic_io import atomic_write_text, sha256_text
from workflow_loop.core.errors import CheckReport
from workflow_loop.core.models import (
    DispatchTicket,
    FailureClass,
    RepairTracker,
    RunStatus,
    SessionState,
)
from workflow_loop.engine.invalidation import filter_confirmed_gates_before

MAX_SAME_ERROR_RETRIES = 3
MAX_NO_PROGRESS_ROUNDS = 2

_ENV_KEYWORDS = (
    "command not found",
    "no module named",
    "modulenotfounderror",
    "permissionerror",
    "connectionerror",
    "network is unreachable",
    "temporary failure in name resolution",
    "can't open file",
    "no `pyproject.toml` found",
    "no pyproject.toml found",
    "executable file not found",
    "is not recognized as an internal or external command",
    "the system cannot find the file specified",
    "(rc=127)",
)

_TC_PREFIX_PATTERN = r"(?:[A-Za-z0-9_.-]+:[ \t]+)?"
_CODE_TRACEBACK_RE = re.compile(
    rf"(?:^[ \t]*{_TC_PREFIX_PATTERN}FAILED[ \t]+|"
    r"Traceback \(most recent call last\):|"
    rf'^[ \t]*{_TC_PREFIX_PATTERN}File "[^"\n]+", line \d+)',
    re.MULTILINE,
)
_MISSING_EXEC_ERRNO2_RE = re.compile(
    rf"^[ \t]*{_TC_PREFIX_PATTERN}(?:FileNotFoundError:[ \t]*)?"
    r"\[Errno 2\]\s+No such file or directory:\s*"
    r"['\"]([A-Za-z0-9_+-]+(?:\.\d+|\.(?:exe|bat|cmd|sh|com))?)['\"][ \t]*$",
    re.IGNORECASE,
)


def _is_missing_executable_errno2(raw_output: str) -> bool:
    if _CODE_TRACEBACK_RE.search(raw_output):
        return False
    return any(_MISSING_EXEC_ERRNO2_RE.match(line) for line in raw_output.splitlines())


def classify_failure(
    raw_output: str,
    *,
    hard_lock_violated: bool = False,
    rule_change_required: bool = False,
) -> FailureClass:
    """Classify a failure deterministically into A (env), B (code/test), or C (rule/lock)."""
    if hard_lock_violated or rule_change_required:
        return FailureClass.RULE_C
    lowered = raw_output.lower()
    if any(keyword in lowered for keyword in _ENV_KEYWORDS):
        return FailureClass.ENV_A
    if _is_missing_executable_errno2(raw_output):
        return FailureClass.ENV_A
    return FailureClass.CODE_B


def record_error_log(run_dir: Path, round_no: int, raw_output: str) -> Path:
    """Persist full raw error output to disk so main chat window stays clean."""
    log_path = run_dir / "logs" / f"error-{round_no:02d}.log"
    atomic_write_text(log_path, raw_output)
    return log_path


def compute_error_signature(raw_output: str) -> str:
    """Normalize raw error text into a stable signature for repeat-error detection."""
    significant = [line.strip() for line in raw_output.splitlines() if line.strip()][:8]
    return sha256_text("\n".join(significant))[:16]


def decide_repair_transition(
    state: SessionState,
    run_dir: Path,
    failure_class: FailureClass,
    raw_output: str,
    current_code_digest: str,
) -> tuple[SessionState, str, Path]:
    """Apply A/B/C repair policy and return updated SessionState, human message, and log path."""
    round_no = len(state.repair.history) + 1
    log_path = record_error_log(run_dir, round_no, raw_output)
    sig = compute_error_signature(raw_output)
    if failure_class == FailureClass.ENV_A:
        updated = replace(state, status=RunStatus.WAITING_ENV, active_ticket=None)
        msg = (
            f"检测到 A 类环境或依赖问题（不扣返修次数），原始报错见 {log_path}。"
            "环境就绪后执行 `workflow next --resume --json` 原地继续。"
        )
        return updated, msg, log_path
    if failure_class == FailureClass.RULE_C:
        updated = replace(state, status=RunStatus.HANDOVER, active_ticket=None)
        msg = (
            f"检测到 C 类产品规则或硬锁边界冲突，已立即停机交由你决定退回或作废；"
            f"原始记录见 {log_path}。"
        )
        return updated, msg, log_path
    return _apply_class_b_repair(state, sig, current_code_digest, log_path)


def _apply_class_b_repair(
    state: SessionState,
    sig: str,
    current_code_digest: str,
    log_path: Path,
) -> tuple[SessionState, str, Path]:
    prev = state.repair
    same_count = prev.same_error_count + 1 if sig == prev.error_signature else 1
    no_progress = (
        prev.no_progress_rounds + 1
        if prev.last_code_digest and current_code_digest == prev.last_code_digest
        else 0
    )
    entry = {
        "ts": datetime.now(UTC).isoformat(),
        "signature": sig,
        "code_digest": current_code_digest[:12],
        "same_count": str(same_count),
        "log_path": str(log_path),
    }
    tracker = RepairTracker(
        error_signature=sig,
        same_error_count=same_count,
        no_progress_rounds=no_progress,
        last_code_digest=current_code_digest,
        history=(*prev.history, entry),
    )
    if same_count >= MAX_SAME_ERROR_RETRIES or no_progress >= MAX_NO_PROGRESS_ROUNDS:
        updated = replace(state, status=RunStatus.HANDOVER, repair=tracker, active_ticket=None)
        msg = (
            f"触发有界返修熔断（同错 {same_count}/{MAX_SAME_ERROR_RETRIES}，"
            f"连无进展 {no_progress}/{MAX_NO_PROGRESS_ROUNDS}），已停机交你接手；"
            f"共保留 {len(tracker.history)} 轮记录，最新报错见 {log_path}。"
        )
        return updated, msg, log_path
    updated = replace(
        state,
        status=RunStatus.ACTIVE,
        current_node="impl",
        sub_phase="dispatch_repair",
        confirmed_gates=filter_confirmed_gates_before(state.confirmed_gates, "impl"),
        repair=tracker,
        active_ticket=None,
    )
    msg = (
        f"判定为 B 类代码/测试缺陷（同错第 {same_count}/{MAX_SAME_ERROR_RETRIES} 次），"
        f"原始报错已落盘 {log_path}，准备拉起全新写码员定向返修。"
    )
    return updated, msg, log_path


def resume_from_wait(state: SessionState) -> SessionState:
    """Resume a waiting_env or handover run in place, clearing retry counters on resume."""
    reset_repair = (
        RepairTracker(history=state.repair.history)
        if state.status == RunStatus.HANDOVER
        else state.repair
    )
    return replace(state, status=RunStatus.ACTIVE, repair=reset_repair, active_ticket=None)


def record_wait_fix_failure(
    root: Path,
    state: SessionState,
    log_name: str,
    report: CheckReport,
    *,
    reset_sub_phase: str | None = None,
) -> tuple[SessionState, DispatchTicket]:
    """Persist structured check errors, track repeat count, and break to handover at 3 retries."""
    log_rel = f".workflow_loop/runs/{state.run_id}/errors/{log_name}"
    atomic_write_text(root / log_rel, json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    sig_source = "\n".join(f"{it.code}|{it.location}|{it.actual}" for it in report.items)
    sig = compute_error_signature(sig_source or log_name)
    prev = state.repair
    same_count = prev.same_error_count + 1 if sig == prev.error_signature else 1
    entry = {
        "ts": datetime.now(UTC).isoformat(),
        "signature": sig,
        "code_digest": "wait_fix",
        "log_path": log_rel,
    }
    tracker = RepairTracker(
        error_signature=sig,
        same_error_count=same_count,
        no_progress_rounds=prev.no_progress_rounds,
        last_code_digest=prev.last_code_digest,
        history=(*prev.history, entry),
    )
    next_sub = reset_sub_phase if reset_sub_phase is not None else state.sub_phase
    tripped = same_count >= MAX_SAME_ERROR_RETRIES
    updated = replace(
        state,
        status=RunStatus.HANDOVER if tripped else RunStatus.ACTIVE,
        sub_phase=next_sub,
        repair=tracker,
        active_ticket=None if (tripped or reset_sub_phase is not None) else state.active_ticket,
    )
    ticket = _build_wait_fix_ticket(
        updated, log_rel, len(report.items), same_count, tripped=tripped
    )
    return updated, ticket


def _build_wait_fix_ticket(
    state: SessionState,
    log_rel: str,
    issue_count: int,
    same_count: int,
    *,
    tripped: bool,
) -> DispatchTicket:
    handoff = f".workflow_loop/runs/{state.run_id}/handoff.md"
    if tripped:
        summary = (
            f"同一核验问题连续出现 {same_count}/{MAX_SAME_ERROR_RETRIES} 次，"
            f"已自动熔断停机交你接手；完整报错见 {log_rel}。"
        )
        return DispatchTicket(
            action="handover",
            run_id=state.run_id,
            current_node=state.current_node,
            sub_phase=state.sub_phase,
            summary=summary,
            next_cli="workflow next --resume --json",
            handoff_path=handoff,
            error_log_path=log_rel,
        )
    summary = (
        f"程序核验发现 {issue_count} 项问题"
        f"（同错第 {same_count}/{MAX_SAME_ERROR_RETRIES} 次），"
        f"请按 {log_rel} 修正后再跑 workflow next。"
    )
    return DispatchTicket(
        action="wait_fix",
        run_id=state.run_id,
        current_node=state.current_node,
        sub_phase=state.sub_phase,
        summary=summary,
        next_cli="workflow next --json",
        handoff_path=handoff,
        error_log_path=log_rel,
    )


def clear_wait_fix_error(root: Path, state: SessionState, log_name: str) -> SessionState:
    """Remove resolved wait-fix log and restore any active Class-B repair context."""
    log_rel = f".workflow_loop/runs/{state.run_id}/errors/{log_name}"
    log_path = root / log_rel
    if not log_path.is_file():
        return state
    log_path.unlink()
    last_log = state.repair.history[-1].get("log_path", "") if state.repair.history else ""
    if last_log and last_log != log_rel:
        return state
    if state.repair.same_error_count == 0 and not state.repair.error_signature:
        return state
    return replace(state, repair=_restore_class_b_repair(state.repair))


def _restore_class_b_repair(repair: RepairTracker) -> RepairTracker:
    if not repair.last_code_digest:
        return RepairTracker(history=repair.history)
    sig, same_count = _recover_last_class_b_signature(repair.history)
    return RepairTracker(
        error_signature=sig,
        same_error_count=same_count,
        no_progress_rounds=repair.no_progress_rounds,
        last_code_digest=repair.last_code_digest,
        history=repair.history,
    )


def _recover_last_class_b_signature(history: tuple[dict[str, str], ...]) -> tuple[str, int]:
    class_b_entries = [e for e in history if e.get("code_digest") != "wait_fix"]
    if not class_b_entries:
        return "", 0
    latest = class_b_entries[-1]
    sig = latest.get("signature", "")
    if not sig:
        return "", 0
    stored = latest.get("same_count", "")
    if stored.isdigit() and int(stored) > 0:
        return sig, int(stored)
    count = 0
    for entry in reversed(class_b_entries):
        if entry.get("signature", "") != sig:
            break
        count += 1
    return sig, count
