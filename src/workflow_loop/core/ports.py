"""Abstract external ports isolating L1/L3/L4 from OS, processes, and VCS."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ProcessResult:
    """Immutable outcome of a single shell-free argv process invocation."""

    argv: tuple[str, ...]
    cwd: str
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: int


@dataclass(frozen=True, slots=True)
class TreeDiff:
    """Real filesystem delta captured between a baseline snapshot and current tree."""

    added: tuple[str, ...]
    modified: tuple[str, ...]
    deleted: tuple[str, ...]
    code_digest: str

    @property
    def all_changed(self) -> tuple[str, ...]:
        """Return sorted union of added, modified, and deleted relative paths."""
        return tuple(sorted(set(self.added) | set(self.modified) | set(self.deleted)))

    @property
    def is_empty(self) -> bool:
        """Return True when no tracked paths differ."""
        return not (self.added or self.modified or self.deleted)


class OsRuntimePort(Protocol):
    """Port abstracting OS identity, executable lookup, and process-tree cleanup."""

    def platform_key(self) -> str:
        """Return normalized platform key: darwin, linux, or windows."""
        ...

    def home_dir(self) -> Path:
        """Return current user home directory."""
        ...

    def which(self, executable: str) -> str | None:
        """Resolve executable on PATH without invoking a shell."""
        ...

    def env(self) -> Mapping[str, str]:
        """Return read-only snapshot of environment variables."""
        ...


class ProcessPort(Protocol):
    """Port running external commands strictly via argv without shell interpolation."""

    def run(
        self,
        argv: Sequence[str],
        cwd: Path,
        *,
        timeout_s: float = 600.0,
        env_overrides: Mapping[str, str] | None = None,
    ) -> ProcessResult:
        """Execute argv in an isolated process group and terminate tree on timeout."""
        ...


class VcsPort(Protocol):
    """Port managing in-place dual baselines, slice checkpoints, and tree diffs."""

    def compute_tree_digest(
        self,
        project_root: Path,
        exclude_prefixes: tuple[str, ...] = (),
        *,
        exclude_tests: bool = False,
    ) -> str:
        """Compute deterministic content digest across project files."""
        ...

    def capture_baseline(self, project_root: Path, baseline_dir: Path) -> dict[str, str]:
        """Capture immutable in-place baseline file manifest and byte backups."""
        ...

    def diff_since_baseline(
        self,
        project_root: Path,
        baseline_dir: Path,
        exclude_prefixes: tuple[str, ...] = (),
    ) -> TreeDiff:
        """Compare current project workspace against a saved baseline snapshot."""
        ...

    def save_checkpoint(self, project_root: Path, checkpoint_dir: Path) -> str:
        """Save traceless internal slice snapshot without creating a git commit."""
        ...
