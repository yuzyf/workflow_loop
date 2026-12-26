"""Transactional project installer with read-only preview, self-checks, and full rollback."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from workflow_loop import __version__
from workflow_loop.adapters.hosts.protocol import ManagedFileSpec, McpPatchPlan
from workflow_loop.adapters.hosts.registry import list_host_adapters
from workflow_loop.core.atomic_io import (
    atomic_write_json,
    atomic_write_text,
    read_json_object,
    sha256_file,
    sha256_text,
)
from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity, WorkflowError
from workflow_loop.core.models import ProjectConfig
from workflow_loop.core.path_guard import resolve_in_root
from workflow_loop.core.ports import OsRuntimePort
from workflow_loop.core.prompting import load_manifest, read_prompt_resource


@dataclass(frozen=True, slots=True)
class InstallPlan:
    """Read-only preview listing machine-side, project-side, and optional MCP changes."""

    project_root: str
    target_version: str
    enabled_hosts: tuple[str, ...]
    machine_changes: tuple[str, ...]
    managed_files: tuple[ManagedFileSpec, ...]
    mcp_patches: tuple[McpPatchPlan, ...]
    drawio_mcp_mode: str

    def to_dict(self) -> dict[str, object]:
        """Serialize install preview for transparent user confirmation."""
        return {
            "project_root": self.project_root,
            "target_version": self.target_version,
            "enabled_hosts": list(self.enabled_hosts),
            "machine_changes": list(self.machine_changes),
            "project_files": [
                {"path": item.rel_path, "host": item.host_id, "desc": item.description}
                for item in self.managed_files
            ],
            "mcp_patches": [
                {
                    "host": patch.host_id,
                    "target_path": patch.target_path,
                    "writable": patch.writable,
                    "snippet": patch.snippet,
                    "manual_fallback": patch.manual_fallback,
                }
                for patch in self.mcp_patches
            ],
            "drawio_mcp_mode": self.drawio_mcp_mode,
        }


def plan_install(
    project_root: Path,
    os_rt: OsRuntimePort,
    host_ids: tuple[str, ...] | None = None,
    *,
    apply_mcp_patches: bool = False,
) -> InstallPlan:
    """Inspect project and host environment without modifying a single file."""
    adapters = list_host_adapters(host_ids)
    selected_hosts = tuple(adapter.host_id for adapter in adapters)
    agents_content = read_prompt_resource("host/agents_md.md")
    managed: list[ManagedFileSpec] = [
        ManagedFileSpec(
            rel_path="AGENTS.md",
            content=agents_content,
            host_id="core",
            description="Workflow Loop v2.0 极薄主控契约入口",
        )
    ]
    mcp_patches: list[McpPatchPlan] = []
    any_mcp_configured = False
    for adapter in adapters:
        managed.extend(adapter.plan_managed_files(project_root))
        status = adapter.probe_drawio_mcp(project_root, os_rt)
        if status.configured:
            any_mcp_configured = True
        patch = adapter.plan_drawio_mcp_patch(project_root, os_rt)
        if patch is not None:
            mcp_patches.append(patch)
    writable_patches = [p for p in mcp_patches if p.writable]
    mcp_mode = (
        "configured"
        if (any_mcp_configured or (apply_mcp_patches and writable_patches))
        else "degraded_template"
    )
    machine_changes = _detect_machine_changes(os_rt)
    return InstallPlan(
        project_root=str(project_root.resolve()),
        target_version=__version__,
        enabled_hosts=selected_hosts,
        machine_changes=machine_changes,
        managed_files=tuple(managed),
        mcp_patches=tuple(mcp_patches),
        drawio_mcp_mode=mcp_mode,
    )


def _detect_machine_changes(os_rt: OsRuntimePort) -> tuple[str, ...]:
    if os_rt.which("workflow"):
        return ("电脑侧已存在 workflow 全局命令，本次仅更新项目侧受管文件",)
    return ("电脑侧需通过 uv tool install 安装 workflow 全局命令（不改动用户已有 PATH 项）",)


def apply_install(
    project_root: Path,
    plan: InstallPlan,
    *,
    apply_mcp_patches: bool = False,
    simulate_failure_at: str = "",
) -> CheckReport:
    """Execute transactional install with backup, digest registration, self-checks, and rollback."""
    root = project_root.resolve()
    backups: list[tuple[Path, bytes | None]] = []
    created_dirs: list[Path] = []
    try:
        _backup_and_write_managed(root, plan, backups, created_dirs, simulate_failure_at)
        if apply_mcp_patches:
            _apply_writable_mcp_patches(root, plan, backups, created_dirs)
        _write_project_metadata(root, plan, backups, created_dirs)
        report = run_self_checks(root)
        if not report.passed:
            raise WorkflowError("INSTALL_SELF_CHECK_FAILED", "安装收尾四项自检未通过")
        return report
    except Exception:
        _rollback_install(backups, created_dirs)
        raise


def _record_backup(
    target: Path,
    backups: list[tuple[Path, bytes | None]],
    created_dirs: list[Path],
    root: Path,
) -> None:
    if any(existing == target for existing, _ in backups):
        return
    if target.exists():
        backups.append((target, target.read_bytes()))
        return
    backups.append((target, None))
    parent = target.parent
    missing_parents: list[Path] = []
    while parent != root and not parent.exists():
        missing_parents.append(parent)
        parent = parent.parent
    for directory in reversed(missing_parents):
        if directory not in created_dirs:
            created_dirs.append(directory)


def _backup_and_write_managed(
    root: Path,
    plan: InstallPlan,
    backups: list[tuple[Path, bytes | None]],
    created_dirs: list[Path],
    simulate_failure_at: str,
) -> None:
    for spec in plan.managed_files:
        if simulate_failure_at and spec.rel_path == simulate_failure_at:
            raise OSError(f"模拟写入失败：{spec.rel_path}")
        target = resolve_in_root(root, spec.rel_path)
        _record_backup(target, backups, created_dirs, root)
        atomic_write_text(target, spec.content)


def _apply_writable_mcp_patches(
    root: Path,
    plan: InstallPlan,
    backups: list[tuple[Path, bytes | None]],
    created_dirs: list[Path],
) -> None:
    for patch in plan.mcp_patches:
        if not patch.writable:
            continue
        target = resolve_in_root(root, patch.target_path)
        _record_backup(target, backups, created_dirs, root)
        atomic_write_text(target, patch.snippet)


def _write_project_metadata(
    root: Path,
    plan: InstallPlan,
    backups: list[tuple[Path, bytes | None]],
    created_dirs: list[Path],
) -> None:
    wf_dir = root / ".workflow_loop"
    project_path = wf_dir / "project.json"
    managed_path = wf_dir / "managed_files.json"
    active_path = wf_dir / "active_run.json"
    for meta_file in (project_path, managed_path, active_path):
        _record_backup(meta_file, backups, created_dirs, root)
    config = ProjectConfig(
        schema_version=2,
        installed_version=plan.target_version,
        design_initialized=False,
        enabled_hosts=plan.enabled_hosts,
        drawio_mcp_mode=plan.drawio_mcp_mode,
        test_entry={},
    )
    atomic_write_json(project_path, config.to_dict())
    managed_records = [
        {
            "rel_path": spec.rel_path,
            "host_id": spec.host_id,
            "sha256": sha256_text(spec.content),
        }
        for spec in plan.managed_files
    ]
    atomic_write_json(
        managed_path,
        {"schema_version": 2, "files": managed_records},
    )
    if not active_path.exists():
        atomic_write_json(active_path, {"active_run_id": None})


def _rollback_install(
    backups: list[tuple[Path, bytes | None]],
    created_dirs: list[Path],
) -> None:
    for path, previous in reversed(backups):
        if previous is None:
            if path.exists():
                path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(previous)
    for directory in reversed(created_dirs):
        if directory.exists() and not any(directory.iterdir()):
            shutil.rmtree(directory, ignore_errors=True)


def run_self_checks(project_root: Path) -> CheckReport:
    """Run four mandatory post-install checks: version, root metadata, prompts, digests."""
    root = project_root.resolve()
    items: list[DiagnosticItem] = []
    _check_version_and_project_json(root, items)
    _check_prompts_loadable(items)
    _check_managed_digests(root, items)
    return CheckReport(check_name="install_self_checks", items=tuple(items))


def _check_version_and_project_json(root: Path, items: list[DiagnosticItem]) -> None:
    project_path = root / ".workflow_loop/project.json"
    if not project_path.is_file():
        items.append(
            _self_check_error(
                "SELF_CHECK_PROJECT_MISSING",
                str(project_path),
                "存在 .workflow_loop/project.json",
                "文件缺失",
            )
        )
        return
    data = read_json_object(project_path)
    if data.get("installed_version") != __version__:
        items.append(
            _self_check_error(
                "SELF_CHECK_VERSION_MISMATCH",
                ".workflow_loop/project.json",
                f"installed_version == {__version__}",
                str(data.get("installed_version")),
            )
        )


def _check_prompts_loadable(items: list[DiagnosticItem]) -> None:
    try:
        manifest = load_manifest()
        if len(manifest.standard_files) < 4 or len(manifest.roles) < 11:
            items.append(
                _self_check_error(
                    "SELF_CHECK_PROMPTS_INCOMPLETE",
                    "prompts/manifest.json",
                    "4 份内置标准规范与 11 份角色模板",
                    f"standards={len(manifest.standard_files)}, roles={len(manifest.roles)}",
                )
            )
    except WorkflowError as exc:
        items.append(
            _self_check_error(
                "SELF_CHECK_PROMPTS_ERROR", "prompts/manifest.json", "可加载", exc.message
            )
        )


def _check_managed_digests(root: Path, items: list[DiagnosticItem]) -> None:
    managed_path = root / ".workflow_loop/managed_files.json"
    if not managed_path.is_file():
        items.append(
            _self_check_error(
                "SELF_CHECK_MANAGED_MISSING",
                ".workflow_loop/managed_files.json",
                "受管清单存在",
                "文件缺失",
            )
        )
        return
    data = read_json_object(managed_path)
    records = cast(list[dict[str, object]], data.get("files", []))
    for rec in records:
        rel_path = str(rec.get("rel_path", ""))
        expected_hash = str(rec.get("sha256", ""))
        target = root / rel_path
        if not target.is_file():
            items.append(
                _self_check_error("SELF_CHECK_FILE_MISSING", rel_path, "受管文件存在", "文件缺失")
            )
        elif sha256_file(target) != expected_hash:
            items.append(
                _self_check_error(
                    "SELF_CHECK_DIGEST_MISMATCH", rel_path, expected_hash, "摘要不一致"
                )
            )


def _self_check_error(code: str, location: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location}: {actual}",
        impact="安装自检未通过，将回滚本次写入",
        next_action="修正异常后重新执行安装",
    )
