"""End-to-end pure CLI full lifecycle test from install -> start -> 4 stops -> report -> done."""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path
from typing import cast

import pytest

from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.domains.spec_checker.drawio_template import (
    FlowEdgeSpec,
    FlowNodeSpec,
    FlowPageSpec,
    render_drawio_xml,
)
from workflow_loop.domains.spec_checker.link_checker import check_spec_links_and_coverage
from workflow_loop.domains.spec_checker.sync_checker import check_tech_sync_fidelity
from workflow_loop.interfaces.cli.main import build_parser, dispatch_command, parse_cli_args
from workflow_loop.interfaces.cli.main import main as cli_main


def _cli_json(root: Path, *argv: str) -> dict[str, object]:
    if "--" in argv:
        idx = argv.index("--")
        full = ["--project-root", str(root), *argv[:idx], "--json", *argv[idx:]]
    else:
        full = ["--project-root", str(root), *argv, "--json"]
    args = parse_cli_args(full)
    code, out = dispatch_command(args)
    assert code == 0
    return cast(dict[str, object], json.loads(out))


def _cli_plain(root: Path, *argv: str) -> str:
    args = parse_cli_args(["--project-root", str(root), *argv])
    code, out = dispatch_command(args)
    assert code == 0
    return out


def _write_compliant_specs(root: Path, tech_final: bool = False) -> None:
    (root / "spec/tech").mkdir(parents=True, exist_ok=True)
    (root / "spec/flows").mkdir(parents=True, exist_ok=True)
    (root / "spec/产品总说明.md").write_text(
        "# 计算器\n## 1. 产品背景与目标\n做精确加法工具。\n"
        "## 2. 用户与场景\n用户输入两个整数。\n"
        "## 3. 产品边界\n仅支持整数加法。\n"
        "## 4. 主要流程\n见 [功能](./功能_计算.md)。\n"
        "## 5. 产品通用规则\n输出必须准确。\n",
        encoding="utf-8",
    )
    (root / "spec/功能_计算.md").write_text(
        "# 计算\n## 1. 背景\n支持整数相加。\n## 2. 场景\n调用加法。\n"
        '## 3. 功能边界\n支持整数。\n## 4. 规则\n<a id="r-1"></a>R1：返回两数之和。\n'
        "## 5. 使用过程\n调用 add(a, b)。\n## 6. 异常情况\n参数非法报错。\n",
        encoding="utf-8",
    )
    (root / "spec/tech/总架构.md").write_text(
        "# 总架构\n## 1. 文档定位与设计依据\n承接 [产品总说明](../产品总说明.md)。\n"
        "## 2. 分层架构\n单模块实现。\n"
        "## 3. 产品功能与技术设计映射\n- [功能_计算](../功能_计算.md) -> [技01](./技01_计算.md)\n",
        encoding="utf-8",
    )
    impl_note = "已落地于 `src/calc.py`。" if tech_final else "待实现 `src/calc.py`。"
    (root / "spec/tech/技01_计算.md").write_text(
        "# 技01\n## 1. 支撑哪些产品功能\n承接 [功能 R1](../功能_计算.md#r-1)。\n"
        f"## 2. 模块结构与契约\n{impl_note}\n",
        encoding="utf-8",
    )
    page = FlowPageSpec(
        "p1",
        "主流程",
        (FlowNodeSpec("n1", "输入数字", col=0), FlowNodeSpec("n2", "输出结果", col=1)),
        (FlowEdgeSpec("e1", "n1", "n2", "计算"),),
    )
    (root / "spec/flows/master.drawio").write_text(render_drawio_xml((page,)), encoding="utf-8")


