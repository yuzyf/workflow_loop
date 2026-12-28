"""In-place dual baseline snapshots, traceless slice checkpoints, and real diff collector."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import (
    atomic_write_json,
    read_json_object,
    sha256_file,
    sha256_text,
)
from workflow_loop.core.ports import TreeDiff
from workflow_loop.core.project_rules import TestPathPolicy, is_test_path, load_test_path_policy

DEFAULT_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".import_linter_cache",
        ".hypothesis",
        ".eggs",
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
        "htmlcov",
        ".coverage",
        ".idea",
        ".DS_Store",
        "Thumbs.db",
        ".eslintcache",
        ".stylelintcache",
        ".turbo",
        ".parcel-cache",
        ".vite",
        ".gradle",
    }
)

_IGNORED_SEGMENT_SUFFIXES: tuple[str, ...] = (
    ".egg-info",
    ".pyc",
    ".pyo",
    ".pyd",
    ".tsbuildinfo",
    ".swp",
    ".swo",
    ".tmp",
)

_IGNORED_SEGMENT_PREFIXES: tuple[str, ...] = (
    ".coverage.",
    "cmake-build-",
)


def _is_ignored_segment(segment: str) -> bool:
    return (
        segment in DEFAULT_IGNORED_DIRS
        or segment.endswith(_IGNORED_SEGMENT_SUFFIXES)
        or segment.startswith(_IGNORED_SEGMENT_PREFIXES)
    )


def _list_git_rel_paths(root: Path) -> list[str] | None:
    if not (root / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        decoded = proc.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return sorted({item for item in decoded.split("\x00") if item})


def _find_git_ignored_paths(root: Path, candidates: Sequence[str]) -> set[str]:
    if not candidates or not (root / ".git").exists():
        return set()
    payload = ("\x00".join(candidates) + "\x00").encode("utf-8")
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-z", "--stdin"],
            input=payload,
            capture_output=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if proc.returncode != 0:
        return set()
    try:
        decoded = proc.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return set()
    return {item for item in decoded.split("\x00") if item}


def _walk_workspace_rel_paths(root: Path) -> list[str]:
    rel_paths: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in sorted(dirnames) if not _is_ignored_segment(d)]
        current_dir = Path(dirpath)
        for filename in sorted(filenames):
            rel_paths.append((current_dir / filename).relative_to(root).as_posix())
    return sorted(rel_paths)


def scan_workspace_files(
    project_root: Path,
    exclude_prefixes: tuple[str, ...] = (),
    *,
    exclude_tests: bool = False,
) -> dict[str, str]:
    """Scan all tracked workspace files and return sorted `{rel_path: sha256}` map."""
    root = project_root.resolve()
    rel_paths = _list_git_rel_paths(root)
    if rel_paths is None:
        rel_paths = _walk_workspace_rel_paths(root)
    test_policy = _resolve_test_exclusion(root, exclude_prefixes, exclude_tests)
    result: dict[str, str] = {}
    for rel in rel_paths:
        if _is_ignored(rel, exclude_prefixes, test_policy):
            continue
        file_path = root / rel
        if not file_path.is_file() or file_path.is_symlink():
            continue
        result[rel] = sha256_file(file_path)
    return result


def _resolve_test_exclusion(
    root: Path,
    exclude_prefixes: tuple[str, ...],
    exclude_tests: bool,
) -> TestPathPolicy | None:
    if exclude_tests or any(p.strip().strip("/") == "tests" for p in exclude_prefixes):
        return load_test_path_policy(root)
    return None


def _is_ignored(
    rel_path: str,
    exclude_prefixes: tuple[str, ...],
    test_policy: TestPathPolicy | None = None,
) -> bool:
    parts = rel_path.split("/")
    if any(_is_ignored_segment(part) for part in parts):
        return True
    if test_policy is not None and is_test_path(rel_path, test_policy):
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
        *,
        exclude_tests: bool = False,
    ) -> str:
        """Compute deterministic content digest across current project tree."""
        return digest_file_map(
            scan_workspace_files(project_root, exclude_prefixes, exclude_tests=exclude_tests)
        )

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
        root = project_root.resolve()
        manifest = read_json_object(baseline_dir / "manifest.json")
        base_files = {
            str(k): str(v) for k, v in cast(dict[str, object], manifest.get("files", {})).items()
        }
        test_policy = _resolve_test_exclusion(root, exclude_prefixes, False)
        filtered_base = {
            k: v for k, v in base_files.items() if not _is_ignored(k, exclude_prefixes, test_policy)
        }
        current_files = scan_workspace_files(root, exclude_prefixes)
        added = tuple(sorted(set(current_files) - set(filtered_base)))
        missing_paths = sorted(set(filtered_base) - set(current_files))
        git_ignored = _find_git_ignored_paths(root, missing_paths)
        deleted = tuple(path for path in missing_paths if path not in git_ignored)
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
