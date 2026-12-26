"""Theme 1 behavior tests covering foundation, 5 hosts, MCP guidance, install/upgrade/uninstall."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from workflow_loop import __version__
from workflow_loop.adapters.hosts.opencode import OpenCodeAdapter
from workflow_loop.adapters.hosts.registry import get_host_adapter, list_host_adapters
from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.process_ctl import SubprocessRunner, validate_safe_argv
from workflow_loop.core.errors import WorkflowError, merge_reports
from workflow_loop.core.path_guard import normalize_rel_path, resolve_in_root
from workflow_loop.core.ports import ProcessResult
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


class FakeOsRuntime:
    def __init__(self, home: Path, binaries: dict[str, str]) -> None:
        self._home = home
        self._binaries = binaries

    def platform_key(self) -> str:
        return "darwin"

    def home_dir(self) -> Path:
        return self._home

    def which(self, executable: str) -> str | None:
        return self._binaries.get(executable)

    def env(self) -> Mapping[str, str]:
        return {"PATH": "/usr/bin"}


def test_path_guard_and_argv_security(tmp_path: Path) -> None:
    assert normalize_rel_path("./src\\app\\main.py") == "src/app/main.py"
    resolved = resolve_in_root(tmp_path, "src/app.py")
    assert resolved == (tmp_path / "src/app.py").resolve()
    with pytest.raises(WorkflowError, match="越界"):
        normalize_rel_path("../secret.txt")
    with pytest.raises(WorkflowError, match="Shell"):
        validate_safe_argv(["echo", "hi", "&&", "rm", "-rf", "/"])
    local_os = LocalOsRuntime()
    assert local_os.platform_key() in {"darwin", "linux", "windows"}
    assert isinstance(local_os.env(), dict)
    runner = SubprocessRunner()
    res: ProcessResult = runner.run(["python3", "-c", "print('ok')"], tmp_path, timeout_s=10.0)
    assert res.exit_code == 0 and res.stdout.strip() == "ok" and res.duration_ms >= 0


def test_install_preview_apply_and_full_rollback(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('keep')\n", encoding="utf-8")
    os_rt = FakeOsRuntime(tmp_path / "home", {"agy": "/bin/agy", "npx": "/bin/npx"})
    plan = plan_install(tmp_path, os_rt, host_ids=("antigravity", "claude_code"))
    assert not (tmp_path / ".workflow_loop").exists()
    assert plan.target_version == __version__
    assert plan.to_dict()["project_files"]

    with pytest.raises(OSError, match="模拟写入失败"):
        apply_install(tmp_path, plan, simulate_failure_at=".agents/hooks.json")
    assert not (tmp_path / ".workflow_loop").exists()
    assert not (tmp_path / "AGENTS.md").exists()
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "print('keep')\n"

    report = apply_install(tmp_path, plan, apply_mcp_patches=True)
    assert report.passed
    assert run_self_checks(tmp_path).passed
    assert (tmp_path / ".mcp.json").is_file()
    assert not (tmp_path / ".workflow_loop/nonexistent").exists()


def test_five_hosts_sp001_contracts_and_corrupt_config_protection(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents/hooks.json").write_text("{corrupt json", encoding="utf-8")
    os_rt = FakeOsRuntime(tmp_path / "home", {"opencode": "/bin/opencode", "npx": "/bin/npx"})

    adapters = list_host_adapters()
    assert len(adapters) == 5
    ag = get_host_adapter("antigravity")
    ag_probe = ag.probe(tmp_path, os_rt)
    assert not ag_probe.available and ag_probe.executable_path == ""
    assert ag_probe.hooks_mode == "native_protojson_camelcase" and ag_probe.notes
    ag_mcp_status = ag.probe_drawio_mcp(tmp_path, os_rt)
    assert ag_mcp_status.requires_global_manual_step
    ag_files = ag.plan_managed_files(tmp_path)
    assert ag_files[0].rel_path.startswith(".workflow_loop/manual_patches/")
    assert (tmp_path / ".agents/hooks.json").read_text(encoding="utf-8") == "{corrupt json"
    ag_mcp = ag.plan_drawio_mcp_patch(tmp_path, os_rt)
    assert ag_mcp is not None and not ag_mcp.writable

    oc = OpenCodeAdapter()
    assert "--pure" in oc.probe_command_argv()
    oc_patch = oc.plan_drawio_mcp_patch(tmp_path, os_rt)
    assert oc_patch is not None and oc_patch.target_path == "opencode.json"
    oc_data = json.loads(oc_patch.snippet)
    assert "mcp" in oc_data and "drawio" in oc_data["mcp"]

    codex = get_host_adapter("codex")
    codex_patch = codex.plan_drawio_mcp_patch(tmp_path, os_rt)
    assert codex_patch is not None and "[mcp_servers.drawio]" in codex_patch.snippet

    no_npx = FakeOsRuntime(tmp_path / "home", {"claude": "/bin/claude"})
    degraded_plan = plan_install(tmp_path, no_npx, host_ids=("claude_code", "deepseek_harness"))
    assert degraded_plan.drawio_mcp_mode == "degraded_template"


def test_upgrade_guard_downgrade_rejection_and_spec_migration(tmp_path: Path) -> None:
    os_rt = FakeOsRuntime(tmp_path / "home", {"agy": "/bin/agy"})
    wf = tmp_path / ".workflow_loop"
    wf.mkdir()
    (wf / "project.json").write_text(json.dumps({"installer_version": "0.4.1"}), encoding="utf-8")
    (wf / "state.json").write_text(
        json.dumps({"workflow_id": "old-run", "stage": "impl", "status": "in_progress"}),
        encoding="utf-8",
    )
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec/代码架构设计.md").write_text("# 旧单体架构\n## 模块A\n", encoding="utf-8")

    blocked = check_upgrade(tmp_path)
    assert not blocked.allowed and "old-run" in blocked.blocking_run_location
    assert blocked.legacy_spec_detected

    (wf / "state.json").write_text(json.dumps({"status": "done"}), encoding="utf-8")
    downgrade = check_upgrade(tmp_path, target_version="0.3.0")
    assert not downgrade.allowed and "降级" in downgrade.reason

    upgraded = apply_upgrade(tmp_path, os_rt, host_ids=("antigravity",))
    assert upgraded.allowed
    assert (tmp_path / "spec/代码架构设计.md").is_file()

    mig_plan = plan_migrate_spec(tmp_path)
    assert mig_plan.keep_source_readonly
    assert not (tmp_path / "spec/tech/总架构.md").exists()
    apply_migrate_spec(tmp_path)
    assert (tmp_path / "spec/tech/总架构.md").is_file()
    assert (
        (tmp_path / "spec/代码架构设计.md").read_text(encoding="utf-8").startswith("# 旧单体架构")
    )


def test_independent_uninstall_and_release_tag_guard(tmp_path: Path) -> None:
    os_rt = FakeOsRuntime(tmp_path / "home", {"agy": "/bin/agy"})
    (tmp_path / "business.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec/产品总说明.md").write_text("# 产品\n", encoding="utf-8")
    plan = plan_install(tmp_path, os_rt, host_ids=("antigravity",))
    apply_install(tmp_path, plan)

    report = uninstall_project(tmp_path)
    assert not report.already_clean
    assert (tmp_path / "business.py").is_file()
    assert (tmp_path / "spec/产品总说明.md").is_file()
    assert not (tmp_path / ".workflow_loop").exists()
    assert uninstall_project(tmp_path).already_clean

    fake_bin = tmp_path / "bin/workflow"
    fake_bin.parent.mkdir()
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_tool = tmp_path / "tool_dir"
    fake_tool.mkdir()
    g_rep = uninstall_global(fake_bin, fake_tool)
    assert len(g_rep.removed_paths) == 2
    assert uninstall_global(fake_bin, fake_tool).already_clean

    with pytest.raises(WorkflowError, match="拒绝覆盖"):
        validate_release_version("2.0.1", "2.0.0", ["v2.0.0", "v2.0.1"])

    def fail_on_push(step: str, argv: object, root: Path) -> None:
        _ = (argv, root)
        if step == "推送远程默认分支":
            raise RuntimeError("network offline")

    exec_rep = execute_release_steps(
        "2.0.1",
        (
            ("创建提交", ("git", "commit")),
            ("推送远程默认分支", ("git", "push")),
            ("打标签", ("git", "tag")),
        ),
        tmp_path,
        fail_on_push,
    )
    assert not exec_rep.succeeded
    assert exec_rep.completed_steps == ("创建提交",)
    assert exec_rep.failed_step == "推送远程默认分支"
    assert exec_rep.pending_steps == ("打标签",)
    assert "network offline" in exec_rep.error_detail
    assert merge_reports("m", ()).passed


def test_outer_scripts_rewritten_for_v2_without_legacy_commands() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    legacy_tokens = (
        "_install-project",
        "_uninstall-project",
        "Standardized_Repository",
        "Template_Repository",
    )
    script_expectations = (
        ("install.sh", "maintain install"),
        ("install.ps1", "maintain install"),
        ("update.sh", "maintain update"),
        ("update.ps1", "maintain update"),
        ("uninstall.sh", "maintain uninstall"),
        ("uninstall.ps1", "maintain uninstall"),
    )
    for rel, expected_cmd in script_expectations:
        content = (repo_root / rel).read_text(encoding="utf-8")
        assert __version__ in content, f"{rel} 缺少当前版本 {__version__}"
        assert expected_cmd in content, f"{rel} 未调用 v2.0 命令 {expected_cmd}"
        for token in legacy_tokens:
            assert token not in content, f"{rel} 残留旧版 0.4.x 符号 {token}"
    runner = SubprocessRunner()
    for sh_script in ("install.sh", "update.sh", "uninstall.sh"):
        syntax = runner.run(["bash", "-n", sh_script], repo_root, timeout_s=10.0)
        assert syntax.exit_code == 0, syntax.stderr
        help_res = runner.run(["bash", sh_script, "--help"], repo_root, timeout_s=10.0)
        assert help_res.exit_code == 0 and __version__ in help_res.stdout


def test_legacy_041_in_place_upgrade_without_uninstall(tmp_path: Path) -> None:
    os_rt = FakeOsRuntime(tmp_path / "home", {"agy": "/bin/agy"})
    wf_dir = tmp_path / ".workflow_loop"
    (wf_dir / "Template_Repository").mkdir(parents=True)
    (wf_dir / "Template_Repository/old.md").write_text("old", encoding="utf-8")
    (wf_dir / "Standardized_Repository").mkdir(parents=True)
    (wf_dir / "Standardized_Repository/old.md").write_text("old", encoding="utf-8")
    (wf_dir / "spike_tmp/sp1").mkdir(parents=True)
    (wf_dir / "spike_tmp/sp1/probe.py").write_text("print(1)\n", encoding="utf-8")
    (wf_dir / "journal.jsonl").write_text('{"event":"legacy"}\n', encoding="utf-8")
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec/产品总说明.md").write_text("# 产品总说明\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/biz.py").write_text("VALUE = 42\n", encoding="utf-8")

    (wf_dir / "project.json").write_text(
        json.dumps(
            {
                "installer_version": "0.4.1",
                "project_design_initialized": True,
                "test_entry": {"darwin": ["scripts/test_all.sh"]},
            }
        ),
        encoding="utf-8",
    )
    (wf_dir / "state.json").write_text(
        json.dumps(
            {
                "workflow_id": "2026-12-25-legacy",
                "run_status": "in_progress",
                "current_stage": "impl",
            }
        ),
        encoding="utf-8",
    )

    blocked = check_upgrade(tmp_path)
    assert not blocked.allowed and "stage=impl" in blocked.blocking_run_location

    # Verify update.sh --check-only also blocks unfinished 0.4.1 run without calling v2 CLI
    repo_root = Path(__file__).resolve().parents[2]
    runner = SubprocessRunner()
    sh_blocked = runner.run(
        ["bash", str(repo_root / "update.sh"), "--project", str(tmp_path), "--check-only"],
        repo_root,
        timeout_s=15.0,
    )
    assert sh_blocked.exit_code != 0

    (wf_dir / "state.json").write_text(
        json.dumps(
            {
                "workflow_id": "2026-12-25-legacy",
                "run_status": "done",
                "current_stage": "update_code_design",
            }
        ),
        encoding="utf-8",
    )
    sh_ok = runner.run(
        ["bash", str(repo_root / "update.sh"), "--project", str(tmp_path), "--check-only"],
        repo_root,
        timeout_s=15.0,
    )
    assert sh_ok.exit_code == 0 and '"allowed": true' in sh_ok.stdout

    upgraded = apply_upgrade(tmp_path, os_rt, host_ids=("antigravity",))
    assert upgraded.allowed
    new_proj = json.loads((wf_dir / "project.json").read_text(encoding="utf-8"))
    assert new_proj["schema_version"] == 2
    assert new_proj["design_initialized"] is True
    assert new_proj["test_entry"] == {"darwin": ["scripts/test_all.sh"]}
    assert not (wf_dir / "Template_Repository").exists()
    assert not (wf_dir / "Standardized_Repository").exists()
    assert (wf_dir / "journal.jsonl").is_file()
    assert (wf_dir / "spike_tmp/sp1/probe.py").is_file()
    assert (tmp_path / "spec/产品总说明.md").is_file()
    assert (tmp_path / "src/biz.py").read_text(encoding="utf-8") == "VALUE = 42\n"
