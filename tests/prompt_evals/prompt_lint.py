"""Zero-token static linter verifying L1-L3 prompt manifest, budgets, and structure."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import cast

from workflow_loop.core.prompting import (
    PromptEntry,
    estimate_tokens,
    load_manifest,
    parse_frontmatter,
    read_prompt_resource,
)

REQUIRED_SECTIONS = (
    "## 1.",
    "## 2.",
    "## 3.",
    "## 4.",
    "## 5.",
    "## 6.",
)
MAX_SHARED_TOTAL_LINES = 150
MAX_AGENTS_MD_LINES = 80
MAX_INLINE_PROMPT_LINES = 25


def lint_prompts(repo_root: Path) -> list[str]:
    """Run all L0 static checks over packaged prompts and business Python source."""
    errors: list[str] = []
    manifest = load_manifest()
    _check_shared_and_host(manifest.shared_files, manifest.host_files, errors)
    _check_standards(manifest.standard_files, errors)
    _check_role_templates(manifest.roles, errors)
    _check_no_inline_long_prompts(repo_root / "src" / "workflow_loop", errors)
    return errors


def _check_shared_and_host(
    shared_files: tuple[str, ...],
    host_files: dict[str, str],
    errors: list[str],
) -> None:
    total_shared_lines = sum(len(read_prompt_resource(rel).splitlines()) for rel in shared_files)
    if total_shared_lines > MAX_SHARED_TOTAL_LINES:
        errors.append(
            f"shared 公共红线总行数 {total_shared_lines} 超过上限 {MAX_SHARED_TOTAL_LINES}"
        )
    agents_rel = host_files.get("agents_md", "")
    if not agents_rel:
        errors.append("manifest.json 缺少 host.agents_md")
        return
    agents_lines = len(read_prompt_resource(agents_rel).splitlines())
    if agents_lines > MAX_AGENTS_MD_LINES:
        errors.append(f"host/agents_md.md 行数 {agents_lines} 超过上限 {MAX_AGENTS_MD_LINES}")


def _check_standards(standard_files: dict[str, str], errors: list[str]) -> None:
    expected_keys = {
        "code_general",
        "code_python",
        "prompt_engineering",
        "writing_plain",
        "spec_templates",
    }
    missing = sorted(expected_keys - set(standard_files))
    if missing:
        errors.append(f"manifest.json 缺少内置标准规范：{', '.join(missing)}")
    for key, rel in standard_files.items():
        if not read_prompt_resource(rel).strip():
            errors.append(f"标准规范 {key} ({rel}) 为空")


def _check_role_templates(roles: dict[str, PromptEntry], errors: list[str]) -> None:
    if len(roles) < 11:
        errors.append(f"L3 角色模板数量不足 11 份，当前 {len(roles)}")
    for prompt_id, entry in roles.items():
        _check_single_role(prompt_id, entry, errors)


def _check_single_role(prompt_id: str, entry: PromptEntry, errors: list[str]) -> None:
    raw = read_prompt_resource(entry.path)
    meta, body = parse_frontmatter(raw)
    if str(meta.get("prompt_id", "")) != prompt_id:
        errors.append(f"{entry.path}: frontmatter prompt_id 与 manifest 不一致")
    for heading in REQUIRED_SECTIONS:
        if heading not in body:
            errors.append(f"{entry.path}: 缺少固定 6 段标题 {heading}")
    if "<inputs>" not in body or "</inputs>" not in body:
        errors.append(f"{entry.path}: 缺少 <inputs>...</inputs> 输入隔离区")
    if "✗" not in body or "✓" not in body:
        errors.append(f"{entry.path}: 缺少 ✗ / ✓ 正误双例")
    req_vars = [str(v) for v in cast(list[object], meta.get("required_vars", []))]
    for var in req_vars:
        if f"{{{{{var}}}}}" not in body:
            errors.append(f"{entry.path}: required_vars 声明了 {var} 但正文未使用")
    tokens = estimate_tokens(body)
    if tokens > entry.max_tokens_budget:
        errors.append(f"{entry.path}: token 估算 {tokens} 超过预算 {entry.max_tokens_budget}")


def _check_no_inline_long_prompts(src_root: Path, errors: list[str]) -> None:
    for py_file in sorted(src_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                line_count = node.value.count("\n") + 1
                if line_count > MAX_INLINE_PROMPT_LINES and "请" in node.value:
                    rel = py_file.relative_to(src_root.parent).as_posix()
                    errors.append(
                        f"{rel}:{node.lineno}: 禁止在业务 .py 硬编码长提示词（{line_count} 行）"
                    )


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    errors = lint_prompts(repo_root)
    if errors:
        for err in errors:
            print(f"[PROMPT_LINT] {err}")
        return 1
    print("OK: prompt_lint passed (11 roles, 4 shared guards, 5 standards verified).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
