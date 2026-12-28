"""Safe v0.4.x -> v2.0 upgrade guard, downgrade rejection, and gradual legacy spec migration."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from packaging.version import InvalidVersion, Version

from workflow_loop import __version__
from workflow_loop.adapters.hosts.registry import HOST_ADAPTERS
from workflow_loop.core.atomic_io import atomic_write_text, read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.ports import OsRuntimePort
from workflow_loop.interfaces.installer.install import apply_install, plan_install


@dataclass(frozen=True, slots=True)
class UpgradeCheckResult:
    """Result of checking whether a project can safely upgrade to target version."""

    allowed: bool
    current_version: str
    target_version: str
    reason: str
    blocking_run_location: str = ""
    legacy_spec_detected: bool = False

    def to_dict(self) -> dict[str, object]:
        """Serialize upgrade check result to JSON-ready mapping."""
        return {
            "allowed": self.allowed,
            "current_version": self.current_version,
            "target_version": self.target_version,
            "reason": self.reason,
            "blocking_run_location": self.blocking_run_location,
            "legacy_spec_detected": self.legacy_spec_detected,
        }


def check_upgrade(project_root: Path, target_version: str = __version__) -> UpgradeCheckResult:
    """Verify legacy unfinished runs and disallow version downgrades without modifying disk."""
    root = project_root.resolve()
    project_path = root / ".workflow_loop/project.json"
    if not project_path.is_file():
        return UpgradeCheckResult(
            allowed=False,
            current_version="none",
            target_version=target_version,
            reason="当前项目尚未安装 Workflow Loop，请改用安装入口",
        )
    project_data = read_json_object(project_path)
    current_ver = str(
        project_data.get("installed_version") or project_data.get("installer_version") or "0.0.0"
    )
    legacy_spec = (root / "spec/代码架构设计.md").is_file() and not (
        root / "spec/tech/总架构.md"
    ).is_file()
    blocking = _find_unfinished_legacy_run(root, project_data)
    if blocking:
        return UpgradeCheckResult(
            allowed=False,
            current_version=current_ver,
            target_version=target_version,
            reason="检测到未结束的旧版工作流轮次，请先在旧版完成收工或作废后再升级",
            blocking_run_location=blocking,
            legacy_spec_detected=legacy_spec,
        )
    if _is_downgrade(current_ver, target_version):
        return UpgradeCheckResult(
            allowed=False,
            current_version=current_ver,
            target_version=target_version,
            reason=f"禁止从高版本 {current_ver} 降级到低版本 {target_version}",
            legacy_spec_detected=legacy_spec,
        )
    return UpgradeCheckResult(
        allowed=True,
        current_version=current_ver,
        target_version=target_version,
        reason="前置校验通过，允许仅刷新受管文件并保留旧设计、历史记录、穿刺资产与业务代码",
        legacy_spec_detected=legacy_spec,
    )


_LEGACY_CLOSED_STATUSES: frozenset[str] = frozenset(
    {"completed", "done", "aborted", "closed_manually", ""}
)


def _find_unfinished_legacy_run(root: Path, project_data: dict[str, object]) -> str:
    if project_data.get("schema_version") == 2:
        return ""
    legacy_state = root / ".workflow_loop/state.json"
    if not legacy_state.is_file():
        return ""
    state_data = read_json_object(legacy_state)
    status = str(state_data.get("run_status") or state_data.get("status") or "")
    if status not in _LEGACY_CLOSED_STATUSES:
        wf_id = str(state_data.get("workflow_id", "unknown"))
        stage = str(state_data.get("current_stage") or state_data.get("stage") or "unknown")
        return f".workflow_loop/state.json (workflow_id={wf_id}, stage={stage}, status={status})"
    return ""


def _is_downgrade(current_version: str, target_version: str) -> bool:
    try:
        return Version(target_version) < Version(current_version)
    except InvalidVersion:
        return False


def _resolve_upgrade_hosts(
    old_project: dict[str, object],
    requested_hosts: tuple[str, ...] | None,
) -> tuple[str, ...] | None:
    if requested_hosts:
        return requested_hosts
    raw_hosts = old_project.get("enabled_hosts")
    if not isinstance(raw_hosts, list):
        return None
    valid = tuple(str(h) for h in raw_hosts if isinstance(h, str) and h in HOST_ADAPTERS)
    return valid or None


def apply_upgrade(
    project_root: Path,
    os_rt: OsRuntimePort,
    host_ids: tuple[str, ...] | None = None,
    *,
    target_version: str = __version__,
) -> UpgradeCheckResult:
    """Refresh only managed files while preserving existing design, history, spikes, and code."""
    check = check_upgrade(project_root, target_version=target_version)
    if not check.allowed:
        raise WorkflowError("UPGRADE_BLOCKED", check.reason, check.blocking_run_location)
    root = project_root.resolve()
    old_project = read_json_object(root / ".workflow_loop/project.json")
    effective_hosts = _resolve_upgrade_hosts(old_project, host_ids)
    plan = plan_install(root, os_rt, host_ids=effective_hosts)
    apply_install(root, plan)
    if old_project.get("schema_version") != 2:
        _cleanup_legacy_static_dirs(root)
    return check


def _cleanup_legacy_static_dirs(root: Path) -> None:
    """Remove obsolete v0.4.x static template/standard mirrors now bundled in the package."""
    for rel in (".workflow_loop/Template_Repository", ".workflow_loop/Standardized_Repository"):
        target = root / rel
        if target.is_dir():
            shutil.rmtree(target)


@dataclass(frozen=True, slots=True)
class MigrateSpecPlan:
    """Read-only preview for splitting legacy monolithic `spec/代码架构设计.md`."""

    source_doc: str
    planned_targets: tuple[str, ...]
    keep_source_readonly: bool = True

    def to_dict(self) -> dict[str, object]:
        """Serialize migration preview for user confirmation."""
        return {
            "source_doc": self.source_doc,
            "planned_targets": list(self.planned_targets),
            "keep_source_readonly": self.keep_source_readonly,
        }


def plan_migrate_spec(project_root: Path) -> MigrateSpecPlan:
    """Preview gradual migration of legacy monolithic architecture doc without writing disk."""
    root = project_root.resolve()
    legacy_path = root / "spec/代码架构设计.md"
    if not legacy_path.is_file():
        raise WorkflowError(
            "LEGACY_SPEC_NOT_FOUND",
            "未找到旧版单体文档 spec/代码架构设计.md，无需迁移",
        )
    return MigrateSpecPlan(
        source_doc="spec/代码架构设计.md",
        planned_targets=(
            "spec/tech/总架构.md",
            "spec/tech/技01_历史架构迁出说明.md",
        ),
        keep_source_readonly=True,
    )


def apply_migrate_spec(project_root: Path) -> MigrateSpecPlan:
    """Create modular `spec/tech/` skeleton while keeping legacy architecture doc untouched."""
    plan = plan_migrate_spec(project_root)
    root = project_root.resolve()
    legacy_text = (root / plan.source_doc).read_text(encoding="utf-8")
    summary_lines = [line for line in legacy_text.splitlines() if line.startswith("#")][:20]
    index_body = (
        "\n".join(f"- {item.lstrip('# ').strip()}" for item in summary_lines)
        or "- 原单体架构文档尚未划分二级标题"
    )
    overview = (
        "# 技术总架构（从旧版架构文档迁出）\n\n"
        "## 1. 文档定位与依据\n\n"
        "- 本文档作为双层 Spec 体系的技术层总览，依据旧版单体架构文档"
        " `spec/代码架构设计.md` 迁出生成。\n"
        "- 原文档保持只读留存，待按模块逐步拆分并经人工确认后再决定是否归档。\n\n"
        "## 2. 分层架构与迁出章节索引\n\n"
        f"{index_body}\n\n"
        "## 3. 产品功能与技术模块映射\n\n"
        "| 产品功能范围 | 技术专题文档 | 迁移状态 |\n"
        "|---|---|---|\n"
        "| 历史单体架构存量能力 | `spec/tech/技01_历史架构迁出说明.md` | 已建索引，待渐进拆分 |\n"
    )
    atomic_write_text(root / "spec/tech/总架构.md", overview)
    atomic_write_text(
        root / "spec/tech/技01_历史架构迁出说明.md",
        "# 技01 历史架构迁出说明\n\n"
        "## 1. 支撑功能与迁移目的\n\n"
        "- 支撑老项目从单体 `spec/代码架构设计.md` 平滑过渡到双层模块化 `spec/tech/` 目录，"
        "确保历史设计内容不丢失。\n\n"
        "## 2. 历史架构迁出结构与后续拆分流程\n\n"
        "- 原 `spec/代码架构设计.md` 保持只读留存，一字未改。\n"
        "- 后续涉及具体模块变更时，按模块新建 `spec/tech/技XX_<主题>.md` "
        "并在 `spec/tech/总架构.md` 更新映射。\n",
    )
    return plan
