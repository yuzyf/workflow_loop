#!/usr/bin/env python3
"""SP-002 reusable probe: verify Python 3.15 + uv + 8 automated quality gates and JUnit XML strict validation."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


def _run(cmd: list[str], cwd: Path, timeout: int = 120) -> tuple[int, float, str]:
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    dt_ms = round((time.perf_counter() - t0) * 1000, 1)
    combined = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode, dt_ms, combined


def _max_nesting(node: ast.AST, depth: int = 0) -> int:
    branches = (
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
        nxt = depth + 1 if isinstance(child, branches) else depth
        best = max(best, _max_nesting(child, nxt))
    return best


def _check_hygiene(src_root: Path) -> list[str]:
    """Check function <=50 LOC, nesting <=3, file <=400 LOC, bad-reuse >2 bool flags, and cross-file >=12-line dupes."""
    issues: list[str] = []
    windows: dict[tuple[str, ...], list[tuple[str, int]]] = {}
    for py_file in sorted(src_root.rglob("*.py")):
        rel = str(py_file.relative_to(src_root))
        lines = py_file.read_text(encoding="utf-8").splitlines()
        if len(lines) > 400:
            issues.append(f"FILE_TOO_LONG:{rel}:{len(lines)}>400")
        tree = ast.parse("\n".join(lines), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                span = (node.end_lineno or node.lineno) - node.lineno + 1
                if span > 50:
                    issues.append(f"FUNC_TOO_LONG:{rel}:{node.name}:{span}>50")
                nest = _max_nesting(node)
                if nest > 3:
                    issues.append(f"NESTING_TOO_DEEP:{rel}:{node.name}:{nest}>3")
                bool_params = [
                    a.arg
                    for a in (node.args.args + node.args.kwonlyargs)
                    if isinstance(a.annotation, ast.Name) and a.annotation.id == "bool"
                ]
                if len(bool_params) > 2:
                    issues.append(f"BAD_REUSE_BOOL_FLAGS:{rel}:{node.name}:{len(bool_params)}>2")
        # Normalized non-empty non-comment lines for cross-file >=12-line duplicate scan
        norm: list[tuple[int, str]] = []
        for idx, raw in enumerate(lines, start=1):
            s = raw.strip()
            if s and not s.startswith("#"):
                norm.append((idx, s))
        for i in range(0, max(0, len(norm) - 11)):
            chunk = tuple(x[1] for x in norm[i : i + 12])
            windows.setdefault(chunk, []).append((rel, norm[i][0]))
    seen_pairs: set[tuple[str, str]] = set()
    for locs in windows.values():
        files = {f for f, _ in locs}
        if len(files) >= 2:
            pair = tuple(sorted(files)[:2])
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                issues.append(f"DUPLICATE_12L:{pair[0]}<->{pair[1]}")
    return sorted(issues)


def _check_junit_5_rules(xml_path: Path, expected_targets: set[str]) -> tuple[bool, list[str]]:
    root = ET.parse(xml_path).getroot()
    cases = list(root.findall(".//testcase"))
    executed = len(cases)
    skipped = sum(1 for c in cases if c.find("skipped") is not None)
    failed = sum(1 for c in cases if c.find("failure") is not None or c.find("error") is not None)
    actual_targets = {c.get("name", "") for c in cases}
    reasons: list[str] = []
    if failed > 0:
        reasons.append(f"failed={failed}")
    if executed <= 0:
        reasons.append("executed==0")
    if skipped > 0:
        reasons.append(f"skipped={skipped}")
    missing = sorted(expected_targets - actual_targets)
    if missing:
        reasons.append(f"missing_targets={missing}")
    return len(reasons) == 0, reasons


def _write_clean_project(root: Path) -> None:
    (root / "pyproject.toml").write_text(
        """[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "wf-spike-sample"
version = "0.1.0"
requires-python = ">=3.11"

[tool.hatch.build.targets.wheel]
packages = ["src/workflow_loop"]

[dependency-groups]
dev = ["ruff", "mypy", "vulture", "import-linter", "pytest"]

[tool.pytest.ini_options]
pythonpath = ["src"]

[tool.ruff]
target-version = "py311"
line-length = 100

[tool.ruff.lint]
select = ["E", "F", "I", "C90", "SIM", "ARG", "ERA"]

[tool.ruff.lint.mccabe]
max-complexity = 10

[tool.mypy]
strict = true
python_version = "3.11"

[tool.importlinter]
root_package = "workflow_loop"

[[tool.importlinter.contracts]]
name = "Five-layer unidirectional architecture"
type = "layers"
layers = [
    "workflow_loop.interfaces",
    "workflow_loop.engine",
    "workflow_loop.domains",
    "workflow_loop.adapters",
    "workflow_loop.core",
]
""",
        encoding="utf-8",
    )
    pkg = root / "src" / "workflow_loop"
    for layer in ("core", "adapters", "domains", "engine", "interfaces"):
        (pkg / layer).mkdir(parents=True)
        (pkg / layer / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "core" / "models.py").write_text(
        "from dataclasses import dataclass\n\n\n@dataclass(frozen=True, slots=True)\nclass RunState:\n    run_id: str\n",
        encoding="utf-8",
    )
    (pkg / "adapters" / "store.py").write_text(
        "from workflow_loop.core.models import RunState\n\n\ndef load_state(run_id: str) -> RunState:\n    return RunState(run_id=run_id)\n",
        encoding="utf-8",
    )
    (pkg / "domains" / "checker.py").write_text(
        "from workflow_loop.adapters.store import load_state\nfrom workflow_loop.core.models import RunState\n\n\ndef check_run(run_id: str) -> RunState:\n    return load_state(run_id)\n",
        encoding="utf-8",
    )
    (pkg / "engine" / "sm.py").write_text(
        "from workflow_loop.domains.checker import check_run\n\n\ndef advance(run_id: str) -> str:\n    return check_run(run_id).run_id\n",
        encoding="utf-8",
    )
    (pkg / "interfaces" / "cli.py").write_text(
        "from workflow_loop.engine.sm import advance\n\n\ndef main(run_id: str) -> str:\n    return advance(run_id)\n",
        encoding="utf-8",
    )
    (root / "tests").mkdir()
    (root / "tests" / "test_cli.py").write_text(
        'from workflow_loop.interfaces.cli import main\n\n\ndef test_advance_returns_run_id() -> None:\n    assert main("R-001") == "R-001"\n',
        encoding="utf-8",
    )


def main() -> None:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    with tempfile.TemporaryDirectory(prefix="wf_sp002_gates_") as td:
        root = Path(td)
        _write_clean_project(root)
        rc_sync, ms_sync, sync_out = _run(
            ["uv", "sync", "--python", f"{sys.version_info.major}.{sys.version_info.minor}"], root
        )
        if rc_sync != 0:
            print(
                json.dumps(
                    {"python": py_ver, "uv_sync_rc": rc_sync, "error": sync_out[-600:]},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            sys.exit(1)

        junit_xml = root / "junit_clean.xml"
        clean_gates: dict[str, Any] = {}
        for name, cmd in [
            ("ruff_check", ["uv", "run", "ruff", "check", "src", "tests"]),
            ("mypy_strict", ["uv", "run", "mypy", "--strict", "src"]),
            ("vulture", ["uv", "run", "vulture", "src", "tests"]),
            ("import_linter", ["uv", "run", "lint-imports"]),
            ("pytest_junit", ["uv", "run", "pytest", "-q", f"--junitxml={junit_xml}"]),
        ]:
            rc, ms, out = _run(cmd, root)
            clean_gates[name] = {"rc": rc, "ms": ms, "tail": out[-160:]}
        hygiene_clean = _check_hygiene(root / "src")
        junit_ok, junit_reasons = _check_junit_5_rules(junit_xml, {"test_advance_returns_run_id"})
        clean_gates["hygiene_ast"] = {"issues": hygiene_clean}
        clean_gates["junit_5_rules"] = {"passed": junit_ok, "reasons": junit_reasons}

        # Inject 7 deliberate AI bad-code defects and verify every gate catches its target
        pkg = root / "src" / "workflow_loop"
        # 1) Reverse layer import (L1 -> L2) + 2) mypy implicit Any + 3) dead function + 4) C90>10 + >50 LOC + >3 nesting + >2 bool flags
        bad_lines = [
            "from workflow_loop.adapters.store import load_state",
            "",
            "",
            "def unused_dead_helper():",
            "    return 42",
            "",
            "",
            "def bad_bloated(a: bool, b: bool, c: bool, n: int) -> int:",
            "    total = 0",
            "    if a:",
            "        if b:",
            "            if c:",
            "                if n > 0:",
            "                    total += 1",
        ]
        for i in range(12):
            bad_lines.append(f"    if n == {i}:")
            bad_lines.append(f"        total += {i + 1}")
        for i in range(25):
            bad_lines.append(f"    total += {i}")
        bad_lines.append("    _ = load_state('x')")
        bad_lines.append("    return total")
        (pkg / "core" / "bad_core.py").write_text("\n".join(bad_lines) + "\n", encoding="utf-8")

        # 5) Cross-file >=12-line duplicate code block in two files
        dup_block = "\n".join(f"    acc += {i} * 2" for i in range(1, 14))
        (pkg / "domains" / "dup_a.py").write_text(
            f"def calc_a(acc: int) -> int:\n{dup_block}\n    return acc\n", encoding="utf-8"
        )
        (pkg / "engine" / "dup_b.py").write_text(
            f"def calc_b(acc: int) -> int:\n{dup_block}\n    return acc\n", encoding="utf-8"
        )

        # 6) Skipped pytest test for JUnit 5-rule rejection
        (root / "tests" / "test_skip.py").write_text(
            'import pytest\n\n@pytest.mark.skip(reason="demo")\ndef test_skipped_case() -> None:\n    assert True\n',
            encoding="utf-8",
        )
        junit_skip = root / "junit_skip.xml"
        red_gates: dict[str, Any] = {}
        for name, cmd in [
            ("ruff_catches_c90", ["uv", "run", "ruff", "check", "src"]),
            ("mypy_catches_untyped", ["uv", "run", "mypy", "--strict", "src"]),
            ("vulture_catches_dead", ["uv", "run", "vulture", "src"]),
            ("import_linter_catches_reverse", ["uv", "run", "lint-imports"]),
            ("pytest_skip_run", ["uv", "run", "pytest", "-q", f"--junitxml={junit_skip}"]),
        ]:
            rc, ms, out = _run(cmd, root)
            red_gates[name] = {"rc": rc, "ms": ms, "snippet": out[:420]}
        red_gates["hygiene_catches"] = _check_hygiene(root / "src")
        ok_skip, skip_reasons = _check_junit_5_rules(
            junit_skip, {"test_advance_returns_run_id", "test_skipped_case"}
        )
        red_gates["junit_5_rules_rejects_skip"] = {"passed": ok_skip, "reasons": skip_reasons}

        print(
            json.dumps(
                {
                    "python": py_ver,
                    "uv_sync_ms": ms_sync,
                    "clean_gates": clean_gates,
                    "red_gates": red_gates,
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
