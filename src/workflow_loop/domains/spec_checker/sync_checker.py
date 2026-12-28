"""Two-stage fidelity checker: lenient at design time, strict at final doc-sync time."""

from __future__ import annotations

import re
from pathlib import Path

from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity
from workflow_loop.core.project_rules import SOURCE_CODE_EXTENSIONS
from workflow_loop.domains.spec_checker.symbol_checker import check_tech_symbol_references

_FUTURE_PHRASES = ("待实现", "待实施", "计划实现", "计划中", "拟采用", "待验证")
_SOURCE_EXT_PATTERN = "|".join(SOURCE_CODE_EXTENSIONS)
_SRC_REF_RE = re.compile(
    rf"`((?:src|lib|app|pkg|tests|test|autotests|include|cmd|internal)/[A-Za-z0-9_./-]+\.(?:{_SOURCE_EXT_PATTERN}))`"
)


def check_tech_sync_fidelity(
    project_root: Path,
    *,
    is_final_sync: bool,
    target_tech_files: tuple[str, ...] = (),
) -> CheckReport:
    """Enforce future-phrase removal and real code path existence only at final sync stage."""
    if not is_final_sync:
        return CheckReport(check_name="tech_sync_fidelity", items=())
    tech_dir = project_root / "spec/tech"
    if not tech_dir.is_dir():
        return CheckReport(check_name="tech_sync_fidelity", items=())
    files = (
        [project_root / rel for rel in target_tech_files]
        if target_tech_files
        else sorted(tech_dir.glob("*.md"))
    )
    items: list[DiagnosticItem] = []
    for doc_path in files:
        if not doc_path.is_file():
            continue
        rel = doc_path.relative_to(project_root).as_posix()
        _scan_final_tech_doc(project_root, doc_path, rel, items)
    items.extend(check_tech_symbol_references(project_root, target_tech_files).items)
    return CheckReport(check_name="tech_sync_fidelity", items=tuple(items))


def _scan_final_tech_doc(
    project_root: Path,
    doc_path: Path,
    rel: str,
    items: list[DiagnosticItem],
) -> None:
    for line_no, line in enumerate(doc_path.read_text(encoding="utf-8").splitlines(), start=1):
        for phrase in _FUTURE_PHRASES:
            if phrase in line:
                items.append(
                    DiagnosticItem(
                        code="TECH_DOC_FUTURE_PHRASE",
                        severity=DiagnosticSeverity.ERROR,
                        location=f"{rel}:{line_no}",
                        expected="终态技术文档不得残留未落地计划性表述",
                        actual=f"残留过时表述：{phrase}",
                        evidence=f"{rel}:{line_no} -> {line.strip()}",
                        impact="技术文档未同步为终态事实，无法通过最终交付校验",
                        next_action="按真实落地代码回填入口并删除该计划性表述",
                    )
                )
        for ref_path in _SRC_REF_RE.findall(line):
            if not (project_root / ref_path).is_file():
                items.append(
                    DiagnosticItem(
                        code="TECH_DOC_MISSING_CODE_REF",
                        severity=DiagnosticSeverity.ERROR,
                        location=f"{rel}:{line_no}",
                        expected=f"声明的源码路径真实存在：{ref_path}",
                        actual="文件不存在",
                        evidence=f"{rel}:{line_no} -> {ref_path}",
                        impact="技术文档指向不存在的源码文件",
                        next_action="修正为实际落盘路径后复检",
                    )
                )
