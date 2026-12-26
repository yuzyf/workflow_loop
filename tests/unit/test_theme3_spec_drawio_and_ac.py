"""Theme 3 behavior tests covering draw.io 5 checks, dual-layer spec, spike hygiene, and AC lock."""

from __future__ import annotations

from pathlib import Path

from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.atomic_io import atomic_write_json
from workflow_loop.core.models import GateId, StrategyId
from workflow_loop.core.prompting import load_standard_doc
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
from workflow_loop.domains.spec_checker.section_checker import check_spec_required_sections
from workflow_loop.domains.spec_checker.sync_checker import check_tech_sync_fidelity
from workflow_loop.domains.spike.manager import check_spike_hygiene
from workflow_loop.engine.state_machine import confirm_gate, start_run
from workflow_loop.interfaces.installer.install import apply_install, plan_install


def test_drawio_template_and_five_defect_checks(tmp_path: Path) -> None:
    page = FlowPageSpec(
        page_id="p1",
        name="主流程",
        nodes=(
            FlowNodeSpec("n1", "用户提需求", "user", col=0, row=0),
            FlowNodeSpec("n2", "程序路由校验", "tech", col=1, row=0),
        ),
        edges=(FlowEdgeSpec("e1", "n1", "n2", "路由"),),
    )
    flows = tmp_path / "spec/flows"
    flows.mkdir(parents=True)
    good_file = flows / "master.drawio"
    good_file.write_text(render_drawio_xml((page,)), encoding="utf-8")
    assert check_drawio_directory(tmp_path).passed

    bad_xml = """<mxfile><diagram id="d1" name="Bad"><mxGraphModel><root>
      <mxCell id="0"/><mxCell id="1" parent="0"/>
      <mxCell id="n1" value="旧术语" vertex="1" parent="1">
        <mxGeometry x="0" y="0" width="100" height="50" as="geometry"/>
      </mxCell>
      <mxCell id="n2" value="重叠节点" vertex="1" parent="1">
        <mxGeometry x="20" y="10" width="100" height="50" as="geometry"/>
      </mxCell>
      <mxCell id="e1" edge="1" parent="1" source="n1" target="missing"/>
    </root></mxGraphModel></diagram></mxfile>"""
    bad_file = flows / "bad.drawio"
    bad_file.write_text(bad_xml, encoding="utf-8")
    rules = tmp_path / ".workflow_loop/flow_rules.json"
    atomic_write_json(rules, {"banned_terms": ["旧术语"], "required_phrases": ["必现短语"]})
    rep = check_drawio_file(bad_file, rules)
    codes = {item.code for item in rep.items}
    assert {
        "DRAWIO_DANGLING_EDGE",
        "DRAWIO_ORPHAN_NODE",
        "DRAWIO_OVERLAP",
        "DRAWIO_BANNED_TERM",
        "DRAWIO_REQUIRED_PHRASE",
    } <= codes


def test_product_boundary_links_and_two_stage_fidelity(tmp_path: Path) -> None:
    spec = tmp_path / "spec"
    tech = spec / "tech"
    tech.mkdir(parents=True)
    (spec / "产品总说明.md").write_text("# 总说明\n见 [安装](./功能_安装.md)\n", encoding="utf-8")
    (spec / "功能_安装.md").write_text(
        '<a id="r-1"></a>R1：预览安装不修改文件。\n', encoding="utf-8"
    )
    (tech / "技01_安装.md").write_text(
        "承接 [安装 R1](../功能_安装.md#r-1)\n待实现 `src/missing.py`\n", encoding="utf-8"
    )
    assert check_product_boundary(tmp_path).passed
    assert check_spec_links_and_coverage(tmp_path).passed
    assert check_tech_sync_fidelity(tmp_path, is_final_sync=False).passed
    final_rep = check_tech_sync_fidelity(tmp_path, is_final_sync=True)
    assert {i.code for i in final_rep.items} == {
        "TECH_DOC_FUTURE_PHRASE",
        "TECH_DOC_MISSING_CODE_REF",
    }

    (spec / "功能_安装.md").write_text(
        "调用 src/workflow_loop/cli.py\n见 [断链](./no.md#r-9)\n", encoding="utf-8"
    )
    assert not check_product_boundary(tmp_path).passed
    assert not check_spec_links_and_coverage(tmp_path).passed


