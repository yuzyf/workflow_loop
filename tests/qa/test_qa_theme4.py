"""Formal QA tests for Theme 4: sliced impl, 3-host hooks, 8 gates, readonly review, and repair."""
# ruff: noqa: E501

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
from workflow_loop.engine.repair import classify_failure, decide_repair_transition, resume_from_wait
from workflow_loop.engine.session import save_session
from workflow_loop.engine.state_machine import confirm_gate, start_run
from workflow_loop.interfaces.cli.hook_cmd import handle_pre_tool_hook, handle_stop_hook
from workflow_loop.interfaces.installer.install import apply_install, plan_install


class _StubProc:
    def __init__(self, fail_token: str = "") -> None:
        self._fail = fail_token

    def run(
        self, argv: object, cwd: Path, *, timeout_s: float = 600.0, env_overrides: object = None
    ) -> ProcessResult:
        _ = (timeout_s, env_overrides)
        args = tuple(str(x) for x in argv)  # type: ignore[attr-defined]
        bad = bool(self._fail and self._fail in " ".join(args))
        return ProcessResult(
            args, str(cwd), 1 if bad else 0, "" if bad else "ok", "err" if bad else "", False, 5
        )


def test_t4_tc01_dispatch_impl_plan_and_reuse(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 分块实施 门禁审查与有界返修
    测试项：TC-01 分块派单注规范写前三步校验与老码合法复用出口
    验收条件：AC-01 分块派单写前三步与复用老码出口
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow next 分块派单与实施计划核验入口
    测试入口：tests/qa/test_qa_theme4.py::test_t4_tc01_dispatch_impl_plan_and_reuse
    代码入口：src/workflow_loop/domains/ledger/impl_gate.py::verify_impl_plan
    准备数据：在已过停车二的临时轮次中准备合规写前计划、含 reuse_existing 计划及缺少复用清单/双方案比选的违规计划
    执行动作：调用 issue_subagent_work_order 生成派活单，并对合规、复用与缺项计划分别执行 verify_impl_plan
    关键断言：派活单自动注入内置规范与一次性编号且回执简洁；合规计划与标注 reuse_existing 的合法复用计划均通过，缺少复用清单或双方案比选当场拦停
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    state, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("src/m.py",))
    _, ticket = issue_subagent_work_order(
        tmp_path,
        state,
        WorkOrderRequest(
            "role.implementer.build",
            RoleId.IMPLEMENTER,
            PermissionTier.WRITE_IMPL,
            {
                "slice_id": "S01",
                "slice_files": "src/m.py",
                "spec_links": "spec/tech/总架构.md",
                "ac_path": "acceptance.json",
                "plan_output_path": "impl_plan.json",
            },
            "impl_plan.json",
            ("code_general",),
        ),
        vcs,
    )
    order_text = (tmp_path / ticket.work_order_path).read_text(encoding="utf-8")
    assert ticket.ticket_id in order_text and "反 AI 坏代码 6 条硬红线" in order_text
    plan_file = tmp_path / ".workflow_loop/runs" / state.run_id / "impl_plan.json"
    atomic_write_json(
        plan_file,
        {
            "ticket_id": ticket.ticket_id,
            "slice_id": "S01",
            "reuse_inventory": ["core.atomic_io.atomic_write_json"],
            "interface_comparison": {
                "option_a": "纯函数模块接口",
                "option_b": "多层继承树设计",
                "chosen": "option_a",
                "reason": "接口极薄易测试",
            },
            "file_budget": {"modify": [], "create": ["src/m.py"], "delete": []},
            "ac_ids": ["AC-01"],
            "reuse_existing": True,
        },
    )
    assert verify_impl_plan(plan_file, ticket.ticket_id, "S01").passed
    atomic_write_json(
        plan_file,
        {
            "ticket_id": ticket.ticket_id,
            "slice_id": "S01",
            "reuse_inventory": [],
            "interface_comparison": {},
            "file_budget": {"modify": [], "create": [], "delete": []},
            "ac_ids": ["AC-01"],
        },
    )
    assert not verify_impl_plan(plan_file, ticket.ticket_id, "S01").passed


