"""Shared PTY, isolated stub PATH, fixture, and workflow extraction helpers for v2.0 fix tests."""

from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import shutil
import subprocess
import sys
import termios
import textwrap
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RELEASE_CARRIER_FILES: tuple[str, ...] = (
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
)

_STUB_UV_BODY = """
import json, os, shutil, stat, sys
from pathlib import Path
with Path(os.environ["STUB_LOG_FILE"]).open("a", encoding="utf-8") as fp:
    fp.write(json.dumps({"tool": "uv", "argv": sys.argv[1:]}, ensure_ascii=False) + "\\n")
wf_target = Path(os.environ["UV_TOOL_BIN_DIR"]) / "workflow"
if sys.argv[1:3] == ["tool", "install"]:
    wf_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(os.environ["STUB_WORKFLOW_TEMPLATE"], wf_target)
    wf_target.chmod(wf_target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
elif sys.argv[1:3] == ["tool", "uninstall"] and wf_target.exists():
    wf_target.unlink()
"""

_STUB_WORKFLOW_BODY = """
import json, os, shutil, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["STUB_LOG_FILE"]).open("a", encoding="utf-8") as fp:
    fp.write(json.dumps({"tool": "workflow", "argv": args}, ensure_ascii=False) + "\\n")
if args[:2] == ["maintain", "--help"]:
    print("usage: workflow maintain")
    raise SystemExit(0)
root = Path(args[args.index("--project-root") + 1]) if "--project-root" in args else Path.cwd()
if "maintain" not in args:
    raise SystemExit(0)
m_idx = args.index("maintain")
action = args[m_idx + 1] if m_idx + 1 < len(args) else ""
confirm = "--confirm" in args
wf_dir, proj_path = root / ".workflow_loop", root / ".workflow_loop/project.json"
if action == "install":
    if confirm:
        wf_dir.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": 2, "installed_version": "2.0.0"}
        proj_path.write_text(json.dumps(payload) + "\\n", encoding="utf-8")
        (root / "AGENTS.md").write_text("# Workflow Loop v2.0\\n", encoding="utf-8")
    print(json.dumps({"installed": confirm, "installed_version": "2.0.0"}))
elif action == "update":
    if "--check" in args:
        print(json.dumps({"allowed": True, "mode": "v2_stub"}))
    else:
        if confirm:
            wf_dir.mkdir(parents=True, exist_ok=True)
            data = json.loads(proj_path.read_text(encoding="utf-8")) if proj_path.is_file() else {}
            data.update({"schema_version": 2, "installed_version": "2.0.0"})
            proj_path.write_text(json.dumps(data, indent=2) + "\\n", encoding="utf-8")
        print(json.dumps({"updated": confirm, "installed_version": "2.0.0"}))
elif action == "uninstall" and confirm:
    shutil.rmtree(wf_dir, ignore_errors=True)
    if (root / "AGENTS.md").is_file():
        (root / "AGENTS.md").unlink()
    print(json.dumps({"uninstalled": True}))
"""


