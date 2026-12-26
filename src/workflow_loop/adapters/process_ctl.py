"""Shell-free argv subprocess runner delegating OS isolation to the OS dispatcher."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from workflow_loop.adapters.os_runtime import OsAdapter, get_os_adapter
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.ports import ProcessResult

_FORBIDDEN_SHELL_TOKENS = frozenset({"&&", "||", ";", "|", ">", ">>", "<"})


def validate_safe_argv(argv: Sequence[str]) -> tuple[str, ...]:
    """Validate that argv is a non-empty direct command array without shell chaining."""
    args = tuple(str(item) for item in argv if str(item) != "")
    if not args:
        raise WorkflowError("ARGV_EMPTY", "执行命令参数数组不能为空", "请提供明确可执行文件与参数")
    for token in args:
        if token in _FORBIDDEN_SHELL_TOKENS:
            raise WorkflowError(
                "ARGV_SHELL_CHAIN_FORBIDDEN",
                f"禁止在参数数组中拼接 Shell 操作符：{token}",
                "请使用直接可执行的单命令参数数组，禁止管道与分号串联",
            )
    return args


class SubprocessRunner:
    """Execute commands directly via argv using the active OS adapter's isolation policy."""

    def __init__(self, os_adapter: OsAdapter | None = None) -> None:
        self._os = os_adapter or get_os_adapter()

    def run(
        self,
        argv: Sequence[str],
        cwd: Path,
        *,
        timeout_s: float = 600.0,
        env_overrides: Mapping[str, str] | None = None,
    ) -> ProcessResult:
        """Run argv with shell=False, UTF-8 replace tolerance, and OS process-tree cleanup."""
        safe_argv = validate_safe_argv(argv)
        resolved_argv = [self._os.resolve_executable(safe_argv[0], cwd), *safe_argv[1:]]
        run_env = dict(os.environ)
        run_env["PWD"] = str(cwd.resolve())
        if env_overrides:
            run_env.update(env_overrides)
        policy = self._os.spawn_policy()
        started = time.monotonic()
        try:
            proc = subprocess.Popen(
                resolved_argv,
                cwd=str(cwd),
                env=run_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding=policy.encoding,
                errors=policy.errors,
                shell=False,
                creationflags=policy.creationflags,
                start_new_session=policy.start_new_session,
            )
        except OSError as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            return ProcessResult(
                argv=safe_argv,
                cwd=str(cwd),
                exit_code=127,
                stdout="",
                stderr=str(exc),
                timed_out=False,
                duration_ms=elapsed,
            )
        return _collect_process_outcome(proc, safe_argv, cwd, timeout_s, started, self._os)


def _collect_process_outcome(
    proc: subprocess.Popen[str],
    safe_argv: tuple[str, ...],
    cwd: Path,
    timeout_s: float,
    started: float,
    os_adapter: OsAdapter,
) -> ProcessResult:
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
        timed_out = False
        exit_code = int(proc.returncode or 0)
    except subprocess.TimeoutExpired:
        os_adapter.terminate_process_tree(proc.pid)
        stdout_raw, stderr_raw = proc.communicate()
        stdout = stdout_raw or ""
        stderr = (stderr_raw or "") + f"\n命令执行超时（>{timeout_s}s），已强制清理整个进程树。"
        timed_out = True
        exit_code = 124
    elapsed = int((time.monotonic() - started) * 1000)
    return ProcessResult(
        argv=safe_argv,
        cwd=str(cwd),
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
        duration_ms=elapsed,
    )
