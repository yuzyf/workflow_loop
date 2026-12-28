"""Unified HostAdapter protocol and immutable managed-file / MCP plan models."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from workflow_loop.core.ports import OsRuntimePort


@dataclass(frozen=True, slots=True)
class ManagedFileSpec:
    """Single managed file planned by a host adapter."""

    rel_path: str
    content: str
    host_id: str
    description: str
    mode: str = "owned"
    merge_kind: str = ""
    managed_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class HostProbeResult:
    """Read-only probe snapshot for one coding host."""

    host_id: str
    available: bool
    executable_path: str
    hooks_mode: str
    notes: str


@dataclass(frozen=True, slots=True)
class DrawioMcpStatus:
    """Current draw.io MCP readiness status for a coding host."""

    host_id: str
    configured: bool
    config_path: str
    runtime_ready: bool
    requires_global_manual_step: bool
    detail: str


@dataclass(frozen=True, slots=True)
class McpPatchPlan:
    """Transparent preview of a draw.io MCP config patch requiring user approval."""

    host_id: str
    target_path: str
    snippet: str
    writable: bool
    manual_fallback: str
    merge_kind: str = ""
    managed_keys: tuple[str, ...] = ()


class HostAdapter(Protocol):
    """Unified contract implemented by each coding host adapter."""

    host_id: str

    def probe(self, project_root: Path, os_rt: OsRuntimePort) -> HostProbeResult:
        """Inspect local host readiness without modifying any files."""
        ...

    def plan_managed_files(self, project_root: Path) -> tuple[ManagedFileSpec, ...]:
        """Plan project-scoped managed files and hooks without writing disk."""
        ...

    def probe_drawio_mcp(self, project_root: Path, os_rt: OsRuntimePort) -> DrawioMcpStatus:
        """Check whether draw.io MCP is configured and runtime dependencies exist."""
        ...

    def plan_drawio_mcp_patch(
        self, project_root: Path, os_rt: OsRuntimePort
    ) -> McpPatchPlan | None:
        """Build a transparent MCP patch snippet for explicit user confirmation."""
        ...


def safe_load_json_dict(path: Path) -> tuple[dict[str, object] | None, str]:
    """Read a JSON object safely; return `(None, error_msg)` on malformed or unreadable file."""
    if not path.exists():
        return {}, ""
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"现有配置无法解析或无权读取（{path}）：{exc}"
    if not isinstance(parsed, dict):
        return None, f"现有配置顶层不是 JSON 对象（{path}）"
    return {str(k): v for k, v in parsed.items()}, ""


def build_readonly_agent_markdown(
    agent_name: str,
    description: str,
    tools_yaml: str,
) -> str:
    """Render concise managed agent frontmatter shared by host adapters."""
    return (
        "---\n"
        f"name: {agent_name}\n"
        f"description: {description}\n"
        f"{tools_yaml}\n"
        "---\n"
        "请严格按照 `.workflow_loop/runs/` 下派活单执行，"
        "绝不调用 workflow 命令，完成后仅返回固定 3 行回执。\n"
    )
