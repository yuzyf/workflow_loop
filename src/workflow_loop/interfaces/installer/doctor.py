"""Read-only environment doctor, project gate/test configurators, and maintain dispatcher."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import cast

from workflow_loop import __version__
from workflow_loop.adapters.hosts.registry import list_host_adapters
from workflow_loop.adapters.os_runtime import LocalOsRuntime, get_os_adapter
from workflow_loop.adapters.process_ctl import validate_safe_argv
from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import QualityGateSpec
from workflow_loop.core.ports import OsRuntimePort
from workflow_loop.core.project_rules import is_python_project, parse_quality_gates
from workflow_loop.core.prompting import load_host_template, load_manifest, load_standard_doc
from workflow_loop.domains.spec_checker.link_checker import (
    apply_spec_anchor_repairs,
    plan_spec_anchor_repairs,
)
from workflow_loop.domains.test_runner.planner import write_back_test_entry
from workflow_loop.engine.session import inspect_status
from workflow_loop.interfaces.installer.install import apply_install, plan_install
from workflow_loop.interfaces.installer.uninstall import (
    preview_uninstall_global,
    preview_uninstall_project,
    uninstall_global,
    uninstall_project,
)
from workflow_loop.interfaces.installer.upgrade import (
    apply_migrate_spec,
    apply_upgrade,
    check_upgrade,
    plan_migrate_spec,
)

MIN_PYTHON = (3, 11)
_BASE_TOOL_NAMES: tuple[str, ...] = ("uv", "git", "npx")
_STACK_TOOL_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("CMakeLists.txt", ("cmake", "ctest")),
    ("Cargo.toml", ("cargo",)),
    ("go.mod", ("go",)),
    ("package.json", ("node", "npm")),
)


@dataclass(frozen=True, slots=True)
class QualityGateUpdate:
    """Structured update options for `workflow maintain set-quality-gates`."""

    gates_json: str | None = None
    gate_name: str | None = None
    argv: tuple[str, ...] = ()
    clear: bool = False
    replace_all: bool = False
    remove_name: str | None = None


def _resolve_doctor_tools(root: Path) -> tuple[str, ...]:
    names = list(_BASE_TOOL_NAMES)
    if is_python_project(root):
        names.append("pytest")
    for marker, tools in _STACK_TOOL_MARKERS:
        if (root / marker).is_file():
            names.extend(tools)
    return tuple(dict.fromkeys(names))


def run_environment_doctor(
    project_root: Path,
    os_rt: OsRuntimePort,
    hosts: tuple[str, ...] | None = None,
) -> dict[str, object]:
    """Inspect Python runtime, stack-aware toolchain binaries, test_entry, status, and hosts."""
    root = project_root.resolve()
    py_ver = sys.version_info[:3]
    py_ok = py_ver >= MIN_PYTHON
    tools = {name: bool(os_rt.which(name)) for name in _resolve_doctor_tools(root)}
    test_entry_info = _inspect_test_entry(root, os_rt)
    adapters = list_host_adapters(hosts)
    probes = [asdict(adapter.probe(root, os_rt)) for adapter in adapters]
    drawio_mcp = [asdict(adapter.probe_drawio_mcp(root, os_rt)) for adapter in adapters]
    return {
        "version": __version__,
        "python_version": ".".join(str(x) for x in py_ver),
        "python_ok": py_ok,
        "platform": os_rt.platform_key(),
        "tools": tools,
        "test_entry": test_entry_info,
        "status": inspect_status(root).to_dict(),
        "hosts": probes,
        "drawio_mcp": drawio_mcp,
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
    safe_argv = validate_safe_argv(argv)
    write_back_test_entry(proj_path, target_plat, safe_argv)
    return {
        "updated": True,
        "platform": target_plat,
        "argv": list(safe_argv),
        "message": f"已将 {target_plat} 全量测试入口更新为 {list(safe_argv)}。",
    }


def _validate_gate_update(update: QualityGateUpdate) -> str:
    has_single_opts = bool(update.argv or update.gate_name is not None or update.replace_all)
    modes = [
        name
        for name, active in (
            ("clear", update.clear),
            ("gates_json", update.gates_json is not None),
            ("remove", update.remove_name is not None),
            ("single", has_single_opts),
        )
        if active
    ]
    if not modes:
        return "query"
    if len(modes) > 1:
        raise WorkflowError(
            "QUALITY_GATES_INVALID",
            "互斥的质量门禁更新选项不能同时使用（--clear / --gates-json / --remove / -- <命令>）",
            "请每次仅选择一种更新方式",
        )
    mode = modes[0]
    if mode == "single" and not update.argv:
        raise WorkflowError(
            "QUALITY_GATES_INVALID",
            "传入 --name 或 --replace 时必须通过 `-- <命令与参数>` 提供门禁命令",
            "示例：workflow maintain set-quality-gates --name cpp_lint --replace -- clang-tidy ...",
        )
    if mode == "remove" and not (update.remove_name or "").strip():
        raise WorkflowError("QUALITY_GATES_INVALID", "--remove 必须提供非空门禁名称")
    if mode == "single" and update.gate_name is not None and not update.gate_name.strip():
        raise WorkflowError("QUALITY_GATES_INVALID", "--name 不能为空白字符串")
    return mode


def _derive_gate_name(explicit_name: str | None, executable: str) -> str:
    if explicit_name is not None:
        return explicit_name.strip()
    derived = Path(executable.strip().replace("\\", "/")).stem.strip()
    if not derived or derived in {".", ".."} or derived.endswith(":"):
        raise WorkflowError(
            "QUALITY_GATES_INVALID",
            "无法从命令推导非空门禁名称，请通过 --name 显式指定",
            "示例：workflow maintain set-quality-gates --name my_gate -- <命令与参数>",
        )
    return derived


def _parse_gates_json_payload(gates_json: str) -> tuple[QualityGateSpec, ...]:
    try:
        parsed = json.loads(gates_json)
    except json.JSONDecodeError as exc:
        raise WorkflowError(
            "QUALITY_GATES_INVALID",
            f"quality_gates JSON 解析失败：{exc}",
            '请提供 JSON 数组，例如 [] 或 [{"name": "build", "argv": ["cmake", "--build"]}]',
        ) from exc
    if not isinstance(parsed, list):
        raise WorkflowError("QUALITY_GATES_INVALID", "quality_gates 必须是 JSON 数组")
    gates = parse_quality_gates(parsed)
    return tuple(QualityGateSpec(gate.name, validate_safe_argv(gate.argv)) for gate in gates)


def _compute_updated_gates(
    existing: tuple[QualityGateSpec, ...],
    update: QualityGateUpdate,
    mode: str,
) -> tuple[QualityGateSpec, ...]:
    if mode == "clear":
        return ()
    if mode == "gates_json":
        return _parse_gates_json_payload(update.gates_json or "")
    if mode == "remove":
        target = (update.remove_name or "").strip()
        return tuple(gate for gate in existing if gate.name != target)
    if any(not tok.strip() for tok in update.argv):
        raise WorkflowError("QUALITY_GATES_INVALID", "门禁命令参数数组不能包含空字符串")
    safe = validate_safe_argv(update.argv)
    name = _derive_gate_name(update.gate_name, safe[0])
    entry = QualityGateSpec(name=name, argv=safe)
    if update.replace_all:
        return (entry,)
    replaced = [entry if gate.name == name else gate for gate in existing]
    if not any(gate.name == name for gate in existing):
        replaced.append(entry)
    return tuple(replaced)


def configure_quality_gates(
    project_root: Path,
    update: QualityGateUpdate,
) -> dict[str, object]:
    """Inspect or persist project-scoped `.workflow_loop/project.json` quality_gates."""
    root = project_root.resolve()
    proj_path = root / ".workflow_loop/project.json"
    if not proj_path.is_file():
        raise WorkflowError("PROJECT_NOT_INSTALLED", "项目尚未安装 v2.0，无法配置质量门禁")
    mode = _validate_gate_update(update)
    data = read_json_object(proj_path)
    if mode == "query":
        existing = parse_quality_gates(data.get("quality_gates"))
        return {
            "configured": isinstance(data.get("quality_gates"), list),
            "quality_gates": [gate.to_dict() for gate in existing],
            "next_cli": (
                "workflow maintain set-quality-gates --name <名称> --json -- <命令与参数>"
            ),
        }
    existing = (
        () if mode in {"clear", "gates_json"} else parse_quality_gates(data.get("quality_gates"))
    )
    updated_gates = _compute_updated_gates(existing, update, mode)
    validated = parse_quality_gates([gate.to_dict() for gate in updated_gates])
    serialized = [gate.to_dict() for gate in validated]
    data["quality_gates"] = serialized
    atomic_write_json(proj_path, data)
    return {
        "updated": True,
        "quality_gates": serialized,
        "message": f"已更新项目质量门禁配置，当前共 {len(serialized)} 项。",
    }


def show_builtin_standard(doc_key: str = "") -> dict[str, object]:
    """List or read built-in standard documents and host templates strictly read-only."""
    manifest = load_manifest()
    std_keys = sorted(manifest.standard_files)
    host_keys = sorted(manifest.host_files)
    all_keys = [*std_keys, *host_keys]
    key = doc_key.strip()
    if not key:
        return {
            "standards": std_keys,
            "host_templates": host_keys,
            "available_keys": all_keys,
            "next_cli": "workflow maintain show-standard --name code_general --json",
        }
    if key in manifest.standard_files:
        return {
            "kind": "standard",
            "key": key,
            "path": manifest.standard_files[key],
            "content": load_standard_doc(key),
        }
    if key in manifest.host_files:
        return {
            "kind": "host_template",
            "key": key,
            "path": manifest.host_files[key],
            "content": load_host_template(key),
        }
    raise WorkflowError(
        "STANDARD_NOT_FOUND",
        f"未找到内置规范或模板：{key}",
        f"可用键名：{', '.join(all_keys)}",
    )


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


def dispatch_maintain_action(
    root: Path,
    action: str,
    hosts: tuple[str, ...] | None,
    args: argparse.Namespace,
    command_argv: tuple[str, ...],
) -> dict[str, object]:
    """Dispatch all `workflow maintain` sub-actions cleanly outside cli/main.py."""
    os_rt = LocalOsRuntime()
    if action == "show-standard":
        return show_builtin_standard("" if args.name is None else str(args.name))
    if action == "set-quality-gates":
        update = QualityGateUpdate(
            gates_json=None if args.gates_json is None else str(args.gates_json),
            gate_name=None if args.name is None else str(args.name),
            argv=command_argv,
            clear=bool(args.clear),
            replace_all=bool(args.replace),
            remove_name=None if args.remove is None else str(args.remove),
        )
        return configure_quality_gates(root, update)
    if action == "set-test-entry":
        return configure_test_entry(root, os_rt, str(args.platform), command_argv)
    return _dispatch_lifecycle_maintain(root, os_rt, action, hosts, args)


def _dispatch_lifecycle_maintain(
    root: Path,
    os_rt: OsRuntimePort,
    action: str,
    hosts: tuple[str, ...] | None,
    args: argparse.Namespace,
) -> dict[str, object]:
    if action == "doctor":
        return run_environment_doctor(root, os_rt, hosts)
    if action == "install":
        apply_mcp = bool(args.apply_mcp)
        plan = plan_install(root, os_rt, host_ids=hosts, apply_mcp_patches=apply_mcp)
        if bool(args.confirm):
            return {
                "installed": True,
                "self_check": apply_install(root, plan, apply_mcp_patches=apply_mcp).to_dict(),
            }
        return plan.to_dict()
    if action == "update":
        if bool(args.check) or not bool(args.confirm):
            return check_upgrade(root).to_dict()
        return apply_upgrade(root, os_rt, host_ids=hosts).to_dict()
    if action == "migrate-spec":
        return (apply_migrate_spec(root) if bool(args.apply) else plan_migrate_spec(root)).to_dict()
    if action == "repair-links":
        h = str(args.apply_hash)
        return apply_spec_anchor_repairs(root, h) if h else plan_spec_anchor_repairs(root)
    return dispatch_uninstall_action(
        root, os_rt, global_scope=bool(args.global_scope), confirmed=bool(args.confirm)
    )
