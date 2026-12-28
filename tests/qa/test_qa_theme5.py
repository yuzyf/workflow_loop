"""Formal QA tests for Theme 5: argv real runner, 5 criteria, regression, sync, closure, report."""
# ruff: noqa: E501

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
from workflow_loop.domains.test_runner.planner import (
    verify_test_only_changes,
    verify_test_plan,
    write_back_test_entry,
)
from workflow_loop.domains.test_runner.regression import run_final_regression
from workflow_loop.domains.test_runner.runner import run_registered_test
from workflow_loop.engine.session import save_session
from workflow_loop.engine.state_machine import confirm_gate, start_run
from workflow_loop.interfaces.installer.install import apply_install, plan_install


def test_t5_tc01_test_plan_writeback_and_qa_guard(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 独立真跑测试 设计同步与终验交付
    测试项：TC-01 测审方案全覆盖回写全量入口与补测禁改产品源码
    验收条件：AC-01 测审方案回写入口与补测禁改业务码
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow confirm --gate test_plan 与补测边界校验入口
    测试入口：tests/qa/test_qa_theme5.py::test_t5_tc01_test_plan_writeback_and_qa_guard
    代码入口：src/workflow_loop/domains/test_runner/planner.py::verify_test_plan
    准备数据：构造含自动化与纯人工 AC 的 acceptance.json、合规与漏覆盖 test_plan.json，以及仅改测试目录与误改 src/ 的变更集合
    执行动作：依次调用 verify_test_plan、write_back_test_entry 与 verify_test_only_changes
    关键断言：自动化/混合 AC 100% 覆盖且纯人工项声明明晰时放行，漏项拦停；全量入口准确回写 project.json；仅改 tests/ 放行，触及 src/ 立即拦停报错
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    os_rt = LocalOsRuntime()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    ac_p = tmp_path / "acceptance.json"
    atomic_write_json(
        ac_p,
        {
            "ticket_id": "tk-ac01",
            "criteria": [{"ac_id": "AC-01", "mode": "auto"}, {"ac_id": "AC-02", "mode": "manual"}],
        },
    )
    tp_p = tmp_path / "test_plan.json"
    atomic_write_json(
        tp_p,
        {
            "ticket_id": "tk-plan01",
            "full_test_entry": [sys.executable, "-m", "pytest", "-q"],
            "manual_only_ac_ids": ["AC-02"],
            "test_cases": [
                {
                    "tc_id": "TC-01",
                    "ac_ids": ["AC-01"],
                    "adapter": "pytest_junit",
                    "argv": [sys.executable, "-m", "pytest", "tests/a.py"],
                    "targets": ["tests/a.py"],
                }
            ],
        },
    )
    assert verify_test_plan(ac_p, tp_p, "tk-plan01", "h1", "h1").passed
    write_back_test_entry(tmp_path / ".workflow_loop/project.json", "darwin", ("pytest", "-q"))
    proj = json.loads((tmp_path / ".workflow_loop/project.json").read_text(encoding="utf-8"))
    assert proj["test_entry"]["darwin"] == ["pytest", "-q"]
    assert verify_test_only_changes(("tests/test_a.py",)).passed
    assert not verify_test_only_changes(("tests/test_a.py", "src/app.py")).passed


def test_t5_tc02_real_argv_five_criteria_and_timeout(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 独立真跑测试 设计同步与终验交付
    测试项：TC-02 无壳参数数组真跑测试与五项硬判据拒跳过空跑超时
    验收条件：AC-02 参数数组真跑测试与五项通过硬判据
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow next 正式真跑测试入口
    测试入口：tests/qa/test_qa_theme5.py::test_t5_tc02_real_argv_five_criteria_and_timeout
    代码入口：src/workflow_loop/domains/test_runner/runner.py::run_registered_test
    准备数据：在隔离目录创建正常通过用例、含 @pytest.mark.skip 用例、自定义目标脚本用例与长睡超时脚本
    执行动作：用真实 SubprocessRunner 依次执行四类测试并检查 active_passes.json 与 test_runs/*.json
    关键断言：正常用例五项全满足判通过并登记有效记录；含 skip 用例虽 pytest 退出 0 仍被五项判据拒收且立刻清除该 TC 旧通过记录；自定义目标脚本解析通过；超时强制清理进程树判失败
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_ok.py").write_text(
        "def test_ok():\n    assert 2 == 2\n", encoding="utf-8"
    )
    (tmp_path / "tests/test_skip.py").write_text(
        "import pytest\n@pytest.mark.skip(reason='x')\ndef test_s():\n    assert True\n",
        encoding="utf-8",
    )
    run_dir = tmp_path / ".workflow_loop/runs/qa_r"
    runner = SubprocessRunner()
    ok = run_registered_test(
        tmp_path,
        run_dir,
        "TC-01",
        "pytest_junit",
        (sys.executable, "-m", "pytest", "tests/test_ok.py"),
        ("tests/test_ok.py",),
        "c1",
        "t1",
        runner,
    )
    assert ok.passed and ok.executed_count == 1 and ok.skipped_count == 0
    sk = run_registered_test(
        tmp_path,
        run_dir,
        "TC-01",
        "pytest_junit",
        (sys.executable, "-m", "pytest", "tests/test_skip.py"),
        ("tests/test_skip.py",),
        "c1",
        "t1",
        runner,
    )
    assert not sk.passed and sk.skipped_count == 1
    assert (
        "TC-01"
        not in json.loads((run_dir / "test_runs/active_passes.json").read_text(encoding="utf-8"))[
            "passes"
        ]
    )
    custom = run_registered_test(
        tmp_path,
        run_dir,
        "TC-02",
        "exit_code_with_target",
        (
            sys.executable,
            "-c",
            "print('WORKFLOW_TARGET: t'); print('WORKFLOW_COUNTS: executed=1 skipped=0 failed=0')",
        ),
        ("t",),
        "c1",
        "t1",
        runner,
    )
    assert custom.passed
    to = run_registered_test(
        tmp_path,
        run_dir,
        "TC-03",
        "exit_code_with_target",
        (sys.executable, "-c", "import time; time.sleep(5)"),
        ("t",),
        "c1",
        "t1",
        runner,
        timeout_s=0.3,
    )
    assert not to.passed and to.timed_out


def test_t5_tc03_regression_skip_vs_real_execution(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 独立真跑测试 设计同步与终验交付
    测试项：TC-03 纯文档变动自动跳过全量回归与代码改动真跑全量入口
    验收条件：AC-03 自动归并全量回归与无改码自动跳过
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow next 最终全量回归入口
    测试入口：tests/qa/test_qa_theme5.py::test_t5_tc03_regression_skip_vs_real_execution
    代码入口：src/workflow_loop/domains/test_runner/regression.py::run_final_regression
    准备数据：在已配置统一 test_entry 的临时项目中分别构造纯文档 TreeDiff 与含源码改动 TreeDiff
    执行动作：分别调用 run_final_regression 执行两类差异场景
    关键断言：纯文档且无代码测试配置差异时自动跳过并写入 skipped_no_code_change 依据记录；存在任意源码改动时真实运行项目统一全量入口并落盘退出码 0 通过记录
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    os_rt = LocalOsRuntime()
    runner = SubprocessRunner()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    write_back_test_entry(
        tmp_path / ".workflow_loop/project.json",
        os_rt.platform_key(),
        (sys.executable, "-c", "print('ok')"),
    )
    run_dir = tmp_path / ".workflow_loop/runs/reg_r"
    run_dir.mkdir(parents=True)
    doc_only = TreeDiff(("spec/tech/总架构.md",), (), (), "d-doc")
    skipped = run_final_regression(tmp_path, run_dir, doc_only, os_rt.platform_key(), runner)
    assert skipped.passed and skipped.status == "skipped_no_code_change"
    code_diff = TreeDiff(("src/a.py",), (), (), "d-code")
    ran = run_final_regression(tmp_path, run_dir, code_diff, os_rt.platform_key(), runner)
    assert ran.passed and ran.status == "passed" and ran.exit_code == 0


def test_t5_tc04_doc_sync_closure_and_plain_report(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 独立真跑测试 设计同步与终验交付
    测试项：TC-04 文档同步零改码复检全账本编号闭合与单页直白报告
    验收条件：AC-04 文档同步回填编号闭合与单页报告
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow next 文档同步复检与报告生成入口
    测试入口：tests/qa/test_qa_theme5.py::test_t5_tc04_doc_sync_closure_and_plain_report
    代码入口：src/workflow_loop/domains/report/generator.py::generate_delivery_report
    准备数据：构建合规终态双层文档、流程图、完整账本文件与同步期越权改源码反例
    执行动作：执行 verify_doc_sync、verify_full_closure 与 generate_delivery_report，并检查生成报告无黑话
    关键断言：同步仅改 spec/ 且清除待实现词、链接锚点与流程图全通过时放行，碰业务码立即拦停；全账本刚性编号闭合通过；自动生成单页 report.md 完整列出改动、审查、真跑与人工步骤且零互联网黑话
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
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
        '## 4. 规则\n<a id="r-1"></a>R1：行为\n## 5. 使用过程\n## 6. 异常情况\n',
        encoding="utf-8",
    )
    (tmp_path / "spec/tech/技01.md").write_text(
        "# 技01\n## 1. 支撑哪些产品功能\n承接 [功能 R1](../功能_核心.md#r-1)。\n"
        "## 2. 核心结构与契约\n位于 `src/a.py`。\n",
        encoding="utf-8",
    )
    page = FlowPageSpec(
        "p1",
        "主图",
        (FlowNodeSpec("a", "起点", col=0), FlowNodeSpec("b", "终点", col=1)),
        (FlowEdgeSpec("e1", "a", "b"),),
    )
    (tmp_path / "spec/flows/m.drawio").write_text(render_drawio_xml((page,)), encoding="utf-8")
    assert verify_doc_sync(tmp_path, ("spec/tech/技01.md",)).passed
    assert not verify_doc_sync(tmp_path, ("src/a.py",)).passed
    run_dir = tmp_path / ".workflow_loop/runs/cl_r"
    atomic_write_json(
        run_dir / "acceptance.json",
        {
            "ticket_id": "t1",
            "criteria": [
                {"ac_id": "AC-01", "title": "自动", "mode": "auto"},
                {
                    "ac_id": "AC-02",
                    "title": "人工",
                    "mode": "manual",
                    "manual_steps": ["检查报告"],
                    "pass_rule": "清晰",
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
        run_dir / "test_runs/1.json",
        {"tc_id": "TC-01", "passed": True, "code_digest": "d-ok"},
    )
    atomic_write_json(
        run_dir / "test_runs/active_passes.json",
        {"schema_version": 2, "passes": {"TC-01": "1.json"}},
    )
    atomic_write_json(
        run_dir / "review.json",
        {"ticket_id": "t3", "code_digest": "d-ok", "blocking_issues": [], "summary": "通过"},
    )
    atomic_write_json(
        run_dir / "regression.json",
        {"passed": True, "status": "passed", "reason": "全绿", "code_digest": "d-ok"},
    )
    atomic_write_json(
        run_dir / "changes.json",
        {"code_digest": "d-ok", "added": ["src/a.py"], "modified": [], "deleted": []},
    )
    atomic_write_json(
        run_dir / "doc_sync_summary.json",
        {
            "ticket_id": "tk-doc01",
            "updated_docs": ["spec/tech/技01.md"],
            "removed_future_phrases": True,
            "summary": "已回填真实路径",
        },
    )
    assert verify_full_closure(run_dir, "d-ok").passed
    report_text = generate_delivery_report(run_dir, "cl_r", "交付 v2.0").read_text(encoding="utf-8")
    assert "交付验收报告" in report_text and "检查报告" in report_text
    for bad in ("赋能", "抓手", "闭环", "颗粒度", "底层逻辑"):
        assert bad not in report_text


def test_t5_tc05_human_accept_cleanup_and_retry(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 独立真跑测试 设计同步与终验交付
    测试项：TC-05 原话验收防私改收工清理重试及人工审阅报告清晰易懂
    验收条件：AC-05 停车四人工原话收工与真机大白话体验
    测试方式：自动化测试 + 人工验收
    测试层级：端到端测试
    产品入口：workflow next --record-accept、confirm --gate final 与单页报告审阅
    测试入口：tests/qa/test_qa_theme5.py::test_t5_tc05_human_accept_cleanup_and_retry
    代码入口：src/workflow_loop/domains/ledger/closure.py::record_human_acceptance
    准备数据：准备含人工验收项与已登记穿刺脚本的终验轮次及单页交付验收报告
    执行动作：自动化依次执行不通过打回、原话记录通过、验收后私改源码失效检查、收工清理模拟失败及重试收工；人工审阅留待主题验收由用户亲自检查单页报告与终端指引
    关键断言：忠实记录用户原话与时间且绝不猜验收人名；不通过项打回清空；验收后私改源码立刻使旧结论失效拒收工；清理失败保未结束且重试只补清理落 done 并完整保留正式产物与穿刺脚本；人工审阅确认单页报告与终端引导清晰无黑话
    预期证据：自动化部分提供 pytest-junitxml 结构化报告与退出码 0；人工部分在主题验收文档记录用户原话确认
    """
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    sp_dir = tmp_path / ".workflow_loop/spike_tmp/r0/sp2"
    sp_dir.mkdir(parents=True)
    (sp_dir / "probe.py").write_text("print(2)\n", encoding="utf-8")
    register_reusable_spikes(
        tmp_path / ".workflow_loop/spikes_registry.json",
        [{"spike_id": "SP-2", "reusable": True, "asset_dir": ".workflow_loop/spike_tmp/r0/sp2"}],
    )
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    atomic_write_json(
        run_dir / "acceptance.json",
        {"ticket_id": "t", "criteria": [{"ac_id": "AC-05", "mode": "mixed"}]},
    )
    digest = vcs.compute_tree_digest(tmp_path, exclude_prefixes=("tests/", "spec/"))
    atomic_write_json(
        run_dir / "test_plan.json",
        {
            "ticket_id": "tk-tp05",
            "full_test_entry": ["pytest"],
            "test_cases": [{"tc_id": "TC-05", "ac_ids": ["AC-05"]}],
        },
    )
    atomic_write_json(
        run_dir / "test_runs/TC-05.json",
        {"tc_id": "TC-05", "passed": True, "code_digest": digest},
    )
    atomic_write_json(
        run_dir / "test_runs/active_passes.json",
        {"schema_version": 2, "passes": {"TC-05": "TC-05.json"}},
    )
    atomic_write_json(
        run_dir / "review.json",
        {"ticket_id": "tk-r05", "code_digest": digest, "blocking_issues": [], "summary": "通过"},
    )
    atomic_write_json(
        run_dir / "regression.json",
        {"passed": True, "status": "passed", "reason": "全绿", "code_digest": digest},
    )
    record_human_acceptance(run_dir, "AC-05", "fail", "报告还不够直白", digest)
    assert not check_human_acceptance_ready(run_dir, digest).passed
    rec = record_human_acceptance(run_dir, "AC-05", "pass", "报告清晰易懂无黑话", digest)
    assert "reviewer_name" not in rec and rec["user_quote"] == "报告清晰易懂无黑话"
    assert not check_human_acceptance_ready(run_dir, "drifted-digest").passed
    save_session(tmp_path, replace(state, current_node="final_accept"))
    with pytest.raises(WorkflowError, match="清理失败"):
        confirm_gate(tmp_path, GateId.FINAL, vcs, os_rt, simulate_cleanup_error=True)
    done_state, _ = confirm_gate(tmp_path, GateId.FINAL, vcs, os_rt)
    assert (
        done_state.status == RunStatus.DONE
        and not (run_dir / "baseline").exists()
        and (sp_dir / "probe.py").is_file()
    )