def test_spike_hygiene_challenge_ac_five_violations_and_slicing(tmp_path: Path) -> None:
    spike_dir = tmp_path / ".workflow_loop/spike_tmp/r1/sp1"
    spike_dir.mkdir(parents=True)
    (spike_dir / "probe.py").write_text("print('ok')\n", encoding="utf-8")
    assert check_spike_hygiene(spike_dir, tmp_path).passed
    (spike_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")
    assert not check_spike_hygiene(spike_dir, tmp_path).passed

    challenge = tmp_path / "spec_challenge.json"
    atomic_write_json(
        challenge,
        {"ticket_id": "tk-1", "blocking_issues": [], "suggestions": [], "summary": "已核查通过"},
    )
    assert verify_spec_challenge(challenge, "tk-1", "hashA", "hashA").passed
    assert not verify_spec_challenge(challenge, "tk-wrong", "hashA", "hashB").passed

    (tmp_path / "spec").mkdir()
    (tmp_path / "spec/功能_示例.md").write_text(
        '<a id="r-1"></a>R1\n<a id="r-2"></a>R2\n', encoding="utf-8"
    )
    ac_path = tmp_path / "acceptance.json"
    atomic_write_json(
        ac_path,
        {
            "ticket_id": "tk-2",
            "criteria": [
                {
                    "ac_id": "AC-01",
                    "title": "反例",
                    "mode": "manual",
                    "spec_anchors": ["spec/功能_示例.md#r-99"],
                    "precondition": "状态A",
                    "action": " ",
                    "pass_rule": "功能正常",
                    "fail_rule": "失败",
                    "manual_steps": [],
                }
            ],
        },
    )
    ac_rep = verify_acceptance_criteria(
        tmp_path,
        ac_path,
        "tk-2",
        "h1",
        "h1",
        required_rule_anchors=("spec/功能_示例.md#r-1", "spec/功能_示例.md#r-2"),
        required_bug_ids=("BUG-01",),
    )
    ac_codes = {i.code for i in ac_rep.items}
    assert {
        "AC_VAGUE_PHRASE",
        "AC_MANUAL_STEPS_MISSING",
        "AC_ANCHOR_NOT_FOUND",
        "AC_MISSING_RULE_COVERAGE",
        "AC_MISSING_BUG_COVERAGE",
    } <= ac_codes

    # Slicing: <=6 single slice, 10 files -> 3-6 per slice
    small = plan_implementation_slices(("a.py", "b.py"), ("AC-01",))
    assert len(small) == 1 and small[0].slice_id == "S01"
    big = plan_implementation_slices(tuple(f"f{i}.py" for i in range(10)), ("AC-01", "AC-02"))
    assert all(3 <= len(s.files) <= 6 for s in big)
    assert write_tasks_plan(tmp_path / "tasks.json", big, ("AC-01", "AC-02")).passed

    # Permanent first impl_entry_baseline inheritance on stop-2
    os_rt = LocalOsRuntime()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    vcs = InPlaceBaselineVcs()
    start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs, confirm_clean=True)
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    locked_state, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("x.py",))
    assert locked_state.impl_entry_baseline_id == "impl_entry_baseline"


def test_spec_templates_and_required_sections_checker(tmp_path: Path) -> None:
    tpl = load_standard_doc("spec_templates")
    for token in ("产品背景与目标", "功能边界", "异常情况", "总架构.md"):
        assert token in tpl

    repo_root = Path(__file__).resolve().parents[2]
    assert check_spec_required_sections(repo_root).passed

    spec = tmp_path / "spec"
    (spec / "tech").mkdir(parents=True)
    (spec / "产品总说明.md").write_text("# 产品\n## 1. 术语\n", encoding="utf-8")
    (spec / "功能_演示.md").write_text("# 演示\n## 1. 规则\n", encoding="utf-8")
    (spec / "tech/总架构.md").write_text("# 架构\n## 1. 杂项\n", encoding="utf-8")
    (spec / "tech/技01_演示.md").write_text("# 技01\n## 1. 杂项\n", encoding="utf-8")

    rep = check_spec_required_sections(tmp_path)
    assert not rep.passed
    assert all(item.code == "SPEC_MISSING_REQUIRED_SECTION" for item in rep.items)
    locs = {item.location for item in rep.items}
    assert locs == {
        "spec/产品总说明.md",
        "spec/功能_演示.md",
        "spec/tech/总架构.md",
        "spec/tech/技01_演示.md",
    }
