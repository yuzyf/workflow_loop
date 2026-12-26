"""Whole-run abort four-list preflight, idempotent resume restore, and two-phase manual close."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from workflow_loop.adapters.vcs import scan_workspace_files
from workflow_loop.core.atomic_io import (
    atomic_write_json,
    read_json_object,
    sha256_file,
)
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import RunStatus, SessionState, StrategyId
from workflow_loop.core.path_guard import resolve_in_root
from workflow_loop.domains.ledger.closure import finalize_and_cleanup
from workflow_loop.domains.spike.manager import load_spike_ledger
from workflow_loop.engine.invalidation import NODE_ORDER
from workflow_loop.engine.session import append_journal, load_active_session, save_session


@dataclass(frozen=True, slots=True)
class AbortPreflight:
    """Four transparent inventories shown to the user before aborting a run."""

    restorable_old_files: tuple[str, ...]
    deletable_new_files: tuple[str, ...]
    missing_backup_files: tuple[str, ...]
    preserved_spikes: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Serialize four abort preflight lists."""
        return {
            "restorable_old_files": list(self.restorable_old_files),
            "deletable_new_files": list(self.deletable_new_files),
            "missing_backup_files": list(self.missing_backup_files),
            "preserved_spikes": list(self.preserved_spikes),
        }


def preview_abort(
    project_root: Path,
    exclude_user_paths: tuple[str, ...] = (),
) -> AbortPreflight:
    """Pure read-only preflight computing all 4 abort lists without modifying any file."""
    root = project_root.resolve()
    state = load_active_session(root)
    if state.strategy == StrategyId.LIGHT_TASK:
        return AbortPreflight((), (), (), ())
    run_dir = root / ".workflow_loop/runs" / state.run_id
    baseline_dir = run_dir / "baseline/start_baseline"
    manifest_path = baseline_dir / "manifest.json"
    if not manifest_path.is_file():
        return AbortPreflight(
            (), (), ("start_baseline 缺失",), _list_preserved_spikes(root, run_dir)
        )
    base_files = {
        str(k): str(v)
        for k, v in cast(
            dict[str, object], read_json_object(manifest_path).get("files", {})
        ).items()
    }
    current_files = scan_workspace_files(root)
    excluded = set(exclude_user_paths)
    restorable: list[str] = []
    missing_backup: list[str] = []
    deletable: list[str] = []
    for rel, base_hash in sorted(base_files.items()):
        if rel in excluded:
            continue
        if current_files.get(rel) != base_hash:
            if (baseline_dir / "blobs" / rel).is_file():
                restorable.append(rel)
            else:
                missing_backup.append(rel)
    for rel in sorted(set(current_files) - set(base_files)):
        if rel not in excluded:
            deletable.append(rel)
    return AbortPreflight(
        restorable_old_files=tuple(restorable),
        deletable_new_files=tuple(deletable),
        missing_backup_files=tuple(missing_backup),
        preserved_spikes=_list_preserved_spikes(root, run_dir),
    )


def apply_abort(
    project_root: Path,
    *,
    exclude_user_paths: tuple[str, ...] = (),
    simulate_fail_on: str = "",
) -> SessionState:
    """Execute idempotent file-by-file abort restore; resume only pending items after failure."""
    root = project_root.resolve()
    state = load_active_session(root)
    run_dir = root / ".workflow_loop/runs" / state.run_id
    if state.strategy == StrategyId.LIGHT_TASK:
        aborted = replace(state, status=RunStatus.ABORTED, active_ticket=None)
        save_session(root, aborted)
        return aborted
    manifest_file = run_dir / "abort_manifest.json"
    entries = _load_or_freeze_abort_manifest(root, manifest_file, exclude_user_paths)
    baseline_blobs = run_dir / "baseline/start_baseline/blobs"
    for item in entries:
        if item["status"] == "restored":
            continue
        rel = str(item["path"])
        item["status"] = "restoring"
        atomic_write_json(manifest_file, {"schema_version": 2, "items": entries})
        if simulate_fail_on and rel == simulate_fail_on:
            raise WorkflowError(
                "ABORT_RESTORE_INTERRUPTED", f"模拟恢复中断：{rel}，轮次保持进行中可重跑续还"
            )
        _restore_single_item(root, baseline_blobs, rel, str(item["action"]))
        item["status"] = "restored"
        atomic_write_json(manifest_file, {"schema_version": 2, "items": entries})
    finalize_and_cleanup(root, state.run_id)
    aborted = replace(state, status=RunStatus.ABORTED, active_ticket=None)
    save_session(root, aborted)
    append_journal(run_dir, "run_aborted", {"restored_count": len(entries)})
    return aborted


def _load_or_freeze_abort_manifest(
    root: Path,
    manifest_file: Path,
    exclude_user_paths: tuple[str, ...],
) -> list[dict[str, object]]:
    if manifest_file.is_file():
        raw = cast(list[dict[str, object]], read_json_object(manifest_file).get("items", []))
        return [dict(item) for item in raw]
    preflight = preview_abort(root, exclude_user_paths=exclude_user_paths)
    entries: list[dict[str, object]] = [
        {"path": p, "action": "restore", "status": "pending"}
        for p in preflight.restorable_old_files
    ]
    entries.extend(
        {"path": p, "action": "delete", "status": "pending"} for p in preflight.deletable_new_files
    )
    atomic_write_json(manifest_file, {"schema_version": 2, "items": entries})
    return entries


def _restore_single_item(root: Path, blobs_dir: Path, rel: str, action: str) -> None:
    target = resolve_in_root(root, rel)
    if action == "delete":
        if target.is_file():
            target.unlink()
        return
    src = blobs_dir / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, target)


