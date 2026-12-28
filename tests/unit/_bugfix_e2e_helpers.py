"""Shared fixtures and CLI helpers for BUG-01/02/03 end-to-end state-machine tests."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

import pytest

from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.ports import ProcessResult
from workflow_loop.domains.spec_checker.drawio_template import (
    FlowEdgeSpec,
    FlowNodeSpec,
    FlowPageSpec,
    render_drawio_xml,
)
from workflow_loop.interfaces.cli.main import dispatch_command, parse_cli_args
from workflow_loop.interfaces.installer.install import apply_install, plan_install

REPO_ROOT = Path(__file__).resolve().parents[2]


class OkProc:
    """Stub process port returning exit code 0 for deterministic state-machine tests."""

    def run(
        self,
        argv: Sequence[str],
        cwd: Path,
        *,
        timeout_s: float = 600.0,
        env_overrides: Mapping[str, str] | None = None,
    ) -> ProcessResult:
        _ = (timeout_s, env_overrides)
        args = tuple(str(x) for x in argv)
        return ProcessResult(args, str(cwd), 0, "ok", "", False, 5)


class FailGateProc:
    """Stub process port returning sequential failing stderr messages."""

    def __init__(self, messages: list[str]) -> None:
        self._messages = messages
        self._idx = 0

    def run(
        self,
        argv: Sequence[str],
        cwd: Path,
        *,
        timeout_s: float = 600.0,
        env_overrides: Mapping[str, str] | None = None,
    ) -> ProcessResult:
        _ = (timeout_s, env_overrides)
        args = tuple(str(x) for x in argv)
        msg = self._messages[min(self._idx, len(self._messages) - 1)]
        self._idx += 1
        return ProcessResult(args, str(cwd), 1, "", msg, False, 5)


def cli_json(root: Path, *argv: str) -> dict[str, object]:
    """Invoke CLI parser and command dispatcher expecting exit code 0 and JSON output."""
    if "--" in argv:
        idx = argv.index("--")
        full = ["--project-root", str(root), *argv[:idx], "--json", *argv[idx:]]
    else:
        full = ["--project-root", str(root), *argv, "--json"]
    args = parse_cli_args(full)
    code, out = dispatch_command(args)
    assert code == 0
    return cast(dict[str, object], json.loads(out))


def cli_expect_error(root: Path, *argv: str) -> WorkflowError:
    """Invoke CLI parser and command dispatcher expecting a WorkflowError guard."""
    args = parse_cli_args(["--project-root", str(root), *argv, "--json"])
    with pytest.raises(WorkflowError) as exc_info:
        dispatch_command(args)
    return exc_info.value


def install_project(root: Path, *, design_initialized: bool = True) -> None:
    """Initialize an isolated project with minimal noop quality gate."""
    os_rt = LocalOsRuntime()
    apply_install(root, plan_install(root, os_rt, host_ids=("antigravity",)))
    proj_path = root / ".workflow_loop/project.json"
    data = read_json_object(proj_path)
    data["design_initialized"] = design_initialized
    data["quality_gates"] = [
        {"name": "noop", "argv": [sys.executable, "-c", "print('ok')"]},
    ]
    atomic_write_json(proj_path, data)


def write_two_rule_specs(root: Path, *, final_tech: bool = False) -> None:
    """Write compliant dual-layer product/tech specs with #r-1/#r-2 anchors and master.drawio."""
    (root / "spec/tech").mkdir(parents=True, exist_ok=True)
    (root / "spec/flows").mkdir(parents=True, exist_ok=True)
    (root / "spec/产品总说明.md").write_text(
        "# 示例产品\n## 1. 产品背景与目标\n目标清晰。\n"
        "## 2. 用户与场景\n日常使用。\n## 3. 产品边界\n聚焦核心。\n"
        "## 4. 主要流程\n见 [核心](./功能_核心.md)。\n## 5. 产品通用规则\n准确可靠。\n",
        encoding="utf-8",
    )
    (root / "spec/功能_核心.md").write_text(
        "# 核心\n## 1. 背景\n背景。\n## 2. 场景\n场景。\n## 3. 功能边界\n边界。\n"
        '## 4. 规则\n<a id="r-1"></a>R1：规则一。\n<a id="r-2"></a>R2：规则二。\n'
        "## 5. 使用过程\n步骤。\n## 6. 异常情况\n异常处理。\n",
        encoding="utf-8",
    )
    (root / "spec/tech/总架构.md").write_text(
        "# 总架构\n## 1. 文档定位与设计依据\n承接 [产品总说明](../产品总说明.md)。\n"
        "## 2. 分层架构\n清晰分层。\n"
        "## 3. 产品功能与技术设计映射\n- [功能_核心](../功能_核心.md) -> [技01](./技01_核心.md)\n",
        encoding="utf-8",
    )
    note = "已实现于 `src/a.py`。" if final_tech else "待实现 `src/a.py`。"
    (root / "spec/tech/技01_核心.md").write_text(
        "# 技01\n## 1. 支撑哪些产品功能\n"
        "承接 [R1](../功能_核心.md#r-1) 与 [R2](../功能_核心.md#r-2)。\n"
        f"## 2. 模块契约\n{note}\n",
        encoding="utf-8",
    )
    page = FlowPageSpec(
        "p1",
        "主流程",
        (FlowNodeSpec("n1", "输入", col=0), FlowNodeSpec("n2", "输出", col=1)),
        (FlowEdgeSpec("e1", "n1", "n2", "执行"),),
    )
    (root / "spec/flows/master.drawio").write_text(render_drawio_xml((page,)), encoding="utf-8")


