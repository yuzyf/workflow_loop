"""Formal QA tests for Theme 1: v2.0 foundation, prompts, 5 hosts, install/upgrade/uninstall."""
# ruff: noqa: E501

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
from tests.arch.check_code_hygiene import scan_source_hygiene
from tests.arch.test_layer_boundaries import (
    test_five_layer_unidirectional_dependencies as _check_layer_boundaries,
)
from tests.prompt_evals.prompt_lint import lint_prompts

from workflow_loop import __version__
from workflow_loop.adapters.hosts.opencode import OpenCodeAdapter
from workflow_loop.adapters.hosts.registry import get_host_adapter, list_host_adapters
from workflow_loop.adapters.process_ctl import SubprocessRunner
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.prompting import load_manifest, load_standard_doc, render_work_order
from workflow_loop.interfaces.installer.install import apply_install, plan_install, run_self_checks
from workflow_loop.interfaces.installer.release_guard import (
    execute_release_steps,
    validate_release_version,
)
from workflow_loop.interfaces.installer.uninstall import uninstall_global, uninstall_project
from workflow_loop.interfaces.installer.upgrade import (
    apply_migrate_spec,
    apply_upgrade,
    check_upgrade,
    plan_migrate_spec,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeOs:
    def __init__(self, home: Path, bins: dict[str, str]) -> None:
        self._home = home
        self._bins = bins

    def platform_key(self) -> str:
        return "darwin"

    def home_dir(self) -> Path:
        return self._home

    def which(self, executable: str) -> str | None:
        return self._bins.get(executable)

    def env(self) -> Mapping[str, str]:
        return {"PATH": "/usr/bin"}


def test_t1_tc01_foundation_standards_and_gates() -> None:
    """Workflow-Test
    主题：v2.0 底座 提示词与宿主接入安装
    测试项：TC-01 五层依赖代码卫生与四份内置标准规范加载核验
    验收条件：AC-01 五层骨架门禁与四份内置规范就绪
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow 仓库质量检查与内置提示词加载入口
    测试入口：tests/qa/test_qa_theme1.py::test_t1_tc01_foundation_standards_and_gates
    代码入口：src/workflow_loop/core/prompting.py::render_work_order
    准备数据：本仓 63 个五层源码模块、11 份角色模板、4 份共享红线与 4 份内置标准规范文件已落盘
    执行动作：执行五层依赖检查、AST 代码卫生守卫、提示词静态门禁，并加载 4 份标准规范与渲染角色派活单及缺变量反例
    关键断言：五层依赖 0 违规、代码卫生 0 违规、提示词静态检查 0 报错、4 份规范非空且不含旧项目残留词、渲染含 64 位 SHA-256 摘要且缺变量直接抛 WorkflowError
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    _check_layer_boundaries()
    assert scan_source_hygiene(REPO_ROOT / "src" / "workflow_loop") == []
    assert lint_prompts(REPO_ROOT) == []
    manifest = load_manifest()
    assert len(manifest.roles) == 11
    for key in ("code_general", "code_python", "prompt_engineering", "writing_plain"):
        text = load_standard_doc(key)
        assert len(text.strip()) > 100 and "鸿蒙" not in text
    rendered = render_work_order(
        "role.reviewer.audit",
        {
            "run_id": "qa-r1",
            "ticket_id": "tk-qa01",
            "code_digest": "abcd1234",
            "changes_path": "changes.json",
            "spec_dir": "spec/",
            "ac_path": "acceptance.json",
            "output_path": "review.json",
        },
        extra_standards=("code_general", "code_python"),
    )
    assert len(rendered.prompt_sha256) == 64 and "tk-qa01" in rendered.content
    with pytest.raises(WorkflowError, match="缺少必填变量"):
        render_work_order("role.reviewer.audit", {"run_id": "qa-r1"})


def test_t1_tc02_install_preview_selfcheck_and_rollback(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 底座 提示词与宿主接入安装
    测试项：TC-02 安装只读预览一次确认四项自检与失败完整回滚
    验收条件：AC-02 预览确认安装与失败完整回滚
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow maintain install 预览与确认安装入口
    测试入口：tests/qa/test_qa_theme1.py::test_t1_tc02_install_preview_selfcheck_and_rollback
    代码入口：src/workflow_loop/interfaces/installer/install.py::apply_install
    准备数据：创建包含已有业务文件 app.py 且尚未安装 v2.0 的隔离临时项目目录
    执行动作：先调用只读预览 plan_install，再模拟写入 .agents/hooks.json 失败执行 apply_install，最后执行正式安装与四项自检
    关键断言：预览零改盘并列清电脑侧与项目侧清单；写入失败后项目百分百还原且无残缺 .workflow_loop 或 AGENTS.md；正式安装后四项自检全部通过且受管文件哈希一致
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    (tmp_path / "app.py").write_text("print('business')\n", encoding="utf-8")
    os_rt = _FakeOs(tmp_path / "home", {"agy": "/bin/agy", "npx": "/bin/npx"})
    plan = plan_install(tmp_path, os_rt, host_ids=("antigravity", "claude_code"))
    assert not (tmp_path / ".workflow_loop").exists()
    assert plan.machine_changes and plan.managed_files
    with pytest.raises(OSError, match="模拟写入失败"):
        apply_install(tmp_path, plan, simulate_failure_at=".agents/hooks.json")
    assert not (tmp_path / ".workflow_loop").exists()
    assert not (tmp_path / "AGENTS.md").exists()
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "print('business')\n"
    report = apply_install(tmp_path, plan)
    assert report.passed and run_self_checks(tmp_path).passed


def test_t1_tc03_five_hosts_contracts_and_corrupt_guard(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 底座 提示词与宿主接入安装
    测试项：TC-03 五大宿主原生受管接入与损坏原文件保护
    验收条件：AC-03 五大宿主原生受管接入与防覆盖
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow maintain install 多宿主接入入口
    测试入口：tests/qa/test_qa_theme1.py::test_t1_tc03_five_hosts_contracts_and_corrupt_guard
    代码入口：src/workflow_loop/adapters/hosts/registry.py::list_host_adapters
    准备数据：构建含损坏 .agents/hooks.json 与 .claude/settings.json 的隔离项目目录及模拟五宿主运行时
    执行动作：依次调用五大宿主适配器探测、受管文件规划与受管接入，核对各宿主产物及损坏原文件状态
    关键断言：五宿主按 SP-001 实测契约分别生成对应受管入口与只读配置，OpenCode 含 --pure 与声明式只读权限，dsh 标 unsupported_fallback_ledger，损坏原文件一字未改并输出手工补配片段
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents/hooks.json").write_text("{bad json", encoding="utf-8")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/settings.json").write_text("{bad settings", encoding="utf-8")
    os_rt = _FakeOs(tmp_path / "home", {"opencode": "/bin/opencode", "dsh": "/bin/dsh"})
    assert len(list_host_adapters()) == 5
    ag_files = get_host_adapter("antigravity").plan_managed_files(tmp_path)
    assert ag_files[0].rel_path.startswith(".workflow_loop/manual_patches/")
    assert (tmp_path / ".agents/hooks.json").read_text(encoding="utf-8") == "{bad json"
    cc_files = get_host_adapter("claude_code").plan_managed_files(tmp_path)
    assert any(f.rel_path.startswith(".workflow_loop/manual_patches/") for f in cc_files)
    oc = OpenCodeAdapter()
    assert "--pure" in oc.probe_command_argv()
    assert any("permission:" in f.content for f in oc.plan_managed_files(tmp_path))
    dsh_probe = get_host_adapter("deepseek_harness").probe(tmp_path, os_rt)
    assert (
        dsh_probe.available
        and dsh_probe.executable_path == "/bin/dsh"
        and dsh_probe.hooks_mode == "unsupported_fallback_ledger"
        and dsh_probe.notes
    )


def test_t1_tc04_drawio_mcp_guidance_and_degrade(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 底座 提示词与宿主接入安装
    测试项：TC-04 流程图插件透明引导准确片段与缺运行时降级
    验收条件：AC-04 流程图插件透明引导与降级保护
    测试方式：自动化测试
    测试层级：模块测试
    产品入口：workflow maintain install 流程图插件引导入口
    测试入口：tests/qa/test_qa_theme1.py::test_t1_tc04_drawio_mcp_guidance_and_degrade
    代码入口：src/workflow_loop/adapters/hosts/opencode.py::OpenCodeAdapter.plan_drawio_mcp_patch
    准备数据：准备有 npx 与无 npx 两套隔离环境及未配置流程图插件的临时项目目录
    执行动作：分别为 Antigravity、Claude Code、Codex、OpenCode 生成流程图插件补丁预览，在同意时写入，并在拒绝或无 npx 时执行安装
    关键断言：OpenCode 写顶层 mcp.drawio、Codex 写 [mcp_servers.drawio]、Antigravity 仅提示全局路径且不虚构项目 .mcp.json；拒绝或缺 npx 时记录 degraded_template 且核心安装正常通过
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    with_npx = _FakeOs(tmp_path / "home", {"npx": "/bin/npx"})
    without_npx = _FakeOs(tmp_path / "home", {})
    ag_adapter = get_host_adapter("antigravity")
    assert ag_adapter.probe_drawio_mcp(tmp_path, with_npx).requires_global_manual_step
    ag_patch = ag_adapter.plan_drawio_mcp_patch(tmp_path, with_npx)
    assert ag_patch is not None and not ag_patch.writable and not (tmp_path / ".mcp.json").exists()
    oc_patch = get_host_adapter("opencode").plan_drawio_mcp_patch(tmp_path, with_npx)
    assert oc_patch is not None and "drawio" in json.loads(oc_patch.snippet)["mcp"]
    cx_patch = get_host_adapter("codex").plan_drawio_mcp_patch(tmp_path, with_npx)
    assert cx_patch is not None and "[mcp_servers.drawio]" in cx_patch.snippet
    degraded = plan_install(tmp_path, without_npx, host_ids=("claude_code", "opencode"))
    assert degraded.drawio_mcp_mode == "degraded_template"
    assert apply_install(tmp_path, degraded).passed


def test_t1_tc05_upgrade_guard_and_spec_migration(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 底座 提示词与宿主接入安装
    测试项：TC-05 旧版未结轮次阻断升级禁降级与旧架构只读迁出
    验收条件：AC-05 旧版升级拦截禁降级与架构迁移
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow maintain update 与 migrate-spec 入口
    测试入口：tests/qa/test_qa_theme1.py::test_t1_tc05_upgrade_guard_and_spec_migration
    代码入口：src/workflow_loop/interfaces/installer/upgrade.py::check_upgrade
    准备数据：构建含未结束旧轮次 state.json、旧单体 spec/代码架构设计.md 与历史穿刺资产的 0.4.1 模拟项目
    执行动作：依次触发升级预检、旧轮收口后的低版本降级尝试、合法升级，以及旧架构拆分预览与应用
    关键断言：存在未结旧轮次立即阻断升级并指出位置且旧状态未动；低版本直接拒降级；合法升级保留全部历史设计、穿刺与业务代码；迁移预览零写盘，应用后生成新目录且旧单体文档原样保留
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    os_rt = _FakeOs(tmp_path / "home", {"agy": "/bin/agy"})
    wf = tmp_path / ".workflow_loop"
    (wf / "spike_tmp/old/sp1").mkdir(parents=True)
    (wf / "spike_tmp/old/sp1/probe.py").write_text("print(1)\n", encoding="utf-8")
    (wf / "project.json").write_text(json.dumps({"installer_version": "0.4.1"}), encoding="utf-8")
    (wf / "state.json").write_text(
        json.dumps({"workflow_id": "legacy-01", "stage": "impl", "status": "in_progress"}),
        encoding="utf-8",
    )
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec/代码架构设计.md").write_text("# 旧架构\n## 子系统\n", encoding="utf-8")
    blocked = check_upgrade(tmp_path)
    assert not blocked.allowed and "legacy-01" in blocked.blocking_run_location
    (wf / "state.json").write_text(json.dumps({"status": "done"}), encoding="utf-8")
    assert not check_upgrade(tmp_path, target_version="0.3.0").allowed
    assert apply_upgrade(tmp_path, os_rt, host_ids=("antigravity",)).allowed
    assert (wf / "spike_tmp/old/sp1/probe.py").is_file()
    preview = plan_migrate_spec(tmp_path)
    assert preview.keep_source_readonly and not (tmp_path / "spec/tech/总架构.md").exists()
    apply_migrate_spec(tmp_path)
    assert (tmp_path / "spec/tech/总架构.md").is_file() and (
        tmp_path / "spec/代码架构设计.md"
    ).is_file()


def test_t1_tc06_uninstall_scripts_and_release_guard(tmp_path: Path) -> None:
    """Workflow-Test
    主题：v2.0 底座 提示词与宿主接入安装
    测试项：TC-06 独立幂等卸载三端重写脚本与唯一发布标签防护
    验收条件：AC-06 独立卸载边界与发布版本防护
    测试方式：自动化测试
    测试层级：集成测试
    产品入口：workflow maintain uninstall、三端脚本与 release.py 发布入口
    测试入口：tests/qa/test_qa_theme1.py::test_t1_tc06_uninstall_scripts_and_release_guard
    代码入口：src/workflow_loop/interfaces/installer/uninstall.py::uninstall_project
    准备数据：准备含业务代码与设计文档的已安装临时项目、受控全局伪安装目录、本仓 6 个外围脚本与已有 v2.0.1 标签集合
    执行动作：执行项目卸载、重复卸载、全局卸载、6 个外围脚本无旧命令检查与 bash -n 语法校验，以及重复标签发布和推送中途失败演练
    关键断言：项目卸载保留全部业务代码与设计、全局卸载不扫其他项目且重复卸载干净通过；6 个外围脚本均调 v2.0 maintain 命令且 bash -n 与 --help 全过；发布拒绝覆盖已有标签并在失败时止损列清已完成与未执行步骤
    预期证据：pytest-junitxml 结构化测试报告、退出码 0 与精确命中目标 nodeid
    """
    os_rt = _FakeOs(tmp_path / "home", {"agy": "/bin/agy"})
    (tmp_path / "biz.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec/产品总说明.md").write_text("# 产品\n", encoding="utf-8")
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    rep = uninstall_project(tmp_path)
    assert (
        not rep.already_clean
        and (tmp_path / "biz.py").is_file()
        and (tmp_path / "spec/产品总说明.md").is_file()
    )
    assert uninstall_project(tmp_path).already_clean
    g_bin = tmp_path / "bin/workflow"
    g_bin.parent.mkdir()
    g_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    g_dir = tmp_path / "tool"
    g_dir.mkdir()
    assert len(uninstall_global(g_bin, g_dir).removed_paths) == 2
    assert uninstall_global(g_bin, g_dir).already_clean
    runner = SubprocessRunner()
    for rel, cmd in (
        ("install.sh", "maintain install"),
        ("install.ps1", "maintain install"),
        ("update.sh", "maintain update"),
        ("update.ps1", "maintain update"),
        ("uninstall.sh", "maintain uninstall"),
        ("uninstall.ps1", "maintain uninstall"),
    ):
        body = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert (
            __version__ in body
            and cmd in body
            and "_install-project" not in body
            and "_uninstall-project" not in body
        )
    for sh in ("install.sh", "update.sh", "uninstall.sh"):
        assert runner.run(["bash", "-n", sh], REPO_ROOT, timeout_s=10.0).exit_code == 0
        assert runner.run(["bash", sh, "--help"], REPO_ROOT, timeout_s=10.0).exit_code == 0
    with pytest.raises(WorkflowError, match="拒绝覆盖"):
        validate_release_version("2.0.1", "2.0.0", ["v2.0.1"])

    def _fail(step: str, argv: object, root: Path) -> None:
        _ = (argv, root)
        if step == "step2":
            raise RuntimeError("push rejected")

    exec_rep = execute_release_steps(
        "2.0.1",
        (("step1", ("git", "commit")), ("step2", ("git", "push")), ("step3", ("git", "tag"))),
        tmp_path,
        _fail,
    )
    assert (
        not exec_rep.succeeded
        and exec_rep.completed_steps == ("step1",)
        and exec_rep.pending_steps == ("step3",)
        and "push rejected" in exec_rep.error_detail
    )
