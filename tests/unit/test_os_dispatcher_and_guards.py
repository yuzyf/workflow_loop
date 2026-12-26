"""Cross-platform OS strategy dispatcher and low-level hardening tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from workflow_loop.adapters.os_runtime import (
    DarwinOsAdapter,
    LinuxOsAdapter,
    WindowsOsAdapter,
    get_os_adapter,
    terminate_process_tree,
)
from workflow_loop.adapters.process_ctl import SubprocessRunner
from workflow_loop.adapters.vcs import scan_workspace_files
from workflow_loop.core.atomic_io import file_lock
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.path_guard import normalize_rel_path


def test_os_dispatcher_routes_darwin_linux_windows_policies(tmp_path: Path) -> None:
    darwin = get_os_adapter("darwin", home_dir=tmp_path)
    assert isinstance(darwin, DarwinOsAdapter)
    assert darwin.platform_key() == "darwin"
    assert darwin.spawn_policy().start_new_session is True
    assert darwin.global_tool_paths().bin_path == (tmp_path / ".local/bin/workflow").resolve()
    assert (
        darwin.global_tool_paths().tool_dir
        == (tmp_path / ".local/share/uv/tools/workflow-loop").resolve()
    )

    linux = get_os_adapter(
        "linux", home_dir=tmp_path, env_map={"XDG_DATA_HOME": str(tmp_path / "xdg_data")}
    )
    assert isinstance(linux, LinuxOsAdapter)
    assert linux.platform_key() == "linux"
    assert linux.global_tool_paths().tool_dir == tmp_path / "xdg_data/uv/tools/workflow-loop"

    windows = get_os_adapter(
        "windows", home_dir=tmp_path, env_map={"APPDATA": str(tmp_path / "Roaming")}
    )
    assert isinstance(windows, WindowsOsAdapter)
    assert windows.platform_key() == "windows"
    assert windows.spawn_policy().start_new_session is False
    assert windows.spawn_policy().creationflags != 0
    assert windows.global_tool_paths().bin_path == (tmp_path / ".local/bin/workflow.exe").resolve()
    assert windows.global_tool_paths().tool_dir == tmp_path / "Roaming/uv/tools/workflow-loop"

    with pytest.raises(WorkflowError, match="不支持的操作系统平台"):
        get_os_adapter("solaris")
    terminate_process_tree(0)


def test_path_guard_stale_lock_build_dir_ignores_and_utf8_replace(tmp_path: Path) -> None:
    with pytest.raises(WorkflowError, match="空字节"):
        normalize_rel_path("src/a\x00.py")
    for bad in ("CON", "src/nul.txt", "docs/COM1.md", "LPT9"):
        with pytest.raises(WorkflowError, match="Windows 保留设备名"):
            normalize_rel_path(bad)

    # Dead-PID stale lock is automatically reclaimed without timing out
    lock_file = tmp_path / ".workflow_loop/.state.lock"
    lock_file.parent.mkdir(parents=True)
    lock_file.write_text("99999999\n", encoding="ascii")
    with file_lock(lock_file, timeout_s=0.5):
        assert lock_file.is_file()
    assert not lock_file.exists()

    # Build/cache dirs across JS/Rust/C++/Python are excluded from workspace scans
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("X = 1\n", encoding="utf-8")
    for ignored in ("dist", "build", "target", "out", ".next", "venv", "coverage"):
        d = tmp_path / ignored
        d.mkdir()
        (d / "artifact.bin").write_bytes(b"binary")
    scanned = scan_workspace_files(tmp_path)
    assert list(scanned) == ["src/app.py"]

    # Non-UTF-8 raw subprocess bytes do not crash with UnicodeDecodeError
    res = SubprocessRunner().run(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok-\\xff\\xfe-end')"],
        tmp_path,
        timeout_s=10.0,
    )
    assert res.exit_code == 0 and "ok-" in res.stdout and "-end" in res.stdout
