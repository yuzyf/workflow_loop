"""Theme 4 behavior tests covering impl gate, 3-host hooks, checkpoints, review, and repair."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.atomic_io import atomic_write_json
from workflow_loop.core.models import (
    FailureClass,
    GateId,
    PermissionTier,
    RoleId,
    RunStatus,
    StrategyId,
)
from workflow_loop.core.ports import ProcessResult
from workflow_loop.domains.ledger.impl_gate import (
    collect_changes,
    run_quality_gates,
    save_slice_checkpoint,
    verify_code_review,
    verify_impl_plan,
)
from workflow_loop.engine.dispatcher import WorkOrderRequest, issue_subagent_work_order
from workflow_loop.engine.repair import (
    classify_failure,
    decide_repair_transition,
    resume_from_wait,
)
from workflow_loop.engine.session import load_active_session, save_session
from workflow_loop.engine.state_machine import advance_next, confirm_gate, start_run
from workflow_loop.interfaces.cli.hook_cmd import handle_pre_tool_hook, handle_stop_hook
from workflow_loop.interfaces.installer.install import apply_install, plan_install


class StubProcessPort:
    def __init__(self, fail_gate: str = "") -> None:
        self._fail_gate = fail_gate

    def run(
        self, argv: object, cwd: Path, *, timeout_s: float = 600.0, env_overrides: object = None
    ) -> ProcessResult:
        _ = (timeout_s, env_overrides)
        args = tuple(str(x) for x in argv)  # type: ignore[attr-defined]
        failed = bool(self._fail_gate and self._fail_gate in " ".join(args))
        return ProcessResult(
            argv=args,
            cwd=str(cwd),
            exit_code=1 if failed else 0,
            stdout="" if failed else "ok",
            stderr="lint error" if failed else "",
            timed_out=False,
            duration_ms=10,
        )


def test_work_order_impl_plan_checkpoint_and_review_double_check(tmp_path: Path) -> None:
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    state, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("src/a.py",))
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id

    updated, dispatch = issue_subagent_work_order(
        tmp_path,
        state,
        WorkOrderRequest(
            prompt_id="role.implementer.build",
            role=RoleId.IMPLEMENTER,
            permission=PermissionTier.WRITE_IMPL,
            variables={
                "slice_id": "S01",
                "slice_files": "src/a.py",
                "spec_links": "spec/tech/总架构.md",
                "ac_path": "acceptance.json",
                "plan_output_path": "impl_plan.json",
            },
            expected_output_path="impl_plan.json",
            extra_standards=("code_general",),
        ),
        vcs,
    )
    assert dispatch.ticket_id and (tmp_path / dispatch.work_order_path).is_file()

    plan_file = run_dir / "impl_plan.json"
    atomic_write_json(
        plan_file,
        {
            "ticket_id": dispatch.ticket_id,
            "slice_id": "S01",
            "reuse_inventory": ["core.atomic_io.atomic_write_json"],
            "interface_comparison": {
                "option_a": "纯函数+Protocol",
                "option_b": "类继承树",
                "chosen": "option_a",
                "reason": "更简洁且免继承耦合",
            },
            "file_budget": {"modify": [], "create": ["src/a.py"], "delete": []},
            "ac_ids": ["AC-01"],
            "reuse_existing": False,
        },
    )
    assert verify_impl_plan(plan_file, dispatch.ticket_id, "S01").passed

    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("VALUE = 1\n", encoding="utf-8")
    cp_digest = save_slice_checkpoint(tmp_path, run_dir, "S01", vcs)
    assert cp_digest and (run_dir / "checkpoints/S01/manifest.json").is_file()

    diff, lock_rep = collect_changes(
        tmp_path,
        run_dir / "baseline/impl_entry_baseline",
        run_dir / "changes.json",
        vcs,
        updated.hard_locked_paths,
    )
    assert lock_rep.passed and "src/a.py" in diff.added

    gates_ok = run_quality_gates(tmp_path, StubProcessPort(), diff.code_digest)
    assert gates_ok.report.passed
    gates_fail = run_quality_gates(tmp_path, StubProcessPort(fail_gate="mypy"), diff.code_digest)
    assert not gates_fail.report.passed

    rev_path = run_dir / "review.json"
    atomic_write_json(
        rev_path,
        {
            "ticket_id": "tk-rev",
            "code_digest": diff.code_digest,
            "blocking_issues": [],
            "summary": "无阻断缺陷",
        },
    )
    assert verify_code_review(rev_path, "tk-rev", diff.code_digest, "d1", "d1").passed
    assert not verify_code_review(rev_path, "tk-rev", "stale-digest", "d1", "d1").passed
    assert not verify_code_review(rev_path, "tk-rev", diff.code_digest, "d1", "d2").passed


def test_three_host_hooks_and_anti_deadlock(tmp_path: Path) -> None:
    assert handle_pre_tool_hook(tmp_path, "antigravity", "spec/产品总说明.md").allowed
    assert handle_stop_hook(tmp_path, "antigravity").allowed

    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    # At stop point `spec`: stop hook must allow
    assert handle_stop_hook(tmp_path, "antigravity").allowed

    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    state, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt)

    # PreToolUse blocks hard-locked product spec across all 3 hosts
    ag_deny = handle_pre_tool_hook(tmp_path, "antigravity", "spec/产品总说明.md")
    assert (
        not ag_deny.allowed
        and ag_deny.exit_code == 0
        and json.loads(ag_deny.stdout_json)["decision"] == "deny"
    )
    cc_deny = handle_pre_tool_hook(tmp_path, "claude_code", "spec/功能_安装.md")
    assert not cc_deny.allowed and cc_deny.exit_code == 2
    cx_deny = handle_pre_tool_hook(tmp_path, "codex", "spec/tech/总架构.md")
    assert not cx_deny.allowed and cx_deny.exit_code == 2

    # Stop hook in automated `impl` segment blocks up to MAX_STOP_HOOK_REENTRY then allows
    stop1 = handle_stop_hook(tmp_path, "antigravity")
    assert not stop1.allowed and json.loads(stop1.stdout_json)["decision"] == "continue"
    assert handle_stop_hook(tmp_path, "antigravity", continuation_active=True).allowed
    handle_stop_hook(tmp_path, "antigravity")
    assert handle_stop_hook(tmp_path, "antigravity").allowed  # Reentry cap prevents deadlock

    # QA write tests stage blocks editing product src/
    qa_state = replace(state, current_node="test_run", sub_phase="dispatch_write_tests")
    save_session(tmp_path, qa_state)
    assert not handle_pre_tool_hook(tmp_path, "antigravity", "src/app.py").allowed
    assert handle_pre_tool_hook(tmp_path, "antigravity", "tests/test_app.py").allowed


def test_abc_repair_classification_and_circuit_breaker(tmp_path: Path) -> None:
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id

    assert classify_failure("ModuleNotFoundError: No module named 'foo'") == FailureClass.ENV_A
    assert classify_failure("AssertionError: 1 != 2") == FailureClass.CODE_B
    assert classify_failure("any", hard_lock_violated=True) == FailureClass.RULE_C

    env_state, _, _ = decide_repair_transition(
        state, run_dir, FailureClass.ENV_A, "No module named x", "c1"
    )
    assert env_state.status == RunStatus.WAITING_ENV and env_state.repair.same_error_count == 0
    resumed = resume_from_wait(env_state)
    assert resumed.status == RunStatus.ACTIVE

    rule_state, _, _ = decide_repair_transition(
        state, run_dir, FailureClass.RULE_C, "hard lock", "c1"
    )
    assert rule_state.status == RunStatus.HANDOVER

    s1, _, log1 = decide_repair_transition(
        state, run_dir, FailureClass.CODE_B, "AssertionError: boom", "c1"
    )
    assert s1.status == RunStatus.ACTIVE and log1.is_file()
    s2, _, _ = decide_repair_transition(
        s1, run_dir, FailureClass.CODE_B, "AssertionError: boom", "c2"
    )
    assert s2.status == RunStatus.ACTIVE and s2.repair.same_error_count == 2
    s3, msg3, _ = decide_repair_transition(
        s2, run_dir, FailureClass.CODE_B, "AssertionError: boom", "c3"
    )
    assert s3.status == RunStatus.HANDOVER and "熔断" in msg3 and len(s3.repair.history) == 3


def test_wait_fix_attaches_error_log_on_redispatch_and_breaks_at_three_retries(
    tmp_path: Path,
) -> None:
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    proc = StubProcessPort()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id

    # Round 1: dispatch QA draft_ac, then submit invalid empty acceptance.json
    t1 = advance_next(tmp_path, vcs, proc)
    assert t1.action == "dispatch_subagent" and t1.error_log_path == ""
    atomic_write_json(run_dir / "acceptance.json", {"ticket_id": t1.ticket_id, "criteria": []})
    f1 = advance_next(tmp_path, vcs, proc)
    assert f1.action == "wait_fix" and f1.error_log_path.endswith("errors/ac_check.log")

    # Round 2: re-dispatched work order MUST automatically embed the previous error log path
    t2 = advance_next(tmp_path, vcs, proc)
    assert t2.action == "dispatch_subagent" and t2.error_log_path.endswith("errors/ac_check.log")
    order_text = (tmp_path / t2.work_order_path).read_text(encoding="utf-8")
    assert "errors/ac_check.log" in order_text and "上一轮校验失败记录" in order_text
    atomic_write_json(run_dir / "acceptance.json", {"ticket_id": t2.ticket_id, "criteria": []})
    f2 = advance_next(tmp_path, vcs, proc)
    assert f2.action == "wait_fix" and "2/3" in f2.summary

    # Round 3: same error 3rd time trips circuit breaker directly to handover
    t3 = advance_next(tmp_path, vcs, proc)
    atomic_write_json(run_dir / "acceptance.json", {"ticket_id": t3.ticket_id, "criteria": []})
    f3 = advance_next(tmp_path, vcs, proc)
    assert f3.action == "handover" and "熔断" in f3.summary
    assert load_active_session(tmp_path).status == RunStatus.HANDOVER

    # Without --resume it stays halted; with --resume it resets counter and re-dispatches with log
    stalled = advance_next(tmp_path, vcs, proc)
    assert stalled.action == "handover"
    resumed_ticket = advance_next(tmp_path, vcs, proc, resume=True)
    assert resumed_ticket.action == "dispatch_subagent"
    assert "errors/ac_check.log" in (tmp_path / resumed_ticket.work_order_path).read_text(
        encoding="utf-8"
    )
