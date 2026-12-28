"""Explicit upstream return dry-run preview and scoped ID-based partial invalidation."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import RunStatus, SessionState, StrategyId
from workflow_loop.domains.ledger.impl_gate import refresh_hard_lock_paths
from workflow_loop.engine.session import append_journal, load_active_session, save_session

NODE_ORDER: tuple[str, ...] = (
    "init_design",
    "spec",
    "ac",
    "impl",
    "test_plan",
    "test_run",
    "regression",
    "doc_sync",
    "final_accept",
)

_GATE_OWNER_NODE: dict[str, str] = {
    "init_entries": "init_design",
    "init_baseline": "init_design",
    "design": "spec",
    "ac": "ac",
    "test_plan": "test_plan",
    "final": "final_accept",
}

_RETURN_ENTRY_SUB_PHASE: dict[str, str] = {
    "init_design": "dispatch_explore",
    "spec": "co_create_spec",
    "ac": "dispatch_draft_ac",
    "impl": "dispatch_impl",
    "test_plan": "dispatch_review_tests",
    "test_run": "dispatch_write_tests",
    "regression": "run_regression",
    "doc_sync": "dispatch_doc_sync",
    "final_accept": "wait_confirm_final",
}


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
    kept_gates = filter_confirmed_gates_before(state.confirmed_gates, target_node)
    next_sub = _entry_sub_phase_for_return(target_node, state.strategy)
    next_slice = _reset_slice_for_return(run_dir, target_node, state.current_slice_id)
    if state.current_node == "doc_sync" and NODE_ORDER.index(target_node) > NODE_ORDER.index("ac"):
        refresh_hard_lock_paths(
            project_root, run_dir / "hard_lock_snapshot.json", ("spec/tech/总架构.md",)
        )
    updated = replace(
        state,
        status=RunStatus.ACTIVE,
        current_node=target_node,
        sub_phase=next_sub,
        current_slice_id=next_slice,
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
    scope_set = _expand_scope_ids(run_dir, scope_ids)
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
    scope_set = _expand_scope_ids(run_dir, scope_ids)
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


def _expand_scope_ids(run_dir: Path, scope_ids: tuple[str, ...]) -> set[str]:
    if not scope_ids or "ALL" in scope_ids:
        return {"ALL"}
    expanded = set(scope_ids)
    _expand_bugs_to_acs(run_dir / "acceptance.json", expanded)
    _expand_acs_to_tcs(run_dir / "test_plan.json", expanded)
    return expanded


def _expand_bugs_to_acs(ac_path: Path, expanded: set[str]) -> None:
    if not ac_path.is_file():
        return
    rows = cast(list[dict[str, object]], read_json_object(ac_path).get("criteria", []))
    for row in rows:
        bug_id = str(row.get("bug_id", "")).strip()
        ac_id = str(row.get("ac_id", "")).strip()
        if bug_id and ac_id and _matches_scope(bug_id, expanded):
            expanded.add(ac_id)


def _expand_acs_to_tcs(plan_path: Path, expanded: set[str]) -> None:
    if not plan_path.is_file():
        return
    cases = cast(list[dict[str, object]], read_json_object(plan_path).get("test_cases", []))
    for tc in cases:
        tc_id = str(tc.get("tc_id", "")).strip()
        ac_ids = [str(x).strip() for x in cast(list[object], tc.get("ac_ids", []))]
        if tc_id and any(_matches_scope(ac_id, expanded) for ac_id in ac_ids):
            expanded.add(tc_id)


def _matches_scope(item_id: str, scope_set: set[str]) -> bool:
    if not scope_set or "ALL" in scope_set:
        return True
    return any(
        item_id == s or item_id.startswith(f"{s}-") or item_id.startswith(f"{s}:")
        for s in scope_set
    )


def _entry_sub_phase_for_return(target_node: str, strategy: StrategyId) -> str:
    if target_node == "ac" and strategy == StrategyId.BUGFIX:
        return "dispatch_reproduce_bug"
    return _RETURN_ENTRY_SUB_PHASE.get(target_node, "entry")


def _reset_slice_for_return(run_dir: Path, target_node: str, current_slice_id: str) -> str:
    target_idx = NODE_ORDER.index(target_node)
    impl_idx = NODE_ORDER.index("impl")
    if target_idx < impl_idx:
        return ""
    if target_idx > impl_idx:
        return current_slice_id
    tasks_path = run_dir / "tasks.json"
    if tasks_path.is_file():
        slices = cast(list[dict[str, object]], read_json_object(tasks_path).get("slices", []))
        if slices and slices[0].get("slice_id"):
            return str(slices[0]["slice_id"])
    return "S01"


def filter_confirmed_gates_before(gates: tuple[str, ...], target_node: str) -> tuple[str, ...]:
    """Keep only confirmed gates owned by nodes strictly earlier than target_node."""
    if target_node not in NODE_ORDER:
        return gates
    target_idx = NODE_ORDER.index(target_node)
    return tuple(
        g
        for g in gates
        if (owner := _GATE_OWNER_NODE.get(g)) is not None and NODE_ORDER.index(owner) < target_idx
    )
