"""Read-only environment doctor and cross-platform project test_entry configurator."""

from __future__ import annotations

import sys
from dataclasses import asdict
from pathlib import Path
from typing import cast

from workflow_loop import __version__
from workflow_loop.adapters.hosts.registry import list_host_adapters
from workflow_loop.adapters.os_runtime import get_os_adapter
from workflow_loop.core.atomic_io import read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.ports import OsRuntimePort
from workflow_loop.domains.test_runner.planner import write_back_test_entry
from workflow_loop.engine.session import inspect_status
from workflow_loop.interfaces.installer.uninstall import (
    preview_uninstall_global,
    preview_uninstall_project,
    uninstall_global,
    uninstall_project,
)

MIN_PYTHON = (3, 11)
_TOOL_NAMES = ("uv", "git", "npx", "pytest")


def run_environment_doctor(
    project_root: Path,
    os_rt: OsRuntimePort,
    hosts: tuple[str, ...] | None = None,
) -> dict[str, object]:
    """Inspect Python runtime, toolchain binaries, test_entry health, status, and 5 hosts."""
    root = project_root.resolve()
    py_ver = sys.version_info[:3]
    py_ok = py_ver >= MIN_PYTHON
    tools = {name: bool(os_rt.which(name)) for name in _TOOL_NAMES}
    test_entry_info = _inspect_test_entry(root, os_rt)
    probes = [asdict(adapter.probe(root, os_rt)) for adapter in list_host_adapters(hosts)]
    return {
        "version": __version__,
        "python_version": ".".join(str(x) for x in py_ver),
        "python_ok": py_ok,
        "platform": os_rt.platform_key(),
        "tools": tools,
        "test_entry": test_entry_info,
        "status": inspect_status(root).to_dict(),
        "hosts": probes,
    }


def _inspect_test_entry(root: Path, os_rt: OsRuntimePort) -> dict[str, object]:
    proj_path = root / ".workflow_loop/project.json"
    if not proj_path.is_file():
        return {
            "configured": False,
            "platform": os_rt.platform_key(),
            "argv": [],
            "script_ok": False,
        }
    raw = read_json_object(proj_path).get("test_entry")
    if not isinstance(raw, dict):
        return {
            "configured": False,
            "platform": os_rt.platform_key(),
            "argv": [],
            "script_ok": False,
        }
    entry_map = cast(dict[str, object], raw)
    plat = os_rt.platform_key()
    selected = entry_map.get(plat) or entry_map.get("default")
    if not isinstance(selected, list) or not selected:
        return {"configured": False, "platform": plat, "argv": [], "script_ok": False}
    argv = [str(x) for x in selected]
    first = argv[0]
    script_ok = bool(os_rt.which(first)) or (root / first).is_file() or Path(first).is_file()
    return {"configured": True, "platform": plat, "argv": argv, "script_ok": script_ok}


def configure_test_entry(
    project_root: Path,
    os_rt: OsRuntimePort,
    platform_key: str,
    argv: tuple[str, ...],
) -> dict[str, object]:
    """Inspect or explicitly update `.workflow_loop/project.json` full test entry."""
    root = project_root.resolve()
    proj_path = root / ".workflow_loop/project.json"
    if not proj_path.is_file():
        raise WorkflowError("PROJECT_NOT_INSTALLED", "项目尚未安装 v2.0，无法配置全量测试入口")
    target_plat = platform_key.strip() or os_rt.platform_key()
    if not argv:
        return {
            "platform": target_plat,
            "current": _inspect_test_entry(root, os_rt),
            "next_cli": (
                f"workflow maintain set-test-entry --platform {target_plat} --json -- <命令与参数>"
            ),
        }
    if any(not tok.strip() for tok in argv):
        raise WorkflowError("TEST_ENTRY_INVALID", "测试入口参数数组不能包含空字符串")
    write_back_test_entry(proj_path, target_plat, argv)
    return {
        "updated": True,
        "platform": target_plat,
        "argv": list(argv),
        "message": f"已将 {target_plat} 全量测试入口更新为 {list(argv)}。",
    }


def dispatch_uninstall_action(
    root: Path,
    os_rt: OsRuntimePort,
    *,
    global_scope: bool,
    confirmed: bool,
) -> dict[str, object]:
    """Dispatch project or global uninstall preview/execution via OS strategy dispatcher."""
    if global_scope:
        adapter = get_os_adapter(
            os_rt.platform_key(),
            home_dir=os_rt.home_dir(),
            env_map=os_rt.env(),
        )
        paths = adapter.global_tool_paths()
        if confirmed:
            return uninstall_global(paths.bin_path, paths.tool_dir).to_dict()
        return preview_uninstall_global(paths.bin_path, paths.tool_dir)
    return uninstall_project(root).to_dict() if confirmed else preview_uninstall_project(root)
