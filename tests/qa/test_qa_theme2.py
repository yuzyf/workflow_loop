"""Formal QA tests for Theme 2: status, 10-strategy routing, start, return, abort, light_task."""
# ruff: noqa: E501

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_loop.adapters.os_runtime import LocalOsRuntime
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
from workflow_loop.engine.session import inspect_status, load_active_session
from workflow_loop.engine.state_machine import confirm_gate, start_run
from workflow_loop.interfaces.cli.main import main as cli_main
from workflow_loop.interfaces.installer.install import apply_install, plan_install


def _setup_v2(tmp_path: Path, design_initialized: bool = True) -> None:
    os_rt = LocalOsRuntime()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    p = tmp_path / ".workflow_loop/project.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    data["design_initialized"] = design_initialized
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def test_t2_tc01_readonly_status_handoff_and_corrupt(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 轮次入口 十策略路由与生命周期
    测试项：TC-01 只读查态禁双开坏状态报错与交接卡行数上限
    验收条件：AC-01 只读查态禁双开与交接卡续跑
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow status --json 与 workflow start 入口
    测试入口：tests/qa/test_qa_theme2.py::test_t2_tc01_readonly_status_handoff_and_corrupt
    代码入口：src/workflow_loop/engine/session.py::inspect_status
    准备数据：准备未安装目录、已安装并启动一轮的临时项目以及损坏 session.json 反例
    执行动作：依次在未安装目录查态、启动首轮后查态与尝试双开、写入损坏 session.json 后再次查态
    关键断言：未安装查态零写盘；活跃轮次拒开第二轮并返回 ≤30 行交接卡摘要；损坏状态文件明确报损坏路径绝不误判空闲
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    idle = inspect_status(tmp_path)
    assert idle.install_state == "not_installed" and not (tmp_path / ".workflow_loop").exists()
    _setup_v2(tmp_path)
    vcs = InPlaceBaselineVcs()
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    snap = inspect_status(tmp_path)
    assert snap.active_run_id == state.run_id and len(snap.handoff_summary.splitlines()) <= 30
    with pytest.raises(WorkflowError, match="严禁双开"):
        start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    (tmp_path / ".workflow_loop/runs" / state.run_id / "session.json").write_text(
        "{corrupt", encoding="utf-8"
    )
    with pytest.raises(WorkflowError, match="损坏"):
        inspect_status(tmp_path)


def test_t2_tc02_ten_strategy_routing_and_guards(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 轮次入口 十策略路由与生命周期
    测试项：TC-02 十策略两步路由防否定误触老仓前置与多缺陷分流
    验收条件：AC-02 十策略两阶段路由与老仓基线插队
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow route 两阶段路由入口
    测试入口：tests/qa/test_qa_theme2.py::test_t2_tc02_ten_strategy_routing_and_guards
    代码入口：src/workflow_loop/engine/intent.py::route_confirmed_strategy
    准备数据：准备 design_initialized=false 的已安装老项目与 10 策略正常及违规输入样本
    执行动作：分别输入明确快捷口令、含否定词复合句、越界需求、互斥参数、轻任务碰代码、修缺陷改产品规则以及同轮双缺陷输入
    关键断言：整句明确口令命中唯一命令、否定复合句不误触发、越界需求列清单退出、互斥项与轻任务碰码被拦、修缺陷改规则提示转 product_change、未初始化老仓自动前置摸底且双缺陷分得 BUG-01 与 BUG-02
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    _setup_v2(tmp_path, design_initialized=False)
    assert route_utterance("查进度", tmp_path)["stage"] == "shortcut_matched"
    assert route_utterance("不要查进度，帮我做功能", tmp_path)["stage"] == "needs_confirmation"
    unsup = route_utterance("请帮我建一个常驻网页服务器并直连大模型", tmp_path)
    assert unsup["stage"] == "unsupported" and unsup["unsupported_items"]
    with pytest.raises(WorkflowError, match="互斥"):
        route_confirmed_strategy(
            StrategyId.FROM_SCRATCH, tmp_path, RouteOptions(confirm_clean=True, keep_spec=True)
        )
    with pytest.raises(WorkflowError, match="禁止走轻任务"):
        route_confirmed_strategy(
            StrategyId.LIGHT_TASK, tmp_path, RouteOptions(touches_code_or_rules=True)
        )
    with pytest.raises(WorkflowError, match="修改已定稿产品规则") as exc_info:
        route_confirmed_strategy(
            StrategyId.BUGFIX, tmp_path, RouteOptions(needs_product_rule_change=True)
        )
    assert "product_change" in exc_info.value.hint
    res = route_confirmed_strategy(
        StrategyId.BUGFIX, tmp_path, RouteOptions(bug_descriptions=("问题A", "问题B"))
    )
    assert res["prepend_design_init"] is True and res["bug_ids"] == ["BUG-01", "BUG-02"]


def test_t2_tc03_start_clean_guard_and_idempotent_confirm(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 轮次入口 十策略路由与生命周期
    测试项：TC-03 启轮残余清理防误清旧文档承接校验与幂等确认
    验收条件：AC-03 事务建账清场保护与关卡防连点
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow start 与 workflow confirm --gate 入口
    测试入口：tests/qa/test_qa_theme2.py::test_t2_tc03_start_clean_guard_and_idempotent_confirm
    代码入口：src/workflow_loop/engine/state_machine.py::confirm_gate
    准备数据：准备含旧 spec/、残余 .start_tx.tmp、历史穿刺登记及散落旧过程目录的隔离项目
    执行动作：分别执行无授权清场、承接缺文件/含旧过程目录反例、授权清场启轮，以及对同一关卡 design 连续确认两次
    关键断言：无授权遇旧文档拦停且一字未删；承接校验拦停残缺设计或散落旧过程目录；授权清场重建基线并继承历史穿刺脚本；重复确认同一关卡只提示幂等已确认绝不跨关
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    _setup_v2(tmp_path)
    (tmp_path / ".workflow_loop/.start_tx.tmp").write_text("residual", encoding="utf-8")
    register_reusable_spikes(
        tmp_path / ".workflow_loop/spikes_registry.json",
        [{"spike_id": "SP-1", "reusable": True, "asset_dir": ".workflow_loop/spike_tmp/x"}],
    )
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec/产品总说明.md").write_text("# old\n", encoding="utf-8")
    vcs = InPlaceBaselineVcs()
    os_rt = LocalOsRuntime()
    with pytest.raises(WorkflowError, match="禁止删档"):
        start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    assert (tmp_path / "spec/产品总说明.md").is_file()
    with pytest.raises(WorkflowError, match="缺少必要文件"):
        start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs, keep_spec=True)
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs, confirm_clean=True)
    assert not (tmp_path / ".workflow_loop/.start_tx.tmp").exists()
    assert (tmp_path / ".workflow_loop/runs" / state.run_id / "spikes.json").is_file()
    s1, _ = confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    s2, msg = confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    assert s1.current_node == "ac" and s2.current_node == "ac" and "幂等" in msg


def test_t2_tc04_return_preview_and_scoped_invalidation(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 轮次入口 十策略路由与生命周期
    测试项：TC-04 退回六项预演按编号局部失效与保留首次写码基线
    验收条件：AC-04 显式退回预演与精准局部失效
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow return --dry-run 与正式退回入口
    测试入口：tests/qa/test_qa_theme2.py::test_t2_tc04_return_preview_and_scoped_invalidation
    代码入口：src/workflow_loop/engine/invalidation.py::apply_return
    准备数据：推进轮次至 impl 阶段并写入主题 T1 与 T2 两条测试通过记录和首次 impl_entry_baseline
    执行动作：先对 T1 执行退回 spec 预演，再正式执行退回，最后尝试退回非法更晚环节
    关键断言：预演返回完整六项影响清单且不改盘；正式退回仅作废 T1 相关记录、完整保留 T2 证据与首次写码前基线；非法退回目标直接拒绝且状态不变
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    _setup_v2(tmp_path)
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
    pre = preview_return(tmp_path, "spec", ("T1",), "调整 T1 范围")
    assert (
        pre.target_node == "spec"
        and any("T1-01" in x for x in pre.will_invalidate)
        and any("T2-01" in x for x in pre.will_preserve)
    )
    assert load_active_session(tmp_path).current_node == "impl"
    returned, _ = apply_return(tmp_path, "spec", ("T1",), "调整 T1 范围")
    assert (
        returned.current_node == "spec" and returned.impl_entry_baseline_id == "impl_entry_baseline"
    )
    passes = json.loads((run_dir / "test_runs/active_passes.json").read_text(encoding="utf-8"))[
        "passes"
    ]
    assert "T1-01" not in passes and "T2-01" in passes
    with pytest.raises(WorkflowError, match="严格早于"):
        preview_return(tmp_path, "impl", ("T1",), "非法目标")


def test_t2_tc05_abort_preflight_and_resume_restore(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 轮次入口 十策略路由与生命周期
    测试项：TC-05 整轮作废四清单预检中断幂等续还与保护自改及穿刺
    验收条件：AC-05 整轮作废双备份还原与断电续恢
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow abort --dry-run 与 --confirm 入口
    测试入口：tests/qa/test_qa_theme2.py::test_t2_tc05_abort_preflight_and_resume_restore
    代码入口：src/workflow_loop/engine/rollback.py::apply_abort
    准备数据：在活跃轮次中修改旧文件、新建本轮文件、保留用户范围外自改文件及已登记穿刺脚本
    执行动作：执行纯只读四清单预检，模拟还原中途失败中断后重跑正式作废
    关键断言：预检准确列清四张清单；中途失败保持 active 状态并记录已还项；重跑仅继续未完项不覆写已还原文件，完整恢复旧文件、删本轮新档、不动用户自改且保留穿刺脚本，清备份后落 aborted
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    _setup_v2(tmp_path)
    (tmp_path / "old.py").write_text("orig\n", encoding="utf-8")
    (tmp_path / "user.txt").write_text("u0\n", encoding="utf-8")
    sp_dir = tmp_path / ".workflow_loop/spike_tmp/r0/sp1"
    sp_dir.mkdir(parents=True)
    (sp_dir / "probe.py").write_text("print('sp')\n", encoding="utf-8")
    register_reusable_spikes(
        tmp_path / ".workflow_loop/spikes_registry.json",
        [{"spike_id": "SP-1", "reusable": True, "asset_dir": ".workflow_loop/spike_tmp/r0/sp1"}],
    )
    vcs = InPlaceBaselineVcs()
    start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    (tmp_path / "old.py").write_text("edited\n", encoding="utf-8")
    (tmp_path / "created.py").write_text("new\n", encoding="utf-8")
    (tmp_path / "user.txt").write_text("u1\n", encoding="utf-8")
    pre = preview_abort(tmp_path, exclude_user_paths=("user.txt",))
    assert (
        "old.py" in pre.restorable_old_files
        and "created.py" in pre.deletable_new_files
        and pre.preserved_spikes
    )
    with pytest.raises(WorkflowError, match="模拟恢复中断"):
        apply_abort(tmp_path, exclude_user_paths=("user.txt",), simulate_fail_on="created.py")
    assert load_active_session(tmp_path).status == RunStatus.ACTIVE
    done = apply_abort(tmp_path, exclude_user_paths=("user.txt",))
    assert done.status == RunStatus.ABORTED
    assert (tmp_path / "old.py").read_text(encoding="utf-8") == "orig\n"
    assert not (tmp_path / "created.py").exists()
    assert (tmp_path / "user.txt").read_text(encoding="utf-8") == "u1\n"
    assert (sp_dir / "probe.py").is_file()


def test_t2_tc06_manual_close_and_light_task_cli(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 轮次入口 十策略路由与生命周期
    测试项：TC-06 写码后两阶段授权人工收工与无需开发极简四步流程
    验收条件：AC-06 授权提前收工保护与轻任务极简闭环
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow close-manual 与 light_task CLI 入口
    测试入口：tests/qa/test_qa_theme2.py::test_t2_tc06_manual_close_and_light_task_cli
    代码入口：src/workflow_loop/engine/rollback.py::close_manual
    准备数据：准备处于 spec 与 impl 的研发轮及无需开发轻任务轮
    执行动作：验证写码前及空原话拒收工、写码后模拟清理失败重试收工、轻任务单条批准难撤销动作、转研发与失败不回滚及 CLI 命令行实跑
    关键断言：写码前或空原话拒人工收工；写码后先落准备再清备份保代码与穿刺、未跑阶段标跳过绝不伪造通过、清理失败原参数重试成功；轻任务无重型备份、单条记录难撤销批准、转研发与失败保现场不回滚且 CLI 返回 0
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    _setup_v2(tmp_path)
    vcs = InPlaceBaselineVcs()
    os_rt = LocalOsRuntime()
    start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    with pytest.raises(WorkflowError, match="写码阶段之后"):
        close_manual(tmp_path, "太早收工")
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    confirm_gate(tmp_path, GateId.AC, vcs, os_rt)
    with pytest.raises(WorkflowError, match="用户原话"):
        close_manual(tmp_path, "   ")
    with pytest.raises(WorkflowError, match="清理失败"):
        close_manual(tmp_path, "用户原话：保留代码直接结束", simulate_cleanup_error=True)
    closed = close_manual(tmp_path, "用户原话：保留代码直接结束")
    assert (
        closed.status == RunStatus.CLOSED_MANUALLY
        and closed.closing_prepared
        and "test_run" in closed.skipped_stages
    )
    light = start_run(tmp_path, StrategyId.LIGHT_TASK, vcs, goal="更新文档并提交")
    assert not (tmp_path / ".workflow_loop/runs" / light.run_id / "baseline").exists()
    confirm_gate(tmp_path, GateId.LIGHT_DISCUSS, vcs, os_rt)
    approved = approve_irreversible_action(tmp_path, "git commit -m 'docs: polish'")
    assert "git commit -m 'docs: polish'" in approved.approved_actions
    esc, info = escalate_light_task_to_dev(tmp_path, "需要改业务码")
    assert esc.status == RunStatus.ABORTED and info["recommended_strategy"] == "product_change"
    start_run(tmp_path, StrategyId.LIGHT_TASK, vcs, goal="发版")
    assert record_light_task_failure(tmp_path, ("a",), ("c",), ("b",)).status == RunStatus.ABORTED
    assert cli_main(["--project-root", str(tmp_path), "status", "--json"]) == 0
    assert cli_main(["--project-root", str(tmp_path), "route", "查进度", "--json"]) == 0