def test_e2e_cli_from_scratch_full_pipeline_to_done(tmp_path: Path) -> None:
    # 1. Install with --apply-mcp and verify human-readable non-JSON output
    install_res = _cli_json(
        tmp_path, "maintain", "install", "--host", "opencode", "--apply-mcp", "--confirm"
    )
    assert install_res["installed"] is True
    proj_path = tmp_path / ".workflow_loop/project.json"
    proj_data = read_json_object(proj_path)
    proj_data["quality_gates"] = [
        {"name": "py_compile", "argv": [sys.executable, "-m", "py_compile", "src/calc.py"]}
    ]
    atomic_write_json(proj_path, proj_data)

    plain_status = _cli_plain(tmp_path, "status")
    assert "安装状态" in plain_status and "{" not in plain_status
    plain_route = _cli_plain(tmp_path, "route", "从零开发一个计算器")
    assert "可选路线" in plain_route and "from_scratch" in plain_route and "{" not in plain_route

    # 2. Start from_scratch and verify CLI confirm cannot bypass unverified design
    started = _cli_json(tmp_path, "start", "--intent", "from_scratch")
    run_id = str(started["run_id"])
    run_dir = tmp_path / ".workflow_loop/runs" / run_id
    assert cli_main(["--project-root", str(tmp_path), "confirm", "--gate", "design"]) == 1

    # 3. Write compliant dual-layer spec + drawio -> next dispatches readonly design_critic
    _write_compliant_specs(tmp_path, tech_final=False)
    t_critic = _cli_json(tmp_path, "next")
    assert t_critic["action"] == "dispatch_subagent" and t_critic["role"] == "design_critic"
    atomic_write_json(
        run_dir / "spec_challenge.json",
        {
            "ticket_id": t_critic["ticket_id"],
            "blocking_issues": [],
            "suggestions": [],
            "summary": "双层设计与流程图规则一致，无阻断问题",
        },
    )
    stop1 = _cli_json(tmp_path, "next")
    assert stop1["action"] == "wait_confirm" and stop1["stop_id"] == "design"
    _cli_json(tmp_path, "confirm", "--gate", "design")

    # 4. AC stage: next dispatches qa.draft_ac -> verify -> stop-2 -> confirm
    t_ac = _cli_json(tmp_path, "next")
    assert t_ac["action"] == "dispatch_subagent" and t_ac["role"] == "qa"
    atomic_write_json(
        run_dir / "acceptance.json",
        {
            "ticket_id": t_ac["ticket_id"],
            "criteria": [
                {
                    "ac_id": "AC-01",
                    "title": "整数相加准确",
                    "mode": "auto",
                    "spec_anchors": ["spec/功能_计算.md#r-1"],
                    "precondition": "导入模块函数",
                    "action": "调用 add(2, 3)",
                    "pass_rule": "返回值等于 5",
                    "fail_rule": "返回值不等于 5",
                },
                {
                    "ac_id": "AC-02",
                    "title": "单页报告易读",
                    "mode": "manual",
                    "spec_anchors": ["spec/功能_计算.md#r-1"],
                    "precondition": "生成 report.md",
                    "action": "人工打开报告审阅",
                    "pass_rule": "结构清晰无黑话",
                    "fail_rule": "含晦涩黑话或漏项",
                    "manual_steps": ["打开 report.md 确认五节清晰可读"],
                },
            ],
        },
    )
    stop2 = _cli_json(tmp_path, "next")
    assert stop2["action"] == "wait_confirm" and stop2["stop_id"] == "ac"
    _cli_json(tmp_path, "confirm", "--gate", "ac", "--slice-file", "src/calc.py")

    # 5. Impl slice -> quality gates -> readonly reviewer -> auto-enter test_plan
    t_impl = _cli_json(tmp_path, "next")
    assert t_impl["action"] == "dispatch_subagent" and t_impl["role"] == "implementer"
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src/calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8"
    )
    atomic_write_json(
        run_dir / "impl_plan.json",
        {
            "ticket_id": t_impl["ticket_id"],
            "slice_id": "S01",
            "reuse_inventory": ["内置加法运算符无需重造"],
            "interface_comparison": {
                "option_a": "纯函数 add(a, b)",
                "option_b": "包装计算器类",
                "chosen": "option_a",
                "reason": "极简纯函数零状态",
            },
            "file_budget": {"modify": [], "create": ["src/calc.py"], "delete": []},
            "ac_ids": ["AC-01", "AC-02"],
        },
    )
    t_rev = _cli_json(tmp_path, "next")
    assert t_rev["action"] == "dispatch_subagent" and t_rev["role"] == "reviewer"
    code_digest = str(read_json_object(run_dir / "changes.json")["code_digest"])
    atomic_write_json(
        run_dir / "review.json",
        {
            "ticket_id": t_rev["ticket_id"],
            "code_digest": code_digest,
            "blocking_issues": [],
            "summary": "纯函数简洁清晰，无阻断问题",
        },
    )

    # 6. Verify review auto-dispatches qa.review_tests -> stop-3 -> confirm
    t_tp = _cli_json(tmp_path, "next")
    assert t_tp["action"] == "dispatch_subagent" and t_tp["role"] == "qa"
    atomic_write_json(
        run_dir / "test_plan.json",
        {
            "ticket_id": t_tp["ticket_id"],
            "full_test_entry": [sys.executable, "-m", "pytest", "tests/test_calc.py"],
            "manual_only_ac_ids": ["AC-02"],
            "test_cases": [
                {
                    "tc_id": "TC-01",
                    "ac_ids": ["AC-01"],
                    "adapter": "pytest_junit",
                    "argv": [sys.executable, "-m", "pytest", "tests/test_calc.py"],
                    "targets": ["tests/test_calc.py"],
                }
            ],
        },
    )
    stop3 = _cli_json(tmp_path, "next")
    assert stop3["action"] == "wait_confirm" and stop3["stop_id"] == "test_plan"
    _cli_json(tmp_path, "confirm", "--gate", "test_plan")

    # 7. QA write tests -> real argv pytest -> auto regression -> auto dispatch doc_sync
    t_wt = _cli_json(tmp_path, "next")
    assert t_wt["action"] == "dispatch_subagent" and t_wt["permissions"] == "write_tests_only"
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests/test_calc.py").write_text(
        "import sys\nsys.path.insert(0, 'src')\nfrom calc import add\n"
        "def test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    atomic_write_json(
        run_dir / "test_registration.json",
        {
            "ticket_id": t_wt["ticket_id"],
            "test_files": ["tests/test_calc.py"],
            "registered_tc_ids": ["TC-01"],
            "summary": "已补齐计算器自动化测试",
        },
    )
    t_doc = _cli_json(tmp_path, "next")
    assert t_doc["action"] == "dispatch_subagent" and t_doc["role"] == "doc_sync"

    # 8. Doc sync -> verify_doc_sync + closure + report.md -> stop-4 -> record quote -> done
    _write_compliant_specs(tmp_path, tech_final=True)
    atomic_write_json(
        run_dir / "doc_sync_summary.json",
        {
            "ticket_id": t_doc["ticket_id"],
            "updated_docs": ["spec/tech/技01_计算.md"],
            "removed_future_phrases": True,
            "summary": "已同步真实代码路径并清除待实现词",
        },
    )
    stop4 = _cli_json(tmp_path, "next")
    assert stop4["action"] == "wait_confirm" and stop4["stop_id"] == "final"
    assert (run_dir / "report.md").is_file()
    assert "交付验收报告" in (run_dir / "report.md").read_text(encoding="utf-8")

    # 9. Record human acceptance quote and finalize
    _cli_json(
        tmp_path,
        "next",
        "--record-accept",
        "--ac",
        "AC-02",
        "--result",
        "pass",
        "--note",
        "报告清晰易懂，通过",
    )
    done = _cli_json(tmp_path, "confirm", "--gate", "final")
    assert done["status"] == "done"
    assert not (run_dir / "baseline").exists()
    assert (tmp_path / "src/calc.py").is_file()


