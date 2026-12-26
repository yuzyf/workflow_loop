"""AST code hygiene guard enforcing size, nesting, duplicate-block, and bad-reuse limits."""

from __future__ import annotations

import ast
import hashlib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

MAX_FUNC_LINES = 50
MAX_NESTING_DEPTH = 3
MAX_FILE_LINES = 400
MAX_BOOL_FLAGS = 2
DUPLICATE_WINDOW_LINES = 12


@dataclass(frozen=True, slots=True)
class HygieneViolation:
    """Single code hygiene violation found in source files."""

    rule: str
    path: str
    line: int
    detail: str


def _max_nesting(node: ast.AST, depth: int = 0) -> int:
    nested_types = (
        ast.If,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.Try,
        ast.With,
        ast.AsyncWith,
        ast.Match,
    )
    best = depth
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        next_depth = depth + 1 if isinstance(child, nested_types) else depth
        best = max(best, _max_nesting(child, next_depth))
    return best


def _count_bool_params(func: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    count = 0
    all_args = [*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs]
    for arg in all_args:
        if arg.annotation is None:
            continue
        ann_text = ast.unparse(arg.annotation).strip()
        if ann_text == "bool":
            count += 1
    return count


def _check_single_file(path: Path, rel_path: str) -> list[HygieneViolation]:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    violations: list[HygieneViolation] = []
    if len(lines) > MAX_FILE_LINES:
        violations.append(
            HygieneViolation(
                "FILE_TOO_LONG",
                rel_path,
                len(lines),
                f"文件行数 {len(lines)} 超过上限 {MAX_FILE_LINES}",
            )
        )
    tree = ast.parse(source, filename=rel_path)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        end_line = node.end_lineno or node.lineno
        effective = _count_effective_lines(lines[node.lineno - 1 : end_line])
        if effective > MAX_FUNC_LINES:
            violations.append(
                HygieneViolation(
                    "FUNC_TOO_LONG",
                    rel_path,
                    node.lineno,
                    f"函数 {node.name} 有效行数 {effective} 超过上限 {MAX_FUNC_LINES}",
                )
            )
        depth = _max_nesting(node, 0)
        if depth > MAX_NESTING_DEPTH:
            violations.append(
                HygieneViolation(
                    "NESTING_TOO_DEEP",
                    rel_path,
                    node.lineno,
                    f"函数 {node.name} 最大嵌套 {depth} 层超过上限 {MAX_NESTING_DEPTH}",
                )
            )
        bool_flags = _count_bool_params(node)
        if bool_flags > MAX_BOOL_FLAGS:
            violations.append(
                HygieneViolation(
                    "BAD_REUSE_BOOL_FLAGS",
                    rel_path,
                    node.lineno,
                    f"函数 {node.name} 含 {bool_flags} 个布尔开关参数（上限 {MAX_BOOL_FLAGS}）",
                )
            )
    return violations


def _count_effective_lines(raw_lines: list[str]) -> int:
    count = 0
    for line in raw_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        count += 1
    return count


def _check_cross_file_duplicates(files: list[tuple[Path, str]]) -> list[HygieneViolation]:
    windows: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for path, rel_path in files:
        norm_lines: list[tuple[int, str]] = []
        for idx, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = raw.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith('"""'):
                continue
            norm_lines.append((idx, stripped))
        for start in range(0, max(0, len(norm_lines) - DUPLICATE_WINDOW_LINES + 1)):
            chunk = "\n".join(
                text for _, text in norm_lines[start : start + DUPLICATE_WINDOW_LINES]
            )
            digest = hashlib.sha256(chunk.encode("utf-8")).hexdigest()
            windows[digest].append((rel_path, norm_lines[start][0]))
    violations: list[HygieneViolation] = []
    seen_pairs: set[tuple[str, str]] = set()
    for occurrences in windows.values():
        distinct_files = {item[0] for item in occurrences}
        if len(distinct_files) < 2:
            continue
        first_file, first_line = occurrences[0]
        second_file, second_line = next(item for item in occurrences[1:] if item[0] != first_file)
        pair = (min(first_file, second_file), max(first_file, second_file))
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        violations.append(
            HygieneViolation(
                "DUPLICATE_12L",
                first_file,
                first_line,
                f"与 {second_file}:{second_line} 存在 ≥{DUPLICATE_WINDOW_LINES} 行跨文件重复代码块",
            )
        )
    return violations


def scan_source_hygiene(src_root: Path) -> list[HygieneViolation]:
    """Scan all Python modules under src_root and return every hygiene violation."""
    files = [
        (path, path.relative_to(src_root.parent).as_posix())
        for path in sorted(src_root.rglob("*.py"))
    ]
    violations: list[HygieneViolation] = []
    for path, rel_path in files:
        violations.extend(_check_single_file(path, rel_path))
    violations.extend(_check_cross_file_duplicates(files))
    return violations


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    src_root = root / "src" / "workflow_loop"
    violations = scan_source_hygiene(src_root)
    if violations:
        for item in violations:
            print(f"[{item.rule}] {item.path}:{item.line} - {item.detail}")
        return 1
    print("OK: code hygiene guard passed (0 violations).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
