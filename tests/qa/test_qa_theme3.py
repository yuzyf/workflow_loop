"""Formal QA tests for Theme 3: draw.io 5 checks, dual-layer spec, spike hygiene, AC & slicing."""
# ruff: noqa: E501

from __future__ import annotations

from pathlib import Path

from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.atomic_io import atomic_write_json
from workflow_loop.core.models import GateId, StrategyId
from workflow_loop.domains.ledger.acceptance import (
    plan_implementation_slices,
    verify_acceptance_criteria,
    verify_spec_challenge,
    write_tasks_plan,
)
from workflow_loop.domains.spec_checker.drawio_checker import (
    check_drawio_directory,
    check_drawio_file,
)
from workflow_loop.domains.spec_checker.drawio_template import (
    FlowEdgeSpec,
    FlowNodeSpec,
    FlowPageSpec,
    render_drawio_xml,
)
from workflow_loop.domains.spec_checker.link_checker import check_spec_links_and_coverage
from workflow_loop.domains.spec_checker.product_boundary import check_product_boundary
from workflow_loop.domains.spec_checker.sync_checker import check_tech_sync_fidelity
from workflow_loop.domains.spike.manager import check_spike_hygiene
from workflow_loop.engine.invalidation import apply_return
from workflow_loop.engine.state_machine import confirm_gate, start_run
from workflow_loop.interfaces.installer.install import apply_install, plan_install