def test_cli_uninstall_preview_abort_exclude_and_light_task_branches(tmp_path: Path) -> None:
    _cli_json(tmp_path, "maintain", "install", "--host", "antigravity", "--confirm")
    (tmp_path / "user_keep.txt").write_text("v0\n", encoding="utf-8")
    (tmp_path / "biz.py").write_text("X = 1\n", encoding="utf-8")

    # Abort with --exclude keeps user-modified file intact
    _cli_json(tmp_path, "start", "--intent", "from_scratch")
    (tmp_path / "user_keep.txt").write_text("user-edited\n", encoding="utf-8")
    (tmp_path / "biz.py").write_text("X = 2\n", encoding="utf-8")
    aborted = _cli_json(tmp_path, "abort", "--exclude", "user_keep.txt", "--confirm")
    assert aborted["status"] == "aborted"
    assert (tmp_path / "user_keep.txt").read_text(encoding="utf-8") == "user-edited\n"
    assert (tmp_path / "biz.py").read_text(encoding="utf-8") == "X = 1\n"

    # Light task escalate-dev and record-failure via CLI
    _cli_json(tmp_path, "start", "--intent", "light_task", "--goal", "整理说明")
    esc = _cli_json(tmp_path, "next", "--escalate-dev", "发现需要改代码")
    assert esc["status"] == "aborted" and esc["recommended_strategy"] == "product_change"

    _cli_json(tmp_path, "start", "--intent", "light_task", "--goal", "发版")
    failed = _cli_json(
        tmp_path, "next", "--record-failure", "--completed", "step1", "--failed", "push"
    )
    assert failed["status"] == "aborted"

    # Uninstall preview lists exact managed files before confirm + global preview works
    pre = _cli_json(tmp_path, "maintain", "uninstall")
    assert pre["requires_confirm"] is True and ".workflow_loop" in cast(
        list[object], pre["will_remove"]
    )
    g_pre = _cli_json(tmp_path, "maintain", "uninstall", "--global")
    assert g_pre["scope"] == "global" and g_pre["requires_confirm"] is True
    done_un = _cli_json(tmp_path, "maintain", "uninstall", "--confirm")
    assert done_un["scope"] == "project" and (tmp_path / "biz.py").is_file()
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--project-root", str(tmp_path), "maintain", "unknown"])