def seed_acceptance(run_dir: Path, criteria: list[dict[str, object]]) -> None:
    """Write minimal acceptance.json for state-machine setup."""
    atomic_write_json(run_dir / "acceptance.json", {"ticket_id": "tk-seed", "criteria": criteria})


def make_repair_report(
    ticket_id: str,
    summary: str,
    *,
    root_cause: str = "测试根因",
) -> dict[str, object]:
    """Build a schema-valid repair_report.json payload."""
    return {
        "ticket_id": ticket_id,
        "slice_id": "S01",
        "root_cause": root_cause,
        "fixed_files": ["src/a.py"],
        "summary": summary,
    }


def make_bug_entry(bug_id: str, *, needs_rule_change: bool = False) -> dict[str, object]:
    """Build a schema-valid bug_reproduce entry."""
    return {
        "bug_id": bug_id,
        "reproduce_steps": f"复现步骤 {bug_id}",
        "observed_evidence": f"实际现象 {bug_id}",
        "root_cause": "需要改产品规则" if needs_rule_change else f"代码根因 {bug_id}",
        "needs_product_rule_change": needs_rule_change,
    }


def seed_closure_pair(run_dir: Path, digest: str, *, tc1_digest: str | None = None) -> None:
    """Seed two-AC / two-TC closure ledger artifacts (review, regression, test_runs)."""
    seed_acceptance(
        run_dir,
        [
            {"ac_id": "AC-01", "bug_id": "BUG-01", "mode": "auto"},
            {"ac_id": "AC-02", "bug_id": "BUG-02", "mode": "auto"},
        ],
    )
    atomic_write_json(
        run_dir / "test_plan.json",
        {
            "ticket_id": "tk-tp",
            "full_test_entry": ["pytest"],
            "test_cases": [
                {"tc_id": "TC-01", "ac_ids": ["AC-01"]},
                {"tc_id": "TC-02", "ac_ids": ["AC-02"]},
            ],
        },
    )
    atomic_write_json(
        run_dir / "review.json",
        {"ticket_id": "tk-r", "code_digest": digest, "blocking_issues": [], "summary": "ok"},
    )
    atomic_write_json(
        run_dir / "regression.json",
        {"passed": True, "status": "passed", "reason": "ok", "code_digest": digest},
    )
    atomic_write_json(
        run_dir / "test_runs/TC-01.json",
        {"tc_id": "TC-01", "passed": True, "code_digest": tc1_digest or digest},
    )
    atomic_write_json(
        run_dir / "test_runs/TC-02.json",
        {"tc_id": "TC-02", "passed": True, "code_digest": digest},
    )
    atomic_write_json(
        run_dir / "test_runs/active_passes.json",
        {"schema_version": 2, "passes": {"TC-01": "TC-01.json", "TC-02": "TC-02.json"}},
    )
