"""Isolated spike hygiene checks, conclusion verification, ledger, and controlled rerun."""

from __future__ import annotations

import shlex
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import (
    atomic_write_json,
    read_json_object,
    sha256_file,
    sha256_text,
)
from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity, WorkflowError
from workflow_loop.core.path_guard import normalize_rel_path, resolve_in_root
from workflow_loop.core.ports import ProcessPort
from workflow_loop.core.schema_validator import load_builtin_schema, validate_json_schema

_FORBIDDEN_NAMES = frozenset({".env", ".env.local", "id_rsa", "credentials.json", ".DS_Store"})
_FORBIDDEN_DIRS = frozenset(
    {"__pycache__", ".venv", ".pytest_cache", "node_modules", ".mypy_cache"}
)
_FORBIDDEN_SUFFIXES = frozenset({".log", ".tmp", ".pem", ".key", ".pyc", ".sqlite", ".db"})
_INLINE_EXEC_FLAGS = frozenset({"-c", "-e", "--eval", "--evaluate", "/c", "-command"})
_MAX_ASSET_BYTES = 2 * 1024 * 1024


def check_spike_hygiene(spike_dir: Path, project_root: Path) -> CheckReport:
    """Verify that an isolated spike directory contains no secrets, caches, logs, or blobs."""
    items: list[DiagnosticItem] = []
    if not spike_dir.is_dir():
        return CheckReport(check_name="spike_hygiene", items=())
    for entry in sorted(spike_dir.rglob("*")):
        rel = entry.relative_to(project_root).as_posix()
        if entry.is_dir() and entry.name in _FORBIDDEN_DIRS:
            items.append(_spike_err("SPIKE_FORBIDDEN_CACHE", rel, "不含运行缓存目录", entry.name))
            continue
        if not entry.is_file():
            continue
        if entry.name in _FORBIDDEN_NAMES or entry.suffix.lower() in _FORBIDDEN_SUFFIXES:
            items.append(_spike_err("SPIKE_FORBIDDEN_FILE", rel, "不含敏感凭据或日志", entry.name))
        elif entry.stat().st_size > _MAX_ASSET_BYTES:
            items.append(
                _spike_err(
                    "SPIKE_LARGE_BINARY",
                    rel,
                    f"单文件 ≤ {_MAX_ASSET_BYTES} 字节",
                    f"{entry.stat().st_size} 字节",
                )
            )
    return CheckReport(check_name="spike_hygiene", items=tuple(items))


def verify_spike_conclusion(
    project_root: Path,
    run_dir: Path,
    conclusion_path: Path,
    expected_ticket_id: str,
    spike_dir: Path,
    *,
    expected_spike_id: str = "",
    before_tree_digest: str = "",
    after_tree_digest: str = "",
) -> tuple[CheckReport, dict[str, object]]:
    """Verify spike isolation, identity, schema, ticket match, and hygiene; persist if reusable."""
    items: list[DiagnosticItem] = list(check_spike_hygiene(spike_dir, project_root).items)
    if before_tree_digest and after_tree_digest and before_tree_digest != after_tree_digest:
        items.append(
            _spike_err(
                "SPIKE_REPO_MUTATED",
                str(conclusion_path),
                "穿刺实验期间仓库正式文件零改动",
                f"目录指纹变更：{before_tree_digest[:12]} -> {after_tree_digest[:12]}",
            )
        )
    if not conclusion_path.is_file():
        items.append(
            _spike_err("SPIKE_CONCLUSION_MISSING", str(conclusion_path), "存在结论文件", "缺失")
        )
        return CheckReport(check_name="spike_conclusion", items=tuple(items)), {}
    data = read_json_object(conclusion_path)
    items.extend(
        validate_json_schema(data, load_builtin_schema("spike_conclusion.schema.json")).items
    )
    _check_spike_identity_fields(
        project_root, conclusion_path, spike_dir, data, expected_ticket_id, expected_spike_id, items
    )
    report = CheckReport(check_name="spike_conclusion", items=tuple(items))
    if report.passed and bool(data.get("reusable", False)):
        register_reusable_spikes(run_dir / "spikes.json", [data])
        register_reusable_spikes(project_root / ".workflow_loop/spikes_registry.json", [data])
    return report, data


def _check_spike_identity_fields(
    project_root: Path,
    conclusion_path: Path,
    spike_dir: Path,
    data: dict[str, object],
    expected_ticket_id: str,
    expected_spike_id: str,
    items: list[DiagnosticItem],
) -> None:
    if str(data.get("ticket_id", "")) != expected_ticket_id:
        items.append(
            _spike_err(
                "TICKET_MISMATCH",
                conclusion_path.name,
                expected_ticket_id,
                str(data.get("ticket_id", "")),
            )
        )
    target_spike_id = expected_spike_id or spike_dir.name
    actual_spike_id = str(data.get("spike_id", "")).strip()
    if actual_spike_id != target_spike_id:
        items.append(
            _spike_err(
                "SPIKE_ID_MISMATCH",
                conclusion_path.name,
                f"spike_id == {target_spike_id}",
                actual_spike_id or "<empty>",
            )
        )
    expected_rel = spike_dir.resolve().relative_to(project_root.resolve()).as_posix()
    actual_raw = str(data.get("asset_dir", "")).strip()
    actual_norm = _safe_norm_rel(actual_raw)
    if actual_norm != expected_rel:
        items.append(
            _spike_err(
                "SPIKE_ASSET_DIR_MISMATCH",
                conclusion_path.name,
                f"asset_dir == {expected_rel}",
                actual_raw or "<empty>",
            )
        )


