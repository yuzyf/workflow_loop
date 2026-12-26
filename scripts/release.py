"""Direct release script enforcing unique version tags and fail-fast reporting."""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path

from workflow_loop.interfaces.installer.release_guard import (
    execute_release_steps,
    validate_release_version,
)

ROOT = Path(__file__).resolve().parents[1]
CURRENT_VERSION_FILES = (
    Path("pyproject.toml"),
    Path("src/workflow_loop/__init__.py"),
    Path("README.md"),
    Path("install.sh"),
    Path("install.ps1"),
    Path("update.sh"),
    Path("update.ps1"),
    Path("uninstall.sh"),
    Path("uninstall.ps1"),
    Path(".github/workflows/release.yml"),
)
PROJECT_STATE_PATH = Path(".workflow_loop/project.json")


class ReleaseError(RuntimeError):
    """An actionable release failure that stops all remaining steps."""


CommandRunner = Callable[[str, Sequence[str], Path], None]


def read_current_version(root: Path = ROOT) -> str:
    path = root / "pyproject.toml"
    try:
        project = tomllib.loads(path.read_text(encoding="utf-8"))["project"]
        version = project["version"]
    except (OSError, KeyError, tomllib.TOMLDecodeError) as exc:
        raise ReleaseError(f"读取当前版本失败：{path}: {exc}") from exc
    if not isinstance(version, str):
        raise ReleaseError(f"读取当前版本失败：{path} 的 project.version 不是字符串")
    return version


def list_existing_tags(root: Path = ROOT) -> tuple[str, ...]:
    proc = subprocess.run(
        ["git", "tag", "--list"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return ()
    return tuple(line.strip() for line in proc.stdout.splitlines() if line.strip())


def _render_updated_project_state(path: Path, new_version: str) -> bytes | None:
    if not path.is_file():
        return None
    project_state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(project_state, dict):
        return None
    if "installed_version" in project_state:
        project_state["installed_version"] = new_version
    if "installer_version" in project_state:
        project_state["installer_version"] = new_version
    return (json.dumps(project_state, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def update_release_identity(root: Path, old_version: str, new_version: str) -> None:
    old_bytes = old_version.encode("ascii")
    new_bytes = new_version.encode("ascii")
    updated_files: dict[Path, bytes] = {}
    for relative_path in CURRENT_VERSION_FILES:
        path = root / relative_path
        if not path.is_file():
            continue
        content = path.read_bytes()
        if old_bytes not in content:
            raise ReleaseError(f"更新当前版本失败：{relative_path} 中未找到旧版本 {old_version}")
        updated_files[path] = content.replace(old_bytes, new_bytes)
    project_state_path = root / PROJECT_STATE_PATH
    rendered_state = _render_updated_project_state(project_state_path, new_version)
    if rendered_state is not None:
        updated_files[project_state_path] = rendered_state
    for path, content in updated_files.items():
        path.write_bytes(content)


def run_command(step: str, command: Sequence[str], root: Path) -> None:
    arguments = list(command)
    print(f"\n[{step}]\n$ {shlex.join(arguments)}", flush=True)
    proc = subprocess.run(arguments, cwd=root, check=False)
    if proc.returncode != 0:
        raise ReleaseError(f"{step}失败，退出码 {proc.returncode}")


def _build_release_steps(version: str, tag: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return (
        ("更新依赖锁定", ("uv", "lock")),
        ("纳入当前全部修改", ("git", "add", "-A")),
        ("创建发布提交", ("git", "commit", "-m", f"release: prepare workflow-loop {version}")),
        ("推送远程默认分支", ("git", "push", "origin", "HEAD:main")),
        ("创建本地版本标签", ("git", "tag", "-a", tag, "-m", f"Workflow Loop {version}")),
        ("推送版本标签", ("git", "push", "origin", tag)),
    )


def run_release(
    version: str,
    root: Path | None = None,
    runner: CommandRunner | None = None,
    existing_tags: Sequence[str] | None = None,
    *,
    previous_version: str | None = None,
) -> None:
    target_version = version.strip()
    target_root = ROOT if root is None else root
    active_runner = run_command if runner is None else runner
    current = (
        previous_version if previous_version is not None else read_current_version(target_root)
    )
    tags = existing_tags if existing_tags is not None else list_existing_tags(target_root)
    try:
        tag = validate_release_version(target_version, current, tags)
    except Exception as exc:
        raise ReleaseError(str(exc)) from exc
    if previous_version is None:
        update_release_identity(target_root, current, target_version)
    steps = _build_release_steps(target_version, tag)
    report = execute_release_steps(target_version, steps, target_root, active_runner)
    if not report.succeeded:
        raise ReleaseError(
            f"发布在【{report.failed_step}】停止（不强推、不回滚远端）。"
            f"已完成：{list(report.completed_steps)}；未执行：{list(report.pending_steps)}；"
            f"原因：{report.error_detail}"
        )


def main(
    argv: Sequence[str] | None = None,
    *,
    root: Path | None = None,
    runner: CommandRunner | None = None,
    existing_tags: Sequence[str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="发布 Workflow Loop 新版本（拒绝覆盖已有标签）")
    parser.add_argument("version", help="稳定版本号，例如 2.0.1")
    args = parser.parse_args(argv)
    try:
        run_release(args.version, root=root, runner=runner, existing_tags=existing_tags)
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