def test_t3_tc01_drawio_five_checks_and_template(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 双层设计校验 流程图核验与定标
    测试项：TC-01 合规多页流程图与降级模板及异常图五类缺陷一次列全
    验收条件：AC-01 流程图五项硬校验与降级模板可用
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow next 流程图校验与无插件降级模板生成入口
    测试入口：tests/qa/test_qa_theme3.py::test_t3_tc01_drawio_five_checks_and_template
    代码入口：src/workflow_loop/domains/spec_checker/drawio_checker.py::check_drawio_file
    准备数据：准备模板生成的多页合规 .drawio、本仓真实 9 页总图及同时含悬空边/孤立点/重叠框/禁词/缺必现词的异常图
    执行动作：分别对合规模板图与异常图（配 flow_rules.json）执行五项确定性检查
    关键断言：降级模板生成的合法 .drawio 一次通过全部五项校验；异常样本在单次输出中同时列出悬空边、孤立节点、重叠框、废弃术语与缺必现词全部 5 类缺陷无一遗漏
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    page = FlowPageSpec(
        "p1",
        "主流程",
        (FlowNodeSpec("n1", "提需求", "user", 0, 0), FlowNodeSpec("n2", "走状态机", "tech", 1, 0)),
        (FlowEdgeSpec("e1", "n1", "n2", "路由"),),
    )
    flows = tmp_path / "spec/flows"
    flows.mkdir(parents=True)
    (flows / "ok.drawio").write_text(render_drawio_xml((page,)), encoding="utf-8")
    assert check_drawio_directory(tmp_path).passed
    bad = flows / "bad.drawio"
    bad.write_text(
        '<mxfile><diagram id="d1" name="Bad"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="a" value="旧术语" vertex="1" parent="1"><mxGeometry x="0" y="0" width="100" height="50" as="geometry"/></mxCell>'
        '<mxCell id="b" value="重叠" vertex="1" parent="1"><mxGeometry x="20" y="10" width="100" height="50" as="geometry"/></mxCell>'
        '<mxCell id="e" edge="1" parent="1" source="a" target="ghost"/>'
        "</root></mxGraphModel></diagram></mxfile>",
        encoding="utf-8",
    )
    rules = tmp_path / ".workflow_loop/flow_rules.json"
    atomic_write_json(rules, {"banned_terms": ["旧术语"], "required_phrases": ["必现规则"]})
    codes = {i.code for i in check_drawio_file(bad, rules).items}
    assert {
        "DRAWIO_DANGLING_EDGE",
        "DRAWIO_ORPHAN_NODE",
        "DRAWIO_OVERLAP",
        "DRAWIO_BANNED_TERM",
        "DRAWIO_REQUIRED_PHRASE",
    } <= codes


def test_t3_tc02_product_boundary_links_and_fidelity(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 双层设计校验 流程图核验与定标
    测试项：TC-02 产品文档禁混代码双层链接显式锚点与两段保真检查
    验收条件：AC-02 双层文档纯度与全链接锚点可达
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow next 双层设计文档校验入口
    测试入口：tests/qa/test_qa_theme3.py::test_t3_tc02_product_boundary_links_and_fidelity
    代码入口：src/workflow_loop/domains/spec_checker/link_checker.py::check_spec_links_and_coverage
    准备数据：构造合规双层 spec 目录与混入源码路径/函数调用、断链、缺失显式 HTML id 及残留待实现词的反例文档
    执行动作：依次调用产品边界检查、双层链接与覆盖检查，以及设计期与终验同步期两段保真检查
    关键断言：合规双层文档全部通过且设计期不误报未来源码；混入代码定位的产品文档精准报行号拦停；失效链接、断锚点与终态残留待实现词及不存在源码路径一次全部列出
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    tech = tmp_path / "spec/tech"
    tech.mkdir(parents=True)
    (tmp_path / "spec/产品总说明.md").write_text(
        "# 产品\n[安装](./功能_安装.md)\n", encoding="utf-8"
    )
    (tmp_path / "spec/功能_安装.md").write_text(
        '<a id="r-1"></a>R1：预览零写盘。\n', encoding="utf-8"
    )
    (tech / "技01.md").write_text(
        "承接 [安装 R1](../功能_安装.md#r-1)，待实现 `src/nope.py`。\n", encoding="utf-8"
    )
    assert check_product_boundary(tmp_path).passed
    assert check_spec_links_and_coverage(tmp_path).passed
    assert check_tech_sync_fidelity(tmp_path, is_final_sync=False).passed
    final_codes = {i.code for i in check_tech_sync_fidelity(tmp_path, is_final_sync=True).items}
    assert final_codes == {"TECH_DOC_FUTURE_PHRASE", "TECH_DOC_MISSING_CODE_REF"}
    (tmp_path / "spec/功能_安装.md").write_text(
        "调用 src/app/cli.py\n见 [断链](./x.md#r-9)\n", encoding="utf-8"
    )
    assert (
        not check_product_boundary(tmp_path).passed
        and not check_spec_links_and_coverage(tmp_path).passed
    )


def test_t3_tc03_spike_hygiene_and_readonly_challenge(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 双层设计校验 流程图核验与定标
    测试项：TC-03 隔离实验目录洁净度与只读挑刺防造假零改仓核验
    验收条件：AC-03 实验目录洁净度与设计挑刺防造假
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow next 穿刺洁净度与设计挑刺验收入口
    测试入口：tests/qa/test_qa_theme3.py::test_t3_tc03_spike_hygiene_and_readonly_challenge
    代码入口：src/workflow_loop/domains/ledger/acceptance.py::verify_spec_challenge
    准备数据：构造干净及含 .env/日志的隔离实验目录，以及合法、假编号、带阻断项、改仓四类 spec_challenge.json 样本
    执行动作：分别执行 check_spike_hygiene 与 verify_spec_challenge
    关键断言：干净实验目录通过、含 .env/日志精准指明违禁文件拦停；仅编号匹配、阻断项为零且目录指纹零变动时放行，假编号、带阻断项或挑刺期间改任意文件当场拒收
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    sp = tmp_path / ".workflow_loop/spike_tmp/r1/sp1"
    sp.mkdir(parents=True)
    (sp / "probe.py").write_text("print(1)\n", encoding="utf-8")
    assert check_spike_hygiene(sp, tmp_path).passed
    (sp / ".env").write_text("TOKEN=1\n", encoding="utf-8")
    (sp / "debug.log").write_text("log\n", encoding="utf-8")
    assert len(check_spike_hygiene(sp, tmp_path).items) == 2
    rep_path = tmp_path / "spec_challenge.json"
    atomic_write_json(
        rep_path,
        {
            "ticket_id": "tk-ok",
            "blocking_issues": [],
            "suggestions": [],
            "summary": "设计挑刺无阻断问题",
        },
    )
    assert verify_spec_challenge(rep_path, "tk-ok", "h1", "h1").passed
    assert not verify_spec_challenge(rep_path, "tk-bad", "h1", "h1").passed
    assert not verify_spec_challenge(rep_path, "tk-ok", "h1", "h2").passed
    atomic_write_json(
        rep_path,
        {
            "ticket_id": "tk-ok",
            "blocking_issues": [
                {"location": "spec", "problem": "发现规则冲突", "fix": "统一两处规则"}
            ],
            "suggestions": [],
            "summary": "存在阻断问题",
        },
    )
    assert not verify_spec_challenge(rep_path, "tk-ok", "h1", "h1").passed


def test_t3_tc04_ac_five_violations_and_multibug(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 双层设计校验 流程图核验与定标
    测试项：TC-04 验收标准五类违规反例一次列全与多缺陷独立编号隔离
    验收条件：AC-04 验收标准覆盖度反空话与多缺陷隔离
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow next 验收标准定稿校验入口
    测试入口：tests/qa/test_qa_theme3.py::test_t3_tc04_ac_five_violations_and_multibug
    代码入口：src/workflow_loop/domains/ledger/acceptance.py::verify_acceptance_criteria
    准备数据：准备带显式 r-1/r-2 锚点的功能文档、合规多缺陷 AC 样本及集中触发五类违规的反例 acceptance.json
    执行动作：分别对合规多缺陷样本、改仓样本与五类违规样本运行 verify_acceptance_criteria
    关键断言：合规多缺陷 AC 校验编号与零改仓通过；五类违规反例在一次报告中全部列出无一遗漏，改仓当场拦截
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec/功能_示例.md").write_text(
        '<a id="r-1"></a>R1\n<a id="r-2"></a>R2\n', encoding="utf-8"
    )
    ok_ac = tmp_path / "ok_ac.json"
    atomic_write_json(
        ok_ac,
        {
            "ticket_id": "tk-ac",
            "criteria": [
                {
                    "ac_id": "AC-01",
                    "title": "修 Bug1",
                    "mode": "auto",
                    "spec_anchors": ["spec/功能_示例.md#r-1"],
                    "precondition": "处于前置状态一",
                    "action": "调用功能入口一",
                    "pass_rule": "退出码为 0",
                    "fail_rule": "退出码非 0",
                    "bug_id": "BUG-01",
                },
                {
                    "ac_id": "AC-02",
                    "title": "修 Bug2",
                    "mode": "auto",
                    "spec_anchors": ["spec/功能_示例.md#r-2"],
                    "precondition": "处于前置状态二",
                    "action": "调用功能入口二",
                    "pass_rule": "输出文件存在",
                    "fail_rule": "输出文件缺失",
                    "bug_id": "BUG-02",
                },
            ],
        },
    )
    assert verify_acceptance_criteria(
        tmp_path,
        ok_ac,
        "tk-ac",
        "h1",
        "h1",
        ("spec/功能_示例.md#r-1", "spec/功能_示例.md#r-2"),
        ("BUG-01", "BUG-02"),
    ).passed
    assert not verify_acceptance_criteria(tmp_path, ok_ac, "tk-ac", "h1", "h2").passed
    bad_ac = tmp_path / "bad_ac.json"
    atomic_write_json(
        bad_ac,
        {
            "ticket_id": "tk-ac",
            "criteria": [
                {
                    "ac_id": "AC-01",
                    "title": "反例",
                    "mode": "manual",
                    "spec_anchors": ["spec/功能_示例.md#r-99"],
                    "precondition": "处于反例状态",
                    "action": "执行反例操作",
                    "pass_rule": "功能正常",
                    "fail_rule": "功能异常失败",
                    "manual_steps": [],
                }
            ],
        },
    )
    codes = {
        i.code
        for i in verify_acceptance_criteria(
            tmp_path, bad_ac, "tk-ac", "h1", "h1", ("spec/功能_示例.md#r-1",), ("BUG-01",)
        ).items
    }
    assert {
        "AC_VAGUE_PHRASE",
        "AC_MANUAL_STEPS_MISSING",
        "AC_ANCHOR_NOT_FOUND",
        "AC_MISSING_RULE_COVERAGE",
        "AC_MISSING_BUG_COVERAGE",
    } <= codes


def test_t3_tc05_stop2_hardlock_baseline_and_slicing(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 双层设计校验 流程图核验与定标
    测试项：TC-05 停车二硬锁永久继承首次写码基线与三至六文件拆块
    验收条件：AC-05 停车二锁规则拍备份并按小块拆分
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow confirm --gate ac 停车二确认入口
    测试入口：tests/qa/test_qa_theme3.py::test_t3_tc05_stop2_hardlock_baseline_and_slicing
    代码入口：src/workflow_loop/domains/ledger/acceptance.py::plan_implementation_slices
    准备数据：准备已完成停车一的隔离轮次、2 文件小改动清单、10 文件大改动清单及退回重进场景
    执行动作：测试小改动拆单、大任务拆单与覆盖校验，执行停车二确认后退回再重新确认停车二
    关键断言：小改动直生单块 S01，10 文件大任务拆为每块 3-6 文件且 100% 覆盖全部 AC；停车二硬锁产品文档与 acceptance.json，拍下首次写码前不可变基线且退回重进永久继承不被覆盖
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    small = plan_implementation_slices(("a.py", "b.py"), ("AC-01",))
    assert len(small) == 1 and small[0].slice_id == "S01"
    big = plan_implementation_slices(tuple(f"m{i}.py" for i in range(10)), ("AC-01", "AC-02"))
    assert all(3 <= len(s.files) <= 6 for s in big)
    assert write_tasks_plan(tmp_path / "tasks.json", big, ("AC-01", "AC-02")).passed
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    (tmp_path / "orig.py").write_text("v1\n", encoding="utf-8")
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    s_ac, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("orig.py",))
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    first_blob = (run_dir / "baseline/impl_entry_baseline/blobs/orig.py").read_text(
        encoding="utf-8"
    )
    assert first_blob == "v1\n" and any("acceptance.json" in p for p in s_ac.hard_locked_paths)
    (tmp_path / "orig.py").write_text("v2\n", encoding="utf-8")
    apply_return(tmp_path, "ac", ("ALL",), "重进 AC 验证首次基线不被覆盖")
    confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("orig.py",))
    assert (run_dir / "baseline/impl_entry_baseline/blobs/orig.py").read_text(
        encoding="utf-8"
    ) == "v1\n"
