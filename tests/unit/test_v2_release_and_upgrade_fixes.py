"""Independent QA behavior tests for v2.0 release, upgrade guard, and PTY confirmation fixes."""

from __future__ import annotations

import json
import os
import subprocess
import tomllib
from collections.abc import Sequence
from pathlib import Path

import pytest
import scripts.release as release_script
from tests.unit._v2_release_helpers import (
    REPO_ROOT,
    copy_release_carriers,
    create_isolated_tool_env,
    extract_quoted_tokens,
    extract_workflow_step_run,
    run_bash_script,
    seed_v041_project,
    snapshot_tree,
)
from tests.unit._v2_release_scenarios import (
    verify_no_tty_safe_aborts,
    verify_pty_pipe_cancel_and_confirm,
    verify_release_midway_failure,
    verify_release_version_and_tag_rejections,
    verify_smoke_yaml_contracts,
    verify_uninstall_pty_scopes,
    verify_unix_smoke_install_and_update,
    verify_unix_smoke_uninstall,
)

from workflow_loop.adapters.os_runtime import get_os_adapter
from workflow_loop.interfaces.installer.upgrade import apply_upgrade, check_upgrade


def test_ac01_upgrade_guard_allows_v041_completed_and_preserves_assets(tmp_path: Path) -> None:
    project_root = tmp_path / "legacy_v041_project"
    seed_v041_project(
        project_root,
        workflow_id="2026-12-25-0254-from_scratch",
        run_status="completed",
        current_stage="completed",
    )
    before_snapshot = snapshot_tree(project_root)
    preserved_paths = (
        "src/app.py",
        "spec/代码架构设计.md",
        "spec/产品总说明.md",
        ".workflow_loop/journal.jsonl",
    )
    preserved_bytes = {rel: (project_root / rel).read_bytes() for rel in preserved_paths}

    checked = check_upgrade(project_root, target_version="2.0.0")
    assert checked.allowed is True
    assert checked.blocking_run_location == ""
    assert checked.current_version == "0.4.1" and checked.target_version == "2.0.0"
    assert snapshot_tree(project_root) == before_snapshot

    os_rt = get_os_adapter("darwin", home_dir=tmp_path / "home", env_map={"PATH": "/usr/bin"})
    upgraded = apply_upgrade(
        project_root,
        os_rt,
        host_ids=("antigravity",),
        target_version="2.0.0",
    )
    assert upgraded.allowed is True

    proj_data = json.loads(
        (project_root / ".workflow_loop/project.json").read_text(encoding="utf-8")
    )
    assert proj_data["schema_version"] == 2 and proj_data["installed_version"] == "2.0.0"
    for rel, expected_bytes in preserved_bytes.items():
        assert (project_root / rel).read_bytes() == expected_bytes


