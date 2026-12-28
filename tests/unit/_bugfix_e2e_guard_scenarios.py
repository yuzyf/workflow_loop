"""Scenario helpers for Class-B breaker, hard-lock snapshot, and shared artifact contracts."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from tests.unit._bugfix_e2e_helpers import (
    FailGateProc,
    cli_json,
    install_project,
    make_repair_report,
    seed_acceptance,
    write_two_rule_specs,
)

from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.atomic_io import atomic_write_json
from workflow_loop.core.errors import CheckReport
from workflow_loop.core.models import GateId, RunStatus, StrategyId
from workflow_loop.domains.ledger.artifacts import verify_ticketed_json_artifact
from workflow_loop.domains.ledger.impl_gate import collect_changes
from workflow_loop.engine.invalidation import apply_return
from workflow_loop.engine.repair import clear_wait_fix_error, record_wait_fix_failure
from workflow_loop.engine.session import load_active_session, save_session
from workflow_loop.engine.state_machine import advance_next, confirm_gate, start_run


def verify_class_b_counters_and_breaker(tmp_path: Path) -> None:
    """Verify clear_wait_fix_error preserves Class-B counters and still trips breaker."""
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    install_project(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("X = 1\n", encoding="utf-8")
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    seed_acceptance(run_dir, [{"ac_id": "AC-01", "mode": "auto"}])
    confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("src/a.py",))

    _verify_plain_wait_fix_reset(tmp_path, run_dir)
    _verify_same_error_class_b_breaker(tmp_path, run_dir, vcs)
    _verify_no_progress_class_b_breaker(tmp_path, run_dir, vcs)
    _verify_legacy_history_counter_recovery(tmp_path, run_dir, state.run_id)


def _verify_plain_wait_fix_reset(tmp_path: Path, run_dir: Path) -> None:
    plain_state = load_active_session(tmp_path)
    wf_state, _ = record_wait_fix_failure(
        tmp_path,
        plain_state,
        "impl_plan.log",
        verify_ticketed_json_artifact(
            run_dir / "missing.json",
            "repair_report.schema.json",
            "tk-x",
            check_name="plain",
            missing_code="MISSING",
            impact="i",
            next_action="n",
        ),
    )
    cleared = clear_wait_fix_error(tmp_path, wf_state, "impl_plan.log")
    assert cleared.repair.same_error_count == 0 and cleared.repair.error_signature == ""


def _submit_bad_then_fixed_report(
    tmp_path: Path,
    run_dir: Path,
    vcs: InPlaceBaselineVcs,
    proc: FailGateProc,
    bad_ticket: str,
) -> str:
    atomic_write_json(run_dir / "repair_report.json", make_repair_report(bad_ticket, "错误票据"))
    wf = advance_next(tmp_path, vcs, proc)
    assert wf.action == "wait_fix" and wf.error_log_path.endswith("errors/repair_check.log")
    retry_ticket = advance_next(tmp_path, vcs, proc)
    atomic_write_json(
        run_dir / "repair_report.json",
        make_repair_report(retry_ticket.ticket_id, "修正报告但未改码"),
    )
    return retry_ticket.ticket_id


def _verify_same_error_class_b_breaker(
    tmp_path: Path, run_dir: Path, vcs: InPlaceBaselineVcs
) -> None:
    save_session(
        tmp_path,
        replace(
            load_active_session(tmp_path),
            current_node="impl",
            sub_phase="run_quality_gates",
            active_ticket=None,
        ),
    )
    fail_proc = FailGateProc(["AssertionError: same-bug"])
    t_b1 = advance_next(tmp_path, vcs, fail_proc)
    assert t_b1.action == "dispatch_subagent" and t_b1.role == "implementer"
    s_b1 = load_active_session(tmp_path)
    assert s_b1.repair.same_error_count == 1 and s_b1.repair.no_progress_rounds == 0
    orig_digest = s_b1.repair.last_code_digest
    assert orig_digest

    _submit_bad_then_fixed_report(tmp_path, run_dir, vcs, fail_proc, "tk-wrong")
    t_b2 = advance_next(tmp_path, vcs, fail_proc)
    assert t_b2.action == "dispatch_subagent"
    s_b2 = load_active_session(tmp_path)
    assert (
        s_b2.repair.same_error_count == 2
        and s_b2.repair.no_progress_rounds == 1
        and s_b2.repair.last_code_digest == orig_digest
    )

    _submit_bad_then_fixed_report(tmp_path, run_dir, vcs, fail_proc, "tk-wrong-2")
    halted = advance_next(tmp_path, vcs, fail_proc)
    assert halted.action == "handover" and "熔断" in halted.summary
    final_s = load_active_session(tmp_path)
    assert final_s.status == RunStatus.HANDOVER
    assert final_s.repair.same_error_count == 3 and final_s.repair.no_progress_rounds == 2


def _verify_no_progress_class_b_breaker(
    tmp_path: Path, run_dir: Path, vcs: InPlaceBaselineVcs
) -> None:
    cur = load_active_session(tmp_path)
    save_session(
        tmp_path,
        replace(
            cur,
            status=RunStatus.ACTIVE,
            current_node="impl",
            sub_phase="run_quality_gates",
            active_ticket=None,
            repair=cur.repair.__class__(),
        ),
    )
    diff_proc = FailGateProc(["Err-A", "Err-B", "Err-C"])
    assert advance_next(tmp_path, vcs, diff_proc).action == "dispatch_subagent"
    _submit_bad_then_fixed_report(tmp_path, run_dir, vcs, diff_proc, "tk-bad-np")
    t_np2 = advance_next(tmp_path, vcs, diff_proc)
    assert t_np2.action == "dispatch_subagent"
    assert load_active_session(tmp_path).repair.no_progress_rounds == 1
    atomic_write_json(
        run_dir / "repair_report.json",
        make_repair_report(t_np2.ticket_id, "二次提交仍不改代码", root_cause="定位到错误根因"),
    )
    np_halted = advance_next(tmp_path, vcs, diff_proc)
    assert np_halted.action == "handover"
    assert load_active_session(tmp_path).repair.no_progress_rounds == 2


def _verify_legacy_history_counter_recovery(tmp_path: Path, run_dir: Path, run_id: str) -> None:
    legacy_log = run_dir / "errors/repair_check.log"
    legacy_log.parent.mkdir(parents=True, exist_ok=True)
    legacy_log.write_text("{}", encoding="utf-8")
    cur = load_active_session(tmp_path)
    legacy_state = replace(
        cur,
        repair=cur.repair.__class__(
            error_signature="sig-wf",
            same_error_count=1,
            no_progress_rounds=1,
            last_code_digest="d-legacy",
            history=(
                {"signature": "sig-b", "code_digest": "d-legacy", "log_path": "logs/e1.log"},
                {"signature": "sig-b", "code_digest": "d-legacy", "log_path": "logs/e2.log"},
                {
                    "signature": "sig-wf",
                    "code_digest": "wait_fix",
                    "log_path": f".workflow_loop/runs/{run_id}/errors/repair_check.log",
                },
            ),
        ),
    )
    restored = clear_wait_fix_error(tmp_path, legacy_state, "repair_check.log")
    assert restored.repair.error_signature == "sig-b" and restored.repair.same_error_count == 2
    assert (
        restored.repair.no_progress_rounds == 1 and restored.repair.last_code_digest == "d-legacy"
    )


def verify_hard_lock_missing_snapshot_and_final_tamper(tmp_path: Path) -> None:
    """Verify missing hard_lock_snapshot fails closed and final_accept tamper is caught."""
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    install_project(tmp_path)
    write_two_rule_specs(tmp_path, final_tech=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("X = 1\n", encoding="utf-8")
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs, keep_spec=True)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    seed_acceptance(run_dir, [{"ac_id": "AC-01", "mode": "auto"}])
    locked, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("src/a.py",))

    snap_path = run_dir / "hard_lock_snapshot.json"
    assert snap_path.is_file()
    snap_path.unlink()
    seed_acceptance(run_dir, [{"ac_id": "AC-01", "mode": "manual"}])
    _, miss_snap_rep = collect_changes(
        tmp_path,
        run_dir / "baseline/impl_entry_baseline",
        run_dir / "changes.json",
        vcs,
        locked.hard_locked_paths,
    )
    assert not miss_snap_rep.passed
    assert any(
        i.code == "HARD_LOCK_VIOLATED" and "hard_lock_snapshot.json" in i.actual
        for i in miss_snap_rep.items
    )

    _, fallback_ok = collect_changes(
        tmp_path,
        run_dir / "baseline/impl_entry_baseline",
        run_dir / "changes.json",
        vcs,
        ("spec/产品总说明.md",),
    )
    assert fallback_ok.passed
    _verify_final_accept_return_tamper(tmp_path, run_dir, vcs, os_rt)


def _verify_final_accept_return_tamper(
    tmp_path: Path, run_dir: Path, vcs: InPlaceBaselineVcs, os_rt: LocalOsRuntime
) -> None:
    apply_return(tmp_path, "ac", ("ALL",), "重建快照基线")
    seed_acceptance(run_dir, [{"ac_id": "AC-01", "mode": "auto"}])
    locked_again, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("src/a.py",))
    save_session(
        tmp_path, replace(locked_again, current_node="final_accept", sub_phase="wait_confirm_final")
    )
    (tmp_path / "spec/tech/总架构.md").write_text(
        (tmp_path / "spec/tech/总架构.md").read_text(encoding="utf-8") + "\n终验等待期非法私改\n",
        encoding="utf-8",
    )
    ret_from_final, _ = apply_return(tmp_path, "impl", ("ALL",), "终验发现问题退回实施")
    _, final_tamper_rep = collect_changes(
        tmp_path,
        run_dir / "baseline/impl_entry_baseline",
        run_dir / "changes.json",
        vcs,
        ret_from_final.hard_locked_paths,
    )
    assert not final_tamper_rep.passed
    assert any(
        i.code == "HARD_LOCK_VIOLATED" and i.location == "spec/tech/总架构.md"
        for i in final_tamper_rep.items
    )


def _check_repair_report_artifact(target: Path) -> CheckReport:
    return verify_ticketed_json_artifact(
        target,
        "repair_report.schema.json",
        "tk-1001",
        check_name="repair_report",
        missing_code="REPAIR_REPORT_MISSING",
        impact="阻断",
        next_action="补齐",
    )


def verify_ticketed_json_artifact_cases(tmp_path: Path) -> None:
    """Verify missing, schema-invalid, ticket-mismatch, and valid JSON artifact checks."""
    target = tmp_path / "repair_report.json"
    miss = _check_repair_report_artifact(target)
    assert not miss.passed and miss.items[0].code == "REPAIR_REPORT_MISSING"

    bad_cases = (
        (make_repair_report("tk-1001", "短", root_cause="具体根因说明"), "SCHEMA_VIOLATION"),
        (
            make_repair_report("tk-wrong", "已完成定向修复", root_cause="具体根因说明"),
            "TICKET_MISMATCH",
        ),
    )
    for payload, expected_code in bad_cases:
        atomic_write_json(target, payload)
        rep = _check_repair_report_artifact(target)
        assert not rep.passed and any(i.code == expected_code for i in rep.items)

    atomic_write_json(
        target, make_repair_report("tk-1001", "已完成定向修复", root_cause="具体根因说明")
    )
    assert _check_repair_report_artifact(target).passed


def verify_ac06_spec_challenge_circuit(tmp_path: Path, run_dir: Path) -> None:
    """Verify 3 consecutive identical spec_challenge blockers trip circuit breaker."""
    for idx, expected_action in enumerate(("wait_fix", "wait_fix", "handover"), start=1):
        t_ch = cli_json(tmp_path, "next")
        assert t_ch["role"] == "design_critic"
        atomic_write_json(
            run_dir / "spec_challenge.json",
            {
                "ticket_id": t_ch["ticket_id"],
                "blocking_issues": [
                    {"location": "spec/功能_核心.md", "problem": "规则一二冲突", "fix": "统一规则"}
                ],
                "suggestions": [],
                "summary": "存在阻断冲突",
            },
        )
        res = cli_json(tmp_path, "next")
        assert res["action"] == expected_action
        assert load_active_session(tmp_path).repair.same_error_count == idx
    assert load_active_session(tmp_path).status == RunStatus.HANDOVER


def verify_ac06_repair_ticket_mismatch(tmp_path: Path, run_dir: Path) -> None:
    """Verify repair_report ticket mismatch writes real run-scoped log and trips breaker at 3."""
    cur = load_active_session(tmp_path)
    save_session(
        tmp_path,
        replace(
            cur,
            status=RunStatus.ACTIVE,
            current_node="impl",
            sub_phase="dispatch_repair",
            active_ticket=None,
            repair=cur.repair.__class__(),
        ),
    )
    for expected_action in ("wait_fix", "wait_fix", "handover"):
        t_rep = cli_json(tmp_path, "next")
        log_rel = str(t_rep["error_log_path"])
        assert log_rel != ".workflow_loop/runs/err.log" and (tmp_path / log_rel).is_file()
        atomic_write_json(
            run_dir / "repair_report.json", make_repair_report("tk-wrong-id", "已完成定向修复")
        )
        res = cli_json(tmp_path, "next")
        err_rel = str(res["error_log_path"])
        assert res["action"] == expected_action and "0 项问题" not in str(res["summary"])
        assert f".workflow_loop/runs/{cur.run_id}/errors/" in err_rel
        assert "TICKET_MISMATCH" in (tmp_path / err_rel).read_text(encoding="utf-8")
    assert load_active_session(tmp_path).status == RunStatus.HANDOVER
