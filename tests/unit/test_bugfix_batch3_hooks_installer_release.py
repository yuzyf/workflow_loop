"""End-to-end regression tests for Batch 3 fixes covering AC-01 through AC-08."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

import pytest
import scripts.release as release_script
from tests.unit._v2_release_helpers import (
    REPO_ROOT,
    copy_release_carriers,
    create_isolated_tool_env,
    extract_workflow_step_run,
    init_clean_git_repo,
    run_bash_script,
)

from workflow_loop.adapters.hosts.antigravity import AntigravityAdapter
from workflow_loop.adapters.hosts.managed_merge import (
    cleanup_managed_record,
    strip_codex_toml_drawio,
)
from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import GateId, StrategyId
from workflow_loop.domains.spec_checker.section_checker import check_spec_required_sections
from workflow_loop.engine.session import load_active_session, save_session
from workflow_loop.engine.state_machine import confirm_gate, start_run
from workflow_loop.interfaces.cli.main import dispatch_command, parse_cli_args
from workflow_loop.interfaces.installer.install import apply_install, plan_install
from workflow_loop.interfaces.installer.release_guard import validate_release_version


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


def _cli_json(root: Path, *argv: str) -> dict[str, object]:
    code, out = dispatch_command(parse_cli_args(["--project-root", str(root), *argv, "--json"]))
    assert code == 0, out
    return json.loads(out)


def _run_hook_subproc(
    cwd: Path,
    event: str,
    host: str,
    stdin_payload: dict[str, object],
) -> tuple[int, dict[str, object]]:
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
    proc = subprocess.run(
        [sys.executable, "-m", "workflow_loop.interfaces.cli.main", "_hook", event, "--host", host],
        cwd=cwd,
        input=json.dumps(stdin_payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        env=env,
        timeout=15.0,
        check=False,
    )
    assert proc.stdout.strip(), f"hook stdout empty (rc={proc.returncode}, err={proc.stderr})"
    return proc.returncode, json.loads(proc.stdout)


def _host_pre_tool_stdin(host: str, rel_path: str, project_root: Path) -> dict[str, object]:
    if host == "claude_code":
        return {"tool_input": {"file_path": rel_path}}
    if host == "antigravity":
        return {
            "toolCall": {"name": "write_file", "args": {"Path": rel_path}},
            "cwd": str(project_root),
            "workspacePaths": [str(project_root)],
        }
    return {"toolInput": {"filePath": rel_path}}


def test_ac01_three_host_hook_stdin_cwd_and_staged_hard_lock(tmp_path: Path) -> None:
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(
        tmp_path,
        plan_install(tmp_path, os_rt, host_ids=("antigravity", "claude_code", "codex")),
    )
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    agents_dir = tmp_path / ".agents"
    session_rel = f".workflow_loop/runs/{state.run_id}/session.json"

    for node in ("init_design", "spec", "doc_sync"):
        save_session(tmp_path, replace(state, current_node=node, sub_phase="work"))
        for spec_path in (
            "spec/产品总说明.md",
            "spec/功能_安装更新与宿主接入.md",
            "spec/tech/总架构.md",
        ):
            for host in ("claude_code", "antigravity", "codex"):
                cwd = agents_dir if host == "antigravity" else tmp_path
                rc, body = _run_hook_subproc(
                    cwd, "pre-tool", host, _host_pre_tool_stdin(host, spec_path, tmp_path)
                )
                assert rc == 0, (node, host, body)
                if host == "antigravity":
                    assert body["decision"] == "allow"
                else:
                    assert body["continue"] is True
        rc_sess, body_sess = _run_hook_subproc(
            agents_dir,
            "pre-tool",
            "antigravity",
            _host_pre_tool_stdin("antigravity", session_rel, tmp_path),
        )
        assert rc_sess == 0 and body_sess["decision"] == "deny"

    save_session(tmp_path, state)
    confirm_gate(tmp_path, GateId.DESIGN, vcs, os_rt)
    state, _ = confirm_gate(tmp_path, GateId.AC, vcs, os_rt, slice_files=("src/app.py",))

    for node in ("impl", "test_plan", "test_run", "regression", "final_accept"):
        save_session(tmp_path, replace(state, current_node=node, sub_phase="dispatch_impl"))
        rc_cc, body_cc = _run_hook_subproc(
            tmp_path,
            "pre-tool",
            "claude_code",
            _host_pre_tool_stdin("claude_code", "spec/产品总说明.md", tmp_path),
        )
        assert rc_cc == 2 and body_cc["decision"] == "block"

        rc_ag, body_ag = _run_hook_subproc(
            agents_dir,
            "pre-tool",
            "antigravity",
            _host_pre_tool_stdin("antigravity", "spec/产品总说明.md", tmp_path),
        )
        assert rc_ag == 0 and body_ag["decision"] == "deny"

        rc_cx, body_cx = _run_hook_subproc(
            tmp_path,
            "pre-tool",
            "codex",
            _host_pre_tool_stdin("codex", "spec/产品总说明.md", tmp_path),
        )
        assert rc_cx == 2 and body_cx["decision"] == "deny"

    save_session(
        tmp_path, replace(state, current_node="test_run", sub_phase="dispatch_write_tests")
    )
    rc_src, body_src = _run_hook_subproc(
        agents_dir,
        "pre-tool",
        "antigravity",
        _host_pre_tool_stdin("antigravity", "src/app.py", tmp_path),
    )
    assert rc_src == 0 and body_src["decision"] == "deny"
    rc_tst, body_tst = _run_hook_subproc(
        agents_dir,
        "pre-tool",
        "antigravity",
        _host_pre_tool_stdin("antigravity", "tests/test_app.py", tmp_path),
    )
    assert rc_tst == 0 and body_tst["decision"] == "allow"

    save_session(
        tmp_path,
        replace(state, current_node="impl", sub_phase="dispatch_impl", stop_hook_reentry=0),
    )
    for host, cont_payload in (
        ("antigravity", {"continuationActive": True, "cwd": str(tmp_path)}),
        ("claude_code", {"stop_hook_active": True}),
        ("codex", {"stop_hook_active": True}),
    ):
        cwd = agents_dir if host == "antigravity" else tmp_path
        before_reentry = load_active_session(tmp_path).stop_hook_reentry
        rc_cont, body_cont = _run_hook_subproc(cwd, "stop", host, cont_payload)
        assert rc_cont == 0
        if host == "antigravity":
            assert body_cont["decision"] == "allow"
        else:
            assert body_cont["continue"] is True
        assert load_active_session(tmp_path).stop_hook_reentry == before_reentry

    for host, expect_rc, expect_dec in (
        ("antigravity", 0, "continue"),
        ("claude_code", 2, "block"),
        ("codex", 2, "block"),
    ):
        save_session(
            tmp_path,
            replace(state, current_node="impl", sub_phase="dispatch_impl", stop_hook_reentry=0),
        )
        cwd = agents_dir if host == "antigravity" else tmp_path
        payload = {"cwd": str(tmp_path)} if host == "antigravity" else {}
        rc_blk, body_blk = _run_hook_subproc(cwd, "stop", host, payload)
        assert rc_blk == expect_rc and body_blk["decision"] == expect_dec


def test_ac02_three_host_hook_formats_merge_idempotency_and_antigravity_dual_mcp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    atomic_write_json(
        proj / ".agents/hooks.json",
        {"user_lint": {"PostToolUse": [{"matcher": "*", "hooks": [{"command": "echo lint"}]}]}},
    )
    atomic_write_json(
        proj / ".claude/settings.json",
        {
            "permissions": {"allow": ["Read"]},
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": "u1"}]}
                ],
                "Stop": [{"matcher": "*", "hooks": [{"type": "command", "command": "u2"}]}],
            },
        },
    )
    atomic_write_json(
        proj / ".codex/hooks.json",
        {
            "SessionStart": [{"type": "command", "command": "echo start"}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "c1"}]}],
            "Stop": [{"matcher": "*", "hooks": [{"type": "command", "command": "c2"}]}],
        },
    )

    os_rt = _FakeOs(tmp_path / "empty_home", {"npx": "/bin/npx"})
    hosts = ("antigravity", "claude_code", "codex")
    for _ in range(2):
        assert apply_install(proj, plan_install(proj, os_rt, host_ids=hosts)).passed

    ag_data = read_json_object(proj / ".agents/hooks.json")
    assert "user_lint" in ag_data and "workflow-loop" in ag_data
    wf_group = ag_data["workflow-loop"]
    assert isinstance(wf_group, dict) and "event" not in wf_group
    ag_pre = wf_group["PreToolUse"]
    ag_stop = wf_group["Stop"]
    assert isinstance(ag_pre, list) and len(ag_pre) == 1
    assert ag_pre[0]["matcher"] == "*" and isinstance(ag_pre[0]["hooks"][0]["command"], str)
    assert isinstance(ag_stop, list) and len(ag_stop) == 1
    assert isinstance(ag_stop[0]["command"], str)

    cc_data = read_json_object(proj / ".claude/settings.json")
    assert cc_data["permissions"] == {"allow": ["Read"]}
    cc_hooks = cc_data["hooks"]
    assert isinstance(cc_hooks, dict)
    assert len(cc_hooks["PreToolUse"]) == 2 and len(cc_hooks["Stop"]) == 2
    assert cc_hooks["PreToolUse"][0]["hooks"][0]["command"] == "u1"
    assert "matcher" in cc_hooks["PreToolUse"][1] and isinstance(
        cc_hooks["PreToolUse"][1]["hooks"][0]["command"], str
    )

    cx_data = read_json_object(proj / ".codex/hooks.json")
    assert cx_data["SessionStart"] == [{"type": "command", "command": "echo start"}]
    assert len(cx_data["PreToolUse"]) == 2 and len(cx_data["Stop"]) == 2
    assert cx_data["PreToolUse"][0]["hooks"][0]["command"] == "c1"
    assert isinstance(cx_data["PreToolUse"][1]["hooks"][0]["command"], str)

    for label, rel_cfg in (
        ("home_ag", ".gemini/antigravity/mcp_config.json"),
        ("home_cfg", ".gemini/config/mcp_config.json"),
    ):
        fake_home = tmp_path / label
        cfg_file = fake_home / rel_cfg
        atomic_write_json(cfg_file, {"mcpServers": {"drawio": {"command": "npx"}}})
        status = AntigravityAdapter().probe_drawio_mcp(
            proj, _FakeOs(fake_home, {"npx": "/bin/npx"})
        )
        assert status.configured is True and Path(status.config_path) == cfg_file
        assert not (proj / ".mcp.json").exists()

        monkeypatch.setenv("HOME", str(fake_home))
        doc = _cli_json(proj, "maintain", "doctor", "--host", "antigravity")
        mcp_entries = doc["drawio_mcp"]
        assert isinstance(mcp_entries, list) and len(mcp_entries) == 1
        assert mcp_entries[0]["configured"] is True
        assert Path(mcp_entries[0]["config_path"]) == cfg_file


def test_ac03_merged_mcp_registration_safe_uninstall_and_v2_gitignore(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".gitignore").write_text("*.user_keep\n", encoding="utf-8")
    (proj / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
    (proj / "spec").mkdir()
    (proj / "spec/产品总说明.md").write_text("# 产品总说明\n", encoding="utf-8")
    atomic_write_json(proj / ".claude/settings.json", {"permissions": {"allow": ["Read"]}})
    atomic_write_json(proj / ".agents/hooks.json", {"user_lint": {"Stop": [{"command": "ok"}]}})
    atomic_write_json(proj / ".codex/hooks.json", {"SessionStart": [{"command": "hi"}]})
    atomic_write_json(proj / "opencode.json", {"theme": "dark"})

    os_rt = _FakeOs(tmp_path / "home", {"npx": "/bin/npx"})
    for _ in range(2):
        plan = plan_install(proj, os_rt, apply_mcp_patches=True)
        assert apply_install(proj, plan, apply_mcp_patches=True).passed

    gitignore_lines = (proj / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "*.user_keep" in gitignore_lines
    for entry in (
        ".workflow_loop/runs/",
        ".workflow_loop/active_run.json",
        ".workflow_loop/.state.lock",
        ".workflow_loop/scratch/",
    ):
        assert gitignore_lines.count(entry) == 1

    repo_gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    for entry in (
        ".workflow_loop/runs/",
        ".workflow_loop/active_run.json",
        ".workflow_loop/.state.lock",
        ".workflow_loop/scratch/",
        ".workflow_loop/manual-close-backups/",
    ):
        assert entry in repo_gitignore

    managed = read_json_object(proj / ".workflow_loop/managed_files.json")
    files_by_path = {str(r["rel_path"]): r for r in managed["files"]}  # type: ignore[index]
    assert files_by_path["AGENTS.md"]["mode"] == "owned"
    assert files_by_path[".agents/hooks.json"]["mode"] == "merged"
    for mcp_rel in (".mcp.json", "opencode.json", ".codex/config.toml"):
        assert mcp_rel in files_by_path and files_by_path[mcp_rel]["mode"] == "merged"

    _cli_json(proj, "maintain", "uninstall", "--confirm")
    for gone in (
        ".workflow_loop",
        "AGENTS.md",
        ".claude/agents/wf-reviewer.md",
        ".opencode/agents/wf-reviewer.md",
        ".dsh/skills/workflow-loop-v2/SKILL.md",
        ".mcp.json",
        ".codex/config.toml",
    ):
        assert not (proj / gone).exists(), f"{gone} should be removed on uninstall"

    assert read_json_object(proj / ".claude/settings.json") == {"permissions": {"allow": ["Read"]}}
    assert read_json_object(proj / ".agents/hooks.json") == {
        "user_lint": {"Stop": [{"command": "ok"}]}
    }
    assert read_json_object(proj / ".codex/hooks.json") == {"SessionStart": [{"command": "hi"}]}
    assert read_json_object(proj / "opencode.json") == {"theme": "dark"}
    assert (proj / "app.py").read_text(encoding="utf-8") == "VALUE = 42\n"
    assert (proj / "spec/产品总说明.md").is_file()
    assert "*.user_keep" in (proj / ".gitignore").read_text(encoding="utf-8")


def test_ac04_upgrade_preserves_hosts_and_custom_fields_and_cleans_orphans(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    atomic_write_json(proj / ".agents/hooks.json", {"user_lint": {"Stop": [{"command": "ok"}]}})

    _cli_json(proj, "maintain", "install", "--host", "claude_code", "--confirm")
    proj_json = proj / ".workflow_loop/project.json"
    cfg = read_json_object(proj_json)
    cfg["quality_gates"] = [{"name": "custom_gate", "argv": ["python3", "-c", "pass"]}]
    cfg["extra_code_extensions"] = [".sql"]
    cfg["test_paths"] = ["spec_tests/"]
    cfg["test_globs"] = ["*_spec.py"]
    cfg["test_entry"] = {"default": ["pytest", "-q"]}
    atomic_write_json(proj_json, cfg)

    _cli_json(proj, "maintain", "update", "--confirm")
    after_step1 = read_json_object(proj_json)
    assert after_step1["enabled_hosts"] == ["claude_code"]
    for key in (
        "quality_gates",
        "extra_code_extensions",
        "test_paths",
        "test_globs",
        "test_entry",
    ):
        assert after_step1[key] == cfg[key]

    _cli_json(
        proj,
        "maintain",
        "update",
        "--host",
        "antigravity",
        "--host",
        "claude_code",
        "--host",
        "codex",
        "--host",
        "opencode",
        "--host",
        "deepseek_harness",
        "--confirm",
    )
    assert (proj / ".codex/hooks.json").is_file()
    assert (proj / ".opencode/agents/wf-reviewer.md").is_file()
    assert (proj / ".dsh/skills/workflow-loop-v2/SKILL.md").is_file()

    _cli_json(proj, "maintain", "update", "--host", "claude_code", "--confirm")
    assert read_json_object(proj_json)["enabled_hosts"] == ["claude_code"]
    assert not (proj / ".codex/hooks.json").exists()
    assert not (proj / ".opencode/agents/wf-reviewer.md").exists()
    assert not (proj / ".dsh/skills/workflow-loop-v2/SKILL.md").exists()
    assert read_json_object(proj / ".agents/hooks.json") == {
        "user_lint": {"Stop": [{"command": "ok"}]}
    }
    managed_paths = {
        str(rec["rel_path"])
        for rec in read_json_object(proj / ".workflow_loop/managed_files.json")["files"]  # type: ignore[index]
    }
    assert ".codex/hooks.json" not in managed_paths and ".agents/hooks.json" not in managed_paths

    _cli_json(proj, "maintain", "install", "--host", "claude_code", "--confirm")
    after_reinstall = read_json_object(proj_json)
    for key in (
        "quality_gates",
        "extra_code_extensions",
        "test_paths",
        "test_globs",
        "test_entry",
    ):
        assert after_reinstall[key] == cfg[key]


def test_ac05_migrate_spec_passes_required_sections_and_keeps_legacy_readonly(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    _cli_json(proj, "maintain", "install", "--host", "antigravity", "--confirm")
    legacy = proj / "spec/代码架构设计.md"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy_content = "# 旧版架构\n\n## 核心模块\n\n细节描述。\n\n## 数据流\n\n流程描述。\n"
    legacy.write_text(legacy_content, encoding="utf-8")
    before_bytes = legacy.read_bytes()

    _cli_json(proj, "maintain", "migrate-spec", "--dry-run")
    assert not (proj / "spec/tech").exists()
    assert legacy.read_bytes() == before_bytes

    _cli_json(proj, "maintain", "migrate-spec", "--apply")
    assert legacy.read_bytes() == before_bytes
    assert (proj / "spec/tech/总架构.md").is_file()
    assert (proj / "spec/tech/技01_历史架构迁出说明.md").is_file()

    report = check_spec_required_sections(proj)
    assert report.passed is True and len(report.items) == 0


def test_ac06_release_guard_no_downgrade_precise_replace_and_git_safety(tmp_path: Path) -> None:
    with pytest.raises(WorkflowError, match="降级"):
        validate_release_version("1.0.0", "2.0.0", ("v2.0.0",))
    with pytest.raises(WorkflowError, match="相同"):
        validate_release_version("2.0.0", "2.0.0", ("v2.0.0",))

    readme_dir = tmp_path / "readme_only"
    readme_dir.mkdir()
    readme_path = readme_dir / "README.md"
    readme_path.write_text(
        "## 安装 v1.0.0\n历史版本 11.0.0 示例与依赖 >=1.0.0\n",
        encoding="utf-8",
    )
    release_script.update_release_identity(readme_dir, "1.0.0", "1.0.1")
    assert (
        readme_path.read_text(encoding="utf-8")
        == "## 安装 v1.0.1\n历史版本 11.0.0 示例与依赖 >=1.0.0\n"
    )

    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    repo = tmp_path / "repo"
    copy_release_carriers(repo, init_git=False)
    init_clean_git_repo(repo, branch="main")
    subprocess.run(["git", "remote", "add", "origin", str(bare)], cwd=repo, check=True)
    subprocess.run(
        ["git", "push", "-u", "origin", "main"], cwd=repo, check=True, capture_output=True
    )

    calls: list[tuple[str, tuple[str, ...]]] = []

    def mock_runner(step: str, argv: Sequence[str], _root: Path) -> None:
        calls.append((step, tuple(argv)))

    # 场景 A：脏工作区阻断
    dirty_file = repo / "untracked.tmp"
    dirty_file.write_text("dirty\n", encoding="utf-8")
    with pytest.raises(release_script.ReleaseError, match="干净"):
        release_script.run_release("2.0.1", root=repo, runner=mock_runner)
    assert calls == [] and release_script.read_current_version(repo) == "2.0.0"
    dirty_file.unlink()

    # 场景 B：非 main 分支阻断
    subprocess.run(
        ["git", "checkout", "-b", "feat/dirty"], cwd=repo, check=True, capture_output=True
    )
    with pytest.raises(release_script.ReleaseError, match="main"):
        release_script.run_release("2.0.1", root=repo, runner=mock_runner)
    assert calls == [] and release_script.read_current_version(repo) == "2.0.0"
    subprocess.run(["git", "checkout", "main"], cwd=repo, check=True, capture_output=True)

    # 场景 C：仅远端存在 v2.0.1 标签阻断
    subprocess.run(["git", "tag", "v2.0.1"], cwd=repo, check=True)
    subprocess.run(["git", "push", "origin", "v2.0.1"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "tag", "-d", "v2.0.1"], cwd=repo, check=True, capture_output=True)
    with pytest.raises(release_script.ReleaseError, match="v2.0.1"):
        release_script.run_release("2.0.1", root=repo, runner=mock_runner)
    assert calls == [] and release_script.read_current_version(repo) == "2.0.0"

    # 正常场景：2.0.2 通过全部护栏
    release_script.run_release("2.0.2", root=repo, runner=mock_runner)
    assert len(calls) == 6
    assert all(not ({"--force", "-f", "--force-with-lease", "-A"} & set(cmd)) for _, cmd in calls)
    assert release_script.read_current_version(repo) == "2.0.2"


def test_ac07_outer_scripts_arg_guards_downgrade_python_fallback_uninstall_and_ps1(
    tmp_path: Path,
) -> None:
    tool_env = create_isolated_tool_env(tmp_path / "env", install_stub_workflow=False)
    for script, opt in (
        ("install.sh", "--project"),
        ("update.sh", "--host"),
        ("uninstall.sh", "--scope"),
    ):
        proc = run_bash_script(script, [opt], env=tool_env.env)
        assert proc.returncode != 0
        assert "缺少参数值" in proc.stderr and "unbound variable" not in proc.stderr

    downgrade_proj = tmp_path / "downgrade_proj"
    atomic_write_json(
        downgrade_proj / ".workflow_loop/project.json",
        {"schema_version": 2, "installed_version": "2.1.0"},
    )
    dg_proc = run_bash_script(
        "update.sh", ["--project", str(downgrade_proj), "--check-only"], env=tool_env.env
    )
    assert dg_proc.returncode != 0
    assert '"allowed": true' not in dg_proc.stdout and "降级" in dg_proc.stderr

    low_py_bin = tmp_path / "low_py_bin"
    low_py_bin.mkdir()
    fake_py = low_py_bin / "python3"
    fake_py.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake_py.chmod(0o755)
    low_py_env = {**tool_env.env, "PATH": f"{low_py_bin}:{tool_env.env['PATH']}"}
    py_proc = run_bash_script(
        "update.sh", ["--project", str(downgrade_proj), "--check-only"], env=low_py_env
    )
    assert py_proc.returncode != 0 and "Python 3.11" in py_proc.stderr

    uninst_proj = tmp_path / "uninst_proj"
    uninst_proj.mkdir()
    (uninst_proj / "biz.txt").write_text("keep-biz\n", encoding="utf-8")
    (uninst_proj / "spec").mkdir()
    (uninst_proj / "spec/产品总说明.md").write_text("# 产品总说明\n", encoding="utf-8")
    atomic_write_json(
        uninst_proj / ".agents/hooks.json", {"user_lint": {"Stop": [{"command": "x"}]}}
    )
    atomic_write_json(uninst_proj / ".claude/settings.json", {"permissions": {"allow": ["Read"]}})
    apply_install(
        uninst_proj,
        plan_install(
            uninst_proj,
            _FakeOs(tmp_path / "h", {"npx": "/bin/npx"}),
            host_ids=("antigravity", "claude_code"),
        ),
    )
    uninst_proc = run_bash_script(
        "uninstall.sh",
        ["--scope", "project", "--project", str(uninst_proj), "--yes"],
        env=tool_env.env,
    )
    assert uninst_proc.returncode == 0, uninst_proc.stderr
    assert not (uninst_proj / ".workflow_loop").exists()
    assert not (uninst_proj / "AGENTS.md").exists()
    assert not (uninst_proj / ".claude/agents/wf-reviewer.md").exists()
    assert read_json_object(uninst_proj / ".agents/hooks.json") == {
        "user_lint": {"Stop": [{"command": "x"}]}
    }
    assert read_json_object(uninst_proj / ".claude/settings.json") == {
        "permissions": {"allow": ["Read"]}
    }
    assert (uninst_proj / "biz.txt").read_text(encoding="utf-8") == "keep-biz\n"
    assert (uninst_proj / "spec/产品总说明.md").is_file()

    for ps1_name in ("install.ps1", "update.ps1", "uninstall.ps1"):
        body = (REPO_ROOT / ps1_name).read_text(encoding="utf-8")
        assert "$env:UV_TOOL_BIN_DIR" in body
        assert "[switch]$Help" in body
        assert "Confirm-Action" in body and "-NonInteractive" in body

    update_ps1 = (REPO_ROOT / "update.ps1").read_text(encoding="utf-8")
    assert "sys.version_info >= (3, 11)" in update_ps1
    assert "Test-SemverDowngrade" in update_ps1

    uninstall_ps1 = (REPO_ROOT / "uninstall.ps1").read_text(encoding="utf-8")
    assert r".local\bin\workflow.exe" in uninstall_ps1
    assert "managed_files.json" in uninstall_ps1 and "Clean-MergedFileFallback" in uninstall_ps1

    install_ps1 = (REPO_ROOT / "install.ps1").read_text(encoding="utf-8")
    assert '$ErrorActionPreference = "Continue"' in install_ps1 and "finally" in install_ps1


def _extract_readme_workflow_commands(readme_text: str) -> list[str]:
    extracted: list[str] = []
    in_fence = False
    for line in readme_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence and stripped.startswith("workflow "):
            extracted.append(stripped)
            continue
        if in_fence:
            continue
        for match in re.findall(r"`(workflow [^`]+)`", line):
            if any(ch in match for ch in ("<", ">", "[", "]", "|", "...")):
                continue
            if match in {"workflow done", "workflow update", "workflow maintain"}:
                continue
            extracted.append(match)
    return extracted


def test_ac08_release_yml_pypi_404_whitelist_declarative_deps_and_readme_cli(
    tmp_path: Path,
) -> None:
    workflow_text = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    pypi_script = extract_workflow_step_run(workflow_text, "检查 PyPI 是否已存在 2.0.0")
    stub_bin = tmp_path / "stub_bin"
    stub_bin.mkdir()
    curl_stub = stub_bin / "curl"
    curl_stub.write_text('#!/bin/sh\nprintf "%s" "${FAKE_HTTP_STATUS}"\n', encoding="utf-8")
    curl_stub.chmod(0o755)
    base_env = {
        **os.environ,
        "PATH": f"{stub_bin}:{os.environ.get('PATH', '')}",
        "PRODUCT_VERSION": "2.0.0",
    }
    for code_str, should_pass in (("404", True), ("200", False), ("000", False), ("503", False)):
        proc = subprocess.run(
            ["bash", "-c", pypi_script],
            env={**base_env, "FAKE_HTTP_STATUS": code_str},
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        assert (proc.returncode == 0) is should_pass, (code_str, proc.stdout, proc.stderr)

    for step_name in (
        "安装、升级与卸载脚本冒烟（Linux）",
        "安装、升级与卸载脚本冒烟（macOS）",
        "安装、升级与卸载脚本冒烟：PowerShell 7（Windows）",
        "安装、升级与卸载脚本冒烟：Windows PowerShell 5.1（Windows）",
    ):
        block = extract_workflow_step_run(workflow_text, step_name)
        assert "pip download --only-binary=:all: packaging" not in block
        assert "pyproject.toml" in block and "dependencies" in block

    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "maintain update --version" not in readme_text

    extracted_cmds = _extract_readme_workflow_commands(readme_text)
    assert len(extracted_cmds) >= 10
    for cmd_str in extracted_cmds:
        tokens = shlex.split(cmd_str)
        assert tokens[0] == "workflow"
        parsed = parse_cli_args(tokens[1:])
        assert parsed.command


_COMPLEX_CODEX_TOML = (
    'model = "o3"\n\n'
    "[mcp_servers.drawio] # managed by workflow-loop\n"
    'command = "npx"\n'
    'args = ["-y", "@drawio/mcp"]\n\n'
    "[[profiles]]\n"
    'name = "work"\n\n'
    '[projects."/repo"] # user repo comment\n'
    'trust_level = "trusted"\n\n'
    "[[mcp_servers.custom.items]] # user array comment\n"
    'key = "val"\n'
)


def _assert_complex_codex_toml_preserved(toml_text: str) -> None:
    parsed = tomllib.loads(toml_text)
    assert parsed["model"] == "o3"
    assert parsed["profiles"] == [{"name": "work"}]
    assert parsed["projects"] == {"/repo": {"trust_level": "trusted"}}
    assert parsed["mcp_servers"] == {"custom": {"items": [{"key": "val"}]}}
    assert "drawio" not in parsed["mcp_servers"]


def test_ac03_codex_toml_safe_strip_preserves_array_tables_and_commented_headers(
    tmp_path: Path,
) -> None:
    cleaned, changed = strip_codex_toml_drawio(_COMPLEX_CODEX_TOML)
    assert changed is True
    _assert_complex_codex_toml_preserved(cleaned)

    only_drawio = '[mcp_servers.drawio] # comment\ncommand = "npx"\nargs = ["-y", "@drawio/mcp"]\n'
    empty_proj = tmp_path / "only_drawio"
    cfg_only = empty_proj / ".codex/config.toml"
    cfg_only.parent.mkdir(parents=True, exist_ok=True)
    cfg_only.write_text(only_drawio, encoding="utf-8")
    outcome = cleanup_managed_record(
        empty_proj,
        {"rel_path": ".codex/config.toml", "mode": "merged", "merge_kind": "codex_toml_drawio"},
    )
    assert outcome.action == "deleted"
    assert not cfg_only.exists() and not cfg_only.parent.exists()

    proj = tmp_path / "proj_codex_uninstall"
    proj.mkdir()
    os_rt = _FakeOs(tmp_path / "home", {"npx": "/bin/npx"})
    plan = plan_install(proj, os_rt, host_ids=("codex",), apply_mcp_patches=True)
    assert apply_install(proj, plan, apply_mcp_patches=True).passed
    (proj / ".codex/config.toml").write_text(_COMPLEX_CODEX_TOML, encoding="utf-8")

    _cli_json(proj, "maintain", "uninstall", "--confirm")
    assert not (proj / ".workflow_loop").exists()
    assert (proj / ".codex/config.toml").is_file()
    _assert_complex_codex_toml_preserved((proj / ".codex/config.toml").read_text(encoding="utf-8"))

    expected_table_re = r"^\s*(?:\[\[[^\]]+\]\]|\[[^\]]+\])\s*(?:#.*)?$"
    expected_drawio_re = r"^\s*\[mcp_servers\.drawio\]\s*(?:#.*)?$"
    for rel in (
        "src/workflow_loop/adapters/hosts/managed_merge.py",
        "uninstall.sh",
        "uninstall.ps1",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert expected_table_re in text, rel
        assert expected_drawio_re in text, rel

    uninstall_ps1 = (REPO_ROOT / "uninstall.ps1").read_text(encoding="utf-8")
    assert "$null -ne $obj.mcpServers -and $obj.mcpServers -is [pscustomobject]" in uninstall_ps1
    assert "$null -ne $obj.mcp -and $obj.mcp -is [pscustomobject]" in uninstall_ps1
    assert "$null -ne $obj.hooks -and $obj.hooks -is [pscustomobject]" in uninstall_ps1


def _install_legacy_v04x_workflow_stub(bin_path: Path) -> None:
    bin_path.parent.mkdir(parents=True, exist_ok=True)
    bin_path.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if 'maintain' in sys.argv[1:]:\n"
        "    print(\"workflow 0.4.1: error: invalid choice: 'maintain'\", file=sys.stderr)\n"
        "    raise SystemExit(2)\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    bin_path.chmod(0o755)


def test_ac07_legacy_v04x_cli_fallback_uninstall_and_ps51_multiline_json_contracts(
    tmp_path: Path,
) -> None:
    tool_env = create_isolated_tool_env(tmp_path / "legacy_env", install_stub_workflow=False)
    _install_legacy_v04x_workflow_stub(tool_env.workflow_bin())

    proj = tmp_path / "proj_legacy_uninst"
    proj.mkdir()
    (proj / "biz.txt").write_text("keep-biz\n", encoding="utf-8")
    (proj / "spec").mkdir()
    (proj / "spec/产品总说明.md").write_text("# 产品总说明\n", encoding="utf-8")
    atomic_write_json(proj / ".agents/hooks.json", {"user_lint": {"Stop": [{"command": "ok"}]}})
    atomic_write_json(proj / ".claude/settings.json", {"permissions": {"allow": ["Read"]}})
    atomic_write_json(proj / ".mcp.json", {"mcpServers": {"other": {"command": "node"}}})
    os_rt = _FakeOs(tmp_path / "home", {"npx": "/bin/npx"})
    plan = plan_install(
        proj, os_rt, host_ids=("antigravity", "claude_code", "codex"), apply_mcp_patches=True
    )
    assert apply_install(proj, plan, apply_mcp_patches=True).passed
    (proj / ".codex/config.toml").write_text(_COMPLEX_CODEX_TOML, encoding="utf-8")

    uninst_proc = run_bash_script(
        "uninstall.sh",
        ["--scope", "project", "--project", str(proj), "--yes"],
        env=tool_env.env,
    )
    assert uninst_proc.returncode == 0, uninst_proc.stderr
    assert "invalid choice: 'maintain'" not in uninst_proc.stderr
    assert not (proj / ".workflow_loop").exists() and not (proj / "AGENTS.md").exists()
    assert not (proj / ".claude/agents/wf-reviewer.md").exists()
    assert read_json_object(proj / ".agents/hooks.json") == {
        "user_lint": {"Stop": [{"command": "ok"}]}
    }
    assert read_json_object(proj / ".claude/settings.json") == {"permissions": {"allow": ["Read"]}}
    assert read_json_object(proj / ".mcp.json") == {"mcpServers": {"other": {"command": "node"}}}
    _assert_complex_codex_toml_preserved((proj / ".codex/config.toml").read_text(encoding="utf-8"))
    assert (proj / "biz.txt").read_text(encoding="utf-8") == "keep-biz\n"
    assert (proj / "spec/产品总说明.md").is_file()

    preview_proj = tmp_path / "proj_legacy_preview"
    preview_proj.mkdir()
    prev_proc = run_bash_script(
        "install.sh",
        ["--project", str(preview_proj), "--preview-only"],
        env=tool_env.env,
    )
    assert prev_proc.returncode == 0, prev_proc.stderr
    assert "invalid choice: 'maintain'" not in prev_proc.stderr

    for sh_name in ("install.sh", "update.sh", "uninstall.sh"):
        sh_body = (REPO_ROOT / sh_name).read_text(encoding="utf-8")
        assert "maintain --help >/dev/null 2>&1" in sh_body, sh_name

    for ps1_name in ("install.ps1", "update.ps1", "uninstall.ps1"):
        ps1_body = (REPO_ROOT / ps1_name).read_text(encoding="utf-8")
        assert "& " in ps1_body and "maintain --help *> $null" in ps1_body, ps1_name
        assert '$ErrorActionPreference = "Continue"' in ps1_body and "finally" in ps1_body, ps1_name
        for line in ps1_body.splitlines():
            if "ConvertFrom-Json" not in line:
                continue
            assert ("-Raw" in line) or ("$checkRaw | ConvertFrom-Json" in line), (ps1_name, line)

    update_ps1 = (REPO_ROOT / "update.ps1").read_text(encoding="utf-8")
    expected_check_line = (
        "$checkRaw = (& $wfExe --project-root $ProjectRoot "
        'maintain update --check --json) -join "`n"'
    )
    assert expected_check_line in update_ps1
    assert "Write-Host $checkRaw" in update_ps1
    assert "$checkObj = $checkRaw | ConvertFrom-Json" in update_ps1

    install_ps1 = (REPO_ROOT / "install.ps1").read_text(encoding="utf-8")
    expected_preview_line = (
        "$previewOut = (& $existingWf --project-root $ProjectRoot "
        'maintain install @hostArgs --json 2>$null) -join "`n"'
    )
    assert expected_preview_line in install_ps1