def test_spike_dispatch_rerun_ast_symbols_repair_links_doctor_and_clean(tmp_path: Path) -> None:
    _cli_json(tmp_path, "maintain", "install", "--host", "antigravity", "--confirm")

    # #5: doctor reports Python/tools/test_entry & set-test-entry updates project.json
    doc_rep = _cli_json(tmp_path, "maintain", "doctor")
    assert doc_rep["python_ok"] is True and isinstance(doc_rep["tools"], dict)
    view_te = _cli_json(tmp_path, "maintain", "set-test-entry")
    assert view_te["current"]["configured"] is False  # type: ignore[index]
    set_te = _cli_json(
        tmp_path,
        "maintain",
        "set-test-entry",
        "--platform",
        "darwin",
        "--",
        sys.executable,
        "-m",
        "pytest",
    )
    assert set_te["updated"] is True

    # #2: AST `path::symbol` check catches nonexistent symbols with suggestions
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src/demo.py").write_text(
        "def compute_total(x: int) -> int:\n    return x\n", encoding="utf-8"
    )
    (tmp_path / "spec/tech").mkdir(parents=True, exist_ok=True)
    (tmp_path / "spec/tech/技01.md").write_text(
        "实现位于 `src/demo.py::compute_total`。\n", encoding="utf-8"
    )
    assert check_tech_sync_fidelity(tmp_path, is_final_sync=True).passed
    (tmp_path / "spec/tech/技01.md").write_text(
        "实现位于 `src/demo.py::compute_totl`。\n", encoding="utf-8"
    )
    bad_sym = check_tech_sync_fidelity(tmp_path, is_final_sync=True)
    assert not bad_sym.passed and any(
        i.code == "TECH_DOC_UNKNOWN_SYMBOL" and "compute_total" in i.actual for i in bad_sym.items
    )

    # #3: maintain repair-links previews hash, rejects drift, and atomically inserts anchors
    (tmp_path / "spec/产品总说明.md").write_text(
        "## 1. 产品背景与目标\n见 [规则](./功能_演示.md#4-规则)\n", encoding="utf-8"
    )
    (tmp_path / "spec/功能_演示.md").write_text("# 演示\n## 4. 规则\n内容\n", encoding="utf-8")
    assert not check_spec_links_and_coverage(tmp_path).passed
    preview = _cli_json(tmp_path, "maintain", "repair-links")
    p_hash = str(preview["preview_hash"])
    assert preview["repairable_files"]
    applied = _cli_json(tmp_path, "maintain", "repair-links", "--apply-hash", p_hash)
    assert applied["applied"] is True and applied["inserted_count"] == 1
    assert '<a id="4-规则"></a>' in (tmp_path / "spec/功能_演示.md").read_text(encoding="utf-8")

    # #4: from_scratch --confirm-clean removes legacy acceptance/qa/impl/bug & traceability doc
    for legacy_dir in ("acceptance", "qa", "impl", "bug"):
        (tmp_path / legacy_dir).mkdir(exist_ok=True)
        (tmp_path / legacy_dir / "old.md").write_text("legacy\n", encoding="utf-8")
    (tmp_path / "需求交付追踪表.md").write_text("# old\n", encoding="utf-8")
    assert cli_main(["--project-root", str(tmp_path), "start", "--intent", "from_scratch"]) == 1
    started = _cli_json(tmp_path, "start", "--intent", "from_scratch", "--confirm-clean")
    run_id = str(started["run_id"])
    run_dir = tmp_path / ".workflow_loop/runs" / run_id
    for legacy_dir in ("acceptance", "qa", "impl", "bug"):
        assert not (tmp_path / legacy_dir).exists()
    assert not (tmp_path / "需求交付追踪表.md").exists()

    # #1: spike dispatch -> verify reusable -> controlled historical rerun preview & execute
    t_sp = _cli_json(tmp_path, "next", "--spike-id", "SP-01", "--spike-question", "验证脚本可执行")
    assert t_sp["action"] == "dispatch_subagent" and t_sp["role"] == "spiker"
    sp_rel = f".workflow_loop/spike_tmp/{run_id}/SP-01"
    probe_rel = f"{sp_rel}/probe.py"
    (tmp_path / probe_rel).write_text("print('spike ok')\n", encoding="utf-8")
    atomic_write_json(
        run_dir / "spike_conclusion_SP-01.json",
        {
            "ticket_id": t_sp["ticket_id"],
            "spike_id": "SP-01",
            "question": "验证脚本可执行",
            "conclusion": "脚本执行返回 0 且输出正常",
            "reusable": True,
            "asset_dir": sp_rel,
            "run_command": f"python3 {probe_rel}",
        },
    )
    verified = _cli_json(tmp_path, "next")
    assert verified["action"] == "continue" and "SP-01" in str(verified["summary"])
    rerun_pre = _cli_json(
        tmp_path, "next", "--rerun-spike", "SP-01", "--", sys.executable, probe_rel
    )
    assert rerun_pre["requires_confirm"] is True
    assert "--" in str(rerun_pre["next_cli"]) and probe_rel in str(rerun_pre["next_cli"])
    with pytest.raises(WorkflowError, match="禁止使用 -c"):
        _cli_json(
            tmp_path,
            "next",
            "--rerun-spike",
            "SP-01",
            "--",
            sys.executable,
            "-c",
            "print(1)",
        )
    follow_tokens = shlex.split(str(rerun_pre["next_cli"]))[1:]
    rerun_args = parse_cli_args(["--project-root", str(tmp_path), *follow_tokens])
    rc, rerun_out = dispatch_command(rerun_args)
    assert rc == 0
    rerun_ok = cast(dict[str, object], json.loads(rerun_out))
    assert rerun_ok["passed"] is True and rerun_ok["exit_code"] == 0
    assert (run_dir / "spike_reruns/SP-01.json").is_file()
