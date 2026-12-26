"""Markdown local link, explicit HTML anchor, and dual-layer coverage checker."""

from __future__ import annotations

import json
import re
from pathlib import Path

from workflow_loop.core.atomic_io import atomic_write_text, sha256_text
from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity, WorkflowError
from workflow_loop.core.path_guard import is_path_within

_LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)\)")
_ANCHOR_RE = re.compile(r'<a\s+id=["\']([^"\']+)["\']\s*>', re.IGNORECASE)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def extract_explicit_anchors(md_path: Path) -> set[str]:
    """Extract all explicit `<a id="...">` anchors declared inside a Markdown file."""
    return set(_ANCHOR_RE.findall(md_path.read_text(encoding="utf-8")))


def check_spec_links_and_coverage(project_root: Path) -> CheckReport:
    """Verify every local Markdown link, explicit anchor, and product<->tech mapping in `spec/`."""
    spec_dir = project_root / "spec"
    items: list[DiagnosticItem] = []
    if not spec_dir.is_dir():
        items.append(_link_err("SPEC_DIR_MISSING", "spec", "存在 spec/ 设计目录", "目录缺失"))
        return CheckReport(check_name="spec_links", items=tuple(items))
    anchor_cache: dict[Path, set[str]] = {}
    md_files = sorted(spec_dir.rglob("*.md"))
    for md_path in md_files:
        _check_file_links(project_root, md_path, anchor_cache, items)
    _check_dual_layer_coverage(project_root, spec_dir, items)
    return CheckReport(check_name="spec_links", items=tuple(items))


def _check_file_links(
    project_root: Path,
    md_path: Path,
    anchor_cache: dict[Path, set[str]],
    items: list[DiagnosticItem],
) -> None:
    rel_src = md_path.relative_to(project_root).as_posix()
    in_fence = False
    for line_no, line in enumerate(md_path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for _, raw_target in _LINK_RE.findall(line):
            _verify_single_link(
                project_root, md_path, rel_src, line_no, raw_target, anchor_cache, items
            )


def _verify_single_link(
    project_root: Path,
    md_path: Path,
    rel_src: str,
    line_no: int,
    raw_target: str,
    anchor_cache: dict[Path, set[str]],
    items: list[DiagnosticItem],
) -> None:
    if raw_target.startswith(("http://", "https://", "mailto:", "file://")):
        return
    path_part, _, fragment = raw_target.partition("#")
    target = md_path if not path_part else (md_path.parent / path_part).resolve()
    loc = f"{rel_src}:{line_no}"
    if not is_path_within(project_root, target) or not target.is_file():
        items.append(
            _link_err("BROKEN_LINK", loc, "指向项目内存在的普通文件", f"目标不存在：{raw_target}")
        )
        return
    if fragment:
        anchors = anchor_cache.setdefault(target, extract_explicit_anchors(target))
        if fragment not in anchors:
            items.append(
                _link_err(
                    "MISSING_ANCHOR",
                    loc,
                    f'目标文件含显式 <a id="{fragment}"></a>',
                    f"缺少锚点 #{fragment} ({raw_target})",
                )
            )


def _check_dual_layer_coverage(
    project_root: Path,
    spec_dir: Path,
    items: list[DiagnosticItem],
) -> None:
    overview = spec_dir / "产品总说明.md"
    overview_text = overview.read_text(encoding="utf-8") if overview.is_file() else ""
    tech_dir = spec_dir / "tech"
    tech_texts = (
        "\n".join(p.read_text(encoding="utf-8") for p in sorted(tech_dir.glob("*.md")))
        if tech_dir.is_dir()
        else ""
    )
    for feature_doc in sorted(spec_dir.glob("功能_*.md")):
        name = feature_doc.name
        rel = feature_doc.relative_to(project_root).as_posix()
        if name not in overview_text:
            items.append(
                _link_err(
                    "FEATURE_UNREFERENCED_IN_OVERVIEW",
                    rel,
                    "在 spec/产品总说明.md 中建立引用",
                    f"产品总说明未引用 {name}",
                )
            )
        if name not in tech_texts:
            items.append(
                _link_err(
                    "FEATURE_UNMAPPED_IN_TECH",
                    rel,
                    "在 spec/tech/ 至少有一份技术文档承接映射",
                    f"spec/tech/ 中未找到指向 {name} 的承接链接",
                )
            )


def _link_err(code: str, location: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location}: {actual}",
        impact="双层设计文档存在断链、缺锚点或未承接功能",
        next_action="补齐缺失文件、显式 HTML 锚点或技术承接链接后重新校验",
    )


