"""In-place dual baseline snapshots, traceless slice checkpoints, and real diff collector."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import (
    atomic_write_json,
    read_json_object,
    sha256_file,
    sha256_text,
)
from workflow_loop.core.ports import TreeDiff

DEFAULT_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".cache",
        ".workflow_loop",
        "node_modules",
        ".next",
        ".nuxt",
        ".svelte-kit",
        "dist",
        "build",
        "target",
        "out",
        "coverage",
        ".coverage",
        ".idea",
        ".DS_Store",
    }
)


def scan_workspace_files(
    project_root: Path,
    exclude_prefixes: tuple[str, ...] = (),
) -> dict[str, str]:
    """Scan all tracked workspace files and return sorted `{rel_path: sha256}` map."""
    root = project_root.resolve()
    result: dict[str, str] = {}
    for file_path in sorted(root.rglob("*")):
        if not file_path.is_file() or file_path.is_symlink():
            continue
        rel = file_path.relative_to(root).as_posix()
        if _is_ignored(rel, exclude_prefixes):
            continue
        result[rel] = sha256_file(file_path)
    return result


def _is_ignored(rel_path: str, exclude_prefixes: tuple[str, ...]) -> bool:
    parts = rel_path.split("/")
    if any(part in DEFAULT_IGNORED_DIRS for part in parts):
        return True
    return any(rel_path == p or rel_path.startswith(f"{p.rstrip('/')}/") for p in exclude_prefixes)


def digest_file_map(file_map: dict[str, str]) -> str:
    """Compute a deterministic SHA-256 digest over a sorted `{rel_path: sha256}` map."""
    lines = [f"{path}:{digest}" for path, digest in sorted(file_map.items())]
    return sha256_text("\n".join(lines))


class InPlaceBaselineVcs:
    """Manage immutable in-place baselines and traceless checkpoints without git commits."""

    def compute_tree_digest(
        self,
        project_root: Path,
        exclude_prefixes: tuple[str, ...] = (),
    ) -> str:
        """Compute deterministic content digest across current project tree."""
        return digest_file_map(scan_workspace_files(project_root, exclude_prefixes))

    def capture_baseline(self, project_root: Path, baseline_dir: Path) -> dict[str, str]:
        """Save immutable file manifest and raw byte backups into baseline_dir."""
        manifest_path = baseline_dir / "manifest.json"
        if manifest_path.is_file():
            existing = read_json_object(manifest_path)
            files_raw = cast(dict[str, object], existing.get("files", {}))
            return {str(k): str(v) for k, v in files_raw.items()}
        file_map = scan_workspace_files(project_root)
        blobs_dir = baseline_dir / "blobs"
        blobs_dir.mkdir(parents=True, exist_ok=True)
        for rel_path in file_map:
            src = project_root / rel_path
            dst = blobs_dir / rel_path
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        atomic_write_json(
            manifest_path,
            {"tree_digest": digest_file_map(file_map), "files": file_map},
        )
        return file_map

    def diff_since_baseline(
        self,
        project_root: Path,
        baseline_dir: Path,
        exclude_prefixes: tuple[str, ...] = (),
    ) -> TreeDiff:
        """Compute real added, modified, and deleted paths since a saved baseline."""
        manifest = read_json_object(baseline_dir / "manifest.json")
        base_files = {
            str(k): str(v) for k, v in cast(dict[str, object], manifest.get("files", {})).items()
        }
        filtered_base = {
            k: v for k, v in base_files.items() if not _is_ignored(k, exclude_prefixes)
        }
        current_files = scan_workspace_files(project_root, exclude_prefixes)
        added = tuple(sorted(set(current_files) - set(filtered_base)))
        deleted = tuple(sorted(set(filtered_base) - set(current_files)))
        modified = tuple(
            sorted(
                path
                for path in set(current_files) & set(filtered_base)
                if current_files[path] != filtered_base[path]
            )
        )
        return TreeDiff(
            added=added,
            modified=modified,
            deleted=deleted,
            code_digest=digest_file_map(current_files),
        )

    def save_checkpoint(self, project_root: Path, checkpoint_dir: Path) -> str:
        """Persist a traceless internal slice snapshot without creating any git commit."""
        if checkpoint_dir.exists():
            shutil.rmtree(checkpoint_dir)
        file_map = self.capture_baseline(project_root, checkpoint_dir)
        return digest_file_map(file_map)
