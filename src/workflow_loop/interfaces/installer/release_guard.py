"""Release version uniqueness guard and fail-fast step reporter."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from packaging.version import InvalidVersion, Version

from workflow_loop.core.errors import WorkflowError

_STABLE_VERSION_RE = re.compile(r"^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)$")


@dataclass(frozen=True, slots=True)
class ReleaseExecutionReport:
    """Honest step-by-step release report without force-push or remote rollback."""

    version: str
    tag: str
    completed_steps: tuple[str, ...]
    failed_step: str
    pending_steps: tuple[str, ...]
    error_detail: str = ""

    @property
    def succeeded(self) -> bool:
        """Return True when all release steps finished with no failed step."""
        return not self.failed_step


def validate_release_version(
    version: str,
    current_version: str,
    existing_tags: Sequence[str],
) -> str:
    """Validate semver format, strict upward progression, and unique release tags."""
    cleaned = version.strip()
    if _STABLE_VERSION_RE.fullmatch(cleaned) is None:
        raise WorkflowError("RELEASE_VERSION_INVALID", f"版本号必须为 X.Y.Z 格式：{version}")
    try:
        target_ver = Version(cleaned)
        current_ver = Version(current_version.strip())
    except InvalidVersion as exc:
        raise WorkflowError(
            "RELEASE_VERSION_INVALID",
            f"无法解析版本号：target={cleaned}, current={current_version}",
        ) from exc
    if target_ver == current_ver:
        raise WorkflowError(
            "RELEASE_VERSION_SAME", f"新版本号不能与当前版本 {current_version} 相同"
        )
    if target_ver < current_ver:
        raise WorkflowError(
            "RELEASE_VERSION_DOWNGRADE",
            f"新版本号 {cleaned} 不能低于当前版本 {current_version}，严禁降级发布",
            "请递增一个严格高于当前版本的稳定版本号",
        )
    tag = f"v{cleaned}"
    if tag in set(existing_tags):
        raise WorkflowError(
            "RELEASE_TAG_EXISTS",
            f"版本标签 {tag} 已存在，拒绝覆盖已有版本",
            "请递增一个新的稳定版本号，禁止强推覆盖历史标签",
        )
    return tag


def execute_release_steps(
    version: str,
    steps: Sequence[tuple[str, tuple[str, ...]]],
    root: Path,
    runner: Callable[[str, Sequence[str], Path], None],
) -> ReleaseExecutionReport:
    """Run release steps strictly in order; stop immediately on failure without remote rollback."""
    tag = f"v{version}"
    completed: list[str] = []
    for idx, (step_name, argv) in enumerate(steps):
        if any(flag in {"--force", "-f", "--force-with-lease"} for flag in argv):
            raise WorkflowError(
                "RELEASE_FORCE_FORBIDDEN", f"禁止在发布步骤 {step_name} 中强制推送或覆盖标签"
            )
        try:
            runner(step_name, argv, root)
        except Exception as exc:
            pending = tuple(name for name, _ in steps[idx + 1 :])
            return ReleaseExecutionReport(
                version=version,
                tag=tag,
                completed_steps=tuple(completed),
                failed_step=step_name,
                pending_steps=pending,
                error_detail=str(exc),
            )
        completed.append(step_name)
    return ReleaseExecutionReport(
        version=version,
        tag=tag,
        completed_steps=tuple(completed),
        failed_step="",
        pending_steps=(),
    )
