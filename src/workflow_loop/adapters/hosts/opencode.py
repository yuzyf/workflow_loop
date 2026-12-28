"""OpenCode host adapter implementing SP-001 verified declarative permissions and top-level mcp."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from workflow_loop.adapters.hosts.protocol import (
    DrawioMcpStatus,
    HostProbeResult,
    ManagedFileSpec,
    McpPatchPlan,
    safe_load_json_dict,
)
from workflow_loop.core.ports import OsRuntimePort

_READONLY_PERMISSION_YAML = (
    'mode: subagent\npermission:\n  "*": deny\n  read: allow\n  grep: allow\n  glob: allow\n'
)

_OPENCODE_AGENTS: tuple[tuple[str, str, str], ...] = (
    ("wf-explorer", "只读调研与缺陷复现专家", _READONLY_PERMISSION_YAML),
    ("wf-design-critic", "只读设计挑刺专家", _READONLY_PERMISSION_YAML),
    ("wf-reviewer", "只读代码审查专家", _READONLY_PERMISSION_YAML),
    ("wf-qa", "独立 QA 定标与补测专家", "mode: subagent\n"),
    ("wf-implementer", "分块写码与返修专家", "mode: subagent\n"),
    ("wf-doc-sync", "文档同步专家", "mode: subagent\n"),
)


class OpenCodeAdapter:
    """Adapter for OpenCode 1.19+: declarative agent permissions, `--pure` probe, top-level mcp."""

    host_id = "opencode"

    def probe(self, project_root: Path, os_rt: OsRuntimePort) -> HostProbeResult:
        """Probe OpenCode CLI and document `--pure` offline isolation requirement."""
        _ = project_root
        exe = os_rt.which("opencode") or ""
        return HostProbeResult(
            host_id=self.host_id,
            available=bool(exe),
            executable_path=exe,
            hooks_mode="declarative_agent_permissions_plus_ledger",
            notes=(
                "声明式只读代理 permission + 探测强制使用 --pure 与 PWD 隔离，并由 L4 目录快照兜底"
            ),
        )

    def probe_command_argv(self) -> tuple[str, ...]:
        """Return safe offline CLI probe argv verified by SP-001 (`--pure` prevents hangs)."""
        return ("opencode", "agent", "list", "--pure")

    def plan_managed_files(self, project_root: Path) -> tuple[ManagedFileSpec, ...]:
        """Plan `.opencode/agents/wf-*.md` declarative subagent definitions."""
        _ = project_root
        return tuple(
            ManagedFileSpec(
                rel_path=f".opencode/agents/{name}.md",
                content=(
                    "---\n"
                    f"description: {desc}\n"
                    f"{perm_block}"
                    "---\n"
                    "请只按 `.workflow_loop/runs/` 派活单完成任务，"
                    "禁止调 workflow 命令，完成后只回 3 行。\n"
                ),
                host_id=self.host_id,
                description=f"OpenCode 声明式受管子代理：{name}",
            )
            for name, desc, perm_block in _OPENCODE_AGENTS
        )

    def probe_drawio_mcp(self, project_root: Path, os_rt: OsRuntimePort) -> DrawioMcpStatus:
        """Inspect `opencode.json` top-level `mcp.drawio` (NOT nonexistent `mcp.servers`)."""
        cfg_path = project_root / "opencode.json"
        runtime_ready = bool(os_rt.which("npx"))
        data, err = safe_load_json_dict(cfg_path)
        if data is None:
            return DrawioMcpStatus(
                host_id=self.host_id,
                configured=False,
                config_path=str(cfg_path),
                runtime_ready=runtime_ready,
                requires_global_manual_step=False,
                detail=err,
            )
        mcp = data.get("mcp")
        configured = isinstance(mcp, dict) and "drawio" in mcp
        return DrawioMcpStatus(
            host_id=self.host_id,
            configured=configured,
            config_path=str(cfg_path),
            runtime_ready=runtime_ready,
            requires_global_manual_step=False,
            detail="已按 SP-001 实测结构核对 opencode.json 顶层 mcp.drawio",
        )

    def plan_drawio_mcp_patch(
        self, project_root: Path, os_rt: OsRuntimePort
    ) -> McpPatchPlan | None:
        """Build top-level `mcp.drawio` merge patch while preserving existing opencode.json keys."""
        status = self.probe_drawio_mcp(project_root, os_rt)
        if status.configured:
            return None
        existing, err = safe_load_json_dict(project_root / "opencode.json")
        writable = existing is not None and status.runtime_ready
        merged = dict(existing or {})
        raw_mcp = merged.get("mcp")
        mcp_obj = dict(cast(dict[str, object], raw_mcp)) if isinstance(raw_mcp, dict) else {}
        mcp_obj["drawio"] = {
            "type": "local",
            "command": ["npx", "-y", "@drawio/mcp"],
            "enabled": True,
        }
        merged["mcp"] = mcp_obj
        snippet = json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
        return McpPatchPlan(
            host_id=self.host_id,
            target_path="opencode.json",
            snippet=snippet,
            writable=writable,
            manual_fallback=err or "可手动合并顶层 mcp.drawio 到 opencode.json，或使用模板降级",
            merge_kind="opencode_mcp_drawio",
            managed_keys=("mcp.drawio",),
        )
