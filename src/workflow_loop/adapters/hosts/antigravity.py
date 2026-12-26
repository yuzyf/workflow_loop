"""Antigravity host adapter implementing SP-001 verified hooks and global MCP guidance."""

from __future__ import annotations

import json
from pathlib import Path

from workflow_loop.adapters.hosts.protocol import (
    DrawioMcpStatus,
    HostProbeResult,
    ManagedFileSpec,
    McpPatchPlan,
    safe_load_json_dict,
)
from workflow_loop.core.ports import OsRuntimePort


class AntigravityAdapter:
    """Adapter for Antigravity (`agy`): named-object hooks.json + global MCP guidance."""

    host_id = "antigravity"

    def probe(self, project_root: Path, os_rt: OsRuntimePort) -> HostProbeResult:
        """Probe local Antigravity CLI and project `.agents` readiness."""
        _ = project_root
        exe = os_rt.which("agy") or ""
        return HostProbeResult(
            host_id=self.host_id,
            available=bool(exe),
            executable_path=exe,
            hooks_mode="native_protojson_camelcase",
            notes="原生支持 .agents/hooks.json（顶层按命名对象分组、protojson camelCase 契约）",
        )

    def plan_managed_files(self, project_root: Path) -> tuple[ManagedFileSpec, ...]:
        """Plan `.agents/hooks.json` while preserving intact user hook groups."""
        hooks_path = project_root / ".agents/hooks.json"
        existing, err = safe_load_json_dict(hooks_path)
        if existing is None:
            return (
                ManagedFileSpec(
                    rel_path=".workflow_loop/manual_patches/antigravity_hooks_snippet.json",
                    content=_render_hooks_json({}),
                    host_id=self.host_id,
                    description=f"原 .agents/hooks.json 损坏保持原样（{err}），已生成手工补配片段",
                ),
            )
        return (
            ManagedFileSpec(
                rel_path=".agents/hooks.json",
                content=_render_hooks_json(existing),
                host_id=self.host_id,
                description="Antigravity 原生 PreToolUse 与 Stop 物理墙配置",
            ),
        )

    def probe_drawio_mcp(self, project_root: Path, os_rt: OsRuntimePort) -> DrawioMcpStatus:
        """Check global `~/.gemini/config/mcp_config.json` without faking project `.mcp.json`."""
        _ = project_root
        global_cfg = os_rt.home_dir() / ".gemini/config/mcp_config.json"
        runtime_ready = bool(os_rt.which("npx"))
        data, err = safe_load_json_dict(global_cfg)
        if data is None:
            return DrawioMcpStatus(
                host_id=self.host_id,
                configured=False,
                config_path=str(global_cfg),
                runtime_ready=runtime_ready,
                requires_global_manual_step=True,
                detail=err,
            )
        servers = data.get("mcpServers")
        configured = isinstance(servers, dict) and "drawio" in servers
        return DrawioMcpStatus(
            host_id=self.host_id,
            configured=configured,
            config_path=str(global_cfg),
            runtime_ready=runtime_ready,
            requires_global_manual_step=True,
            detail="Antigravity 仅支持全局或插件级 MCP 配置，不创建虚构的项目根 .mcp.json",
        )

    def plan_drawio_mcp_patch(
        self, project_root: Path, os_rt: OsRuntimePort
    ) -> McpPatchPlan | None:
        """Provide transparent global MCP snippet for user review without touching global file."""
        status = self.probe_drawio_mcp(project_root, os_rt)
        if status.configured:
            return None
        snippet = json.dumps(
            {
                "mcpServers": {
                    "drawio": {
                        "command": "npx",
                        "args": ["-y", "@drawio/mcp"],
                    }
                }
            },
            ensure_ascii=False,
            indent=2,
        )
        return McpPatchPlan(
            host_id=self.host_id,
            target_path=status.config_path,
            snippet=snippet,
            writable=False,
            manual_fallback=(
                f"请按需将上方片段合并到全局 {status.config_path}，或继续使用内置模板降级模式"
            ),
        )


def _render_hooks_json(existing: dict[str, object]) -> str:
    merged = dict(existing)
    merged["workflow_loop_pre_tool"] = {
        "event": "PreToolUse",
        "command": ["workflow", "_hook", "pre-tool", "--host", "antigravity"],
    }
    merged["workflow_loop_stop_guard"] = {
        "event": "Stop",
        "command": ["workflow", "_hook", "stop", "--host", "antigravity"],
    }
    return json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
