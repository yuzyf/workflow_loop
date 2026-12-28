"""AST-based `path::symbol` verifier for final technical design documents."""

from __future__ import annotations

import ast
import difflib
import re
from collections.abc import Iterable
from pathlib import Path

from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity
from workflow_loop.core.project_rules import SOURCE_CODE_EXTENSIONS

_SOURCE_PREFIXES = ("src/", "tests/")
_SOURCE_EXT_PATTERN = "|".join(SOURCE_CODE_EXTENSIONS)
_SYMBOL_REF_RE = re.compile(
    rf"`?((?:src|lib|app|pkg|tests|test|autotests|include|cmd|internal)/[A-Za-z0-9_./-]+\.(?:{_SOURCE_EXT_PATTERN}))::([A-Za-z_][A-Za-z0-9_.]*)`?"
)


def build_python_symbol_index(project_root: Path) -> dict[str, set[str]]:
    """Parse Python files under `src/` and `tests/` into `{rel_path: {symbol_names}}`."""
    root = project_root.resolve()
    index: dict[str, set[str]] = {}
    for prefix in _SOURCE_PREFIXES:
        base = root / prefix
        if not base.is_dir():
            continue
        for py_file in sorted(base.rglob("*.py")):
            rel = py_file.relative_to(root).as_posix()
            try:
                index[rel] = _extract_module_symbols(py_file.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, ValueError):
                continue
    return index


def _extract_module_symbols(source: str) -> set[str]:
    tree = ast.parse(source)
    symbols: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.add(node.name)
        elif isinstance(node, ast.ClassDef):
            symbols.add(node.name)
            symbols.update(_extract_class_methods(node))
    return symbols


def _extract_class_methods(cls_node: ast.ClassDef) -> set[str]:
    return {
        f"{cls_node.name}.{child.name}"
        for child in cls_node.body
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def suggest_similar_symbols(symbols: Iterable[str], target: str, limit: int = 5) -> list[str]:
    """Return deterministic prefix, substring, or edit-distance close symbol suggestions."""
    names = sorted(set(symbols))
    needle = target.lower()
    prefixed = [name for name in names if name.lower().startswith(needle)]
    contained = [name for name in names if needle in name.lower() and name not in prefixed]
    combined = prefixed + contained
    if len(combined) < limit:
        fuzzy = difflib.get_close_matches(target, names, n=limit, cutoff=0.6)
        combined.extend(name for name in fuzzy if name not in combined)
    return combined[:limit]


def check_tech_symbol_references(
    project_root: Path,
    target_tech_files: tuple[str, ...] = (),
) -> CheckReport:
    """Verify every `src/...py::symbol` reference in `spec/tech/` exists in AST index."""
    root = project_root.resolve()
    tech_dir = root / "spec/tech"
    if not tech_dir.is_dir():
        return CheckReport(check_name="tech_symbol_refs", items=())
    files = (
        [root / rel for rel in target_tech_files]
        if target_tech_files
        else sorted(tech_dir.glob("*.md"))
    )
    index = build_python_symbol_index(root)
    items: list[DiagnosticItem] = []
    for doc_path in files:
        if not doc_path.is_file():
            continue
        _check_single_doc(root, doc_path, index, items)
    return CheckReport(check_name="tech_symbol_refs", items=tuple(items))


def _check_single_doc(
    root: Path,
    doc_path: Path,
    index: dict[str, set[str]],
    items: list[DiagnosticItem],
) -> None:
    rel_doc = doc_path.relative_to(root).as_posix()
    for line_no, line in enumerate(doc_path.read_text(encoding="utf-8").splitlines(), start=1):
        for rel_src, symbol in _SYMBOL_REF_RE.findall(line):
            _verify_symbol(root, rel_doc, line_no, rel_src, symbol, index, items)


def _verify_symbol(
    root: Path,
    rel_doc: str,
    line_no: int,
    rel_src: str,
    symbol: str,
    index: dict[str, set[str]],
    items: list[DiagnosticItem],
) -> None:
    loc = f"{rel_doc}:{line_no}"
    src_file = root / rel_src
    if not src_file.is_file():
        items.append(
            _sym_err(
                "TECH_DOC_MISSING_CODE_REF",
                loc,
                f"文件真实存在：{rel_src}",
                f"引用 {rel_src}::{symbol} 的源文件不存在",
            )
        )
        return
    if not rel_src.endswith(".py"):
        return
    symbols = _resolve_python_file_symbols(src_file, rel_src, index)
    if symbol in symbols:
        return
    similar = suggest_similar_symbols(symbols, symbol.split(".")[-1])
    hint = f"；相近符号：{similar}" if similar else ""
    items.append(
        _sym_err(
            "TECH_DOC_UNKNOWN_SYMBOL",
            loc,
            f"{rel_src} 中存在公开符号 {symbol}",
            f"符号不存在：{rel_src}::{symbol}{hint}",
        )
    )


def _resolve_python_file_symbols(
    src_file: Path,
    rel_src: str,
    index: dict[str, set[str]],
) -> set[str]:
    if rel_src in index:
        return index[rel_src]
    try:
        parsed = _extract_module_symbols(src_file.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return set()
    index[rel_src] = parsed
    return parsed


def _sym_err(code: str, location: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location}: {actual}",
        impact="终态技术文档引用了不存在或已改名的代码符号",
        next_action="按真实代码 AST 符号名修正技术文档引用后重新核验",
    )