def close_manual(
    project_root: Path,
    reason: str,
    *,
    code_design_note: str = "",
    simulate_cleanup_error: bool = False,
) -> SessionState:
    """Two-phase manual close after impl: record preparation, clean temp backups, keep code."""
    root = project_root.resolve()
    state = load_active_session(root)
    if state.strategy == StrategyId.LIGHT_TASK:
        raise WorkflowError("CLOSE_MANUAL_LIGHT_FORBIDDEN", "无需开发轻任务不支持研发人工收工入口")
    if not reason.strip():
        raise WorkflowError("CLOSE_MANUAL_REASON_EMPTY", "人工收工必须记录用户原话依据 --reason")
    if state.current_node not in NODE_ORDER or NODE_ORDER.index(
        state.current_node
    ) < NODE_ORDER.index("impl"):
        raise WorkflowError("CLOSE_MANUAL_TOO_EARLY", "仅在写码阶段之后才允许授权提前收工")
    run_dir = root / ".workflow_loop/runs" / state.run_id
    if (run_dir / "abort_manifest.json").is_file():
        raise WorkflowError("CLOSE_MANUAL_AFTER_ABORT", "整轮作废已开始，禁止改走人工收工")
    skipped = tuple(NODE_ORDER[NODE_ORDER.index(state.current_node) :])
    note_digest = _verify_optional_design_note(root, code_design_note)
    prepared = replace(
        state,
        closing_prepared=True,
        manual_close_reason=reason.strip(),
        skipped_stages=skipped,
    )
    save_session(root, prepared)
    append_journal(
        run_dir,
        "manual_close_prepared",
        {
            "reason": reason.strip(),
            "skipped_stages": list(skipped),
            "design_note_sha256": note_digest,
        },
    )
    finalize_and_cleanup(root, state.run_id, simulate_cleanup_error=simulate_cleanup_error)
    closed = replace(prepared, status=RunStatus.CLOSED_MANUALLY, active_ticket=None)
    save_session(root, closed)
    append_journal(run_dir, "manual_closed", {"reason": reason.strip()})
    return closed


def _verify_optional_design_note(root: Path, code_design_note: str) -> str:
    if not code_design_note.strip():
        return ""
    overview = root / "spec/tech/总架构.md"
    legacy = root / "spec/代码架构设计.md"
    target = overview if overview.is_file() else legacy
    if not target.is_file():
        raise WorkflowError("DESIGN_DOC_MISSING", "提供了人工同步说明但找不到可读架构设计文档")
    return sha256_file(target)


_CLEAN_DETECT_DIRS = ("spec", "acceptance", "qa", "impl", "bug")
_CLEAN_DETECT_FILES = ("需求交付追踪表.md",)


def guard_from_scratch_clean(root: Path, *, confirm_clean: bool, keep_spec: bool) -> None:
    """Enforce clean-confirmation or spec-inheritance rules before starting `from_scratch`."""
    if keep_spec:
        _validate_keep_spec(root, root / "spec")
        return
    existing = _collect_cleanable_artifacts(root)
    if existing and not confirm_clean:
        raise WorkflowError(
            "CLEAN_CONFIRM_REQUIRED",
            f"检测到旧设计或过程产物（共 {len(existing)} 份），未经 --confirm-clean 禁止删档："
            + "、".join(existing[:8]),
            "请先向用户展示待删清单并获授权后传 --confirm-clean，或传 --keep-spec 承接旧设计",
        )
    if existing and confirm_clean:
        for dirname in _CLEAN_DETECT_DIRS:
            if (root / dirname).is_dir():
                shutil.rmtree(root / dirname)
        for fname in _CLEAN_DETECT_FILES:
            if (root / fname).is_file():
                (root / fname).unlink()
        project_path = root / ".workflow_loop/project.json"
        if project_path.is_file():
            pdata = read_json_object(project_path)
            pdata["design_initialized"] = False
            atomic_write_json(project_path, pdata)


def _collect_cleanable_artifacts(root: Path) -> list[str]:
    found: list[str] = []
    for dirname in _CLEAN_DETECT_DIRS:
        target = root / dirname
        if target.is_dir():
            found.extend(
                sorted(p.relative_to(root).as_posix() for p in target.rglob("*") if p.is_file())
            )
    for fname in _CLEAN_DETECT_FILES:
        if (root / fname).is_file():
            found.append(fname)
    return found


def _validate_keep_spec(root: Path, spec_dir: Path) -> None:
    missing = [
        p.relative_to(root).as_posix()
        for p in (spec_dir / "产品总说明.md", spec_dir / "tech/总架构.md")
        if not p.is_file()
    ]
    if missing:
        raise WorkflowError("KEEP_SPEC_INCOMPLETE", f"承接旧设计失败，缺少必要文件：{missing}")
    legacy_dirs = [
        d for d in ("impl", "qa", "acceptance") if (root / d).is_dir() and any((root / d).iterdir())
    ]
    if legacy_dirs:
        raise WorkflowError(
            "KEEP_SPEC_LEGACY_PROCESS_DOCS",
            f"承接旧设计前存在散落旧过程文档目录：{legacy_dirs}",
            "请先清理旧过程目录或改用 --confirm-clean 清场",
        )


def _list_preserved_spikes(root: Path, run_dir: Path) -> tuple[str, ...]:
    ledger = load_spike_ledger(run_dir / "spikes.json")
    global_ledger = load_spike_ledger(root / ".workflow_loop/spikes_registry.json")
    dirs = {
        str(item.get("asset_dir", ""))
        for item in (*ledger, *global_ledger)
        if item.get("reusable", True)
    }
    return tuple(sorted(d for d in dirs if d))
