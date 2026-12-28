"""Claude Code host adapter implementing SP-001 verified hooks, agents, and `.mcp.json`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from workflow_loop.adapters.hosts.managed_merge import (
    build_hook_group_entry,
    merge_hook_event_entries,
)
from workflow_loop.adapters.hosts.protocol import (
    DrawioMcpStatus,
    HostProbeResult,
    ManagedFileSpec,
    McpPatchPlan,
    build_readonly_agent_markdown,
    safe_load_json_dict,
)
from workflow_loop.core.ports import OsRuntimePort

_CLAUDE_AGENT_DEFS: tuple[tuple[str, str, str], ...] = (
    ("wf-explorer", "只读调研与缺陷复现专家", "tools: Read, Grep, Glob, Bash"),
    ("wf-design-critic", "只读设计挑刺专家", "tools: Read, Grep, Glob"),
    ("wf-reviewer", "只读代码审查专家", "tools: Read, Grep, Glob"),
    ("wf-qa", "独立 QA 定标与补测专家", "tools: Read, Grep, Glob, Write, Edit"),
    ("wf-implementer", "分块写码与返修专家", "tools: Read, Grep, Glob, Write, Edit, Bash"),
    ("wf-doc-sync", "文档同步专家", "tools: Read, Grep, Glob, Write, Edit"),
)


class ClaudeCodeAdapter:
    """Adapter for Claude Code: `.claude/settings.json` hooks, agents, and `.mcp.json`."""

    host_id = "claude_code"

    def probe(self, project_root: Path, os_rt: OsRuntimePort) -> HostProbeResult:
        """Probe local Claude Code CLI availability."""
        _ = project_root
        exe = os_rt.which("claude") or ""
        return HostProbeResult(
            host_id=self.host_id,
            available=bool(exe),
            executable_path=exe,
            hooks_mode="native_settings_hooks",
            notes="原生支持 .claude/settings.json 顶层 hooks、.claude/agents/wf-*.md 与 .mcp.json",
        )

    def plan_managed_files(self, project_root: Path) -> tuple[ManagedFileSpec, ...]:
        """Plan `.claude/agents/wf-*.md` and `.claude/settings.json` safely."""
        specs: list[ManagedFileSpec] = [
            ManagedFileSpec(
                rel_path=f".claude/agents/{name}.md",
                content=build_readonly_agent_markdown(name, desc, tools),
                host_id=self.host_id,
                description=f"Claude Code 受管子代理定义：{name}",
            )
            for name, desc, tools in _CLAUDE_AGENT_DEFS
        ]
        settings_path = project_root / ".claude/settings.json"
        existing, err = safe_load_json_dict(settings_path)
        if existing is None:
            specs.append(
                ManagedFileSpec(
                    rel_path=".workflow_loop/manual_patches/claude_settings_hooks.json",
                    content=_render_settings_json({}),
                    host_id=self.host_id,
                    description=f"原 .claude/settings.json 损坏保持原样（{err}），已输出手工片段",
                )
            )
        else:
            specs.append(
                ManagedFileSpec(
                    rel_path=".claude/settings.json",
                    content=_render_settings_json(existing),
                    host_id=self.host_id,
                    description="Claude Code 原生 PreToolUse 与 Stop 物理墙配置",
                    mode="merged",
                    merge_kind="claude_settings_hooks",
                    managed_keys=("hooks.PreToolUse", "hooks.Stop"),
                )
            )
        return tuple(specs)

    def probe_drawio_mcp(self, project_root: Path, os_rt: OsRuntimePort) -> DrawioMcpStatus:
        """Inspect project `.mcp.json` for draw.io MCP registration."""
        mcp_path = project_root / ".mcp.json"
        runtime_ready = bool(os_rt.which("npx"))
        data, err = safe_load_json_dict(mcp_path)
        if data is None:
            return DrawioMcpStatus(
                host_id=self.host_id,
                configured=False,
                config_path=str(mcp_path),
                runtime_ready=runtime_ready,
                requires_global_manual_step=False,
                detail=err,
            )
        servers = data.get("mcpServers")
        configured = isinstance(servers, dict) and "drawio" in servers
        return DrawioMcpStatus(
            host_id=self.host_id,
            configured=configured,
            config_path=str(mcp_path),
            runtime_ready=runtime_ready,
            requires_global_manual_step=False,
            detail="Claude Code 项目级 .mcp.json 探测完成",
        )

    def plan_drawio_mcp_patch(
        self, project_root: Path, os_rt: OsRuntimePort
    ) -> McpPatchPlan | None:
        """Build transparent `.mcp.json` merge snippet when drawio MCP is absent."""
        status = self.probe_drawio_mcp(project_root, os_rt)
        if status.configured:
            return None
        existing, err = safe_load_json_dict(project_root / ".mcp.json")
        writable = existing is not None and status.runtime_ready
        base = dict(existing or {})
        raw_servers = base.get("mcpServers")
        servers = (
            dict(cast(dict[str, object], raw_servers)) if isinstance(raw_servers, dict) else {}
        )
        servers["drawio"] = {"command": "npx", "args": ["-y", "@drawio/mcp"]}
        base["mcpServers"] = servers
        snippet = json.dumps(base, ensure_ascii=False, indent=2) + "\n"
        return McpPatchPlan(
            host_id=self.host_id,
            target_path=".mcp.json",
            snippet=snippet,
            writable=writable,
            manual_fallback=err or "可手动合并到 .mcp.json，或使用内置模板降级模式",
            merge_kind="mcp_json_drawio",
            managed_keys=("mcpServers.drawio",),
        )


def _render_settings_json(existing: dict[str, object]) -> str:
    merged = dict(existing)
    raw_hooks = merged.get("hooks")
    hooks = dict(cast(dict[str, object], raw_hooks)) if isinstance(raw_hooks, dict) else {}
    hooks["PreToolUse"] = merge_hook_event_entries(
        hooks.get("PreToolUse"),
        "claude_code",
        build_hook_group_entry("workflow _hook pre-tool --host claude_code"),
    )
    hooks["Stop"] = merge_hook_event_entries(
        hooks.get("Stop"),
        "claude_code",
        build_hook_group_entry("workflow _hook stop --host claude_code"),
    )
    merged["hooks"] = hooks
    return json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