@dataclass(frozen=True, slots=True)
class IsolatedToolEnv:
    """Isolated PATH/HOME/UV_TOOL_BIN_DIR environment with stubbed uv and workflow CLIs."""

    uv_tool_bin_dir: Path
    log_file: Path
    env: dict[str, str]

    def read_calls(self) -> list[dict[str, object]]:
        if not self.log_file.is_file():
            return []
        lines = [ln for ln in self.log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return [json.loads(line) for line in lines]

    def workflow_bin(self) -> Path:
        return self.uv_tool_bin_dir / "workflow"


@dataclass(frozen=True, slots=True)
class PtyRunResult:
    """Captured result from executing a shell script under a real controlling PTY."""

    exit_code: int
    output: str
    blocked_on_prompt: bool


def snapshot_tree(root: Path) -> dict[str, bytes]:
    """Capture exact relative file paths and raw bytes under root."""
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def seed_v041_project(
    root: Path,
    *,
    workflow_id: str,
    run_status: str,
    current_stage: str,
) -> None:
    """Populate a legacy v0.4.1 project with code, spec docs, journal, and state."""
    wf_dir = root / ".workflow_loop"
    wf_dir.mkdir(parents=True, exist_ok=True)
    project_payload = {
        "installer_version": "0.4.1",
        "project_design_initialized": True,
        "test_entry": {"darwin": ["scripts/test_all.sh"]},
    }
    state_payload = {
        "workflow_id": workflow_id,
        "run_status": run_status,
        "current_stage": current_stage,
    }
    (wf_dir / "project.json").write_text(
        json.dumps(project_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (wf_dir / "state.json").write_text(
        json.dumps(state_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (wf_dir / "journal.jsonl").write_text(
        json.dumps({"event": "v041_record", "workflow_id": workflow_id}) + "\n",
        encoding="utf-8",
    )
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src/app.py").write_text('APP_SENTINEL = "keep-v041-code"\n', encoding="utf-8")
    (root / "spec").mkdir(parents=True, exist_ok=True)
    (root / "spec/代码架构设计.md").write_text("# 旧版架构\n\n保持原样。\n", encoding="utf-8")
    (root / "spec/产品总说明.md").write_text("# 产品总说明\n\n保持原样。\n", encoding="utf-8")


def copy_release_carriers(dest: Path, *, init_git: bool = True) -> None:
    """Copy all repository version carrier files into an isolated directory."""
    for rel_path in RELEASE_CARRIER_FILES:
        dst_file = dest / rel_path
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / rel_path, dst_file)
    if init_git:
        init_clean_git_repo(dest)


def init_clean_git_repo(repo_dir: Path, *, branch: str = "main") -> None:
    """Initialize a clean git repository on the given branch with one baseline commit."""
    for argv in (
        ["git", "init", "-b", branch],
        ["git", "config", "user.name", "Test Bot"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "add", "."],
        ["git", "commit", "-m", "chore: baseline"],
    ):
        proc = subprocess.run(argv, cwd=repo_dir, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"{argv} failed: {proc.stderr}"


def _write_executable(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def create_isolated_tool_env(
    base: Path,
    *,
    install_stub_workflow: bool = False,
) -> IsolatedToolEnv:
    """Build an isolated PATH containing only bash, rm, python3, and stub uv."""
    bin_dir, uv_tool_bin_dir, home_dir = base / "bin", base / "uv_tool_bin", base / "home"
    log_file, wf_template = base / "stub_calls.jsonl", base / "stub_workflow_template.py"
    for directory in (bin_dir, uv_tool_bin_dir, home_dir):
        directory.mkdir(parents=True, exist_ok=True)

    bash_bin = shutil.which("bash") or "/bin/bash"
    rm_bin = shutil.which("rm") or "/bin/rm"
    _write_executable(bin_dir / "bash", f'#!/bin/sh\nexec "{bash_bin}" "$@"\n')
    _write_executable(bin_dir / "rm", f'#!/bin/sh\nexec "{rm_bin}" "$@"\n')
    _write_executable(bin_dir / "python3", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    _write_executable(wf_template, f"#!{sys.executable}\n{_STUB_WORKFLOW_BODY.lstrip()}")
    _write_executable(bin_dir / "uv", f"#!{sys.executable}\n{_STUB_UV_BODY.lstrip()}")

    if install_stub_workflow:
        wf_bin = uv_tool_bin_dir / "workflow"
        shutil.copyfile(wf_template, wf_bin)
        wf_bin.chmod(0o755)

    env = {
        "PATH": str(bin_dir),
        "HOME": str(home_dir),
        "UV_TOOL_BIN_DIR": str(uv_tool_bin_dir),
        "STUB_LOG_FILE": str(log_file),
        "STUB_WORKFLOW_TEMPLATE": str(wf_template),
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
    }
    return IsolatedToolEnv(uv_tool_bin_dir=uv_tool_bin_dir, log_file=log_file, env=env)


def run_bash_script(
    script_name: str,
    script_args: Sequence[str],
    *,
    env: Mapping[str, str],
    timeout_s: float = 15.0,
) -> subprocess.CompletedProcess[str]:
    """Execute one repository shell script directly with bash under the given environment."""
    return subprocess.run(
        ["bash", str(REPO_ROOT / script_name), *script_args],
        env=dict(env),
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )


def _setup_controlling_tty() -> None:
    os.setsid()
    fcntl.ioctl(1, termios.TIOCSCTTY, 0)


def _read_pty_chunk(master_fd: int) -> bytes | None:
    try:
        chunk = os.read(master_fd, 4096)
    except OSError:
        return None
    return chunk if chunk else None


def _drive_pty_session(
    proc: subprocess.Popen[bytes],
    master_fd: int,
    *,
    reply: str,
    prompt_marker: str,
    timeout_s: float,
) -> tuple[str, bool]:
    marker_bytes, reply_bytes = prompt_marker.encode("utf-8"), f"{reply}\n".encode()
    observed, sent, blocked = bytearray(), False, False
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        ready, _, _ = select.select([master_fd], [], [], 0.1)
        if not ready:
            if proc.poll() is not None:
                break
            continue
        chunk = _read_pty_chunk(master_fd)
        if chunk is None:
            break
        observed.extend(chunk)
        if not sent and marker_bytes in observed:
            time.sleep(0.15)
            blocked = proc.poll() is None
            os.write(master_fd, reply_bytes)
            sent = True
    return observed.decode("utf-8", errors="replace"), blocked


def run_script_via_pty(
    script_path: Path,
    script_args: Sequence[str],
    *,
    env: Mapping[str, str],
    reply: str,
    pipe_stdin: bool = True,
    prompt_marker: str = "输入 yes 继续",
    timeout_s: float = 15.0,
) -> PtyRunResult:
    """Execute a shell script with a real controlling PTY via /dev/tty."""
    master_fd, slave_fd = pty.openpty()
    cmd = (
        ["bash", "-s", "--", *script_args]
        if pipe_stdin
        else ["bash", str(script_path), *script_args]
    )
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if pipe_stdin else slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        env=dict(env),
        preexec_fn=_setup_controlling_tty,
    )
    os.close(slave_fd)
    try:
        if pipe_stdin:
            assert proc.stdin is not None
            proc.stdin.write(script_path.read_bytes())
            proc.stdin.close()
        output, blocked = _drive_pty_session(
            proc,
            master_fd,
            reply=reply,
            prompt_marker=prompt_marker,
            timeout_s=timeout_s,
        )
        return PtyRunResult(
            exit_code=proc.wait(timeout=5.0),
            output=output,
            blocked_on_prompt=blocked,
        )
    finally:
        os.close(master_fd)
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2.0)


def run_script_without_tty_pipe(
    script_path: Path,
    script_args: Sequence[str],
    *,
    env: Mapping[str, str],
    timeout_s: float = 10.0,
) -> subprocess.CompletedProcess[str]:
    """Execute a piped shell script in a detached session with no controlling /dev/tty."""
    return subprocess.run(
        ["bash", "-s", "--", *script_args],
        input=script_path.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        env=dict(env),
        start_new_session=True,
        timeout=timeout_s,
        check=False,
    )


def _find_step_run_header(lines: list[str], step_name: str) -> tuple[int, int]:
    target = f"- name: {step_name}"
    for idx, line in enumerate(lines):
        if line.strip() != target:
            continue
        step_indent = len(line) - len(line.lstrip(" "))
        for run_idx in range(idx + 1, len(lines)):
            cur = lines[run_idx]
            if not cur.strip():
                continue
            cur_indent = len(cur) - len(cur.lstrip(" "))
            if cur_indent <= step_indent:
                break
            if cur.strip() == "run: |":
                return run_idx, cur_indent
    raise AssertionError(f"未在 workflow 中找到步骤 run 块：{step_name}")


def extract_workflow_step_run(yaml_text: str, step_name: str) -> str:
    """Extract the dedented `run: |` block for a named GitHub Actions step."""
    lines = yaml_text.splitlines()
    run_idx, run_indent = _find_step_run_header(lines, step_name)
    body: list[str] = []
    for line in lines[run_idx + 1 :]:
        if line.strip() and (len(line) - len(line.lstrip(" "))) <= run_indent:
            break
        body.append(line)
    return textwrap.dedent("\n".join(body)).strip() + "\n"


def extract_quoted_tokens(source: str, pattern: str) -> set[str]:
    """Match pattern containing one capture group and return all double-quoted literals inside."""
    match = re.search(pattern, source, flags=re.DOTALL)
    assert match is not None, f"未匹配到模式：{pattern}"
    return set(re.findall(r'"([^"]*)"', match.group(1)))
