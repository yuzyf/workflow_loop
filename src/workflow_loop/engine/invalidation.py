"""Explicit upstream return dry-run preview and scoped ID-based partial invalidation."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import RunStatus, SessionState
from workflow_loop.engine.session import append_journal, load_active_session, save_session

NODE_ORDER: tuple[str, ...] = (
    "init_design",
    "spec",
    "ac",
    "impl",
    "review",
    "test_plan",
    "test_run",
    "doc_sync",
    "final_accept",
)


@dataclass(frozen=True, slots=True)
class ReturnPreview:
    """Six-item impact preview required before executing an upstream return."""

    problem: str
    evidence: str
    target_node: str
    affected_scope: tuple[str, ...]
    will_invalidate: tuple[str, ...]
    will_preserve: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Serialize six-item preview for transparent user confirmation."""
        return {
            "problem": self.problem,
            "evidence": self.evidence,
            "target_node": self.target_node,
            "affected_scope": list(self.affected_scope),
            "will_invalidate": list(self.will_invalidate),
            "will_preserve": list(self.will_preserve),
        }


def preview_return(
    project_root: Path,
    target_node: str,
    scope_ids: tuple[str, ...],
    reason: str,
) -> ReturnPreview:
    """Validate target strictly precedes current node and compute 6-item impact without writes."""
    state = load_active_session(project_root)
    _validate_return_target(state, target_node, reason)
    run_dir = project_root.resolve() / ".workflow_loop/runs" / state.run_id
    invalidated, preserved = _compute_scoped_impact(run_dir, state, target_node, scope_ids)
    return ReturnPreview(
        problem=reason.strip(),
        evidence=f"当前环节 {state.current_node}/{state.sub_phase} -> 申请退回 {target_node}",
        target_node=target_node,
        affected_scope=scope_ids,
        will_invalidate=invalidated,
        will_preserve=preserved,
    )


def apply_return(
    project_root: Path,
    target_node: str,
    scope_ids: tuple[str, ...],
    reason: str,
) -> tuple[SessionState, ReturnPreview]:
    """Invalidate directly scoped evidence while keeping unrelated evidence and first baseline."""
    preview = preview_return(project_root, target_node, scope_ids, reason)
    state = load_active_session(project_root)
    run_dir = project_root.resolve() / ".workflow_loop/runs" / state.run_id
    _invalidate_scoped_ledgers(run_dir, scope_ids)
    target_idx = NODE_ORDER.index(target_node)
    kept_gates = _filter_confirmed_gates(state.confirmed_gates, target_idx)
    updated = replace(
        state,
        status=RunStatus.ACTIVE,
        current_node=target_node,
        sub_phase="entry",
        confirmed_gates=kept_gates,
        active_ticket=None,
    )
    save_session(project_root, updated)
    append_journal(
        run_dir,
        "return_upstream",
        {
            "from_node": state.current_node,
            "to_node": target_node,
            "scope": list(scope_ids),
            "reason": reason.strip(),
        },
    )
    return updated, preview


def _validate_return_target(state: SessionState, target_node: str, reason: str) -> None:
    if not reason.strip():
        raise WorkflowError("RETURN_REASON_EMPTY", "退回上游必须写明具体原因 --reason")
    if target_node not in NODE_ORDER:
        raise WorkflowError("RETURN_TARGET_INVALID", f"非法退回目标环节：{target_node}")
    if state.current_node not in NODE_ORDER:
        raise WorkflowError("RETURN_NOT_SUPPORTED", f"当前环节 {state.current_node} 不支持研发退回")
    if NODE_ORDER.index(target_node) >= NODE_ORDER.index(state.current_node):
        raise WorkflowError(
            "RETURN_NOT_EARLIER",
            f"退回目标 {target_node} 必须严格早于当前环节 {state.current_node}",
            "当前状态保持不变",
        )


def _compute_scoped_impact(
    run_dir: Path,
    state: SessionState,
    target_node: str,
    scope_ids: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    scope_set = set(scope_ids)
    invalidated: list[str] = [f"环节进度回拨至 {target_node}"]
    preserved: list[str] = []
    if state.impl_entry_baseline_id:
        preserved.append(f"永久保留首次写码前不可变基线（{state.impl_entry_baseline_id}）")
    passes_path = run_dir / "test_runs/active_passes.json"
    if passes_path.is_file():
        passes = cast(dict[str, object], read_json_object(passes_path).get("passes", {}))
        for tc_id in sorted(passes):
            if _matches_scope(tc_id, scope_set):
                invalidated.append(f"作废受影响测试通过记录：{tc_id}")
            else:
                preserved.append(f"保留无关测试通过记录：{tc_id}")
    rec_path = run_dir / "acceptance_records.json"
    if rec_path.is_file():
        recs = cast(dict[str, object], read_json_object(rec_path).get("records", {}))
        for ac_id in sorted(recs):
            if _matches_scope(ac_id, scope_set):
                invalidated.append(f"作废受影响人工验收记录：{ac_id}")
            else:
                preserved.append(f"保留无关人工验收记录：{ac_id}")
    return tuple(invalidated), tuple(preserved)


def _invalidate_scoped_ledgers(run_dir: Path, scope_ids: tuple[str, ...]) -> None:
    scope_set = set(scope_ids)
    passes_path = run_dir / "test_runs/active_passes.json"
    if passes_path.is_file():
        data = read_json_object(passes_path)
        passes = {
            k: v
            for k, v in cast(dict[str, object], data.get("passes", {})).items()
            if not _matches_scope(k, scope_set)
        }
        atomic_write_json(passes_path, {"schema_version": 2, "passes": passes})
    rec_path = run_dir / "acceptance_records.json"
    if rec_path.is_file():
        data = read_json_object(rec_path)
        recs = {
            k: v
            for k, v in cast(dict[str, object], data.get("records", {})).items()
            if not _matches_scope(k, scope_set)
        }
        atomic_write_json(rec_path, {"schema_version": 2, "records": recs})


def _matches_scope(item_id: str, scope_set: set[str]) -> bool:
    if not scope_set or "ALL" in scope_set:
        return True
    return any(
        item_id == s or item_id.startswith(f"{s}-") or item_id.startswith(f"{s}:")
        for s in scope_set
    )


def _filter_confirmed_gates(gates: tuple[str, ...], target_idx: int) -> tuple[str, ...]:
    gate_node_idx = {
        "init_entries": 0,
        "init_baseline": 0,
        "design": 1,
        "ac": 2,
        "test_plan": 5,
        "final": 8,
    }
    return tuple(g for g in gates if gate_node_idx.get(g, 99) < target_idx)
