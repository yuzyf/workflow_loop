"""DeepSeek Harness (`dsh`) host adapter implementing SP-001 fallback-ledger contract."""

from __future__ import annotations

from pathlib import Path

from workflow_loop.adapters.hosts.protocol import (
    DrawioMcpStatus,
    HostProbeResult,
    ManagedFileSpec,
    McpPatchPlan,
)
from workflow_loop.core.ports import OsRuntimePort


class DeepSeekHarnessAdapter:
    """Adapter for DeepSeek Harness (`dsh`): skill entry + L4 ledger fallback."""

    host_id = "deepseek_harness"

    def probe(self, project_root: Path, os_rt: OsRuntimePort) -> HostProbeResult:
        """Probe local `dsh` executable without touching desktop profiles."""
        _ = project_root
        exe = os_rt.which("dsh") or ""
        return HostProbeResult(
            host_id=self.host_id,
            available=bool(exe),
            executable_path=exe,
            hooks_mode="unsupported_fallback_ledger",
            notes="无独立项目级 Hooks 目录，依托受管技能入口、AGENTS.md 与 L4 目录快照兜底",
        )

    def plan_managed_files(self, project_root: Path) -> tuple[ManagedFileSpec, ...]:
        """Plan project-local dsh skill entry without modifying user `~/.dsh/` profiles."""
        _ = project_root
        content = (
            "---\n"
            "name: workflow-loop-v2\n"
            "description: Workflow Loop v2.0 极薄调度技能（dsh 账本兜底模式）\n"
            "---\n"
            "# Workflow Loop v2.0 (dsh)\n\n"
            "- hooks_mode: unsupported_fallback_ledger\n"
            "- 只读角色须在 `--permission-mode read-only` 边界内运行，"
            "最终由 Python 状态机验目录指纹。\n"
            "- 日常仅运行 `workflow status/route/start/next/confirm/"
            "return/abort/close-manual/maintain`。\n"
        )
        return (
            ManagedFileSpec(
                rel_path=".dsh/skills/workflow-loop-v2/SKILL.md",
                content=content,
                host_id=self.host_id,
                description="DeepSeek Harness 受管技能入口（标注 unsupported_fallback_ledger）",
            ),
        )

    def probe_drawio_mcp(self, project_root: Path, os_rt: OsRuntimePort) -> DrawioMcpStatus:
        """Report drawio MCP as manual/degraded because dsh desktop profile is app-managed."""
        _ = project_root
        return DrawioMcpStatus(
            host_id=self.host_id,
            configured=False,
            config_path=str(os_rt.home_dir() / ".dsh"),
            runtime_ready=bool(os_rt.which("npx")),
            requires_global_manual_step=True,
            detail="dsh desktop profile 由桌面端管理，默认建议使用内置 .drawio 模板降级模式",
        )

    def plan_drawio_mcp_patch(
        self, project_root: Path, os_rt: OsRuntimePort
    ) -> McpPatchPlan | None:
        """Return non-writable guidance snippet without touching user `~/.dsh` config."""
        status = self.probe_drawio_mcp(project_root, os_rt)
        return McpPatchPlan(
            host_id=self.host_id,
            target_path=status.config_path,
            snippet='{"drawio": {"command": "npx", "args": ["-y", "@drawio/mcp"]}}',
            writable=False,
            manual_fallback="不自动修改 ~/.dsh 主配置；请按需在宿主界面配置或启用模板降级模式",
        )
