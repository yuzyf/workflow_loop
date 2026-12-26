"""Architecture guard tests verifying 5-layer unidirectional dependency and code hygiene."""

from __future__ import annotations

import ast
from pathlib import Path

from tests.arch.check_code_hygiene import scan_source_hygiene

from workflow_loop.core.models import PermissionTier, RoleId
from workflow_loop.core.ports import TreeDiff
from workflow_loop.engine.intent import STRATEGY_CATALOG
from workflow_loop.engine.runner_port import OfflineRunnerPort

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "workflow_loop"
LAYER_RANK = {
    "core": 1,
    "adapters": 2,
    "domains": 3,
    "engine": 4,
    "interfaces": 5,
}


def _extract_imported_layers(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if len(parts) >= 2 and parts[0] == "workflow_loop" and parts[1] in LAYER_RANK:
                    imported.add(parts[1])
        elif isinstance(node, ast.ImportFrom) and node.module:
            parts = node.module.split(".")
            if len(parts) >= 2 and parts[0] == "workflow_loop" and parts[1] in LAYER_RANK:
                imported.add(parts[1])
    return imported


def test_five_layer_unidirectional_dependencies() -> None:
    violations: list[str] = []
    for layer_name, rank in LAYER_RANK.items():
        layer_dir = SRC_ROOT / layer_name
        if not layer_dir.exists():
            continue
        for py_file in sorted(layer_dir.rglob("*.py")):
            for target_layer in _extract_imported_layers(py_file):
                if LAYER_RANK[target_layer] > rank:
                    rel = py_file.relative_to(REPO_ROOT).as_posix()
                    violations.append(f"{rel} ({layer_name}) -> {target_layer}")
    assert violations == [], f"存在逆向跨层依赖：{violations}"


def test_code_hygiene_zero_violations() -> None:
    violations = scan_source_hygiene(SRC_ROOT)
    assert violations == [], f"存在代码卫生违规：{violations}"


def test_single_source_enums_and_reserved_offline_port() -> None:
    assert len(STRATEGY_CATALOG) == 10
    assert all(
        spec.category in {"shortcut", "dev", "dev_special", "light", "init"}
        for spec in STRATEGY_CATALOG
    )
    assert {
        RoleId.EXPLORER,
        RoleId.SPIKER,
        RoleId.DESIGN_CRITIC,
        RoleId.IMPLEMENTER,
        RoleId.QA,
        RoleId.REVIEWER,
        RoleId.DOC_SYNC,
    } == set(RoleId)
    assert {
        PermissionTier.READONLY,
        PermissionTier.WRITE_SPIKE_ONLY,
        PermissionTier.WRITE_IMPL,
        PermissionTier.WRITE_TESTS_ONLY,
        PermissionTier.WRITE_SPEC_ONLY,
    } == set(PermissionTier)
    assert TreeDiff((), (), (), "d").is_empty
    runner_file = SRC_ROOT / "engine" / "runner_port.py"
    assert len(runner_file.read_text(encoding="utf-8").splitlines()) <= 30
    assert hasattr(OfflineRunnerPort, "execute_ticket")
