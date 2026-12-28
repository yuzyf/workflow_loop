"""End-to-end CLI and state-machine integration tests covering BUG-01/02/03 (AC-01~AC-10)."""

from __future__ import annotations

import json
import shlex
from pathlib import Path

from tests.unit._bugfix_e2e_delivery_scenarios import (
    verify_ac07_closure_and_scoped_return,
    verify_ac09_spike_isolation_and_rerun,
    verify_ac10_mirror_cleanup_and_unique_coverage,
    verify_closure_path_escape_and_spoofing,
)
from tests.unit._bugfix_e2e_guard_scenarios import (
    verify_ac06_repair_ticket_mismatch,
    verify_ac06_spec_challenge_circuit,
    verify_class_b_counters_and_breaker,
    verify_hard_lock_missing_snapshot_and_final_tamper,
    verify_ticketed_json_artifact_cases,
)
from tests.unit._bugfix_e2e_helpers import (
    OkProc,
    cli_expect_error,
    cli_json,
    install_project,
    write_two_rule_specs,
)
from tests.unit._bugfix_e2e_scenarios import (
    verify_ac01_single_failure_node,
    verify_ac02_hard_lock_flow,
    verify_ac03_node_order_and_returns,
    verify_ac04_ac_anchor_coverage,
    verify_ac04_bug_reproduce_gates,
    verify_ac05_doc_sync_contracts,
    verify_ac05_test_registration_circuit,
)

from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.atomic_io import atomic_write_json
from workflow_loop.core.models import GateId, RunStatus, StrategyId
from workflow_loop.engine.session import load_active_session
from workflow_loop.engine.state_machine import advance_next, confirm_gate, start_run
from workflow_loop.interfaces.cli.main import dispatch_command, parse_cli_args
from workflow_loop.interfaces.cli.main import main as cli_main


def test_wait_fix_attaches_error_log_on_redispatch_and_breaks_at_three_retries(
    tmp_path: Path,
) -> None:
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    proc = OkProc()
    install_project(tmp_path)
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id

    t1 = advance_next(tmp_path, vcs, proc)
    assert t1.action == "dispatch_subagent" and t1.error_log_path == ""
    atomic_write_json(run_dir / "acceptance.json", {"ticket_id": t1.ticket_id, "criteria": []})
    f1 = advance_next(tmp_path, vcs, proc)
    assert f1.action == "wait_fix" and f1.error_log_path.endswith("errors/ac_check.log")

    t2 = advance_next(tmp_path, vcs, proc)
    assert t2.action == "dispatch_subagent" and t2.error_log_path.endswith("errors/ac_check.log")
    order_text = (tmp_path / t2.work_order_path).read_text(encoding="utf-8")
    assert "errors/ac_check.log" in order_text and "上一轮校验失败记录" in order_text
    atomic_write_json(run_dir / "acceptance.json", {"ticket_id": t2.ticket_id, "criteria": []})
    f2 = advance_next(tmp_path, vcs, proc)
    assert f2.action == "wait_fix" and "2/3" in f2.summary

    t3 = advance_next(tmp_path, vcs, proc)
    atomic_write_json(run_dir / "acceptance.json", {"ticket_id": t3.ticket_id, "criteria": []})
    f3 = advance_next(tmp_path, vcs, proc)
    assert f3.action == "handover" and "熔断" in f3.summary
    assert load_active_session(tmp_path).status == RunStatus.HANDOVER

    assert advance_next(tmp_path, vcs, proc).action == "handover"
    resumed = advance_next(tmp_path, vcs, proc, resume=True)
    assert resumed.action == "dispatch_subagent"
    assert "errors/ac_check.log" in (tmp_path / resumed.work_order_path).read_text(encoding="utf-8")


def test_ac01_class_b_repair_clears_test_plan_gate_without_deadlock(tmp_path: Path) -> None:
    verify_ac01_single_failure_node(tmp_path / "case_test_run", "test_run")
    verify_ac01_single_failure_node(tmp_path / "case_regression", "regression")


def test_ac02_hard_lock_decoupled_and_detects_acceptance_tamper(tmp_path: Path) -> None:
    verify_ac02_hard_lock_flow(tmp_path)


