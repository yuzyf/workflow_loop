"""Path normalization, null-byte/Windows-reserved checks, and project-root escape guard."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from workflow_loop.core.errors import WorkflowError

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{n}" for n in range(1, 10)),
        *(f"LPT{n}" for n in range(1, 10)),
    }
)


def normalize_rel_path(raw_path: str) -> str:
    """Normalize a relative path to forward slashes and block escapes or reserved names."""
    if "\x00" in raw_path:
        raise WorkflowError(
            "PATH_NULL_BYTE",
            f"路径包含非法空字节：{raw_path!r}",
            "请提供合法的项目内相对路径",
        )
    cleaned = raw_path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned:
        raise WorkflowError("PATH_EMPTY", "路径不能为空", "请提供项目根内的有效相对路径")
    if cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        raise WorkflowError(
            "PATH_ABSOLUTE_FORBIDDEN",
            f"不允许使用绝对路径：{raw_path}",
            "请改用相对项目根目录的相对路径",
        )
    parts = PurePosixPath(cleaned).parts
    if ".." in parts:
        raise WorkflowError(
            "PATH_ESCAPE_FORBIDDEN",
            f"路径越界（包含 ..）：{raw_path}",
            "所有文件操作必须限制在当前项目根目录以内",
        )
    _check_windows_reserved_segments(parts, raw_path)
    return PurePosixPath(*parts).as_posix()


def _check_windows_reserved_segments(parts: tuple[str, ...], raw_path: str) -> None:
    for seg in parts:
        stem = seg.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            raise WorkflowError(
                "PATH_WINDOWS_RESERVED",
                f"路径包含 Windows 保留设备名：{raw_path}",
                "请更换文件名，避免在原生 Windows 环境下创建失败",
            )


def is_path_within(project_root: Path, target: Path) -> bool:
    """Return True when resolved target lies inside resolved project root."""
    root_resolved = project_root.resolve()
    target_resolved = target.resolve()
    return target_resolved == root_resolved or root_resolved in target_resolved.parents


def resolve_in_root(project_root: Path, rel_path: str) -> Path:
    """Resolve relative path inside project_root and reject symlink escapes."""
    normalized = normalize_rel_path(rel_path)
    resolved = (project_root / normalized).resolve()
    if not is_path_within(project_root, resolved):
        raise WorkflowError(
            "PATH_SYMLINK_ESCAPE",
            f"目标路径越出项目根目录：{rel_path}",
            "请勿通过符号链接读写项目根目录外的文件",
        )
    return resolved
