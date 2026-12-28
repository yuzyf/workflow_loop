"""Scenario helpers covering AC-01 through AC-06 for BUG-01/BUG-02 end-to-end tests."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import cast

from tests.unit._bugfix_e2e_helpers import (
    cli_expect_error,
    cli_json,
    install_project,
    make_bug_entry,
    seed_acceptance,
    write_two_rule_specs,
)

from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.models import FailureClass, GateId, RunStatus, StrategyId
from workflow_loop.domains.ledger.impl_gate import collect_changes
from workflow_loop.engine.impl_flow import trigger_bounded_repair
from workflow_loop.engine.invalidation import apply_return
from workflow_loop.engine.session import load_active_session, save_session
from workflow_loop.engine.state_machine import confirm_gate, start_run
from workflow_loop.interfaces.cli.hook_cmd import handle_pre_tool_hook


def verify_ac01_single_failure_node(project_root: Path, failure_node: str) -> None:
    """Verify Class-B repair from failure_node clears test_plan gate without deadlock."""
    project_root.mkdir(parents=True, exist_ok=True)
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    install_project(project_root)
    state = start_run(project_root, StrategyId.FROM_SCRATCH, vcs)
    confirm_gate(project_root, GateId.DESIGN, vcs, os_rt)
    confirm_gate(project_root, GateId.AC, vcs, os_rt, slice_files=("src/a.py",))
    run_dir = project_root / ".workflow_loop/runs" / state.run_id
    save_session(
        project_root,
        replace(
            load_active_session(project_root),
            current_node="test_plan",
            sub_phase="wait_confirm_test_plan",
        ),
    )
    confirm_gate(project_root, GateId.TEST_PLAN, vcs, os_rt)
    at_fail = replace(load_active_session(project_root), current_node=failure_node, sub_phase="run")
    save_session(project_root, at_fail)

    trigger_bounded_repair(
        project_root, run_dir, at_fail, vcs, FailureClass.CODE_B, "AssertionError: fail", "d-1"
    )
    repaired = load_active_session(project_root)
    assert repaired.current_node == "impl" and repaired.sub_phase == "dispatch_repair"
    assert repaired.confirmed_gates == ("design", "ac")
    assert read_json_object(run_dir / "session.json")["confirmed_gates"] == ["design", "ac"]

    save_session(
        project_root,
        replace(
            repaired,
            current_node="test_plan",
            sub_phase="wait_confirm_test_plan",
            active_ticket=None,
        ),
    )
    atomic_write_json(
        run_dir / "test_plan.json",
        {"ticket_id": "tk-tp", "full_test_entry": ["pytest"], "test_cases": []},
    )
    confirmed = cli_json(project_root, "confirm", "--gate", "test_plan")
    assert confirmed["current_node"] == "test_run"
    assert load_active_session(project_root).sub_phase == "dispatch_write_tests"
    nxt = cli_json(project_root, "next")
    assert nxt["action"] == "dispatch_subagent" and nxt["role"] == "qa"
    assert nxt["permissions"] == "write_tests_only"


def verify_ac02_hard_lock_flow(tmp_path: Path) -> None:
    """Verify acceptance.json tamper detection and decoupled hard-lock snapshot refreshes."""
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    install_project(tmp_path)
    write_two_rule_specs(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("X = 1\n", encoding="utf-8")
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs, keep_spec=True)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    seed_acceptance(run_dir, [{"ac_id": "AC-01", "mode": "auto"}])
    locked, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("src/a.py",))
    orig_blob = (run_dir / "baseline/impl_entry_baseline/blobs/spec/产品总说明.md").read_text(
        encoding="utf-8"
    )

    seed_acceptance(run_dir, [{"ac_id": "AC-01", "mode": "manual"}])
    _, bad_rep = collect_changes(
        tmp_path,
        run_dir / "baseline/impl_entry_baseline",
        run_dir / "changes.json",
        vcs,
        locked.hard_locked_paths,
    )
    assert not bad_rep.passed
    assert any(
        i.code == "HARD_LOCK_VIOLATED" and i.location.endswith("acceptance.json")
        for i in bad_rep.items
    )
    _verify_ac02_legitimate_refreshes(
        tmp_path, run_dir, vcs, os_rt, locked.impl_entry_baseline_id, orig_blob
    )


def _verify_ac02_legitimate_refreshes(
    tmp_path: Path,
    run_dir: Path,
    vcs: InPlaceBaselineVcs,
    os_rt: LocalOsRuntime,
    orig_baseline_id: str,
    orig_blob: str,
) -> None:
    apply_return(tmp_path, "spec", ("ALL",), "合法补充产品说明")
    (tmp_path / "spec/产品总说明.md").write_text(
        (tmp_path / "spec/产品总说明.md").read_text(encoding="utf-8") + "\n补充合法条款。\n",
        encoding="utf-8",
    )
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    locked2, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("src/a.py",))
    assert locked2.impl_entry_baseline_id == orig_baseline_id
    _, ok_rep = collect_changes(
        tmp_path,
        run_dir / "baseline/impl_entry_baseline",
        run_dir / "changes.json",
        vcs,
        locked2.hard_locked_paths,
    )
    assert ok_rep.passed
    assert (run_dir / "baseline/impl_entry_baseline/blobs/spec/产品总说明.md").read_text(
        encoding="utf-8"
    ) == orig_blob

    save_session(tmp_path, replace(locked2, current_node="doc_sync", sub_phase="dispatch_doc_sync"))
    (tmp_path / "spec/tech/总架构.md").write_text(
        (tmp_path / "spec/tech/总架构.md").read_text(encoding="utf-8") + "\n同步真实路径。\n",
        encoding="utf-8",
    )
    ret_impl, _ = apply_return(tmp_path, "impl", ("ALL",), "文档同步发现代码需微调")
    _, ok_after_doc = collect_changes(
        tmp_path,
        run_dir / "baseline/impl_entry_baseline",
        run_dir / "changes.json",
        vcs,
        ret_impl.hard_locked_paths,
    )
    assert ok_after_doc.passed


def verify_ac03_node_order_and_returns(tmp_path: Path) -> None:
    """Verify ghost review rejection, regression return/close-manual, and sub-phase resets."""
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    install_project(tmp_path)
    start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    confirm_gate(
        tmp_path, GateId.AC, vcs, os_rt, slice_files=tuple(f"src/f{i}.py" for i in range(8))
    )
    save_session(
        tmp_path,
        replace(
            load_active_session(tmp_path),
            current_node="test_plan",
            sub_phase="dispatch_review_tests",
            current_slice_id="S02",
        ),
    )

    err = cli_expect_error(tmp_path, "return", "--to", "review", "--reason", "退回幽灵节点")
    assert "非法退回目标" in err.message
    assert load_active_session(tmp_path).current_node == "test_plan"

    ret_impl, _ = apply_return(tmp_path, "impl", ("ALL",), "重做切片")
    assert ret_impl.current_slice_id == "S01" and ret_impl.sub_phase == "dispatch_impl"

    save_session(
        tmp_path, replace(ret_impl, current_node="doc_sync", sub_phase="dispatch_doc_sync")
    )
    ret_tr, _ = apply_return(tmp_path, "test_run", ("ALL",), "补漏测")
    assert ret_tr.sub_phase == "dispatch_write_tests"
    assert not handle_pre_tool_hook(tmp_path, "antigravity", "src/biz.py").allowed
    _verify_ac03_regression_and_bugfix_return(tmp_path, vcs)


def _verify_ac03_regression_and_bugfix_return(tmp_path: Path, vcs: InPlaceBaselineVcs) -> None:
    cur = load_active_session(tmp_path)
    reg_state = replace(
        cur,
        current_node="regression",
        sub_phase="run_regression",
        confirmed_gates=("design", "ac", "test_plan"),
    )
    save_session(tmp_path, reg_state)
    pre = cli_json(tmp_path, "return", "--to", "impl", "--reason", "回归失败退回", "--dry-run")
    assert pre["target_node"] == "impl"
    applied = cli_json(tmp_path, "return", "--to", "impl", "--reason", "回归失败退回")
    assert applied["current_node"] == "impl"
    assert load_active_session(tmp_path).confirmed_gates == ("design", "ac")

    save_session(tmp_path, reg_state)
    closed = cli_json(tmp_path, "close-manual", "--reason", "用户授权收工", "--confirm")
    assert closed["status"] == "closed_manually"
    assert "regression" in cast(list[object], closed["skipped_stages"])

    start_run(tmp_path, StrategyId.BUGFIX, vcs, bug_ids=("BUG-01",))
    save_session(
        tmp_path, replace(load_active_session(tmp_path), current_node="impl", sub_phase="impl")
    )
    ret_bug_ac, _ = apply_return(tmp_path, "ac", ("ALL",), "重新复现缺陷")
    assert ret_bug_ac.sub_phase == "dispatch_reproduce_bug"
    t_exp = cli_json(tmp_path, "next")
    assert t_exp["action"] == "dispatch_subagent" and t_exp["role"] == "explorer"


def verify_ac04_bug_reproduce_gates(tmp_path: Path) -> None:
    """Verify missing bug_id wait_fix and needs_product_rule_change handover stop."""
    vcs = InPlaceBaselineVcs()
    bug_state = start_run(tmp_path, StrategyId.BUGFIX, vcs, bug_ids=("BUG-01", "BUG-02"))
    bug_dir = tmp_path / ".workflow_loop/runs" / bug_state.run_id
    t_rep1 = cli_json(tmp_path, "next")
    assert t_rep1["role"] == "explorer"
    atomic_write_json(
        bug_dir / "bug_reproduce.json",
        {"ticket_id": t_rep1["ticket_id"], "bugs": [make_bug_entry("BUG-01")]},
    )
    w_miss = cli_json(tmp_path, "next")
    assert w_miss["action"] == "wait_fix"
    assert load_active_session(tmp_path).sub_phase == "dispatch_reproduce_bug"
    assert "BUG-02" in (tmp_path / str(w_miss["error_log_path"])).read_text(encoding="utf-8")

    t_rep2 = cli_json(tmp_path, "next")
    atomic_write_json(
        bug_dir / "bug_reproduce.json",
        {
            "ticket_id": t_rep2["ticket_id"],
            "bugs": [make_bug_entry("BUG-01"), make_bug_entry("BUG-02", needs_rule_change=True)],
        },
    )
    halted = cli_json(tmp_path, "next")
    assert halted["action"] == "handover" and "product_change" in str(halted["summary"])
    assert load_active_session(tmp_path).status == RunStatus.HANDOVER
    cli_json(tmp_path, "abort", "--confirm")


def verify_ac04_ac_anchor_coverage(tmp_path: Path) -> None:
    """Verify AC drafting rejects missing affected spec rule anchors and passes once complete."""
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    dev_state = start_run(tmp_path, StrategyId.PRODUCT_CHANGE, vcs)
    dev_dir = tmp_path / ".workflow_loop/runs" / dev_state.run_id
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    t_ac1 = cli_json(tmp_path, "next")
    assert t_ac1["role"] == "qa"
    ac1 = {
        "ac_id": "AC-01",
        "title": "规则一",
        "mode": "auto",
        "spec_anchors": ["spec/功能_核心.md#r-1"],
        "precondition": "前置条件一",
        "action": "执行动作一",
        "pass_rule": "返回 0",
        "fail_rule": "返回非 0",
    }
    atomic_write_json(
        dev_dir / "acceptance.json", {"ticket_id": t_ac1["ticket_id"], "criteria": [ac1]}
    )
    w_ac = cli_json(tmp_path, "next")
    assert w_ac["action"] == "wait_fix" and w_ac["sub_phase"] == "dispatch_draft_ac"
    log_txt = (tmp_path / str(w_ac["error_log_path"])).read_text(encoding="utf-8")
    assert "AC_MISSING_RULE_COVERAGE" in log_txt and "#r-2" in log_txt

    t_ac2 = cli_json(tmp_path, "next")
    ac2 = {**ac1, "ac_id": "AC-02", "title": "规则二", "spec_anchors": ["spec/功能_核心.md#r-2"]}
    atomic_write_json(
        dev_dir / "acceptance.json", {"ticket_id": t_ac2["ticket_id"], "criteria": [ac1, ac2]}
    )
    ok_ac = cli_json(tmp_path, "next")
    assert ok_ac["action"] == "wait_confirm" and ok_ac["stop_id"] == "ac"


def verify_ac05_test_registration_circuit(tmp_path: Path, run_dir: Path) -> None:
    """Verify missing/incomplete test_registration.json logs, counts, and trips breaker at 3."""
    save_session(
        tmp_path,
        replace(
            load_active_session(tmp_path),
            current_node="test_run",
            sub_phase="dispatch_write_tests",
            active_ticket=None,
        ),
    )
    for idx, expected_action in enumerate(("wait_fix", "wait_fix", "handover"), start=1):
        disp = cli_json(tmp_path, "next")
        assert disp["action"] == "dispatch_subagent" and disp["role"] == "qa"
        res = cli_json(tmp_path, "next")
        log_path = tmp_path / str(res["error_log_path"])
        assert res["action"] == expected_action
        assert str(res["error_log_path"]).endswith("errors/test_registration.log")
        assert log_path.is_file() and log_path.read_text(encoding="utf-8").strip()
        assert load_active_session(tmp_path).repair.same_error_count == idx
    assert load_active_session(tmp_path).status == RunStatus.HANDOVER

    t_resumed = cli_json(tmp_path, "next", "--resume")
    assert "test_registration.log" in (tmp_path / str(t_resumed["work_order_path"])).read_text(
        encoding="utf-8"
    )
    atomic_write_json(run_dir / "test_registration.json", {"ticket_id": t_resumed["ticket_id"]})
    bad_reg = cli_json(tmp_path, "next")
    assert bad_reg["action"] == "wait_fix"
    assert load_active_session(tmp_path).current_node == "test_run"


def _seed_doc_sync_ready_state(tmp_path: Path, run_dir: Path, prod_digest: str) -> None:
    atomic_write_json(run_dir / "impl_plan.json", {"tech_deviations": ["DEVIATION-XYZ"]})
    seed_acceptance(run_dir, [{"ac_id": "AC-01", "title": "自动", "mode": "auto"}])
    atomic_write_json(
        run_dir / "test_plan.json",
        {
            "ticket_id": "tk-tp",
            "full_test_entry": ["pytest"],
            "test_cases": [{"tc_id": "TC-01", "ac_ids": ["AC-01"]}],
        },
    )
    atomic_write_json(
        run_dir / "test_runs/TC-01.json",
        {"tc_id": "TC-01", "passed": True, "code_digest": prod_digest},
    )
    atomic_write_json(
        run_dir / "test_runs/active_passes.json",
        {"schema_version": 2, "passes": {"TC-01": "TC-01.json"}},
    )
    atomic_write_json(
        run_dir / "review.json",
        {"ticket_id": "tk-r", "code_digest": prod_digest, "blocking_issues": [], "summary": "通过"},
    )
    atomic_write_json(
        run_dir / "regression.json",
        {"passed": True, "status": "passed", "reason": "ok", "code_digest": prod_digest},
    )
    atomic_write_json(
        run_dir / "changes.json",
        {"code_digest": prod_digest, "added": ["src/a.py"], "modified": [], "deleted": []},
    )
    save_session(
        tmp_path,
        replace(
            load_active_session(tmp_path),
            current_node="doc_sync",
            sub_phase="dispatch_doc_sync",
            status=RunStatus.ACTIVE,
            active_ticket=None,
        ),
    )


def verify_ac05_doc_sync_contracts(tmp_path: Path, run_dir: Path, vcs: InPlaceBaselineVcs) -> None:
    """Verify doc_sync forwards impl_plan tech_deviations and validates doc_sync_summary."""
    prod_digest = vcs.compute_tree_digest(tmp_path, exclude_prefixes=("tests/", "spec/"))
    _seed_doc_sync_ready_state(tmp_path, run_dir, prod_digest)
    t_doc = cli_json(tmp_path, "next")
    assert "DEVIATION-XYZ" in (tmp_path / str(t_doc["work_order_path"])).read_text(encoding="utf-8")
    atomic_write_json(
        run_dir / "doc_sync_summary.json",
        {"ticket_id": "tk-wrong", "updated_docs": [], "summary": "缺少必填开关"},
    )
    assert cli_json(tmp_path, "next")["action"] == "wait_fix"
    assert load_active_session(tmp_path).current_node == "doc_sync"

    t_doc2 = cli_json(tmp_path, "next")
    atomic_write_json(
        run_dir / "doc_sync_summary.json",
        {
            "ticket_id": t_doc2["ticket_id"],
            "updated_docs": ["spec/tech/技01_核心.md"],
            "removed_future_phrases": True,
            "summary": "已同步真实代码路径",
        },
    )
    ok_doc = cli_json(tmp_path, "next")
    assert ok_doc["action"] == "wait_confirm" and ok_doc["stop_id"] == "final"