def _safe_norm_rel(raw: str) -> str:
    if not raw:
        return ""
    try:
        return normalize_rel_path(raw)
    except WorkflowError:
        return raw


def register_reusable_spikes(ledger_path: Path, entries: list[dict[str, object]]) -> None:
    """Persist reusable spike entries preserving any previously registered assets."""
    existing: dict[str, dict[str, object]] = {}
    if ledger_path.is_file():
        data = read_json_object(ledger_path)
        for item in cast(list[dict[str, object]], data.get("spikes", [])):
            existing[str(item.get("spike_id", ""))] = item
    for entry in entries:
        existing[str(entry.get("spike_id", ""))] = entry
    ordered = [existing[k] for k in sorted(existing) if k]
    atomic_write_json(ledger_path, {"schema_version": 2, "spikes": ordered})


def load_spike_ledger(ledger_path: Path) -> tuple[dict[str, object], ...]:
    """Load registered reusable spike entries without modifying disk."""
    if not ledger_path.is_file():
        return ()
    data = read_json_object(ledger_path)
    return tuple(cast(list[dict[str, object]], data.get("spikes", [])))


def plan_spike_rerun(
    project_root: Path,
    run_dir: Path,
    spike_id: str,
    argv: tuple[str, ...],
) -> dict[str, object]:
    """Read-only preflight validating a historical reusable spike asset before rerunning."""
    root = project_root.resolve()
    asset = _locate_registered_spike(root, run_dir, spike_id)
    asset_rel = str(asset["asset_dir"])
    asset_dir = resolve_in_root(root, asset_rel)
    if not asset_dir.is_dir():
        raise WorkflowError("SPIKE_ASSET_MISSING", f"历史穿刺目录不存在：{asset_rel}")
    hygiene = check_spike_hygiene(asset_dir, root)
    if not hygiene.passed:
        raise WorkflowError("SPIKE_HYGIENE_FAILED", f"历史穿刺目录不洁净：{hygiene.to_dict()}")
    _validate_rerun_argv(argv)
    digest = _digest_directory(asset_dir)
    return {
        "spike_id": spike_id,
        "asset_dir": asset_rel,
        "argv": list(argv),
        "asset_sha256": digest,
        "requires_confirm": True,
        "next_cli": (
            f"workflow next --rerun-spike {spike_id} --confirm --json -- {shlex.join(argv)}"
        ),
    }


def execute_spike_rerun(
    project_root: Path,
    run_dir: Path,
    spike_id: str,
    argv: tuple[str, ...],
    process_port: ProcessPort,
    *,
    timeout_s: float = 600.0,
) -> dict[str, object]:
    """Execute a registered historical spike script from project root via shell-free argv."""
    root = project_root.resolve()
    plan = plan_spike_rerun(root, run_dir, spike_id, argv)
    asset_dir = resolve_in_root(root, str(plan["asset_dir"]))
    res = process_port.run(argv, root, timeout_s=timeout_s)
    after_digest = _digest_directory(asset_dir)
    passed = res.exit_code == 0 and not res.timed_out
    record: dict[str, object] = {
        "spike_id": spike_id,
        "asset_dir": plan["asset_dir"],
        "argv": list(argv),
        "passed": passed,
        "exit_code": res.exit_code,
        "timed_out": res.timed_out,
        "asset_sha256_before": plan["asset_sha256"],
        "asset_sha256_after": after_digest,
        "output_tail": (res.stdout + res.stderr)[-1000:],
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    atomic_write_json(run_dir / "spike_reruns" / f"{spike_id}.json", record)
    return record


def _locate_registered_spike(root: Path, run_dir: Path, spike_id: str) -> dict[str, object]:
    combined = (
        *load_spike_ledger(run_dir / "spikes.json"),
        *load_spike_ledger(root / ".workflow_loop/spikes_registry.json"),
    )
    for item in combined:
        if str(item.get("spike_id", "")) == spike_id:
            return item
    raise WorkflowError(
        "SPIKE_NOT_REGISTERED",
        f"未找到已登记的可复用穿刺项：{spike_id}",
        "请确认该穿刺项已登记在 spikes.json 或 spikes_registry.json 中",
    )


def _validate_rerun_argv(argv: tuple[str, ...]) -> None:
    if not argv or any(not token.strip() for token in argv):
        raise WorkflowError("SPIKE_ARGV_EMPTY", "重跑穿刺必须传入非空参数数组")
    if any(token in _INLINE_EXEC_FLAGS for token in argv):
        raise WorkflowError(
            "SPIKE_INLINE_EXEC_FORBIDDEN",
            "历史穿刺重跑禁止使用 -c / -e 等内联脚本参数，必须运行资产目录中的脚本文件",
        )


def _digest_directory(directory: Path) -> str:
    pairs = [
        f"{p.relative_to(directory).as_posix()}:{sha256_file(p)}"
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    ]
    return sha256_text("\n".join(pairs))


def _spike_err(code: str, location: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location} ({actual})",
        impact="隔离穿刺目录或结论校验未通过，阻断推进",
        next_action="清理违禁文件或补齐结论字段后重试",
    )
