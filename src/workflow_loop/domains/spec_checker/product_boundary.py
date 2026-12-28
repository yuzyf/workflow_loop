"""Product-layer boundary checker blocking internal code leakage in user-facing specs."""

from __future__ import annotations

import re
from pathlib import Path

from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity
from workflow_loop.core.project_rules import SOURCE_CODE_EXTENSIONS

_SOURCE_EXT_PATTERN = "|".join(SOURCE_CODE_EXTENSIONS)
_CODE_LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "源码路径泄露",
        re.compile(
            rf"\b(?:src|lib|app|pkg|include|cmd|internal)/[A-Za-z0-9_./-]+\.(?:{_SOURCE_EXT_PATTERN})\b"
        ),
    ),
    ("程序符号调用泄露", re.compile(r"\b[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*\([^)\n]*\)")),
    ("代码函数调用泄露", re.compile(r"\b(?:def|class)\s+[A-Za-z_][A-Za-z0-9_]*")),
    ("内部接口路由泄露", re.compile(r"\b(?:GET|POST|PUT|DELETE|PATCH)\s+/api/[A-Za-z0-9_/{}-]+")),
    ("SQL 语句泄露", re.compile(r"\b(?:SELECT\s+.+\s+FROM|CREATE\s+TABLE|ALTER\s+TABLE)\b", re.I)),
)


def check_product_boundary(project_root: Path) -> CheckReport:
    """Ensure `spec/产品总说明.md` (excluding ch8/ch9) and `spec/功能_*.md` stay user-facing."""
    spec_dir = project_root / "spec"
    items: list[DiagnosticItem] = []
    overview = spec_dir / "产品总说明.md"
    if overview.is_file():
        _scan_product_doc(overview, "spec/产品总说明.md", items, skip_sections={"## 8.", "## 9."})
    for feature_doc in sorted(spec_dir.glob("功能_*.md")):
        rel = feature_doc.relative_to(project_root).as_posix()
        _scan_product_doc(feature_doc, rel, items, skip_sections=set())
    return CheckReport(check_name="product_boundary", items=tuple(items))


def _scan_product_doc(
    path: Path,
    rel_path: str,
    items: list[DiagnosticItem],
    skip_sections: set[str],
) -> None:
    in_fence = False
    skipping_section = False
    for line_no, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if stripped.startswith("## "):
            skipping_section = any(stripped.startswith(prefix) for prefix in skip_sections)
        if skipping_section:
            continue
        _check_line_leaks(rel_path, line_no, raw_line, items)


def _check_line_leaks(
    rel_path: str,
    line_no: int,
    raw_line: str,
    items: list[DiagnosticItem],
) -> None:
    for label, pattern in _CODE_LEAK_PATTERNS:
        match = pattern.search(raw_line)
        if match is None:
            continue
        items.append(
            DiagnosticItem(
                code="PRODUCT_DOC_CODE_LEAK",
                severity=DiagnosticSeverity.ERROR,
                location=f"{rel_path}:{line_no}",
                expected="产品层文档仅描述用户可见行为，不混入代码路径、类方法或 SQL 实现细节",
                actual=f"{label}：{match.group(0)}",
                evidence=f"{rel_path}:{line_no} -> {raw_line.strip()}",
                impact="产品文档混入代码细节，违反双层设计分离红线",
                next_action=(
                    "将该实现细节移到 spec/tech/ 对应技术设计文档中，产品层改写为用户可见结果"
                ),
            )
        )
