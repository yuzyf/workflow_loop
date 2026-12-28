"""Transactional project installer with read-only preview, self-checks, and full rollback."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from workflow_loop import __version__
from workflow_loop.adapters.hosts.managed_merge import (
    build_managed_records,
    cleanup_managed_record,
    render_updated_gitignore,
)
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

_PRESERVED_LIST_KEYS: tuple[str, ...] = (
    "quality_gates",
    "test_paths",
    "test_globs",
    "extra_code_extensions",
)


@dataclass(slots=True)
class _InstallTx:
    """In-memory transaction ledger tracking backups and newly created directories."""

    root: Path
    backups: list[tuple[Path, bytes | None]] = field(default_factory=list)
    created_dirs: list[Path] = field(default_factory=list)

    def backup(self, target: Path) -> None:
        if any(existing == target for existing, _ in self.backups):
            return
        if target.exists():
            self.backups.append((target, target.read_bytes()))
            return
        self.backups.append((target, None))
        parent = target.parent
        missing: list[Path] = []
        while parent != self.root and not parent.exists():
            missing.append(parent)
            parent = parent.parent
        for directory in reversed(missing):
            if directory not in self.created_dirs:
                self.created_dirs.append(directory)

    def rollback(self) -> None:
        for path, previous in reversed(self.backups):
            if previous is None:
                if path.exists():
                    path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(previous)
        for directory in reversed(self.created_dirs):
            if directory.exists() and not any(directory.iterdir()):
                shutil.rmtree(directory, ignore_errors=True)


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
                {
                    "path": item.rel_path,
                    "host": item.host_id,
                    "mode": item.mode,
                    "desc": item.description,
                }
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
    managed: list[ManagedFileSpec] = [
        ManagedFileSpec(
            rel_path="AGENTS.md",
            content=read_prompt_resource("host/agents_md.md"),
            host_id="core",
            description="Workflow Loop v2.0 极薄主控契约入口",
        )
    ]
    mcp_patches: list[McpPatchPlan] = []
    any_mcp_configured = False
    for adapter in adapters:
        managed.extend(adapter.plan_managed_files(project_root))
        if adapter.probe_drawio_mcp(project_root, os_rt).configured:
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
    return InstallPlan(
        project_root=str(project_root.resolve()),
        target_version=__version__,
        enabled_hosts=selected_hosts,
        machine_changes=_detect_machine_changes(os_rt),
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
    old_project = _load_existing_json_safe(root / ".workflow_loop/project.json")
    old_managed = _load_existing_managed_records(root)
    tx = _InstallTx(root=root)
    try:
        _write_managed_files(tx, plan, simulate_failure_at)
        mcp_records = _apply_writable_mcp_patches(tx, plan) if apply_mcp_patches else []
        _ensure_project_gitignore(tx)
        new_records = build_managed_records(
            root, plan.managed_files, plan.enabled_hosts, old_managed, mcp_records
        )
        _cleanup_removed_managed(tx, old_managed, new_records)
        _write_project_metadata(tx, plan, old_project, new_records)
        report = run_self_checks(root)
        if not report.passed:
            raise WorkflowError("INSTALL_SELF_CHECK_FAILED", "安装收尾四项自检未通过")
        return report
    except Exception:
        tx.rollback()
        raise


def _load_existing_json_safe(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {}
    try:
        return read_json_object(path)
    except WorkflowError:
        return {}


def _load_existing_managed_records(root: Path) -> list[dict[str, object]]:
    data = _load_existing_json_safe(root / ".workflow_loop/managed_files.json")
    raw = data.get("files")
    if not isinstance(raw, list):
        return []
    return [cast(dict[str, object], item) for item in raw if isinstance(item, dict)]


def _write_managed_files(tx: _InstallTx, plan: InstallPlan, simulate_failure_at: str) -> None:
    for spec in plan.managed_files:
        if simulate_failure_at and spec.rel_path == simulate_failure_at:
            raise OSError(f"模拟写入失败：{spec.rel_path}")
        target = resolve_in_root(tx.root, spec.rel_path)
        tx.backup(target)
        atomic_write_text(target, spec.content)


def _apply_writable_mcp_patches(tx: _InstallTx, plan: InstallPlan) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for patch in plan.mcp_patches:
        if not patch.writable:
            continue
        target = resolve_in_root(tx.root, patch.target_path)
        tx.backup(target)
        atomic_write_text(target, patch.snippet)
        records.append(
            {
                "rel_path": patch.target_path,
                "host_id": patch.host_id,
                "sha256": sha256_text(patch.snippet),
                "mode": "merged",
                "merge_kind": patch.merge_kind,
                "managed_keys": list(patch.managed_keys),
            }
        )
    return records


def _ensure_project_gitignore(tx: _InstallTx) -> None:
    gitignore = tx.root / ".gitignore"
    existing = gitignore.read_text(encoding="utf-8") if gitignore.is_file() else ""
    updated = render_updated_gitignore(existing)
    if updated == existing and gitignore.is_file():
        return
    tx.backup(gitignore)
    atomic_write_text(gitignore, updated)


def _cleanup_removed_managed(
    tx: _InstallTx,
    old_managed: list[dict[str, object]],
    new_records: list[dict[str, object]],
) -> None:
    new_paths = {str(rec.get("rel_path", "")) for rec in new_records}
    for old_rec in old_managed:
        rel = str(old_rec.get("rel_path", ""))
        if not rel or rel in new_paths:
            continue
        target = resolve_in_root(tx.root, rel)
        if target.is_file():
            tx.backup(target)
            cleanup_managed_record(tx.root, old_rec)


def _write_project_metadata(
    tx: _InstallTx,
    plan: InstallPlan,
    old_project: dict[str, object],
    managed_records: list[dict[str, object]],
) -> None:
    wf_dir = tx.root / ".workflow_loop"
    project_path, managed_path, active_path = (
        wf_dir / "project.json",
        wf_dir / "managed_files.json",
        wf_dir / "active_run.json",
    )
    for meta_file in (project_path, managed_path, active_path):
        tx.backup(meta_file)
    design_init = bool(
        old_project.get("design_initialized", old_project.get("project_design_initialized", False))
    )
    payload = ProjectConfig(
        schema_version=2,
        installed_version=plan.target_version,
        design_initialized=design_init,
        enabled_hosts=plan.enabled_hosts,
        drawio_mcp_mode=plan.drawio_mcp_mode,
        test_entry={},
    ).to_dict()
    if isinstance(old_project.get("test_entry"), dict):
        payload["test_entry"] = old_project["test_entry"]
    for key in _PRESERVED_LIST_KEYS:
        if key in old_project and isinstance(old_project[key], list):
            payload[key] = old_project[key]
    atomic_write_json(project_path, payload)
    atomic_write_json(managed_path, {"schema_version": 2, "files": managed_records})
    if not active_path.exists():
        atomic_write_json(active_path, {"active_run_id": None})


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
        if len(manifest.standard_files) < 5 or len(manifest.roles) < 11:
            items.append(
                _self_check_error(
                    "SELF_CHECK_PROMPTS_INCOMPLETE",
                    "prompts/manifest.json",
                    "5 份内置标准规范与 11 份角色模板",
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
    for rec in cast(list[dict[str, object]], data.get("files", [])):
        rel_path, expected_hash = str(rec.get("rel_path", "")), str(rec.get("sha256", ""))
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
