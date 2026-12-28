"""L1-L3 prompt manifest loader, YAML frontmatter parser, renderer, and digest tracker."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable
from typing import cast

from workflow_loop.core.atomic_io import sha256_text
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.project_rules import ROLE_STATIC_STANDARDS

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")


@dataclass(frozen=True, slots=True)
class PromptEntry:
    """Single prompt entry registered in `prompts/manifest.json`."""

    prompt_id: str
    path: str
    owner_role: str
    permission: str
    model_tier: str
    output_schema: str
    max_tokens_budget: int


@dataclass(frozen=True, slots=True)
class PromptManifest:
    """Parsed prompt manifest covering shared guards, standards, and role templates."""

    version: str
    shared_files: tuple[str, ...]
    standard_files: dict[str, str]
    host_files: dict[str, str]
    roles: dict[str, PromptEntry]


@dataclass(frozen=True, slots=True)
class RenderedWorkOrder:
    """Rendered prompt work order with integrity digest and token estimate."""

    prompt_id: str
    content: str
    prompt_sha256: str
    estimated_tokens: int


def _prompts_root() -> Traversable:
    return resources.files("workflow_loop.prompts")


def read_prompt_resource(rel_path: str) -> str:
    """Read UTF-8 text of a packaged prompt asset under `workflow_loop.prompts`."""
    current = _prompts_root()
    for part in rel_path.split("/"):
        if part:
            current = current.joinpath(part)
    try:
        return current.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:
        raise WorkflowError(
            "PROMPT_ASSET_MISSING",
            f"内置提示词文件缺失：{rel_path}",
            "请核对 src/workflow_loop/prompts/manifest.json 与内置资源目录",
        ) from exc


def parse_frontmatter(raw_text: str) -> tuple[dict[str, object], str]:
    """Parse lightweight YAML frontmatter block without third-party dependencies."""
    lines = raw_text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        raise WorkflowError("PROMPT_FRONTMATTER_MISSING", "角色提示词缺少 YAML 头部 ---")
    end_idx = _find_frontmatter_end(lines)
    meta = _parse_yaml_lines(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
    return meta, body


def _find_frontmatter_end(lines: list[str]) -> int:
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return idx
    raise WorkflowError("PROMPT_FRONTMATTER_UNCLOSED", "角色提示词 YAML 头部未闭合")


def _parse_yaml_lines(lines: list[str]) -> dict[str, object]:
    meta: dict[str, object] = {}
    current_list_key: str | None = None
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            items = cast(list[str], meta[current_list_key])
            items.append(stripped[2:].strip().strip('"').strip("'"))
            continue
        key, value = _split_yaml_kv(stripped)
        if value == "":
            meta[key] = []
            current_list_key = key
        else:
            meta[key] = _parse_scalar_or_inline_list(value)
            current_list_key = None
    return meta


def _split_yaml_kv(line: str) -> tuple[str, str]:
    if ":" not in line:
        raise WorkflowError("PROMPT_YAML_INVALID", f"非法 YAML 行：{line}")
    key, value = line.split(":", 1)
    cleaned_val = value.split(" #", 1)[0].strip()
    return key.strip(), cleaned_val


def _parse_scalar_or_inline_list(value: str) -> object:
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [part.strip().strip('"').strip("'") for part in inner.split(",")]
    if value.isdigit():
        return int(value)
    return value.strip('"').strip("'")


def estimate_tokens(text: str) -> int:
    """Estimate token footprint conservatively across CJK and ASCII text."""
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii_chars = len(text) - ascii_chars
    return max(1, (ascii_chars // 4) + non_ascii_chars)


def load_manifest() -> PromptManifest:
    """Load and parse `prompts/manifest.json` into immutable PromptManifest."""
    raw = json.loads(read_prompt_resource("manifest.json"))
    if not isinstance(raw, dict):
        raise WorkflowError("MANIFEST_INVALID", "prompts/manifest.json 顶层必须是对象")
    roles_raw = cast(list[dict[str, object]], raw.get("roles", []))
    role_map: dict[str, PromptEntry] = {}
    for item in roles_raw:
        entry = PromptEntry(
            prompt_id=str(item["prompt_id"]),
            path=str(item["path"]),
            owner_role=str(item["owner_role"]),
            permission=str(item["permission"]),
            model_tier=str(item["model_tier"]),
            output_schema=str(item["output_schema"]),
            max_tokens_budget=int(str(item["max_tokens_budget"])),
        )
        role_map[entry.prompt_id] = entry
    return PromptManifest(
        version=str(raw.get("version", "2.0.0")),
        shared_files=tuple(str(x) for x in cast(list[object], raw.get("shared", []))),
        standard_files={
            str(k): str(v) for k, v in cast(dict[str, object], raw.get("standards", {})).items()
        },
        host_files={
            str(k): str(v) for k, v in cast(dict[str, object], raw.get("host", {})).items()
        },
        roles=role_map,
    )


def load_standard_doc(standard_key: str) -> str:
    """Read one of the five built-in standard documents by logical key."""
    manifest = load_manifest()
    rel_path = manifest.standard_files.get(standard_key)
    if rel_path is None:
        raise WorkflowError(
            "STANDARD_NOT_FOUND",
            f"未找到内置标准规范：{standard_key}",
            f"可用规范：{', '.join(sorted(manifest.standard_files))}",
        )
    return read_prompt_resource(rel_path)


def load_host_template(host_key: str) -> str:
    """Read one of the built-in host templates (such as `generic_subagent`) by key."""
    manifest = load_manifest()
    rel_path = manifest.host_files.get(host_key)
    if rel_path is None:
        raise WorkflowError(
            "HOST_TEMPLATE_NOT_FOUND",
            f"未找到内置宿主模板：{host_key}",
            f"可用模板：{', '.join(sorted(manifest.host_files))}",
        )
    return read_prompt_resource(rel_path)


def render_work_order(
    prompt_id: str,
    variables: Mapping[str, str],
    extra_standards: tuple[str, ...] = (),
) -> RenderedWorkOrder:
    """Assemble L1 shared guards, optional standards, and one L3 role template."""
    manifest = load_manifest()
    entry = manifest.roles.get(prompt_id)
    if entry is None:
        raise WorkflowError("PROMPT_ID_UNKNOWN", f"未知角色模板：{prompt_id}")
    meta, body = parse_frontmatter(read_prompt_resource(entry.path))
    required_vars = [str(v) for v in cast(list[object], meta.get("required_vars", []))]
    missing = [name for name in required_vars if name not in variables or not variables[name]]
    if missing:
        raise WorkflowError(
            "PROMPT_VAR_MISSING",
            f"模板 {prompt_id} 缺少必填变量：{', '.join(missing)}",
            "请确保程序已从磁盘账本采集全部必需字段再渲染派活单",
        )
    includes = [str(inc) for inc in cast(list[object], meta.get("includes", []))]
    sections = [read_prompt_resource(inc).strip() for inc in includes]
    effective_standards = tuple(
        dict.fromkeys(extra_standards or ROLE_STATIC_STANDARDS.get(prompt_id, ()))
    )
    for std_key in effective_standards:
        sections.append(load_standard_doc(std_key).strip())
    rendered_body = _PLACEHOLDER_RE.sub(lambda m: variables.get(m.group(1), m.group(0)), body)
    leftover = _PLACEHOLDER_RE.findall(rendered_body)
    if leftover:
        raise WorkflowError(
            "PROMPT_PLACEHOLDER_LEFTOVER",
            f"模板 {prompt_id} 存在未替换占位符：{', '.join(sorted(set(leftover)))}",
        )
    sections.append(rendered_body.strip())
    full_text = "\n\n---\n\n".join(sections) + "\n"
    role_tokens = estimate_tokens(rendered_body)
    if role_tokens > entry.max_tokens_budget:
        raise WorkflowError(
            "PROMPT_BUDGET_EXCEEDED",
            f"模板 {prompt_id} 体积超预算：{role_tokens} > {entry.max_tokens_budget}",
        )
    return RenderedWorkOrder(
        prompt_id=prompt_id,
        content=full_text,
        prompt_sha256=sha256_text(full_text),
        estimated_tokens=role_tokens,
    )