def _slugify_heading(text: str) -> str:
    cleaned = re.sub(r"[`*_~()（）【】\[\]：:，,。.、?!？!]", "", text.strip().lower())
    return re.sub(r"\s+", "-", cleaned).strip("-")


def _collect_missing_anchor_targets(root: Path) -> dict[Path, set[str]]:
    spec_dir = root / "spec"
    missing_by_file: dict[Path, set[str]] = {}
    if not spec_dir.is_dir():
        return missing_by_file
    cache: dict[Path, set[str]] = {}
    for md_path in sorted(spec_dir.rglob("*.md")):
        _scan_doc_missing_anchors(root, md_path, cache, missing_by_file)
    return missing_by_file


def _scan_doc_missing_anchors(
    root: Path,
    md_path: Path,
    cache: dict[Path, set[str]],
    missing_by_file: dict[Path, set[str]],
) -> None:
    in_fence = False
    for line in md_path.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for _, raw_target in _LINK_RE.findall(line):
            if raw_target.startswith(("http://", "https://", "mailto:", "file://")):
                continue
            path_part, _, frag = raw_target.partition("#")
            if not frag:
                continue
            target = md_path if not path_part else (md_path.parent / path_part).resolve()
            if not is_path_within(root, target) or not target.is_file():
                continue
            anchors = cache.setdefault(target, extract_explicit_anchors(target))
            if frag not in anchors:
                missing_by_file.setdefault(target, set()).add(frag)


def _build_repaired_content(md_path: Path, missing_frags: set[str]) -> tuple[str, list[str]]:
    lines = md_path.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    inserted: list[str] = []
    remaining = set(missing_frags)
    for line in lines:
        match = _HEADING_RE.match(line)
        if match and remaining:
            slug = _slugify_heading(match.group(2))
            if slug in remaining:
                out.append(f'<a id="{slug}"></a>')
                inserted.append(slug)
                remaining.remove(slug)
        out.append(line)
    return "\n".join(out) + "\n", inserted


def plan_spec_anchor_repairs(project_root: Path) -> dict[str, object]:
    """Read-only preview of missing explicit HTML anchors fixable under `spec/`."""
    root = project_root.resolve()
    missing_by_file = _collect_missing_anchor_targets(root)
    patches: list[dict[str, object]] = []
    fingerprint_items: list[dict[str, object]] = []
    for target in sorted(missing_by_file):
        rel = target.relative_to(root).as_posix()
        orig = target.read_text(encoding="utf-8")
        new_text, inserted = _build_repaired_content(target, missing_by_file[target])
        if not inserted:
            continue
        patches.append({"file": rel, "insert_anchors": inserted})
        fingerprint_items.append({"file": rel, "orig_sha": sha256_text(orig), "anchors": inserted})
        _ = new_text
    preview_hash = sha256_text(json.dumps(fingerprint_items, ensure_ascii=False, sort_keys=True))
    return {
        "preview_hash": preview_hash,
        "repairable_files": patches,
        "next_cli": f"workflow maintain repair-links --apply-hash {preview_hash} --json"
        if patches
        else "",
    }


def apply_spec_anchor_repairs(project_root: Path, preview_hash: str) -> dict[str, object]:
    """Atomically insert planned explicit anchors only when files still match preview_hash."""
    root = project_root.resolve()
    current = plan_spec_anchor_repairs(root)
    if str(current["preview_hash"]) != preview_hash.strip():
        raise WorkflowError(
            "REPAIR_HASH_MISMATCH",
            "预览哈希已过期，期间文档发生变动，已拒绝整批写入",
            "请先重新运行 workflow maintain repair-links --json 获取最新预览哈希",
        )
    missing_by_file = _collect_missing_anchor_targets(root)
    updated_files: list[str] = []
    total_inserted = 0
    for target in sorted(missing_by_file):
        new_text, inserted = _build_repaired_content(target, missing_by_file[target])
        if inserted:
            atomic_write_text(target, new_text)
            updated_files.append(target.relative_to(root).as_posix())
            total_inserted += len(inserted)
    return {
        "applied": True,
        "updated_files": updated_files,
        "inserted_count": total_inserted,
    }