def test_ac03_node_order_and_return_resets_subphase_and_slice(tmp_path: Path) -> None:
    verify_ac03_node_order_and_returns(tmp_path)


def test_ac04_bug_reproduce_coverage_rule_change_and_ac_anchor_coverage(tmp_path: Path) -> None:
    install_project(tmp_path)
    write_two_rule_specs(tmp_path)
    verify_ac04_bug_reproduce_gates(tmp_path)
    verify_ac04_ac_anchor_coverage(tmp_path)


def test_ac05_test_registration_doc_sync_contracts_and_tech_deviations(tmp_path: Path) -> None:
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    install_project(tmp_path)
    write_two_rule_specs(tmp_path, final_tech=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("X = 1\n", encoding="utf-8")
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs, keep_spec=True)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("src/a.py",))

    verify_ac05_test_registration_circuit(tmp_path, run_dir)
    verify_ac05_doc_sync_contracts(tmp_path, run_dir, vcs)


def test_ac06_repair_ticket_mismatch_real_log_and_spec_challenge_circuit(tmp_path: Path) -> None:
    vcs = InPlaceBaselineVcs()
    install_project(tmp_path)
    write_two_rule_specs(tmp_path)
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs, keep_spec=True)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id

    verify_ac06_spec_challenge_circuit(tmp_path, run_dir)
    verify_ac06_repair_ticket_mismatch(tmp_path, run_dir)


def test_ac07_closure_digest_final_tamper_guard_and_scoped_return_expansion(
    tmp_path: Path,
) -> None:
    verify_ac07_closure_and_scoped_return(tmp_path)


def test_ac08_cli_route_guards_and_multi_bug_id_propagation(tmp_path: Path) -> None:
    install_project(tmp_path)
    light_err = cli_expect_error(
        tmp_path, "route", "--strategy", "light_task", "--touches-code-or-rules"
    )
    assert light_err.code == "LIGHT_TASK_FORBIDDEN" and "product_change" in light_err.hint
    assert (
        cli_main(
            [
                "--project-root",
                str(tmp_path),
                "route",
                "--strategy",
                "light_task",
                "--touches-code-or-rules",
                "--json",
            ]
        )
        == 1
    )

    bug_err = cli_expect_error(
        tmp_path, "route", "--strategy", "bugfix", "--needs-product-rule-change"
    )
    assert bug_err.code == "BUGFIX_NEEDS_PRODUCT_CHANGE" and "product_change" in bug_err.hint

    routed = cli_json(
        tmp_path, "route", "--strategy", "bugfix", "--bug", "缺陷一", "--bug", "缺陷二"
    )
    assert routed["bug_ids"] == ["BUG-01", "BUG-02"]
    next_cli = str(routed["next_cli"])
    assert "--bug-id BUG-01 --bug-id BUG-02" in next_cli
    follow_tokens = shlex.split(next_cli)[1:]
    rc, out = dispatch_command(parse_cli_args(["--project-root", str(tmp_path), *follow_tokens]))
    assert rc == 0 and json.loads(out)["strategy"] == "bugfix"
    assert load_active_session(tmp_path).bug_ids == ("BUG-01", "BUG-02")


def test_ac09_spike_isolation_identity_circuit_and_root_relative_rerun(tmp_path: Path) -> None:
    verify_ac09_spike_isolation_and_rerun(tmp_path)


def test_ac10_mirror_theme_tests_removed_and_unique_coverage_preserved() -> None:
    verify_ac10_mirror_cleanup_and_unique_coverage()


def test_clear_wait_fix_preserves_class_b_counters_and_trips_breaker(tmp_path: Path) -> None:
    verify_class_b_counters_and_breaker(tmp_path)


def test_closure_blocks_tc_path_escape_and_tc_id_spoofing(tmp_path: Path) -> None:
    verify_closure_path_escape_and_spoofing(tmp_path)


def test_hard_lock_missing_snapshot_and_final_accept_return_tamper(tmp_path: Path) -> None:
    verify_hard_lock_missing_snapshot_and_final_tamper(tmp_path)


def test_verify_ticketed_json_artifact_shared_contract(tmp_path: Path) -> None:
    verify_ticketed_json_artifact_cases(tmp_path)
