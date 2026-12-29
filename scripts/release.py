"""Direct release script enforcing git safety, strict semver, remote tags, and precise bumps."""

from __future__ import annotations

import argparse
import json
import re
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


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


def _run_git_capture(root: Path, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", *argv],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def ensure_clean_main_repo(root: Path = ROOT) -> None:
    """Verify repository working tree is completely clean and checked out on `main`."""
    status_proc = _run_git_capture(root, ["status", "--porcelain"])
    if status_proc.returncode != 0:
        detail = status_proc.stderr.strip() or status_proc.stdout.strip()
        raise ReleaseError(f"发布前检查 git 状态失败：{detail}")
    dirty = [line.strip() for line in status_proc.stdout.splitlines() if line.strip()]
    if dirty:
        preview = ", ".join(dirty[:5])
        raise ReleaseError(f"发布前工作区必须干净，检测到未提交或未跟踪变更：{preview}")

    branch_proc = _run_git_capture(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    if branch_proc.returncode != 0:
        detail = branch_proc.stderr.strip() or branch_proc.stdout.strip()
        raise ReleaseError(f"发布前检查当前分支失败：{detail}")
    branch = branch_proc.stdout.strip()
    if branch != "main":
        raise ReleaseError(f"仅允许在 main 分支发起正式发布，当前分支：{branch}")


def _list_remote_origin_tags(root: Path) -> set[str]:
    remote_check = _run_git_capture(root, ["remote", "get-url", "origin"])
    if remote_check.returncode != 0:
        return set()
    remote_proc = _run_git_capture(root, ["ls-remote", "--tags", "origin"])
    if remote_proc.returncode != 0:
        detail = remote_proc.stderr.strip() or remote_proc.stdout.strip()
        raise ReleaseError(f"查询远端 origin 标签失败，已阻断发布：{detail}")
    tags: set[str] = set()
    for line in remote_proc.stdout.splitlines():
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        ref = parts[1].strip()
        if not ref.startswith("refs/tags/"):
            continue
        name = ref[len("refs/tags/") :]
        if name.endswith("^{}"):
            name = name[:-3]
        if name:
            tags.add(name)
    return tags


def list_existing_tags(root: Path = ROOT) -> tuple[str, ...]:
    local_proc = _run_git_capture(root, ["tag", "--list"])
    if local_proc.returncode != 0:
        detail = local_proc.stderr.strip() or local_proc.stdout.strip()
        raise ReleaseError(f"查询本地 git 标签失败：{detail}")
    tags = {line.strip() for line in local_proc.stdout.splitlines() if line.strip()}
    tags.update(_list_remote_origin_tags(root))
    return tuple(sorted(tags))


def _carrier_patterns(relative_path: Path, old_version: str) -> tuple[tuple[str, str], ...]:
    esc = re.escape(old_version)
    key = relative_path.as_posix()
    table: dict[str, tuple[tuple[str, str], ...]] = {
        "pyproject.toml": ((rf'(?m)^(version\s*=\s*"){esc}(")', r"\g<1>{new}\g<2>"),),
        "src/workflow_loop/__init__.py": (
            (rf'(?m)^(__version__\s*=\s*"){esc}(")', r"\g<1>{new}\g<2>"),
        ),
        "install.sh": ((rf'(?m)^(PRODUCT_VERSION="){esc}(")', r"\g<1>{new}\g<2>"),),
        "uninstall.sh": ((rf'(?m)^(PRODUCT_VERSION="){esc}(")', r"\g<1>{new}\g<2>"),),
        "update.sh": ((rf'(?m)^(SCRIPT_VERSION="){esc}(")', r"\g<1>{new}\g<2>"),),
        "install.ps1": (
            (rf'(\$ProductVersion\s*=\s*"){esc}(")', r"\g<1>{new}\g<2>"),
            (rf"(workflow-loop==){esc}(?![0-9.])", r"\g<1>{new}"),
        ),
        "update.ps1": (
            (rf'(\$ScriptVersion\s*=\s*"){esc}(")', r"\g<1>{new}\g<2>"),
            (rf"(workflow-loop==){esc}(?![0-9.])", r"\g<1>{new}"),
        ),
        "uninstall.ps1": ((rf'(\$ProductVersion\s*=\s*"){esc}(")', r"\g<1>{new}\g<2>"),),
        "README.md": (
            (rf"(## 安装 v){esc}(?![0-9.])", r"\g<1>{new}"),
            (rf"(/releases/download/v){esc}(/)", r"\g<1>{new}\g<2>"),
            (rf"(### 第 2 步：从项目根目录执行 v){esc}(?![0-9.])", r"\g<1>{new}"),
            (rf"(下面 `v){esc}(`)", r"\g<1>{new}\g<2>"),
            (rf"(升级到 `){esc}(`)", r"\g<1>{new}\g<2>"),
            (rf"(版本（应为 ){esc}(）)", r"\g<1>{new}\g<2>"),
            (rf"(升到 `){esc}(`)", r"\g<1>{new}\g<2>"),
            (rf"(scripts/release\.py\s+){esc}(?![0-9.])", r"\g<1>{new}"),
        ),
        ".github/workflows/release.yml": (
            (rf"(workflow-loop==){esc}(?![0-9.])", r"\g<1>{new}"),
            (rf"(?<![0-9.<>=!~]){esc}(?![0-9.])", "{new}"),
        ),
    }
    return table[key]


def _replace_carrier_text(
    relative_path: Path,
    text: str,
    old_version: str,
    new_version: str,
) -> tuple[str, int]:
    total = 0
    updated = text
    for pattern, template in _carrier_patterns(relative_path, old_version):
        repl = template.format(new=new_version)
        updated, count = re.subn(pattern, repl, updated)
        total += count
    return updated, total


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


def update_release_identity(root: Path, old_version: str, new_version: str) -> tuple[str, ...]:
    updated_files: dict[Path, bytes] = {}
    updated_rel_paths: list[str] = []
    for relative_path in CURRENT_VERSION_FILES:
        path = root / relative_path
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        replaced, count = _replace_carrier_text(relative_path, text, old_version, new_version)
        if count == 0:
            raise ReleaseError(
                f"更新当前版本失败：{relative_path} 中未找到匹配锚点的旧版本 {old_version}"
            )
        updated_files[path] = replaced.encode("utf-8")
        updated_rel_paths.append(relative_path.as_posix())
    project_state_path = root / PROJECT_STATE_PATH
    rendered_state = _render_updated_project_state(project_state_path, new_version)
    if rendered_state is not None:
        updated_files[project_state_path] = rendered_state
        updated_rel_paths.append(PROJECT_STATE_PATH.as_posix())
    for path, content in updated_files.items():
        path.write_bytes(content)
    return tuple(updated_rel_paths)


def run_command(step: str, command: Sequence[str], root: Path) -> None:
    arguments = list(command)
    print(f"\n[{step}]\n$ {shlex.join(arguments)}", flush=True)
    proc = subprocess.run(arguments, cwd=root, check=False)
    if proc.returncode != 0:
        raise ReleaseError(f"{step}失败，退出码 {proc.returncode}")


def _build_release_steps(
    version: str,
    tag: str,
    staged_paths: Sequence[str],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    unique_paths = tuple(dict.fromkeys([*staged_paths, "uv.lock"]))
    return (
        ("更新依赖锁定", ("uv", "lock")),
        ("暂存版本更新文件", ("git", "add", "--", *unique_paths)),
        ("创建发布提交", ("git", "commit", "-m", f"release: prepare workflow-loop {version}")),
        ("推送远程默认分支", ("git", "push", "origin", "main")),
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
    ensure_clean_main_repo(target_root)
    current = (
        previous_version if previous_version is not None else read_current_version(target_root)
    )
    tags = existing_tags if existing_tags is not None else list_existing_tags(target_root)
    try:
        tag = validate_release_version(target_version, current, tags)
    except Exception as exc:
        raise ReleaseError(str(exc)) from exc
    staged_paths: tuple[str, ...] = ()
    if previous_version is None:
        staged_paths = update_release_identity(target_root, current, target_version)
    steps = _build_release_steps(target_version, tag, staged_paths)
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
    _configure_utf8_stdio()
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
