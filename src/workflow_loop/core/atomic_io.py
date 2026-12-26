"""Atomic filesystem writes, retry-safe replace, strict JSON parsing, and stale-aware locks."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from workflow_loop.core.errors import WorkflowError

_REPLACE_MAX_ATTEMPTS = 4
_REPLACE_RETRY_DELAY_S = 0.02


def sha256_bytes(data: bytes) -> str:
    """Return lowercase hex SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    """Return lowercase hex SHA-256 digest of UTF-8 text."""
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Path) -> str:
    """Return lowercase hex SHA-256 digest of a file's raw bytes."""
    return sha256_bytes(path.read_bytes())


def _replace_with_retry(src: Path, dst: Path) -> None:
    for attempt in range(_REPLACE_MAX_ATTEMPTS):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= _REPLACE_MAX_ATTEMPTS:
                raise
            time.sleep(_REPLACE_RETRY_DELAY_S)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write raw bytes via same-directory temp file with transient lock retries."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def atomic_write_text(path: Path, text: str) -> None:
    """Atomically write UTF-8 text using temporary file replacement."""
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: Path, payload: object) -> None:
    """Atomically serialize payload as deterministic UTF-8 JSON."""
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write_text(path, serialized)


def read_json_object(path: Path) -> dict[str, object]:
    """Read and strictly validate that a JSON file contains a top-level object."""
    if not path.is_file():
        raise WorkflowError("FILE_NOT_FOUND", f"找不到 JSON 文件：{path}", "请确认文件路径已生成")
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkflowError(
            "JSON_CORRUPT",
            f"JSON 文件损坏无法解析：{path} ({exc})",
            "请检查该文件格式或从基线恢复，不要当作空闲状态忽略",
        ) from exc
    if not isinstance(parsed, dict):
        raise WorkflowError(
            "JSON_NOT_OBJECT",
            f"JSON 顶层必须是对象：{path}",
            "请修正为合法 JSON 对象结构",
        )
    return {str(key): value for key, value in parsed.items()}


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _reclaim_stale_lock(lock_path: Path) -> bool:
    try:
        raw = lock_path.read_text(encoding="ascii").strip()
        pid = int(raw)
    except (OSError, ValueError):
        return False
    if _is_pid_alive(pid):
        return False
    try:
        lock_path.unlink()
        return True
    except OSError:
        return False


@contextmanager
def file_lock(lock_path: Path, timeout_s: float = 5.0) -> Iterator[None]:
    """Acquire an exclusive lock file atomically via O_CREAT|O_EXCL with dead-PID recovery."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_s
    acquired_fd: int | None = None
    while acquired_fd is None:
        try:
            acquired_fd = os.open(
                str(lock_path),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
            os.write(acquired_fd, f"{os.getpid()}\n".encode("ascii"))
            os.close(acquired_fd)
        except FileExistsError as exc:
            if _reclaim_stale_lock(lock_path):
                continue
            if time.monotonic() >= deadline:
                raise WorkflowError(
                    "LOCK_TIMEOUT",
                    f"等待状态锁超时：{lock_path}",
                    "请确认没有并发工作流命令正在运行，必要时清理陈旧锁文件后重试",
                ) from exc
            time.sleep(0.05)
    try:
        yield
    finally:
        if lock_path.exists():
            lock_path.unlink()
