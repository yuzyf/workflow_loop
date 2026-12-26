"""Explicit host adapter registry avoiding dynamic reflection."""

from __future__ import annotations

from workflow_loop.adapters.hosts.antigravity import AntigravityAdapter
from workflow_loop.adapters.hosts.claude_code import ClaudeCodeAdapter
from workflow_loop.adapters.hosts.codex import CodexAdapter
from workflow_loop.adapters.hosts.deepseek_harness import DeepSeekHarnessAdapter
from workflow_loop.adapters.hosts.opencode import OpenCodeAdapter
from workflow_loop.adapters.hosts.protocol import HostAdapter
from workflow_loop.core.errors import WorkflowError

HOST_ADAPTERS: dict[str, HostAdapter] = {
    "antigravity": AntigravityAdapter(),
    "claude_code": ClaudeCodeAdapter(),
    "codex": CodexAdapter(),
    "opencode": OpenCodeAdapter(),
    "deepseek_harness": DeepSeekHarnessAdapter(),
}


def get_host_adapter(host_id: str) -> HostAdapter:
    """Return the registered adapter for host_id or raise an explicit error."""
    adapter = HOST_ADAPTERS.get(host_id)
    if adapter is None:
        raise WorkflowError(
            "HOST_UNKNOWN",
            f"不支持的宿主标识：{host_id}",
            f"支持的宿主：{', '.join(sorted(HOST_ADAPTERS))}",
        )
    return adapter


def list_host_adapters(host_ids: tuple[str, ...] | None = None) -> tuple[HostAdapter, ...]:
    """Return selected host adapters in deterministic order."""
    if not host_ids:
        return tuple(HOST_ADAPTERS[key] for key in sorted(HOST_ADAPTERS))
    return tuple(get_host_adapter(host_id) for host_id in host_ids)
