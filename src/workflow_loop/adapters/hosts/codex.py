"""OpenAI Codex host adapter implementing SP-001 verified `.codex/hooks.json` and TOML MCP."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from workflow_loop.adapters.hosts.managed_merge import (
    build_hook_group_entry,
    merge_hook_event_entries,
)
from workflow_loop.adapters.hosts.protocol import (
    DrawioMcpStatus,
    HostProbeResult,
    ManagedFileSpec,
    McpPatchPlan,
    safe_load_json_dict,
)
from workflow_loop.core.ports import OsRuntimePort

_CODEX_MCP_SNIPPET = '[mcp_servers.drawio]\ncommand = "npx"\nargs = ["-y", "@drawio/mcp"]\n'


class CodexAdapter:
    """Adapter for OpenAI Codex: `.codex/hooks.json` and `[mcp_servers.drawio]` TOML."""

    host_id = "codex"

    def probe(self, project_root: Path, os_rt: OsRuntimePort) -> HostProbeResult:
        """Probe local Codex CLI availability."""
        _ = project_root
        exe = os_rt.which("codex") or ""
        return HostProbeResult(
            host_id=self.host_id,
            available=bool(exe),
            executable_path=exe,
            hooks_mode="native_codex_hooks_json",
            notes=(
                "实测 hooks=stable 与 multi_agent=stable，部署 .codex/hooks.json（需 trusted 项目）"
            ),
        )

    def plan_managed_files(self, project_root: Path) -> tuple[ManagedFileSpec, ...]:
        """Plan `.codex/hooks.json` safely without clobbering malformed user JSON."""
        hooks_path = project_root / ".codex/hooks.json"
        existing, err = safe_load_json_dict(hooks_path)
        if existing is None:
            return (
                ManagedFileSpec(
                    rel_path=".workflow_loop/manual_patches/codex_hooks.json",
                    content=_render_codex_hooks({}),
                    host_id=self.host_id,
                    description=f"原 .codex/hooks.json 损坏保持原样（{err}），已输出手工片段",
                ),
            )
        return (
            ManagedFileSpec(
                rel_path=".codex/hooks.json",
                content=_render_codex_hooks(existing),
                host_id=self.host_id,
                description="Codex 原生事件顶层 PreToolUse 与 Stop 钩子配置",
                mode="merged",
                merge_kind="codex_hooks",
                managed_keys=("PreToolUse", "Stop"),
            ),
        )

    def probe_drawio_mcp(self, project_root: Path, os_rt: OsRuntimePort) -> DrawioMcpStatus:
        """Inspect `.codex/config.toml` for `[mcp_servers.drawio]`."""
        cfg_path = project_root / ".codex/config.toml"
        runtime_ready = bool(os_rt.which("npx"))
        if not cfg_path.exists():
            return DrawioMcpStatus(
                host_id=self.host_id,
                configured=False,
                config_path=str(cfg_path),
                runtime_ready=runtime_ready,
                requires_global_manual_step=False,
                detail="尚未配置 .codex/config.toml",
            )
        try:
            parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            return DrawioMcpStatus(
                host_id=self.host_id,
                configured=False,
                config_path=str(cfg_path),
                runtime_ready=runtime_ready,
                requires_global_manual_step=False,
                detail=f".codex/config.toml 解析失败，保持原样：{exc}",
            )
        mcp_servers = parsed.get("mcp_servers")
        configured = isinstance(mcp_servers, dict) and "drawio" in mcp_servers
        return DrawioMcpStatus(
            host_id=self.host_id,
            configured=configured,
            config_path=str(cfg_path),
            runtime_ready=runtime_ready,
            requires_global_manual_step=False,
            detail="Codex .codex/config.toml 探测完成",
        )

    def plan_drawio_mcp_patch(
        self, project_root: Path, os_rt: OsRuntimePort
    ) -> McpPatchPlan | None:
        """Plan transparent TOML patch for `[mcp_servers.drawio]`."""
        status = self.probe_drawio_mcp(project_root, os_rt)
        if status.configured:
            return None
        cfg_path = project_root / ".codex/config.toml"
        existing_text = ""
        writable = status.runtime_ready
        if cfg_path.exists():
            try:
                existing_text = cfg_path.read_text(encoding="utf-8")
                tomllib.loads(existing_text)
            except (OSError, tomllib.TOMLDecodeError):
                writable = False
        combined = (existing_text.rstrip() + "\n\n" + _CODEX_MCP_SNIPPET).lstrip()
        return McpPatchPlan(
            host_id=self.host_id,
            target_path=".codex/config.toml",
            snippet=combined,
            writable=writable,
            manual_fallback=(
                "可将 [mcp_servers.drawio] 手动追加至 .codex/config.toml，或启用模板降级"
            ),
            merge_kind="codex_toml_drawio",
            managed_keys=("mcp_servers.drawio",),
        )


def _render_codex_hooks(existing: dict[str, object]) -> str:
    merged = dict(existing)
    merged["PreToolUse"] = merge_hook_event_entries(
        merged.get("PreToolUse"),
        "codex",
        build_hook_group_entry("workflow _hook pre-tool --host codex"),
    )
    merged["Stop"] = merge_hook_event_entries(
        merged.get("Stop"),
        "codex",
        build_hook_group_entry("workflow _hook stop --host codex"),
    )
    return json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
