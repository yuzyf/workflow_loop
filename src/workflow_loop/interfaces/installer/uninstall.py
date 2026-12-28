"""Independent project-side and global-side uninstaller preserving user assets."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from workflow_loop.adapters.hosts.managed_merge import (
    cleanup_managed_record,
    infer_managed_mode_and_kind,
)
from workflow_loop.core.atomic_io import read_json_object
from workflow_loop.core.path_guard import resolve_in_root


@dataclass(frozen=True, slots=True)
class UninstallReport:
    """Outcome summary of project or global uninstall."""

    scope: str
    removed_paths: tuple[str, ...]
    preserved_note: str
    already_clean: bool
    cleaned_paths: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize uninstall report to JSON-ready mapping."""
        return {
            "scope": self.scope,
            "removed_paths": list(self.removed_paths),
            "cleaned_paths": list(self.cleaned_paths),
            "preserved_note": self.preserved_note,
            "already_clean": self.already_clean,
        }


def preview_uninstall_project(project_root: Path) -> dict[str, object]:
    """Read-only preview listing exact managed files to delete or strip and user assets kept."""
    root = project_root.resolve()
    wf_dir = root / ".workflow_loop"
    managed_path = wf_dir / "managed_files.json"
    will_remove: list[str] = []
    will_clean_merged: list[str] = []
    if managed_path.is_file():
        data = read_json_object(managed_path)
        for rec in cast(list[dict[str, object]], data.get("files", [])):
            rel = str(rec.get("rel_path", ""))
            if not rel or not resolve_in_root(root, rel).is_file():
                continue
            mode, _ = infer_managed_mode_and_kind(rec)
            if mode == "merged":
                will_clean_merged.append(rel)
            else:
                will_remove.append(rel)
    if wf_dir.exists():
        will_remove.append(".workflow_loop")
    return {
        "scope": "project",
        "requires_confirm": True,
        "will_remove": sorted(set(will_remove)),
        "will_clean_merged": sorted(set(will_clean_merged)),
        "preserved_note": "完整保留全部业务代码、测试代码、spec/ 设计文档与用户原有宿主配置项",
        "next_cli": "workflow maintain uninstall --confirm --json",
    }


def preview_uninstall_global(managed_bin_path: Path, managed_tool_dir: Path) -> dict[str, object]:
    """Read-only preview listing managed global paths to delete without scanning projects."""
    will_remove = [
        str(p)
        for p in (managed_bin_path, managed_tool_dir)
        if p.is_file() or p.is_symlink() or p.is_dir()
    ]
    return {
        "scope": "global",
        "requires_confirm": True,
        "will_remove": will_remove,
        "preserved_note": "未扫描任何其他项目，也未删除用户原有的 PATH 与宿主配置",
        "next_cli": "workflow maintain uninstall --global --confirm --json",
    }


def _clean_manifest_entries(root: Path, managed_path: Path) -> tuple[list[str], list[str]]:
    if not managed_path.is_file():
        return [], []
    removed: list[str] = []
    cleaned: list[str] = []
    data = read_json_object(managed_path)
    for rec in cast(list[dict[str, object]], data.get("files", [])):
        outcome = cleanup_managed_record(root, rec)
        if outcome.action == "deleted":
            removed.append(outcome.rel_path)
        elif outcome.action == "cleaned":
            cleaned.append(outcome.rel_path)
    return removed, cleaned


def uninstall_project(project_root: Path) -> UninstallReport:
    """Remove owned files, strip merged keys, and remove `.workflow_loop/` safely."""
    root = project_root.resolve()
    wf_dir = root / ".workflow_loop"
    removed, cleaned = _clean_manifest_entries(root, wf_dir / "managed_files.json")
    if wf_dir.exists():
        shutil.rmtree(wf_dir)
        removed.append(".workflow_loop")
    return UninstallReport(
        scope="project",
        removed_paths=tuple(sorted(set(removed))),
        cleaned_paths=tuple(sorted(set(cleaned))),
        preserved_note="完整保留全部业务代码、测试代码、spec/ 设计文档与用户原有宿主配置项",
        already_clean=len(removed) == 0 and len(cleaned) == 0,
    )


def uninstall_global(managed_bin_path: Path, managed_tool_dir: Path) -> UninstallReport:
    """Remove only managed global binary and tool directory without touching user PATH."""
    removed: list[str] = []
    if managed_bin_path.is_file() or managed_bin_path.is_symlink():
        managed_bin_path.unlink()
        removed.append(str(managed_bin_path))
    if managed_tool_dir.is_dir():
        shutil.rmtree(managed_tool_dir)
        removed.append(str(managed_tool_dir))
    return UninstallReport(
        scope="global",
        removed_paths=tuple(removed),
        preserved_note="未扫描任何其他项目，也未删除用户原有的 PATH 与宿主配置",
        already_clean=len(removed) == 0,
    )