def test_ac02_legacy_preflight_allows_completed_blocks_in_progress_and_matches_ps1(
    tmp_path: Path,
) -> None:
    tool_env = create_isolated_tool_env(tmp_path / "isolated_env", install_stub_workflow=False)
    proj_ok = tmp_path / "proj_completed"
    seed_v041_project(
        proj_ok,
        workflow_id="2026-12-25-0254-from_scratch",
        run_status="completed",
        current_stage="completed",
    )
    snap_ok = snapshot_tree(proj_ok)
    ok_proc = run_bash_script(
        "update.sh", ["--project", str(proj_ok), "--check-only"], env=tool_env.env
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    json_lines = [ln for ln in ok_proc.stdout.splitlines() if ln.strip().startswith("{")]
    assert json_lines, ok_proc.stdout
    preflight = json.loads(json_lines[-1])
    assert preflight["allowed"] is True and preflight["mode"] == "legacy_preflight"
    assert snapshot_tree(proj_ok) == snap_ok and tool_env.read_calls() == []

    proj_active = tmp_path / "proj_active"
    seed_v041_project(
        proj_active,
        workflow_id="2026-12-25-active-run",
        run_status="in_progress",
        current_stage="impl",
    )
    snap_active = snapshot_tree(proj_active)
    blocked = run_bash_script(
        "update.sh", ["--project", str(proj_active), "--check-only"], env=tool_env.env
    )
    assert blocked.returncode != 0
    assert "workflow_id=2026-12-25-active-run" in blocked.stderr
    assert "stage=impl" in blocked.stderr and "status=in_progress" in blocked.stderr
    assert snapshot_tree(proj_active) == snap_active

    ps1_set = extract_quoted_tokens(
        (REPO_ROOT / "update.ps1").read_text(encoding="utf-8"), r"-notin\s+@\(([^)]*)\)"
    )
    sh_set = extract_quoted_tokens(
        (REPO_ROOT / "update.sh").read_text(encoding="utf-8"), r"run_st\s+not\s+in\s+\{([^}]*)\}"
    )
    py_set = extract_quoted_tokens(
        (REPO_ROOT / "src/workflow_loop/interfaces/installer/upgrade.py").read_text(
            encoding="utf-8"
        ),
        r"_LEGACY_CLOSED_STATUSES[^=]*=\s*frozenset\(\s*\{([^}]*)\}",
    )
    assert ps1_set == sh_set == py_set
    assert "completed" in ps1_set and "in_progress" not in ps1_set


def test_ac03_pipe_install_and_update_prompt_via_pty_dev_tty(tmp_path: Path) -> None:
    proj_install = tmp_path / "proj_install"
    proj_install.mkdir()
    (proj_install / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    verify_pty_pipe_cancel_and_confirm(
        tmp_path,
        "install.sh",
        proj_install,
        expected_action="install",
        preview_marker="安装预览",
        cancel_marker="已取消安装",
    )

    proj_update = tmp_path / "proj_update"
    seed_v041_project(
        proj_update,
        workflow_id="2026-12-25-done",
        run_status="completed",
        current_stage="completed",
    )
    verify_pty_pipe_cancel_and_confirm(
        tmp_path,
        "update.sh",
        proj_update,
        expected_action="update",
        preview_marker="只读升级前置检查",
        cancel_marker="已取消升级",
    )


def test_ac04_pipe_uninstall_scopes_via_pty_and_no_tty_safe_abort(tmp_path: Path) -> None:
    verify_uninstall_pty_scopes(tmp_path)
    verify_no_tty_safe_aborts(tmp_path)


def test_ac05_release_script_syncs_all_carriers_without_self_conflict_and_guards_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work_dir = tmp_path / "release_ok"
    copy_release_carriers(work_dir)
    recorded: list[tuple[str, tuple[str, ...]]] = []

    def record_runner(step: str, cmd: Sequence[str], root: Path) -> None:
        assert root == work_dir
        recorded.append((step, tuple(cmd)))

    rc = release_script.main(
        ["2.0.1"], root=work_dir, runner=record_runner, existing_tags=("v2.0.0",)
    )
    assert rc == 0, capsys.readouterr().err
    assert Path("README.md") in release_script.CURRENT_VERSION_FILES
    assert Path(".github/workflows/release.yml") in release_script.CURRENT_VERSION_FILES

    for rel_path in release_script.CURRENT_VERSION_FILES:
        text = (work_dir / rel_path).read_text(encoding="utf-8")
        assert "2.0.1" in text and "2.0.0" not in text, f"{rel_path} 版本未完整更新"

    proj_state = json.loads((work_dir / ".workflow_loop/project.json").read_text(encoding="utf-8"))
    assert proj_state["installed_version"] == "2.0.1"

    expected_staged = (
        "pyproject.toml",
        "src/workflow_loop/__init__.py",
        "README.md",
        "install.sh",
        "install.ps1",
        "update.sh",
        "update.ps1",
        "uninstall.sh",
        "uninstall.ps1",
        ".github/workflows/release.yml",
        ".workflow_loop/project.json",
        "uv.lock",
    )
    expected_cmds = [
        ("uv", "lock"),
        ("git", "add", "--", *expected_staged),
        ("git", "commit", "-m", "release: prepare workflow-loop 2.0.1"),
        ("git", "push", "origin", "main"),
        ("git", "tag", "-a", "v2.0.1", "-m", "Workflow Loop 2.0.1"),
        ("git", "push", "origin", "v2.0.1"),
    ]
    actual_cmds = [cmd for _, cmd in recorded]
    assert actual_cmds == expected_cmds
    assert all(
        not ({"--force", "-f", "--force-with-lease", "-A"} & set(cmd)) for cmd in actual_cmds
    )

    verify_release_version_and_tag_rejections(tmp_path, capsys)
    verify_release_midway_failure(tmp_path, capsys)


def test_ac06_release_workflow_identity_check_deps_and_eight_quality_gates() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = str(pyproject["project"]["version"])
    tag = f"v{version}"
    workflow_text = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")

    forbidden = ("0.4.1", "installer_version", "## 安装 0.4.1", 'pip install -e ".[dev]"')
    assert all(token not in workflow_text for token in forbidden)
    assert f'- "{tag}"' in workflow_text and f'PRODUCT_VERSION: "{version}"' in workflow_text
    assert workflow_text.count(f"refs/tags/{tag}") == 2
    assert f"tag_name: {tag}" in workflow_text and f"name: Workflow Loop {version}" in workflow_text
    assert f"Workflow Loop {version} 为 AI 驱动的软件开发" in workflow_text
    assert "Python 3.11" in workflow_text and "Antigravity" in workflow_text

    identity_script = extract_workflow_step_run(workflow_text, "核对全部版本身份")
    run_env = {**os.environ, "GITHUB_EVENT_NAME": "push", "GITHUB_REF_NAME": tag}
    identity_proc = subprocess.run(
        ["bash", "-c", identity_script],
        cwd=REPO_ROOT,
        env=run_env,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert identity_proc.returncode == 0, identity_proc.stdout + identity_proc.stderr

    gates_script = extract_workflow_step_run(
        workflow_text, "安装 PEP 735 dev 依赖组并运行八项自动质量门禁"
    )
    assert "uv sync --frozen --group dev" in gates_script
    eight_gates = (
        "ruff format --check",
        "ruff check",
        "check_code_hygiene.py",
        "mypy --strict",
        "lint-imports",
        "vulture",
        "prompt_lint.py",
        "pytest",
    )
    assert all(gate in gates_script for gate in eight_gates)


def test_ac07_release_workflow_prepublish_smoke_matches_v2_outer_scripts(tmp_path: Path) -> None:
    workflow_text = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    verify_smoke_yaml_contracts(workflow_text)
    proj, tool_env = verify_unix_smoke_install_and_update(tmp_path)
    verify_unix_smoke_uninstall(proj, tool_env)
