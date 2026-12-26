"""OS strategy dispatcher isolating macOS (darwin), Linux, and native Windows differences."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from workflow_loop.core.errors import WorkflowError

_POSIX_TERM_GRACE_S = 0.5


@dataclass(frozen=True, slots=True)
class GlobalToolPaths:
    """Platform-specific global CLI binary and uv tool installation directory."""

    bin_path: Path
    tool_dir: Path


@dataclass(frozen=True, slots=True)
class SpawnPolicy:
    """Platform-specific subprocess isolation parameters."""

    start_new_session: bool
    creationflags: int
    encoding: str = "utf-8"
    errors: str = "replace"


class OsAdapter(Protocol):
    """Unified L2 operating-system adapter protocol dispatched per OS family."""

    def platform_key(self) -> str:
        """Return normalized platform identifier (`darwin`, `linux`, or `windows`)."""
        ...

    def home_dir(self) -> Path:
        """Return resolved current user home directory."""
        ...

    def which(self, executable: str) -> str | None:
        """Resolve executable from PATH without spawning a shell."""
        ...

    def env(self) -> Mapping[str, str]:
        """Return a shallow read-only copy of environment variables."""
        ...

    def resolve_executable(self, command: str, cwd: Path) -> str:
        """Resolve argv[0] safely for the current OS (handling scripts and Windows suffixes)."""
        ...

    def spawn_policy(self) -> SpawnPolicy:
        """Return OS-appropriate process-group isolation flags and encoding policy."""
        ...

    def terminate_process_tree(self, pid: int) -> None:
        """Terminate a process and all its descendants cleanly on the current OS."""
        ...

    def global_tool_paths(self) -> GlobalToolPaths:
        """Return OS-native global `workflow` binary and `uv tool` directory paths."""
        ...


def detect_platform_key() -> str:
    """Return normalized platform identifier: darwin, linux, or windows."""
    raw = sys.platform.lower()
    if raw.startswith("darwin"):
        return "darwin"
    if raw.startswith("win"):
        return "windows"
    return "linux"


class _BaseOsAdapter:
    """Shared base implementation for concrete per-OS runtime adapters."""

    def __init__(
        self,
        *,
        home_dir: Path | None = None,
        env_map: Mapping[str, str] | None = None,
    ) -> None:
        self._home = home_dir
        self._env = dict(env_map) if env_map is not None else None

    def home_dir(self) -> Path:
        """Return resolved user home directory."""
        return (self._home or Path.home()).resolve()

    def which(self, executable: str) -> str | None:
        """Resolve executable from PATH without shell invocation."""
        path_val = self._env.get("PATH") if self._env is not None else None
        return shutil.which(executable, path=path_val)

    def env(self) -> Mapping[str, str]:
        """Return a shallow read-only environment copy."""
        return dict(self._env) if self._env is not None else dict(os.environ)

    def resolve_executable(self, command: str, cwd: Path) -> str:
        """Resolve local relative executable or PATH binary."""
        candidate = cwd / command
        if ("/" in command or "\\" in command) and candidate.is_file():
            return str(candidate)
        return self.which(command) or command


class _PosixOsAdapter(_BaseOsAdapter):
    """POSIX process-group isolation and SIGTERM-then-SIGKILL cleanup."""

    def spawn_policy(self) -> SpawnPolicy:
        """Isolate subprocess in a new POSIX session."""
        return SpawnPolicy(start_new_session=True, creationflags=0)

    def terminate_process_tree(self, pid: int) -> None:
        """Gracefully send SIGTERM to POSIX process group, then SIGKILL after grace window."""
        if pid <= 0:
            return
        if not _signal_posix_group(pid, signal.SIGTERM):
            return
        deadline = time.monotonic() + _POSIX_TERM_GRACE_S
        while time.monotonic() < deadline:
            if not _signal_posix_group(pid, 0):
                return
            time.sleep(0.05)
        _signal_posix_group(pid, signal.SIGKILL)


def _signal_posix_group(pid: int, sig: int) -> bool:
    try:
        os.killpg(pid, sig)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        try:
            os.kill(pid, sig)
            return True
        except OSError:
            return False


class DarwinOsAdapter(_PosixOsAdapter):
    """macOS (darwin) OS runtime adapter."""

    def platform_key(self) -> str:
        """Return `darwin`."""
        return "darwin"

    def global_tool_paths(self) -> GlobalToolPaths:
        """Return macOS `~/.local/bin/workflow` and `~/.local/share/uv/tools/workflow-loop`."""
        home = self.home_dir()
        return GlobalToolPaths(
            bin_path=home / ".local/bin/workflow",
            tool_dir=home / ".local/share/uv/tools/workflow-loop",
        )


class LinuxOsAdapter(_PosixOsAdapter):
    """Linux OS runtime adapter honoring XDG_DATA_HOME."""

    def platform_key(self) -> str:
        """Return `linux`."""
        return "linux"

    def global_tool_paths(self) -> GlobalToolPaths:
        """Return Linux bin and XDG_DATA_HOME uv tool directory."""
        home = self.home_dir()
        xdg_data = self.env().get("XDG_DATA_HOME", "").strip()
        data_root = Path(xdg_data) if xdg_data else home / ".local/share"
        return GlobalToolPaths(
            bin_path=home / ".local/bin/workflow",
            tool_dir=data_root / "uv/tools/workflow-loop",
        )


class WindowsOsAdapter(_BaseOsAdapter):
    """Native Windows OS runtime adapter using CREATE_NEW_PROCESS_GROUP and APPDATA."""

    def platform_key(self) -> str:
        """Return `windows`."""
        return "windows"

    def spawn_policy(self) -> SpawnPolicy:
        """Use CREATE_NEW_PROCESS_GROUP so taskkill /T terminates the full process tree."""
        flags = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
        return SpawnPolicy(start_new_session=False, creationflags=flags)

    def terminate_process_tree(self, pid: int) -> None:
        """Terminate full Windows process tree via `taskkill /PID /T /F`."""
        if pid <= 0:
            return
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    def global_tool_paths(self) -> GlobalToolPaths:
        """Return Windows `workflow.exe` and APPDATA uv tool directory paths."""
        home = self.home_dir()
        appdata = self.env().get("APPDATA", "").strip()
        data_root = Path(appdata) if appdata else home / "AppData/Roaming"
        return GlobalToolPaths(
            bin_path=home / ".local/bin/workflow.exe",
            tool_dir=data_root / "uv/tools/workflow-loop",
        )


_OS_DISPATCH: dict[str, Callable[..., OsAdapter]] = {
    "darwin": DarwinOsAdapter,
    "linux": LinuxOsAdapter,
    "windows": WindowsOsAdapter,
}


def get_os_adapter(
    platform_key: str | None = None,
    *,
    home_dir: Path | None = None,
    env_map: Mapping[str, str] | None = None,
) -> OsAdapter:
    """Dispatch and return the dedicated OS adapter for darwin, linux, or windows."""
    key = (platform_key or detect_platform_key()).strip().lower()
    factory = _OS_DISPATCH.get(key)
    if factory is None:
        raise WorkflowError(
            "OS_PLATFORM_UNSUPPORTED",
            f"不支持的操作系统平台：{key}",
            f"仅支持：{', '.join(sorted(_OS_DISPATCH))}",
        )
    return factory(home_dir=home_dir, env_map=env_map)


def terminate_process_tree(pid: int) -> None:
    """Terminate a process and all its child processes via the current OS adapter."""
    get_os_adapter().terminate_process_tree(pid)


class LocalOsRuntime:
    """Concrete local OS runtime delegating to the OS strategy dispatcher."""

    def __init__(self, platform_key: str | None = None) -> None:
        self._adapter = get_os_adapter(platform_key)

    def platform_key(self) -> str:
        """Return normalized platform identifier."""
        return self._adapter.platform_key()

    def home_dir(self) -> Path:
        """Return resolved current user home directory."""
        return self._adapter.home_dir()

    def which(self, executable: str) -> str | None:
        """Resolve an executable from PATH without spawning a shell."""
        return self._adapter.which(executable)

    def env(self) -> Mapping[str, str]:
        """Return a shallow read-only copy of current environment variables."""
        return self._adapter.env()
