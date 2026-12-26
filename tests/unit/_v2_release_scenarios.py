"""Scenario verification helpers keeping test_v2_release_and_upgrade_fixes concise and clean."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest
import scripts.release as release_script
from tests.unit._v2_release_helpers import (
    REPO_ROOT,
    IsolatedToolEnv,
    copy_release_carriers,
    create_isolated_tool_env,
    extract_workflow_step_run,
    run_bash_script,
    run_script_via_pty,
    run_script_without_tty_pipe,
    seed_v041_project,
    snapshot_tree,
)


def verify_pty_pipe_cancel_and_confirm(
    base: Path,
    script_name: str,
    project_root: Path,
    expected_action: str,
    preview_marker: str,
    cancel_marker: str,
) -> None:
    """Verify piped script blocks on /dev/tty prompt for both cancel (no) and confirm (yes)."""
    script_path = REPO_ROOT / script_name
    before_snap = snapshot_tree(project_root)

    env_cancel = create_isolated_tool_env(base / f"{script_name}_no", install_stub_workflow=False)
    cancel_res = run_script_via_pty(
        script_path,
        ["--project", str(project_root)],
        env=env_cancel.env,
        reply="no",
    )
    assert cancel_res.blocked_on_prompt is True
    assert cancel_res.exit_code == 0, cancel_res.output
    assert preview_marker in cancel_res.output and "输入 yes 继续" in cancel_res.output
    assert cancel_marker in cancel_res.output
    assert env_cancel.read_calls() == []
    assert snapshot_tree(project_root) == before_snap

    env_confirm = create_isolated_tool_env(base / f"{script_name}_yes", install_stub_workflow=False)
    confirm_res = run_script_via_pty(
        script_path,
        ["--project", str(project_root)],
        env=env_confirm.env,
        reply="yes",
    )
    assert confirm_res.blocked_on_prompt is True
    assert confirm_res.exit_code == 0, confirm_res.output
    calls = env_confirm.read_calls()
    assert len(calls) == 2, calls
    assert calls[0]["tool"] == "uv"
    assert calls[0]["argv"][:3] == ["tool", "install", "--upgrade"]
    assert calls[1]["tool"] == "workflow"
    wf_argv = calls[1]["argv"]
    assert isinstance(wf_argv, list)
    assert wf_argv == [
        "--project-root",
        str(project_root.resolve()),
        "maintain",
        expected_action,
        "--confirm",
        "--json",
    ]


def verify_uninstall_pty_scopes(base: Path) -> None:
    """Verify piped uninstall.sh prompts via /dev/tty for project and global scopes."""
    proj = base / "proj_uninstall"
    seed_v041_project(
        proj,
        workflow_id="2026-12-25-done",
        run_status="completed",
        current_stage="completed",
    )
    (proj / "AGENTS.md").write_text("# managed agents\n", encoding="utf-8")
    code_bytes = (proj / "src/app.py").read_bytes()
    spec_bytes = (proj / "spec/产品总说明.md").read_bytes()
    before_snap = snapshot_tree(proj)
    tool_env = create_isolated_tool_env(base / "env_uninstall", install_stub_workflow=True)
    uninstall_sh = REPO_ROOT / "uninstall.sh"

    for scope_args in (["--scope", "project", "--project", str(proj)], ["--scope", "global"]):
        res_no = run_script_via_pty(uninstall_sh, scope_args, env=tool_env.env, reply="no")
        assert res_no.blocked_on_prompt is True and res_no.exit_code == 0
        assert snapshot_tree(proj) == before_snap and tool_env.workflow_bin().is_file()
        assert tool_env.read_calls() == []

    res_proj = run_script_via_pty(
        uninstall_sh,
        ["--scope", "project", "--project", str(proj)],
        env=tool_env.env,
        reply="yes",
    )
    assert res_proj.blocked_on_prompt is True and res_proj.exit_code == 0
    assert not (proj / ".workflow_loop").exists() and not (proj / "AGENTS.md").exists()
    assert (proj / "src/app.py").read_bytes() == code_bytes
    assert (proj / "spec/产品总说明.md").read_bytes() == spec_bytes

    after_proj_snap = snapshot_tree(proj)
    res_global = run_script_via_pty(
        uninstall_sh,
        ["--scope", "global"],
        env=tool_env.env,
        reply="yes",
    )
    assert res_global.blocked_on_prompt is True and res_global.exit_code == 0
    assert {"tool": "uv", "argv": ["tool", "uninstall", "workflow-loop"]} in tool_env.read_calls()
    assert not tool_env.workflow_bin().exists()
    assert snapshot_tree(proj) == after_proj_snap


def verify_no_tty_safe_aborts(base: Path) -> None:
    """Verify all four piped script paths abort safely with zero mutations without /dev/tty."""
    proj = base / "proj_notty"
    seed_v041_project(
        proj,
        workflow_id="2026-12-25-done",
        run_status="completed",
        current_stage="completed",
    )
    (proj / "AGENTS.md").write_text("# managed agents\n", encoding="utf-8")
    before_snap = snapshot_tree(proj)
    tool_env = create_isolated_tool_env(base / "env_notty", install_stub_workflow=True)

    cases: tuple[tuple[str, list[str]], ...] = (
        ("install.sh", ["--project", str(proj)]),
        ("update.sh", ["--project", str(proj)]),
        ("uninstall.sh", ["--scope", "project", "--project", str(proj)]),
        ("uninstall.sh", ["--scope", "global"]),
    )
    for script_name, args in cases:
        res = run_script_without_tty_pipe(REPO_ROOT / script_name, args, env=tool_env.env)
        assert res.returncode != 0, f"{script_name} {args} 不应在无 /dev/tty 下返回 0"
        assert "/dev/tty" in res.stderr and "--yes" in res.stderr
        assert snapshot_tree(proj) == before_snap and tool_env.workflow_bin().is_file()

    mutating = [
        call
        for call in tool_env.read_calls()
        if call["tool"] == "uv" or "--confirm" in str(call["argv"])
    ]
    assert mutating == []


def verify_release_version_and_tag_rejections(
    base: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify same-version and duplicate-tag release attempts fail with zero file changes."""

    def unused_runner(step: str, cmd: Sequence[str], root: Path) -> None:
        raise AssertionError(f"校验失败时不应执行步骤：{step} {cmd} @ {root}")

    for label, target, tags, expected_msg in (
        ("same_version", "2.0.0", ("v2.0.0",), "不能与当前版本"),
        ("dup_tag", "2.0.1", ("v2.0.0", "v2.0.1"), "v2.0.1"),
    ):
        work_dir = base / label
        copy_release_carriers(work_dir)
        before_snap = snapshot_tree(work_dir)
        rc = release_script.main([target], root=work_dir, runner=unused_runner, existing_tags=tags)
        assert rc != 0
        assert snapshot_tree(work_dir) == before_snap
        assert expected_msg in capsys.readouterr().err


