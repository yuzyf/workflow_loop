"""Shared non-destructive merge, strip, cleanup, and `.gitignore` helpers for host configs."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from workflow_loop.adapters.hosts.protocol import ManagedFileSpec, safe_load_json_dict
from workflow_loop.core.atomic_io import atomic_write_text, sha256_file, sha256_text
from workflow_loop.core.path_guard import resolve_in_root

V2_GITIGNORE_ENTRIES: tuple[str, ...] = (
    ".workflow_loop/runs/",
    ".workflow_loop/active_run.json",
    ".workflow_loop/.state.lock",
    ".workflow_loop/scratch/",
    ".workflow_loop/manual-close-backups/",
)

MCP_MERGE_KINDS: frozenset[str] = frozenset(
    {"mcp_json_drawio", "opencode_mcp_drawio", "codex_toml_drawio"}
)

_KNOWN_MERGED_PATHS: dict[str, str] = {
    ".agents/hooks.json": "antigravity_hooks",
    ".claude/settings.json": "claude_settings_hooks",
    ".codex/hooks.json": "codex_hooks",
    ".mcp.json": "mcp_json_drawio",
    "opencode.json": "opencode_mcp_drawio",
    ".codex/config.toml": "codex_toml_drawio",
}

_TOML_TABLE_RE = re.compile(r"^\s*(?:\[\[[^\]]+\]\]|\[[^\]]+\])\s*(?:#.*)?$")
_CODEX_DRAWIO_HEADER_RE = re.compile(r"^\s*\[mcp_servers\.drawio\]\s*(?:#.*)?$")


@dataclass(frozen=True, slots=True)
class CleanupOutcome:
    """Outcome of removing or stripping a single managed file entry."""

    rel_path: str
    action: str  # "deleted" | "cleaned" | "unchanged"


def render_updated_gitignore(existing_text: str) -> str:
    """Append missing v2.0 runtime ignore entries idempotently without disturbing user rules."""
    existing_lines = existing_text.splitlines()
    present = {line.strip() for line in existing_lines}
    missing = [entry for entry in V2_GITIGNORE_ENTRIES if entry not in present]
    if not missing:
        if existing_text and not existing_text.endswith("\n"):
            return existing_text + "\n"
        return existing_text
    result_lines = list(existing_lines)
    if result_lines and result_lines[-1].strip():
        result_lines.append("")
    if "# Workflow Loop v2.0 runtime" not in present:
        result_lines.append("# Workflow Loop v2.0 runtime")
    result_lines.extend(missing)
    return "\n".join(result_lines) + "\n"


def is_workflow_hook_entry(entry: object, host_id: str) -> bool:
    """Return True when a hook handler or matcher group belongs to workflow-loop for host_id."""
    if not isinstance(entry, dict):
        return False
    mapping = cast(dict[str, object], entry)
    if _command_matches_workflow(mapping.get("command"), host_id):
        return True
    nested = mapping.get("hooks")
    if isinstance(nested, list) and nested:
        return all(is_workflow_hook_entry(item, host_id) for item in nested)
    return False


def _command_matches_workflow(cmd: object, host_id: str) -> bool:
    if isinstance(cmd, str):
        return "workflow _hook " in cmd and f"--host {host_id}" in cmd
    if isinstance(cmd, list):
        tokens = [str(tok) for tok in cmd]
        return tokens[:2] == ["workflow", "_hook"] and host_id in tokens
    return False


def build_hook_group_entry(command: str, matcher: str = "*") -> dict[str, object]:
    """Build a matcher+hooks grouped command hook entry shared across native hook hosts."""
    return {
        "matcher": matcher,
        "hooks": [{"type": "command", "command": command}],
    }


def merge_hook_event_entries(
    existing_raw: object,
    host_id: str,
    new_entry: dict[str, object],
) -> list[object]:
    """Keep all user entries in order while deduplicating and appending our hook entry."""
    kept = strip_hook_event_entries(existing_raw, host_id)
    kept.append(new_entry)
    return kept


def strip_hook_event_entries(existing_raw: object, host_id: str) -> list[object]:
    """Remove only workflow-loop hook entries for host_id while preserving user items."""
    if not isinstance(existing_raw, list):
        return []
    return [item for item in existing_raw if not is_workflow_hook_entry(item, host_id)]


def infer_managed_mode_and_kind(rec: dict[str, object]) -> tuple[str, str]:
    """Resolve managed file mode and merge_kind with backward compatibility for legacy manifests."""
    rel_path = str(rec.get("rel_path", ""))
    raw_mode = str(rec.get("mode", "")).strip()
    raw_kind = str(rec.get("merge_kind", "")).strip()
    if raw_mode == "merged":
        return "merged", raw_kind or _KNOWN_MERGED_PATHS.get(rel_path, "")
    if raw_mode == "owned":
        return "owned", ""
    inferred = _KNOWN_MERGED_PATHS.get(rel_path, "")
    if inferred:
        return "merged", inferred
    return "owned", ""


def prune_empty_parents(directory: Path, stop_at: Path) -> None:
    """Remove empty parent directories upward without ever deleting stop_at."""
    current = directory
    stop_resolved = stop_at.resolve()
    while current.resolve() != stop_resolved and current.exists():
        if any(current.iterdir()):
            return
        current.rmdir()
        current = current.parent


def _strip_antigravity_hooks(data: dict[str, object]) -> bool:
    changed = False
    for key in ("workflow-loop", "workflow_loop_pre_tool", "workflow_loop_stop_guard"):
        if key in data:
            del data[key]
            changed = True
    return changed


def _strip_claude_settings_hooks(data: dict[str, object]) -> bool:
    raw_hooks = data.get("hooks")
    if not isinstance(raw_hooks, dict):
        return False
    hooks = dict(cast(dict[str, object], raw_hooks))
    changed = _strip_event_map(hooks, "claude_code")
    if not changed:
        return False
    if hooks:
        data["hooks"] = hooks
    else:
        data.pop("hooks", None)
    return True


def _strip_codex_hooks(data: dict[str, object]) -> bool:
    return _strip_event_map(data, "codex")


def _strip_event_map(mapping: dict[str, object], host_id: str) -> bool:
    changed = False
    for event_name in ("PreToolUse", "Stop"):
        if event_name not in mapping or not isinstance(mapping[event_name], list):
            continue
        original = cast(list[object], mapping[event_name])
        kept = strip_hook_event_entries(original, host_id)
        if len(kept) == len(original):
            continue
        changed = True
        if kept:
            mapping[event_name] = kept
        else:
            del mapping[event_name]
    return changed


def _strip_nested_key(data: dict[str, object], parent_key: str, child_key: str) -> bool:
    raw_parent = data.get(parent_key)
    if not isinstance(raw_parent, dict):
        return False
    parent = dict(cast(dict[str, object], raw_parent))
    if child_key not in parent:
        return False
    del parent[child_key]
    if parent:
        data[parent_key] = parent
    else:
        data.pop(parent_key, None)
    return True


def _strip_mcp_json_drawio(data: dict[str, object]) -> bool:
    return _strip_nested_key(data, "mcpServers", "drawio")


def _strip_opencode_mcp_drawio(data: dict[str, object]) -> bool:
    return _strip_nested_key(data, "mcp", "drawio")


_JSON_STRIPPERS: dict[str, Callable[[dict[str, object]], bool]] = {
    "antigravity_hooks": _strip_antigravity_hooks,
    "claude_settings_hooks": _strip_claude_settings_hooks,
    "codex_hooks": _strip_codex_hooks,
    "mcp_json_drawio": _strip_mcp_json_drawio,
    "opencode_mcp_drawio": _strip_opencode_mcp_drawio,
}


def strip_codex_toml_drawio(text: str) -> tuple[str, bool]:
    """Remove only the `[mcp_servers.drawio]` section from `.codex/config.toml`."""
    kept: list[str] = []
    in_drawio = False
    removed = False
    for line in text.splitlines():
        if _CODEX_DRAWIO_HEADER_RE.match(line):
            in_drawio = True
            removed = True
            continue
        if in_drawio and _TOML_TABLE_RE.match(line):
            in_drawio = False
        if not in_drawio:
            kept.append(line)
    if not removed:
        return text, False
    cleaned = "\n".join(kept).strip()
    return (cleaned + "\n") if cleaned else "", True


def _cleanup_json_merged(
    root: Path, target: Path, rel_path: str, merge_kind: str
) -> CleanupOutcome:
    stripper = _JSON_STRIPPERS.get(merge_kind)
    if stripper is None:
        return CleanupOutcome(rel_path=rel_path, action="unchanged")
    data, _ = safe_load_json_dict(target)
    if data is None:
        return CleanupOutcome(rel_path=rel_path, action="unchanged")
    if not stripper(data):
        return CleanupOutcome(rel_path=rel_path, action="unchanged")
    if not data:
        target.unlink()
        prune_empty_parents(target.parent, root)
        return CleanupOutcome(rel_path=rel_path, action="deleted")
    atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return CleanupOutcome(rel_path=rel_path, action="cleaned")


def _cleanup_toml_merged(root: Path, target: Path, rel_path: str) -> CleanupOutcome:
    try:
        original = target.read_text(encoding="utf-8")
    except OSError:
        return CleanupOutcome(rel_path=rel_path, action="unchanged")
    cleaned, changed = strip_codex_toml_drawio(original)
    if not changed:
        return CleanupOutcome(rel_path=rel_path, action="unchanged")
    if not cleaned:
        target.unlink()
        prune_empty_parents(target.parent, root)
        return CleanupOutcome(rel_path=rel_path, action="deleted")
    atomic_write_text(target, cleaned)
    return CleanupOutcome(rel_path=rel_path, action="cleaned")


def build_managed_records(
    root: Path,
    managed_files: tuple[ManagedFileSpec, ...],
    enabled_hosts: tuple[str, ...],
    old_managed: list[dict[str, object]],
    mcp_records: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Build deterministic managed_files.json entries preserving active-host MCP records."""
    records: list[dict[str, object]] = [
        {
            "rel_path": spec.rel_path,
            "host_id": spec.host_id,
            "sha256": sha256_text(spec.content),
            "mode": spec.mode,
            "merge_kind": spec.merge_kind,
            "managed_keys": list(spec.managed_keys),
        }
        for spec in managed_files
    ]
    seen_paths = {str(rec["rel_path"]) for rec in records}
    for rec in mcp_records:
        rel = str(rec["rel_path"])
        if rel not in seen_paths:
            records.append(rec)
            seen_paths.add(rel)
    _carry_forward_mcp_records(root, set(enabled_hosts), old_managed, records, seen_paths)
    return records


