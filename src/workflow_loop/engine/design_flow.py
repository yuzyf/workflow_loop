"""Upstream workflow phase drivers: init_design, spec verification/challenge, ac, and gate guard."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity, WorkflowError
from workflow_loop.core.models import (
    DispatchTicket,
    GateId,
    PermissionTier,
    RoleId,
    RunStatus,
    SessionState,
    StrategyId,
)
from workflow_loop.core.ports import VcsPort
from workflow_loop.core.project_rules import resolve_role_standards
from workflow_loop.domains.ledger.acceptance import (
    check_bug_reproduce_coverage,
    collect_affected_rule_anchors,
    verify_acceptance_criteria,
    verify_spec_challenge,
)
from workflow_loop.domains.ledger.artifacts import verify_ticketed_json_artifact
from workflow_loop.domains.spec_checker.drawio_checker import check_drawio_directory
from workflow_loop.domains.spec_checker.link_checker import check_spec_links_and_coverage
from workflow_loop.domains.spec_checker.product_boundary import check_product_boundary
from workflow_loop.domains.spec_checker.section_checker import check_spec_required_sections
from workflow_loop.engine.dispatcher import WorkOrderRequest, issue_subagent_work_order
from workflow_loop.engine.repair import clear_wait_fix_error, record_wait_fix_failure
from workflow_loop.engine.session import save_session


def run_all_spec_static_checks(root: Path) -> CheckReport:
    """Run all 4 deterministic design checks: drawio, product boundary, links, core sections."""
    items: list[DiagnosticItem] = []
    items.extend(check_drawio_directory(root).items)
    items.extend(check_product_boundary(root).items)
    items.extend(check_spec_links_and_coverage(root).items)
    items.extend(check_spec_required_sections(root).items)
    return CheckReport(check_name="spec_all_checks", items=tuple(items))


def step_init_design(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
) -> DispatchTicket:
    """Drive legacy-repo design initialization: explore -> confirm entries -> baseline checks."""
    if state.sub_phase == "wait_confirm_init_entries":
        return _wait_ticket(state, "init_entries", "请确认老项目摸底入口清单与目录归属。")
    if state.sub_phase == "wait_confirm_init_baseline":
        return _wait_ticket(state, "init_baseline", "双层设计基线校验通过，请确认老仓设计基线。")
    if state.sub_phase == "draft_baseline":
        return _check_init_baseline(root, state)
    return _step_init_explore(root, run_dir, state, vcs)


def _step_init_explore(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
) -> DispatchTicket:
    out_rel = f".workflow_loop/runs/{state.run_id}/explore_report.json"
    if state.active_ticket is None:
        req = WorkOrderRequest(
            prompt_id="role.explorer.scan",
            role=RoleId.EXPLORER,
            permission=PermissionTier.READONLY,
            variables={
                "project_root": str(root),
                "scope_hint": "全仓入口与核心模块摸底",
                "output_path": out_rel,
            },
            expected_output_path=out_rel,
            retry_error_log=f".workflow_loop/runs/{state.run_id}/errors/explore_check.log",
        )
        _, ticket = issue_subagent_work_order(root, state, req, vcs)
        return ticket
    err = _verify_readonly_artifact(
        root, state, run_dir / "explore_report.json", "explore_report", vcs
    )
    if err is not None:
        return _persist_wait_fix(root, state, "explore_check.log", err, "dispatch_explore")
    cleaned = clear_wait_fix_error(root, state, "explore_check.log")
    updated = replace(cleaned, sub_phase="wait_confirm_init_entries", active_ticket=None)
    save_session(root, updated)
    return _wait_ticket(updated, "init_entries", "老仓摸底完成，请确认入口与归属清单。")


def _check_init_baseline(root: Path, state: SessionState) -> DispatchTicket:
    report = run_all_spec_static_checks(root)
    if not report.passed:
        return _persist_wait_fix(root, state, "init_baseline_check.log", report)
    cleaned = clear_wait_fix_error(root, state, "init_baseline_check.log")
    updated = replace(cleaned, sub_phase="wait_confirm_init_baseline", active_ticket=None)
    save_session(root, updated)
    return _wait_ticket(updated, "init_baseline", "老仓双层设计基线与流程图已过校验，请确认。")


def step_spec(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
) -> DispatchTicket:
    """Drive spec verification and readonly design critic before stop-1 (design)."""
    if state.sub_phase == "wait_confirm_design":
        return _wait_ticket(
            state, "design", "双层设计、流程图与只读挑刺已全通过，请确认停车①定稿。"
        )
    if state.sub_phase == "verify_spec_challenge" and state.active_ticket is not None:
        return _verify_challenge_step(root, run_dir, state, vcs)
    report = run_all_spec_static_checks(root)
    if not report.passed:
        return _persist_wait_fix(root, state, "spec_static_check.log", report)
    cleaned = clear_wait_fix_error(root, state, "spec_static_check.log")
    flows = sorted(p.relative_to(root).as_posix() for p in (root / "spec/flows").glob("*.drawio"))
    out_rel = f".workflow_loop/runs/{state.run_id}/spec_challenge.json"
    req = WorkOrderRequest(
        prompt_id="role.spec_challenger.audit",
        role=RoleId.DESIGN_CRITIC,
        permission=PermissionTier.READONLY,
        variables={
            "spec_dir": "spec/",
            "flow_paths": ", ".join(flows),
            "output_path": out_rel,
        },
        expected_output_path=out_rel,
        extra_standards=resolve_role_standards("role.spec_challenger.audit", root),
        retry_error_log=f".workflow_loop/runs/{state.run_id}/errors/spec_challenge.log",
    )
    next_state = replace(cleaned, sub_phase="verify_spec_challenge")
    _, ticket = issue_subagent_work_order(root, next_state, req, vcs)
    return ticket


def _verify_challenge_step(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
) -> DispatchTicket:
    ticket = state.active_ticket
    assert ticket is not None
    after = vcs.compute_tree_digest(root)
    rep = verify_spec_challenge(
        run_dir / "spec_challenge.json", ticket.ticket_id, ticket.before_tree_digest, after
    )
    if not rep.passed:
        return _persist_wait_fix(root, state, "spec_challenge.log", rep, "co_create_spec")
    cleaned = clear_wait_fix_error(root, state, "spec_challenge.log")
    updated = replace(cleaned, sub_phase="wait_confirm_design", active_ticket=None)
    save_session(root, updated)
    return _wait_ticket(updated, "design", "双层设计、流程图与只读挑刺全部通过，请拍板停车①定稿。")


def step_ac(
    root: Path,
    run_dir: Path,
    state: SessionState,
    vcs: VcsPort,
) -> DispatchTicket:
    """Drive bug reproduction (bugfix) and independent QA AC drafting before stop-2 (ac)."""
    if state.sub_phase == "wait_confirm_ac":
        return _wait_ticket(state, "ac", "验收标准已通过五类硬校验，请拍板停车②定死标准。")
    if state.sub_phase == "dispatch_reproduce_bug":
        return _step_reproduce_bug(root, run_dir, state, vcs)
    return _step_draft_ac(root, run_dir, state, vcs)


def _step_reproduce_bug(
    root: Path, run_dir: Path, state: SessionState, vcs: VcsPort
) -> DispatchTicket:
    out_rel = f".workflow_loop/runs/{state.run_id}/bug_reproduce.json"
    if state.active_ticket is None:
        req = WorkOrderRequest(
            prompt_id="role.bugfix.reproduce",
            role=RoleId.EXPLORER,
            permission=PermissionTier.READONLY,
            variables={
                "bug_list_json": json.dumps(list(state.bug_ids), ensure_ascii=False),
                "spec_dir": "spec/",
                "output_path": out_rel,
            },
            expected_output_path=out_rel,
            retry_error_log=f".workflow_loop/runs/{state.run_id}/errors/bug_reproduce.log",
        )
        _, ticket = issue_subagent_work_order(root, state, req, vcs)
        return ticket
    rep_path = run_dir / "bug_reproduce.json"
    err = _verify_readonly_artifact(root, state, rep_path, "bug_reproduce", vcs)
    if err is not None:
        return _persist_wait_fix(root, state, "bug_reproduce.log", err, "dispatch_reproduce_bug")
    cov_rep, rule_change_ids = check_bug_reproduce_coverage(rep_path, state.bug_ids)
    if not cov_rep.passed:
        return _persist_wait_fix(
            root, state, "bug_reproduce.log", cov_rep, "dispatch_reproduce_bug"
        )
    cleaned = clear_wait_fix_error(root, state, "bug_reproduce.log")
    if rule_change_ids:
        return _halt_rule_change(root, cleaned, rule_change_ids)
    updated = replace(cleaned, sub_phase="dispatch_draft_ac", active_ticket=None)
    save_session(root, updated)
    return _step_draft_ac(root, run_dir, updated, vcs)


def _halt_rule_change(
    root: Path, state: SessionState, rule_change_ids: tuple[str, ...]
) -> DispatchTicket:
    halted = replace(state, status=RunStatus.HANDOVER, active_ticket=None)
    save_session(root, halted)
    return DispatchTicket(
        action="handover",
        run_id=halted.run_id,
        current_node=halted.current_node,
        sub_phase=halted.sub_phase,
        summary=(
            f"复现确认 {', '.join(rule_change_ids)} 需要修改已定稿产品规则，"
            "已阻断修缺陷流程，请改走 product_change（改产品）路线。"
        ),
        next_cli="workflow abort --dry-run --json",
        handoff_path=f".workflow_loop/runs/{halted.run_id}/handoff.md",
    )


def _step_draft_ac(root: Path, run_dir: Path, state: SessionState, vcs: VcsPort) -> DispatchTicket:
    out_rel = f".workflow_loop/runs/{state.run_id}/acceptance.json"
    base_id = state.start_baseline_id
    baseline_dir = run_dir / "baseline" / base_id if base_id else None
    required_anchors = collect_affected_rule_anchors(
        root, baseline_dir, include_all_when_unchanged=state.strategy != StrategyId.BUGFIX
    )
    if state.active_ticket is None:
        affected_text = ", ".join(required_anchors) if required_anchors else "全部受影响功能规则"
        req = WorkOrderRequest(
            prompt_id="role.qa.draft_ac",
            role=RoleId.QA,
            permission=PermissionTier.READONLY,
            variables={
                "spec_dir": "spec/",
                "affected_rules": affected_text,
                "bug_ids": ", ".join(state.bug_ids) if state.bug_ids else "无",
                "output_path": out_rel,
            },
            expected_output_path=out_rel,
            retry_error_log=f".workflow_loop/runs/{state.run_id}/errors/ac_check.log",
        )
        _, ticket = issue_subagent_work_order(root, state, req, vcs)
        return ticket
    active = state.active_ticket
    after = vcs.compute_tree_digest(root)
    rep = verify_acceptance_criteria(
        root,
        run_dir / "acceptance.json",
        active.ticket_id,
        active.before_tree_digest,
        after,
        required_rule_anchors=required_anchors,
        required_bug_ids=state.bug_ids,
    )
    if not rep.passed:
        return _persist_wait_fix(root, state, "ac_check.log", rep, "dispatch_draft_ac")
    cleaned = clear_wait_fix_error(root, state, "ac_check.log")
    updated = replace(cleaned, sub_phase="wait_confirm_ac", active_ticket=None)
    save_session(root, updated)
    return _wait_ticket(updated, "ac", "验收标准通过全部校验，请审阅并确认停车②。")


def verify_gate_preconditions(
    root: Path,
    run_dir: Path,
    state: SessionState,
    gate: GateId,
) -> None:
    """Enforce that CLI confirmations cannot bypass required static checks or artifacts."""
    required_phase = {
        GateId.DESIGN: ("wait_confirm_design", "spec_challenge.json"),
        GateId.AC: ("wait_confirm_ac", "acceptance.json"),
        GateId.TEST_PLAN: ("wait_confirm_test_plan", "test_plan.json"),
        GateId.FINAL: ("wait_confirm_final", "report.md"),
        GateId.INIT_ENTRIES: ("wait_confirm_init_entries", "explore_report.json"),
        GateId.INIT_BASELINE: ("wait_confirm_init_baseline", ""),
    }
    if gate not in required_phase:
        return
    expected_sub, artifact_name = required_phase[gate]
    if state.sub_phase != expected_sub:
        raise WorkflowError(
            "GATE_PRECONDITION_UNMET",
            f"尚未完成 {gate.value} 前置核验（当前 {state.sub_phase}，需为 {expected_sub}）",
            "请先执行 workflow next --json 完成程序校验与只读审阅后再确认",
        )
    if artifact_name and not (run_dir / artifact_name).is_file():
        raise WorkflowError("GATE_ARTIFACT_MISSING", f"缺少关卡前置产物：{artifact_name}")
    if gate in {GateId.DESIGN, GateId.INIT_BASELINE}:
        rep = run_all_spec_static_checks(root)
        if not rep.passed:
            raise WorkflowError("GATE_SPEC_INVALID", f"设计文档或流程图未通过复检：{rep.to_dict()}")


def _verify_readonly_artifact(
    root: Path,
    state: SessionState,
    artifact_path: Path,
    schema_base: str,
    vcs: VcsPort,
) -> CheckReport | None:
    ticket = state.active_ticket
    assert ticket is not None
    items: list[DiagnosticItem] = []
    after_digest = vcs.compute_tree_digest(root)
    if after_digest != ticket.before_tree_digest:
        items.append(
            DiagnosticItem(
                code=f"{schema_base.upper()}_REPO_MUTATED",
                severity=DiagnosticSeverity.ERROR,
                location=artifact_path.name,
                expected="只读专家执行期间仓库零改动",
                actual=f"目录指纹变更：{ticket.before_tree_digest[:12]} -> {after_digest[:12]}",
                evidence=f"{artifact_path.name}: 目录指纹变更",
                impact="只读产物核验未通过，阻断推进",
                next_action="按当前派活单重新产出后重试 workflow next --json",
            )
        )
    artifact_rep = verify_ticketed_json_artifact(
        artifact_path,
        f"{schema_base}.schema.json",
        ticket.ticket_id,
        check_name=schema_base,
        missing_code=f"{schema_base.upper()}_MISSING",
        impact="只读产物核验未通过，阻断推进",
        next_action="按当前派活单重新产出后重试 workflow next --json",
    )
    items.extend(artifact_rep.items)
    return None if not items else CheckReport(check_name=schema_base, items=tuple(items))


def _persist_wait_fix(
    root: Path,
    state: SessionState,
    log_name: str,
    report: CheckReport,
    reset_sub_phase: str | None = None,
) -> DispatchTicket:
    updated, ticket = record_wait_fix_failure(
        root, state, log_name, report, reset_sub_phase=reset_sub_phase
    )
    save_session(root, updated)
    return ticket


def _wait_ticket(state: SessionState, stop_id: str, summary: str) -> DispatchTicket:
    return DispatchTicket(
        action="wait_confirm",
        run_id=state.run_id,
        current_node=state.current_node,
        sub_phase=state.sub_phase,
        summary=summary,
        next_cli=f"workflow confirm --gate {stop_id} --json",
        stop_id=stop_id,
        handoff_path=f".workflow_loop/runs/{state.run_id}/handoff.md",
    )
