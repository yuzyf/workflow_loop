"""Theme 5 behavior tests covering real argv tests, 5 criteria, regression, closure, report."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.process_ctl import SubprocessRunner
from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.atomic_io import atomic_write_json
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import GateId, RunStatus, StrategyId
from workflow_loop.core.ports import TreeDiff
from workflow_loop.domains.ledger.closure import (
    check_human_acceptance_ready,
    record_human_acceptance,
    verify_doc_sync,
    verify_full_closure,
)
from workflow_loop.domains.report.generator import generate_delivery_report
from workflow_loop.domains.spec_checker.drawio_template import (
    FlowEdgeSpec,
    FlowNodeSpec,
    FlowPageSpec,
    render_drawio_xml,
)
from workflow_loop.domains.spike.manager import register_reusable_spikes
from workflow_loop.domains.test_runner.adapters import parse_junit_xml_report
from workflow_loop.domains.test_runner.planner import (
    verify_test_only_changes,
    verify_test_plan,
    write_back_test_entry,
)
from workflow_loop.domains.test_runner.regression import run_final_regression
from workflow_loop.domains.test_runner.runner import run_registered_test
from workflow_loop.engine.state_machine import confirm_gate, start_run
from workflow_loop.interfaces.installer.install import apply_install, plan_install
from workflow_loop.test_report import PYTEST_NODEID_PROPERTY, pytest_collection_modifyitems


def test_test_plan_coverage_writeback_and_test_only_guard(tmp_path: Path) -> None:
    os_rt = LocalOsRuntime()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    ac_path = tmp_path / "acceptance.json"
    atomic_write_json(
        ac_path,
        {
            "ticket_id": "tk-ac",
            "criteria": [
                {"ac_id": "AC-01", "mode": "auto"},
                {"ac_id": "AC-02", "mode": "manual"},
            ],
        },
    )
    plan_path = tmp_path / "test_plan.json"
    atomic_write_json(
        plan_path,
        {
            "ticket_id": "tk-tp",
            "full_test_entry": [sys.executable, "-m", "pytest", "-q"],
            "manual_only_ac_ids": ["AC-02"],
            "test_cases": [
                {
                    "tc_id": "TC-01",
                    "ac_ids": ["AC-01"],
                    "adapter": "pytest_junit",
                    "argv": [sys.executable, "-m", "pytest", "tests/test_sample.py"],
                    "targets": ["tests/test_sample.py"],
                }
            ],
        },
    )
    assert verify_test_plan(ac_path, plan_path, "tk-tp", "h1", "h1").passed
    write_back_test_entry(tmp_path / ".workflow_loop/project.json", "darwin", ("pytest", "-q"))
    proj = json.loads((tmp_path / ".workflow_loop/project.json").read_text(encoding="utf-8"))
    assert proj["test_entry"]["darwin"] == ["pytest", "-q"]
    assert verify_test_only_changes(("tests/test_a.py",)).passed
    assert not verify_test_only_changes(("tests/test_a.py", "src/app.py")).passed


def test_real_argv_pytest_five_criteria_and_skip_rejection(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_ok.py").write_text(
        "def test_add():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    (tmp_path / "tests/test_skip.py").write_text(
        "import pytest\n@pytest.mark.skip(reason='skip')\ndef test_s():\n    assert True\n",
        encoding="utf-8",
    )
    run_dir = tmp_path / ".workflow_loop/runs/r1"
    runner = SubprocessRunner()

    rec_ok = run_registered_test(
        tmp_path,
        run_dir,
        "TC-01",
        "pytest_junit",
        (sys.executable, "-m", "pytest", "tests/test_ok.py"),
        ("tests/test_ok.py",),
        "code1",
        "test1",
        runner,
    )
    assert rec_ok.passed and rec_ok.executed_count == 1 and rec_ok.skipped_count == 0

    # Re-running with skip must fail and invalidate active_passes
    rec_skip = run_registered_test(
        tmp_path,
        run_dir,
        "TC-01",
        "pytest_junit",
        (sys.executable, "-m", "pytest", "tests/test_skip.py"),
        ("tests/test_skip.py",),
        "code1",
        "test1",
        runner,
    )
    assert not rec_skip.passed and rec_skip.skipped_count == 1
    active = json.loads((run_dir / "test_runs/active_passes.json").read_text(encoding="utf-8"))
    assert "TC-01" not in active["passes"]

    # Custom exit_code_with_target adapter + timeout test
    script_rec = run_registered_test(
        tmp_path,
        run_dir,
        "TC-02",
        "exit_code_with_target",
        (
            sys.executable,
            "-c",
            "print('WORKFLOW_TARGET: smoke\\nWORKFLOW_COUNTS: executed=1 skipped=0 failed=0')",
        ),
        ("smoke",),
        "code1",
        "test1",
        runner,
    )
    assert script_rec.passed

    timeout_rec = run_registered_test(
        tmp_path,
        run_dir,
        "TC-03",
        "exit_code_with_target",
        (sys.executable, "-c", "import time; time.sleep(5)"),
        ("slow",),
        "code1",
        "test1",
        runner,
        timeout_s=0.3,
    )
    assert not timeout_rec.passed and timeout_rec.timed_out


def test_regression_skip_vs_real_run_doc_sync_report_and_final_cleanup(tmp_path: Path) -> None:
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    runner = SubprocessRunner()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    write_back_test_entry(
        tmp_path / ".workflow_loop/project.json",
        os_rt.platform_key(),
        (sys.executable, "-c", "print('full regression ok')"),
    )
    run_dir = tmp_path / ".workflow_loop/runs/r2"
    run_dir.mkdir(parents=True)

    # Doc-only diff skips regression automatically
    doc_diff = TreeDiff(
        added=("spec/tech/总架构.md",), modified=(), deleted=(), code_digest="d-doc"
    )
    skipped = run_final_regression(tmp_path, run_dir, doc_diff, os_rt.platform_key(), runner)
    assert skipped.passed and skipped.status == "skipped_no_code_change"

    # Code diff forces real execution
    code_diff = TreeDiff(added=("src/a.py",), modified=(), deleted=(), code_digest="d-code")
    ran = run_final_regression(tmp_path, run_dir, code_diff, os_rt.platform_key(), runner)
    assert ran.passed and ran.status == "passed"

    # Valid spec + draw.io doc_sync check
    (tmp_path / "spec/tech").mkdir(parents=True)
    (tmp_path / "spec/flows").mkdir(parents=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "spec/产品总说明.md").write_text(
        "# 产品\n## 1. 产品背景与目标\n## 2. 用户与场景\n## 3. 产品边界\n"
        "## 4. 主要流程\n## 5. 产品通用规则\n见 [功能](./功能_核心.md)\n",
        encoding="utf-8",
    )
    (tmp_path / "spec/功能_核心.md").write_text(
        "# 核心\n## 1. 背景\n## 2. 场景\n## 3. 功能边界\n"
        '## 4. 规则\n<a id="r-1"></a>R1：核心行为。\n## 5. 使用过程\n## 6. 异常情况\n',
        encoding="utf-8",
    )
    (tmp_path / "spec/tech/技01.md").write_text(
        "# 技01\n## 1. 支撑哪些产品功能\n承接 [功能 R1](../功能_核心.md#r-1)。\n"
        "## 2. 核心结构与契约\n实现位于 `src/a.py`。\n",
        encoding="utf-8",
    )
    page = FlowPageSpec(
        "p1",
        "主图",
        (FlowNodeSpec("a", "开始", col=0), FlowNodeSpec("b", "结束", col=1)),
        (FlowEdgeSpec("e1", "a", "b"),),
    )
    (tmp_path / "spec/flows/m.drawio").write_text(render_drawio_xml((page,)), encoding="utf-8")
    assert verify_doc_sync(tmp_path, ("spec/tech/技01.md",)).passed
    assert not verify_doc_sync(tmp_path, ("src/a.py",)).passed

    # Full closure + single-page report without buzzwords
    atomic_write_json(
        run_dir / "acceptance.json",
        {
            "ticket_id": "t1",
            "criteria": [
                {"ac_id": "AC-01", "title": "自动项", "mode": "auto"},
                {
                    "ac_id": "AC-02",
                    "title": "人工审阅报告",
                    "mode": "manual",
                    "manual_steps": ["打开 report.md 核对是否说人话"],
                    "pass_rule": "无黑话且结构清晰",
                },
            ],
        },
    )
    atomic_write_json(
        run_dir / "test_plan.json",
        {
            "ticket_id": "t2",
            "full_test_entry": ["pytest"],
            "test_cases": [{"tc_id": "TC-01", "ac_ids": ["AC-01"]}],
        },
    )
    atomic_write_json(
        run_dir / "test_runs/active_passes.json",
        {"schema_version": 2, "passes": {"TC-01": "1.json"}},
    )
    atomic_write_json(
        run_dir / "review.json",
        {"ticket_id": "t3", "code_digest": "d-code", "blocking_issues": [], "summary": "通过"},
    )
    atomic_write_json(
        run_dir / "changes.json",
        {"code_digest": "d-code", "added": ["src/a.py"], "modified": [], "deleted": []},
    )
    atomic_write_json(
        run_dir / "doc_sync_summary.json",
        {"updated_docs": ["spec/tech/技01.md"], "summary": "已同步"},
    )
    assert verify_full_closure(run_dir, "d-code").passed

    report_path = generate_delivery_report(run_dir, "r2", "完成 v2.0 交付")
    report_text = report_path.read_text(encoding="utf-8")
    assert "交付验收报告" in report_text and "打开 report.md" in report_text
    for buzzword in ("赋能", "抓手", "闭环", "颗粒度", "底层逻辑"):
        assert buzzword not in report_text

    # Human acceptance exact quote, fail rollback, post-edit drift, and cleanup retry
    record_human_acceptance(run_dir, "AC-02", "fail", "这里还有模糊词", "d-code")
    assert not check_human_acceptance_ready(run_dir, "d-code").passed
    rec = record_human_acceptance(run_dir, "AC-02", "pass", "报告清晰无黑话，通过", "d-code")
    assert "reviewer_name" not in rec and rec["user_quote"] == "报告清晰无黑话，通过"
    assert check_human_acceptance_ready(run_dir, "d-code").passed
    assert not check_human_acceptance_ready(run_dir, "d-mutated").passed

    # End-to-end final gate cleanup preserving spike asset + retry on cleanup error
    spike_dir = tmp_path / ".workflow_loop/spike_tmp/r3/sp2"
    spike_dir.mkdir(parents=True)
    (spike_dir / "probe.py").write_text("print(2)\n", encoding="utf-8")
    register_reusable_spikes(
        tmp_path / ".workflow_loop/spikes_registry.json",
        [{"spike_id": "SP-02", "reusable": True, "asset_dir": ".workflow_loop/spike_tmp/r3/sp2"}],
    )
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs, confirm_clean=True)
    final_run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    atomic_write_json(
        final_run_dir / "acceptance.json",
        {"ticket_id": "t", "criteria": [{"ac_id": "AC-01", "mode": "manual"}]},
    )
    record_human_acceptance(
        final_run_dir, "AC-01", "pass", "全部通过", vcs.compute_tree_digest(tmp_path)
    )
    state_at_final = replace(state, current_node="final_accept")
    from workflow_loop.engine.session import save_session

    save_session(tmp_path, state_at_final)
    with pytest.raises(WorkflowError, match="清理失败"):
        confirm_gate(tmp_path, GateId.FINAL, vcs, os_rt, simulate_cleanup_error=True)
    done_state, _ = confirm_gate(tmp_path, GateId.FINAL, vcs, os_rt)
    assert done_state.status == RunStatus.DONE
    assert not (final_run_dir / "baseline").exists()
    assert (spike_dir / "probe.py").is_file()


def test_pytest_report_hook_and_junit_nodeid_parsing(tmp_path: Path) -> None:
    class _Item:
        def __init__(self, nodeid: str) -> None:
            self.nodeid = nodeid
            self.user_properties: list[tuple[str, object]] = [(PYTEST_NODEID_PROPERTY, "stale")]

    item = _Item("tests/qa/test_demo.py::test_exact[param]")
    pytest_collection_modifyitems([item])
    assert item.user_properties == [
        (PYTEST_NODEID_PROPERTY, "tests/qa/test_demo.py::test_exact[param]")
    ]

    xml_path = tmp_path / "junit.xml"
    xml_path.write_text(
        '<testsuite tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="tests.qa.test_demo" name="test_exact[param]">'
        "<properties>"
        '<property name="workflow_loop_nodeid" value="tests/qa/test_demo.py::test_exact[param]"/>'
        "</properties></testcase></testsuite>",
        encoding="utf-8",
    )
    parsed = parse_junit_xml_report(xml_path, "")
    assert parsed.executed_count == 1
    assert parsed.skipped_count == 0
    assert "tests/qa/test_demo.py::test_exact[param]" in parsed.executed_targets