def verify_release_midway_failure(base: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Verify failure at step 4 stops immediately and reports completed/failed/pending steps."""
    fail_dir = base / "fail_step4"
    copy_release_carriers(fail_dir)
    executed_steps: list[str] = []

    def fail_on_push(step: str, cmd: Sequence[str], root: Path) -> None:
        _ = (cmd, root)
        executed_steps.append(step)
        if step == "推送远程默认分支":
            raise RuntimeError("remote push rejected")

    rc = release_script.main(
        ["2.0.1"],
        root=fail_dir,
        runner=fail_on_push,
        existing_tags=("v2.0.0",),
    )
    err_text = capsys.readouterr().err
    assert rc != 0
    assert executed_steps == [
        "更新依赖锁定",
        "纳入当前全部修改",
        "创建发布提交",
        "推送远程默认分支",
    ]
    for token in (
        "推送远程默认分支",
        "更新依赖锁定",
        "纳入当前全部修改",
        "创建发布提交",
        "创建本地版本标签",
        "推送版本标签",
        "remote push rejected",
    ):
        assert token in err_text


_DEPRECATED_SMOKE_TOKENS: tuple[str, ...] = (
    "--version",
    "--confirmed",
    "--global",
    "-TargetVersion",
    "-Confirmed",
    "-Global",
    "[y/N]",
    "installer_version",
)
_UNIX_SMOKE_REQUIRED: tuple[str, ...] = (
    "--preview-only",
    "--package-spec",
    "--check-only",
    "--yes",
    "--scope project",
    "--scope global",
    '"yes"',
    '"no"',
    "installed_version",
)
_PS_SMOKE_REQUIRED: tuple[str, ...] = (
    "-PreviewOnly",
    "-PackageSpec",
    "-CheckOnly",
    "-Yes",
    "-Scope project",
    "-Scope global",
    '"yes"',
    '"no"',
    "installed_version",
)


def verify_smoke_yaml_contracts(workflow_text: str) -> None:
    """Verify all 4 platform prepublish-smoke blocks use current v2.0 flags and fields."""
    unix_steps = (
        extract_workflow_step_run(workflow_text, "安装、升级与卸载脚本冒烟（Linux）"),
        extract_workflow_step_run(workflow_text, "安装、升级与卸载脚本冒烟（macOS）"),
    )
    ps_steps = (
        extract_workflow_step_run(
            workflow_text, "安装、升级与卸载脚本冒烟：PowerShell 7（Windows）"
        ),
        extract_workflow_step_run(
            workflow_text,
            "安装、升级与卸载脚本冒烟：Windows PowerShell 5.1（Windows）",
        ),
    )
    for block in (*unix_steps, *ps_steps):
        for token in _DEPRECATED_SMOKE_TOKENS:
            assert token not in block, f"prepublish-smoke 残留已废弃标记：{token}"
    for block in unix_steps:
        assert all(token in block for token in _UNIX_SMOKE_REQUIRED)
    for block in ps_steps:
        assert all(token in block for token in _PS_SMOKE_REQUIRED)


def _verify_unix_smoke_update_step(proj: Path, tool_env: IsolatedToolEnv, pkg_spec: str) -> None:
    proj_json = proj / ".workflow_loop/project.json"
    (proj / "business.txt").write_text("business-sentinel", encoding="utf-8")
    (proj / "spec").mkdir()
    (proj / "spec/产品总说明.md").write_text("# 产品总说明\n", encoding="utf-8")
    state_obj = json.loads(proj_json.read_text(encoding="utf-8"))
    state_obj["installed_version"] = "0.0.9"
    proj_json.write_text(json.dumps(state_obj, indent=2) + "\n", encoding="utf-8")
    before_check = snapshot_tree(proj)

    check_only = run_bash_script(
        "update.sh",
        ["--project", str(proj), "--package-spec", pkg_spec, "--check-only"],
        env=tool_env.env,
    )
    assert check_only.returncode == 0 and snapshot_tree(proj) == before_check

    tool_env.workflow_bin().unlink()
    update_ok = run_bash_script(
        "update.sh",
        ["--project", str(proj), "--package-spec", pkg_spec, "--yes"],
        env=tool_env.env,
    )
    assert update_ok.returncode == 0, update_ok.stderr
    assert json.loads(proj_json.read_text(encoding="utf-8"))["installed_version"] == "2.0.0"
    assert (proj / "business.txt").read_text(encoding="utf-8") == "business-sentinel"
    assert (proj / "spec/产品总说明.md").is_file()


def verify_unix_smoke_install_and_update(base: Path) -> tuple[Path, IsolatedToolEnv]:
    """Run preview/cancel/install/check-only/update Unix smoke combinations against real scripts."""
    proj = base / "smoke_proj"
    proj.mkdir()
    tool_env = create_isolated_tool_env(base / "smoke_env", install_stub_workflow=False)
    pkg_spec = "workflow-loop==2.0.0"

    preview = run_bash_script(
        "install.sh",
        ["--project", str(proj), "--package-spec", pkg_spec, "--preview-only"],
        env=tool_env.env,
    )
    assert preview.returncode == 0 and snapshot_tree(proj) == {}

    cancel = run_script_via_pty(
        REPO_ROOT / "install.sh",
        ["--project", str(proj), "--package-spec", pkg_spec],
        env=tool_env.env,
        reply="no",
        pipe_stdin=False,
    )
    assert cancel.exit_code == 0 and snapshot_tree(proj) == {}

    install_ok = run_script_via_pty(
        REPO_ROOT / "install.sh",
        ["--project", str(proj), "--package-spec", pkg_spec],
        env=tool_env.env,
        reply="yes",
        pipe_stdin=False,
    )
    proj_json = proj / ".workflow_loop/project.json"
    assert install_ok.exit_code == 0 and proj_json.is_file() and (proj / "AGENTS.md").is_file()

    _verify_unix_smoke_update_step(proj, tool_env, pkg_spec)
    return proj, tool_env


def verify_unix_smoke_uninstall(proj: Path, tool_env: IsolatedToolEnv) -> None:
    """Run project and global uninstall Unix smoke commands while verifying asset preservation."""
    uninst_proj = run_bash_script(
        "uninstall.sh",
        ["--scope", "project", "--project", str(proj), "--yes"],
        env=tool_env.env,
    )
    assert uninst_proj.returncode == 0, uninst_proj.stderr
    assert not (proj / ".workflow_loop").exists()
    assert (proj / "business.txt").read_text(encoding="utf-8") == "business-sentinel"
    assert (proj / "spec/产品总说明.md").is_file()

    uninst_global = run_bash_script(
        "uninstall.sh",
        ["--scope", "global", "--yes"],
        env=tool_env.env,
    )
    assert uninst_global.returncode == 0, uninst_global.stderr
    assert not tool_env.workflow_bin().exists()