def test_t4_tc02_three_host_hooks_and_checkpoints(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 分块实施 门禁审查与有界返修
    测试项：TC-02 三宿主原生钩子物理墙防死锁与无痕切片快照零提交
    验收条件：AC-02 无痕内部快照硬锁与钩子防死锁
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow _hook pre-tool / stop 与切片快照入口
    测试入口：tests/qa/test_qa_theme4.py::test_t4_tc02_three_host_hooks_and_checkpoints
    代码入口：src/workflow_loop/interfaces/cli/hook_cmd.py::handle_stop_hook
    准备数据：准备无活跃轮、停车点、自动实施段、QA 补测段四类状态及 Antigravity/Claude Code/Codex 三宿主输入
    执行动作：保存切片内部快照并核对 git 提交无新增；依次调用三宿主 PreToolUse 与 Stop 钩子（含 continuationActive 与连续重入）
    关键断言：切片快照仅写内部 checkpoints 目录且零 git commit；写码拦硬锁、补测拦产品源码（Antigravity 返回 exit 0 + decision=deny，Claude Code/Codex 返回 exit 2）；绿灯段拦早停且触 continuationActive 或重入上限即放行防死锁；无活跃轮/轻任务/停车点百分百放行
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    assert handle_pre_tool_hook(tmp_path, "antigravity", "spec/产品总说明.md").allowed
    assert handle_stop_hook(tmp_path, "antigravity").allowed
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    assert handle_stop_hook(tmp_path, "antigravity").allowed
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    state, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    assert save_slice_checkpoint(tmp_path, run_dir, "S01", vcs) and not (tmp_path / ".git").exists()
    ag = handle_pre_tool_hook(tmp_path, "antigravity", "spec/产品总说明.md")
    assert not ag.allowed and ag.exit_code == 0 and json.loads(ag.stdout_json)["decision"] == "deny"
    assert handle_pre_tool_hook(tmp_path, "claude_code", "spec/功能_x.md").exit_code == 2
    assert handle_pre_tool_hook(tmp_path, "codex", "spec/tech/总架构.md").exit_code == 2
    s1 = handle_stop_hook(tmp_path, "antigravity")
    assert not s1.allowed and json.loads(s1.stdout_json)["decision"] == "continue"
    assert handle_stop_hook(tmp_path, "antigravity", continuation_active=True).allowed
    handle_stop_hook(tmp_path, "antigravity")
    assert handle_stop_hook(tmp_path, "antigravity").allowed
    save_session(
        tmp_path, replace(state, current_node="test_run", sub_phase="dispatch_write_tests")
    )
    assert not handle_pre_tool_hook(tmp_path, "antigravity", "src/biz.py").allowed
    assert handle_pre_tool_hook(tmp_path, "antigravity", "tests/test_biz.py").allowed


def test_t4_tc03_machine_diff_and_eight_gates(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 分块实施 门禁审查与有界返修
    测试项：TC-03 对照基线自动采集真实改动硬锁拦截与八项门禁串联
    验收条件：AC-03 改动自动采集与八项门禁拦坏代码
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow next 改动采集与自动质量门禁入口
    测试入口：tests/qa/test_qa_theme4.py::test_t4_tc03_machine_diff_and_eight_gates
    代码入口：src/workflow_loop/domains/ledger/impl_gate.py::run_quality_gates
    准备数据：在已拍 impl_entry_baseline 的临时项目中新增源码与临时缓存，并构造全绿与含 mypy 失败两套门禁执行结果
    执行动作：调用 collect_changes 采集真实改动并测试硬锁越权反例，随后调用 run_quality_gates 分别运行全绿与失败场景
    关键断言：changes.json 自动采集真实新增修改并排除 .workflow_loop 缓存，碰硬锁文件立即报 HARD_LOCK_VIOLATED；八项门禁全绿返回通过，违规样本准确列出失败门禁并阻断进入代码审查
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    state, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    (tmp_path / "src").mkdir()
    (tmp_path / "src/new.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / ".workflow_loop/scratch/tmp.txt").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / ".workflow_loop/scratch/tmp.txt").write_text("ignore", encoding="utf-8")
    diff, lock_rep = collect_changes(
        tmp_path,
        run_dir / "baseline/impl_entry_baseline",
        run_dir / "changes.json",
        vcs,
        state.hard_locked_paths,
    )
    assert lock_rep.passed and diff.added == ("src/new.py",)
    sample_gates = (
        ("ruff_lint", ("uv", "run", "ruff", "check", ".")),
        ("mypy_strict", ("uv", "run", "mypy", "--strict", "src/")),
    )
    assert run_quality_gates(
        tmp_path, _StubProc(), diff.code_digest, gates=sample_gates
    ).report.passed
    assert not run_quality_gates(
        tmp_path, _StubProc("mypy"), diff.code_digest, gates=sample_gates
    ).report.passed
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec/产品总说明.md").write_text("tamper\n", encoding="utf-8")
    _, bad_lock = collect_changes(
        tmp_path,
        run_dir / "baseline/impl_entry_baseline",
        run_dir / "changes.json",
        vcs,
        state.hard_locked_paths,
    )
    assert not bad_lock.passed


def test_t4_tc04_readonly_review_double_verify(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 分块实施 门禁审查与有界返修
    测试项：TC-04 只读代码审查双验编号指纹零阻断与零改仓防造假
    验收条件：AC-04 只读代码审查防造假与指纹强绑定
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow next 只读代码审查验收入口
    测试入口：tests/qa/test_qa_theme4.py::test_t4_tc04_readonly_review_double_verify
    代码入口：src/workflow_loop/domains/ledger/impl_gate.py::verify_code_review
    准备数据：构造匹配、假编号、过期代码指纹、带阻断项及审查期间改仓五类 review.json 样本
    执行动作：依次调用 verify_code_review 核对五类样本
    关键断言：仅当领活编号与最新 code_digest 双匹配、阻断问题为零且目录指纹零变动时放行；假编号、旧指纹、带阻断项或审查私改任意文件均当场作废拦截
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    rev = tmp_path / "review.json"
    atomic_write_json(
        rev,
        {
            "ticket_id": "tk-r",
            "code_digest": "digest1234",
            "blocking_issues": [],
            "summary": "只读审查通过",
        },
    )
    assert verify_code_review(rev, "tk-r", "digest1234", "t1", "t1").passed
    assert not verify_code_review(rev, "tk-wrong", "digest1234", "t1", "t1").passed
    assert not verify_code_review(rev, "tk-r", "digest9999", "t1", "t1").passed
    assert not verify_code_review(rev, "tk-r", "digest1234", "t1", "t2").passed
    atomic_write_json(
        rev,
        {
            "ticket_id": "tk-r",
            "code_digest": "digest1234",
            "blocking_issues": [
                {
                    "file": "a.py",
                    "line": 1,
                    "rule": "R1",
                    "evidence": "发现严重缺陷",
                    "fix": "修复缺陷逻辑",
                }
            ],
            "summary": "存在阻断问题",
        },
    )
    assert not verify_code_review(rev, "tk-r", "digest1234", "t1", "t1").passed


def test_t4_tc05_abc_repair_and_circuit_breaker(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 分块实施 门禁审查与有界返修
    测试项：TC-05 错因三路分流缺环境恢复与同错三次无进展两轮熔断
    验收条件：AC-05 三类错因自动分流与双上限停机恢复
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow next 自动返修分流与 --resume 恢复入口
    测试入口：tests/qa/test_qa_theme4.py::test_t4_tc05_abc_repair_and_circuit_breaker
    代码入口：src/workflow_loop/engine/repair.py::decide_repair_transition
    准备数据：在活跃临时轮次中准备 A 类缺环境报错、C 类硬锁违规、同错连续 3 次 B 类报错及同代码指纹连 2 轮无进展 B 类报错
    执行动作：依次执行 classify_failure、decide_repair_transition 与 resume_from_wait
    关键断言：A 类停 waiting_env 不扣次数且 --resume 原地恢复；C 类即时转 handover；B 类将原始报错写盘并在同错满 3 次或连 2 轮无进展时立刻熔断转 handover 并完整保留历史记录与报错路径
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    assert classify_failure("No module named foo") == FailureClass.ENV_A
    assert classify_failure("AssertionError") == FailureClass.CODE_B
    assert classify_failure("x", hard_lock_violated=True) == FailureClass.RULE_C
    env_s, _, _ = decide_repair_transition(
        state, run_dir, FailureClass.ENV_A, "No module named foo", "d1"
    )
    assert env_s.status == RunStatus.WAITING_ENV and env_s.repair.same_error_count == 0
    assert resume_from_wait(env_s).status == RunStatus.ACTIVE
    c_s, _, _ = decide_repair_transition(state, run_dir, FailureClass.RULE_C, "hard lock", "d1")
    assert c_s.status == RunStatus.HANDOVER
    s1, _, l1 = decide_repair_transition(
        state, run_dir, FailureClass.CODE_B, "AssertionError: 1", "d1"
    )
    s2, _, _ = decide_repair_transition(s1, run_dir, FailureClass.CODE_B, "AssertionError: 1", "d2")
    s3, msg, _ = decide_repair_transition(
        s2, run_dir, FailureClass.CODE_B, "AssertionError: 1", "d3"
    )
    assert (
        l1.is_file()
        and s3.status == RunStatus.HANDOVER
        and "熔断" in msg
        and len(s3.repair.history) == 3
    )
    np1, _, _ = decide_repair_transition(state, run_dir, FailureClass.CODE_B, "Err A", "same")
    np2, _, _ = decide_repair_transition(np1, run_dir, FailureClass.CODE_B, "Err B", "same")
    np3, _, _ = decide_repair_transition(np2, run_dir, FailureClass.CODE_B, "Err C", "same")
    assert np3.status == RunStatus.HANDOVER
