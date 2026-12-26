"""Theme 2 behavior tests covering status, 10-strategy routing, start, return, abort, light_task."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.process_ctl import SubprocessRunner
from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.atomic_io import atomic_write_json
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import GateId, RunStatus, StrategyId
from workflow_loop.domains.spike.manager import register_reusable_spikes
from workflow_loop.engine.intent import RouteOptions, route_confirmed_strategy, route_utterance
from workflow_loop.engine.invalidation import apply_return, preview_return
from workflow_loop.engine.light_task import (
    approve_irreversible_action,
    escalate_light_task_to_dev,
    record_light_task_failure,
)
from workflow_loop.engine.rollback import apply_abort, close_manual, preview_abort
from workflow_loop.engine.session import inspect_status, load_active_session, save_session
from workflow_loop.engine.state_machine import advance_next, confirm_gate, start_run
from workflow_loop.interfaces.cli.main import main as cli_main
from workflow_loop.interfaces.installer.install import apply_install, plan_install


def _init_v2_project(tmp_path: Path, design_initialized: bool = True) -> None:
    os_rt = LocalOsRuntime()
    plan = plan_install(tmp_path, os_rt, host_ids=("antigravity",))
    apply_install(tmp_path, plan)
    proj = tmp_path / ".workflow_loop/project.json"
    data = json.loads(proj.read_text(encoding="utf-8"))
    data["design_initialized"] = design_initialized
    proj.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def test_readonly_status_corrupt_error_and_handoff_limit(tmp_path: Path) -> None:
    status = inspect_status(tmp_path)
    assert status.install_state == "not_installed"
    assert not (tmp_path / ".workflow_loop").exists()

    _init_v2_project(tmp_path)
    vcs = InPlaceBaselineVcs()
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    handoff = (tmp_path / ".workflow_loop/runs" / state.run_id / "handoff.md").read_text(
        encoding="utf-8"
    )
    assert len(handoff.splitlines()) <= 30

    with pytest.raises(WorkflowError, match="严禁双开"):
        start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)

    session_file = tmp_path / ".workflow_loop/runs" / state.run_id / "session.json"
    session_file.write_text("{broken json", encoding="utf-8")
    with pytest.raises(WorkflowError, match="损坏"):
        inspect_status(tmp_path)


def test_ten_strategy_two_stage_routing_guards(tmp_path: Path) -> None:
    _init_v2_project(tmp_path, design_initialized=False)
    shortcut = route_utterance("查进度", tmp_path)
    assert (
        shortcut["stage"] == "shortcut_matched" and shortcut["next_cli"] == "workflow status --json"
    )

    negated = route_utterance("不要查进度，帮我改产品", tmp_path)
    assert negated["stage"] == "needs_confirmation"

    unsupported = route_utterance("帮我做一个后台守护进程并直连大模型", tmp_path)
    assert unsupported["stage"] == "unsupported"

    with pytest.raises(WorkflowError, match="互斥"):
        route_confirmed_strategy(
            StrategyId.FROM_SCRATCH,
            tmp_path,
            RouteOptions(confirm_clean=True, keep_spec=True),
        )
    with pytest.raises(WorkflowError, match="禁止走轻任务"):
        route_confirmed_strategy(
            StrategyId.LIGHT_TASK,
            tmp_path,
            RouteOptions(touches_code_or_rules=True),
        )
    with pytest.raises(WorkflowError, match="修改已定稿产品规则") as bug_exc:
        route_confirmed_strategy(
            StrategyId.BUGFIX,
            tmp_path,
            RouteOptions(needs_product_rule_change=True),
        )
    assert "product_change" in bug_exc.value.hint

    bugs = route_confirmed_strategy(
        StrategyId.BUGFIX,
        tmp_path,
        RouteOptions(bug_descriptions=("登录报错", "导出空行")),
    )
    assert bugs["prepend_design_init"] is True
    assert bugs["bug_ids"] == ["BUG-01", "BUG-02"]


def test_start_clean_guard_and_idempotent_gate_confirm(tmp_path: Path) -> None:
    _init_v2_project(tmp_path)
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec/产品总说明.md").write_text("# old\n", encoding="utf-8")
    vcs = InPlaceBaselineVcs()
    os_rt = LocalOsRuntime()

    with pytest.raises(WorkflowError, match="禁止删档"):
        start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    assert (tmp_path / "spec/产品总说明.md").is_file()

    start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs, confirm_clean=True)
    assert not (tmp_path / "spec").exists()
    s1, _ = confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    assert s1.current_node == "ac"
    s2, msg2 = confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    assert s2.current_node == "ac" and "幂等" in msg2


def test_return_preview_and_scoped_invalidation(tmp_path: Path) -> None:
    _init_v2_project(tmp_path)
    vcs = InPlaceBaselineVcs()
    os_rt = LocalOsRuntime()
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    state, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    atomic_write_json(
        run_dir / "test_runs/active_passes.json",
        {"schema_version": 2, "passes": {"T1-01": "a.json", "T2-01": "b.json"}},
    )

    preview = preview_return(tmp_path, "spec", ("T1",), "调整主题 1 设计")
    assert any("T1-01" in x for x in preview.will_invalidate)
    assert any("T2-01" in x for x in preview.will_preserve)

    returned, _ = apply_return(tmp_path, "spec", ("T1",), "调整主题 1 设计")
    assert returned.current_node == "spec"
    assert returned.impl_entry_baseline_id == "impl_entry_baseline"
    remaining = json.loads((run_dir / "test_runs/active_passes.json").read_text(encoding="utf-8"))
    assert "T2-01" in remaining["passes"] and "T1-01" not in remaining["passes"]

    with pytest.raises(WorkflowError, match="严格早于"):
        preview_return(tmp_path, "impl", ("T1",), "非法前进")


def test_abort_resume_and_manual_close_and_light_task(tmp_path: Path) -> None:
    _init_v2_project(tmp_path)
    (tmp_path / "keep.py").write_text("v1\n", encoding="utf-8")
    (tmp_path / "user_extra.txt").write_text("orig\n", encoding="utf-8")
    spike_dir = tmp_path / ".workflow_loop/spike_tmp/r0/sp1"
    spike_dir.mkdir(parents=True)
    (spike_dir / "probe.py").write_text("print(1)\n", encoding="utf-8")
    register_reusable_spikes(
        tmp_path / ".workflow_loop/spikes_registry.json",
        [{"spike_id": "SP-01", "reusable": True, "asset_dir": ".workflow_loop/spike_tmp/r0/sp1"}],
    )

    vcs = InPlaceBaselineVcs()
    os_rt = LocalOsRuntime()
    start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    (tmp_path / "keep.py").write_text("v2\n", encoding="utf-8")
    (tmp_path / "new_file.py").write_text("tmp\n", encoding="utf-8")
    (tmp_path / "user_extra.txt").write_text("user edited\n", encoding="utf-8")

    pre = preview_abort(tmp_path, exclude_user_paths=("user_extra.txt",))
    assert "keep.py" in pre.restorable_old_files and "new_file.py" in pre.deletable_new_files
    assert pre.preserved_spikes

    with pytest.raises(WorkflowError, match="模拟恢复中断"):
        apply_abort(
            tmp_path, exclude_user_paths=("user_extra.txt",), simulate_fail_on="new_file.py"
        )
    assert load_active_session(tmp_path).status == RunStatus.ACTIVE

    aborted = apply_abort(tmp_path, exclude_user_paths=("user_extra.txt",))
    assert aborted.status == RunStatus.ABORTED
    assert (tmp_path / "keep.py").read_text(encoding="utf-8") == "v1\n"
    assert not (tmp_path / "new_file.py").exists()
    assert (tmp_path / "user_extra.txt").read_text(encoding="utf-8") == "user edited\n"
    assert (spike_dir / "probe.py").is_file()

    # Manual close after impl
    start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    confirm_gate(tmp_path, GateId.AC, vcs, os_rt)
    with pytest.raises(WorkflowError, match="模拟临时备份清理失败"):
        close_manual(tmp_path, "用户原话：保留代码提前收工", simulate_cleanup_error=True)
    closed = close_manual(tmp_path, "用户原话：保留代码提前收工")
    assert closed.status == RunStatus.CLOSED_MANUALLY
    assert "test_run" in closed.skipped_stages

    # Light task lifecycle
    light = start_run(tmp_path, StrategyId.LIGHT_TASK, vcs, goal="整理 README")
    assert light.strategy == StrategyId.LIGHT_TASK
    confirm_gate(tmp_path, GateId.LIGHT_DISCUSS, vcs, os_rt)
    approved = approve_irreversible_action(tmp_path, "git commit -m 'docs: update'")
    assert "git commit -m 'docs: update'" in approved.approved_actions
    escalated, info = escalate_light_task_to_dev(tmp_path, "发现需要改代码")
    assert (
        escalated.status == RunStatus.ABORTED and info["recommended_strategy"] == "product_change"
    )

    start_run(tmp_path, StrategyId.LIGHT_TASK, vcs, goal="发版")
    failed = record_light_task_failure(tmp_path, ("step1",), ("step3",), ("step2",))
    assert failed.status == RunStatus.ABORTED

    # CLI smoke test
    assert cli_main(["--project-root", str(tmp_path), "status", "--json"]) == 0
    assert cli_main(["--project-root", str(tmp_path), "route", "查进度", "--json"]) == 0
    _ = (save_session, advance_next, SubprocessRunner)