def _carry_forward_mcp_records(
    root: Path,
    enabled_hosts: set[str],
    old_managed: list[dict[str, object]],
    records: list[dict[str, object]],
    seen_paths: set[str],
) -> None:
    for old_rec in old_managed:
        rel = str(old_rec.get("rel_path", ""))
        host_id = str(old_rec.get("host_id", ""))
        merge_kind = str(old_rec.get("merge_kind", ""))
        if rel in seen_paths or host_id not in enabled_hosts or merge_kind not in MCP_MERGE_KINDS:
            continue
        target = resolve_in_root(root, rel)
        if not target.is_file():
            continue
        carried = dict(old_rec)
        carried["sha256"] = sha256_file(target)
        records.append(carried)
        seen_paths.add(rel)


def cleanup_managed_record(project_root: Path, rec: dict[str, object]) -> CleanupOutcome:
    """Safely delete an owned managed file or strip injected keys from a merged user config."""
    rel_path = str(rec.get("rel_path", ""))
    if not rel_path:
        return CleanupOutcome(rel_path="", action="unchanged")
    root = project_root.resolve()
    target = resolve_in_root(root, rel_path)
    if not target.is_file():
        return CleanupOutcome(rel_path=rel_path, action="unchanged")
    mode, merge_kind = infer_managed_mode_and_kind(rec)
    if mode == "owned":
        target.unlink()
        prune_empty_parents(target.parent, root)
        return CleanupOutcome(rel_path=rel_path, action="deleted")
    if merge_kind == "codex_toml_drawio":
        return _cleanup_toml_merged(root, target, rel_path)
    return _cleanup_json_merged(root, target, rel_path, merge_kind)
