"""Scenario helpers for AC-07, AC-09, AC-10, and closure security guards."""

from __future__ import annotations

import ast
import json
import shlex
import sys
from dataclasses import replace
from pathlib import Path
from typing import cast

from tests.unit._bugfix_e2e_helpers import (
    REPO_ROOT,
    cli_json,
    install_project,
    seed_closure_pair,
)

from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.models import RunStatus, StrategyId
from workflow_loop.domains.ledger.closure import verify_full_closure
from workflow_loop.engine.invalidation import apply_return, preview_return
from workflow_loop.engine.session import load_active_session, save_session
from workflow_loop.engine.state_machine import start_run
from workflow_loop.interfaces.cli.main import dispatch_command, parse_cli_args
from workflow_loop.interfaces.cli.main import main as cli_main

_REMOVED_MIRROR_TESTS = (
    "tests/unit/test_theme1_foundation_and_hosts.py",
    "tests/unit/test_theme2_routing_and_lifecycle.py",
    "tests/unit/test_theme3_spec_drawio_and_ac.py",
    "tests/unit/test_theme4_impl_hooks_and_repair.py",
    "tests/unit/test_theme5_tests_sync_and_closure.py",
)

_REQUIRED_UNIQUE_TARGETS = {
    "tests/unit/test_os_dispatcher_and_guards.py": (
        "test_path_guard_and_argv_security",
        "test_spec_templates_and_required_sections_checker",
        "test_pytest_report_hook_and_junit_nodeid_parsing",
    ),
    "tests/unit/test_e2e_cli_full_loop.py": ("test_e2e_cli_from_scratch_full_pipeline_to_done",),
    "tests/unit/test_e2e_bugfix_and_state_machine.py": (
        "test_wait_fix_attaches_error_log_on_redispatch_and_breaks_at_three_retries",
        "test_ac01_class_b_repair_clears_test_plan_gate_without_deadlock",
        "test_ac02_hard_lock_decoupled_and_detects_acceptance_tamper",
        "test_ac03_node_order_and_return_resets_subphase_and_slice",
        "test_ac04_bug_reproduce_coverage_rule_change_and_ac_anchor_coverage",
        "test_ac05_test_registration_doc_sync_contracts_and_tech_deviations",
        "test_ac06_repair_ticket_mismatch_real_log_and_spec_challenge_circuit",
        "test_ac07_closure_digest_final_tamper_guard_and_scoped_return_expansion",
        "test_ac08_cli_route_guards_and_multi_bug_id_propagation",
        "test_ac09_spike_isolation_identity_circuit_and_root_relative_rerun",
        "test_ac10_mirror_theme_tests_removed_and_unique_coverage_preserved",
    ),
}


def verify_ac07_closure_and_scoped_return(tmp_path: Path) -> None:
    """Verify closure digest checks, final-stop tamper block, and AC/BUG scope expansion."""
    vcs = InPlaceBaselineVcs()
    install_project(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("X = 1\n", encoding="utf-8")
    state = start_run(tmp_path, StrategyId.BUGFIX, vcs, bug_ids=("BUG-01", "BUG-02"))
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    prod_digest = vcs.compute_tree_digest(tmp_path, exclude_prefixes=("tests/", "spec/"))
    seed_closure_pair(run_dir, prod_digest, tc1_digest="STALE-999")
    (run_dir / "report.md").write_text("# 交付验收报告\n", encoding="utf-8")

    stale_rep = verify_full_closure(run_dir, prod_digest)
    assert not stale_rep.passed and any(
        i.code == "CLOSURE_TC_STALE_DIGEST" and i.location == "TC-01" for i in stale_rep.items
    )
    (run_dir / "test_runs/TC-01.json").unlink()
    missing_rep = verify_full_closure(run_dir, prod_digest)
    assert not missing_rep.passed and any(
        i.code == "CLOSURE_TC_RECORD_MISSING" and i.location == "TC-01" for i in missing_rep.items
    )

    atomic_write_json(
        run_dir / "test_runs/TC-01.json",
        {"tc_id": "TC-01", "passed": True, "code_digest": prod_digest},
    )
    assert verify_full_closure(run_dir, prod_digest).passed
    save_session(
        tmp_path, replace(state, current_node="final_accept", sub_phase="wait_confirm_final")
    )
    (tmp_path / "src/a.py").write_text("X = 2\n", encoding="utf-8")
    assert cli_main(["--project-root", str(tmp_path), "confirm", "--gate", "final", "--json"]) == 1
    assert load_active_session(tmp_path).status == RunStatus.ACTIVE

    pre_ac = preview_return(tmp_path, "impl", ("AC-01",), "重修 AC-01")
    assert any("TC-01" in x for x in pre_ac.will_invalidate)
    assert any("TC-02" in x for x in pre_ac.will_preserve)
    apply_return(tmp_path, "impl", ("BUG-01",), "重修 BUG-01")
    passes = cast(
        dict[str, object], read_json_object(run_dir / "test_runs/active_passes.json")["passes"]
    )
    assert "TC-01" not in passes and "TC-02" in passes


def verify_closure_path_escape_and_spoofing(tmp_path: Path) -> None:
    """Verify closure rejects path traversal, external paths, cross-TC spoofing, and missing id."""
    run_dir = tmp_path / ".workflow_loop/runs/r-sec"
    digest = "digest-sec-1234"
    seed_closure_pair(run_dir, digest)
    assert verify_full_closure(run_dir, digest).passed

    invalid_cases = (
        ("../regression.json", "CLOSURE_TC_RECORD_INVALID"),
        (str(run_dir / "regression.json"), "CLOSURE_TC_RECORD_INVALID"),
        ("TC-02.json", "CLOSURE_TC_ID_MISMATCH"),
    )
    for tc1_ref, expected_code in invalid_cases:
        atomic_write_json(
            run_dir / "test_runs/active_passes.json",
            {"schema_version": 2, "passes": {"TC-01": tc1_ref, "TC-02": "TC-02.json"}},
        )
        rep = verify_full_closure(run_dir, digest)
        assert not rep.passed
        assert any(i.code == expected_code and i.location == "TC-01" for i in rep.items)

    atomic_write_json(run_dir / "test_runs/TC-01.json", {"passed": True, "code_digest": digest})
    atomic_write_json(
        run_dir / "test_runs/active_passes.json",
        {"schema_version": 2, "passes": {"TC-01": "TC-01.json", "TC-02": "TC-02.json"}},
    )
    no_id_rep = verify_full_closure(run_dir, digest)
    assert not no_id_rep.passed
    assert any(
        i.code == "CLOSURE_TC_ID_MISMATCH" and i.location == "TC-01" for i in no_id_rep.items
    )


def verify_ac09_spike_isolation_and_rerun(tmp_path: Path) -> None:
    """Verify spike circuit breaker, isolation/identity checks, and root-relative rerun."""
    install_project(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/prod.py").write_text("PROD = 1\n", encoding="utf-8")
    started = cli_json(tmp_path, "start", "--intent", "from_scratch")
    run_id = str(started["run_id"])
    run_dir = tmp_path / ".workflow_loop/runs" / run_id

    cli_json(tmp_path, "next", "--spike-id", "SP-01", "--spike-question", "验证脚本")
    assert cli_json(tmp_path, "next")["action"] == "wait_fix"
    assert cli_json(tmp_path, "next")["action"] == "wait_fix"
    assert cli_json(tmp_path, "next")["action"] == "handover"
    assert load_active_session(tmp_path).status == RunStatus.HANDOVER

    cli_json(tmp_path, "next", "--resume")
    t_sp = cli_json(tmp_path, "next", "--spike-id", "SP-01", "--spike-question", "验证脚本")
    _verify_spike_tamper_and_valid_rerun(tmp_path, run_id, run_dir, str(t_sp["ticket_id"]))


def _verify_spike_tamper_and_valid_rerun(
    tmp_path: Path, run_id: str, run_dir: Path, ticket_id: str
) -> None:
    sp_rel = f".workflow_loop/spike_tmp/{run_id}/SP-01"
    probe_rel = f"{sp_rel}/probe.py"
    (tmp_path / probe_rel).write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / "src/prod.py").write_text("PROD = 999\n", encoding="utf-8")
    atomic_write_json(
        run_dir / "spike_conclusion_SP-01.json",
        {
            "ticket_id": ticket_id,
            "spike_id": "SP-WRONG",
            "question": "验证脚本",
            "conclusion": "输出正常",
            "reusable": True,
            "asset_dir": ".workflow_loop/spike_tmp/wrong/SP-WRONG",
            "run_command": f"python3 {probe_rel}",
        },
    )
    bad_sp = cli_json(tmp_path, "next")
    assert bad_sp["action"] == "wait_fix" and not (run_dir / "spikes.json").exists()
    sp_log = (tmp_path / str(bad_sp["error_log_path"])).read_text(encoding="utf-8")
    assert (
        "SPIKE_REPO_MUTATED" in sp_log
        and "SPIKE_ID_MISMATCH" in sp_log
        and "SPIKE_ASSET_DIR_MISMATCH" in sp_log
    )

    (tmp_path / "src/prod.py").write_text("PROD = 1\n", encoding="utf-8")
    atomic_write_json(
        run_dir / "spike_conclusion_SP-01.json",
        {
            "ticket_id": ticket_id,
            "spike_id": "SP-01",
            "question": "验证脚本",
            "conclusion": "实跑成功返回 0",
            "reusable": True,
            "asset_dir": sp_rel,
            "run_command": f"python3 {probe_rel}",
        },
    )
    ok_sp = cli_json(tmp_path, "next")
    assert ok_sp["action"] == "continue" and (run_dir / "spikes.json").is_file()
    _verify_spike_rerun_verbatim(tmp_path, probe_rel)


def _verify_spike_rerun_verbatim(tmp_path: Path, probe_rel: str) -> None:
    preview = cli_json(tmp_path, "next", "--rerun-spike", "SP-01", "--", sys.executable, probe_rel)
    follow_tokens = shlex.split(str(preview["next_cli"]))[1:]
    assert "--" in follow_tokens and probe_rel in follow_tokens
    rc, rerun_out = dispatch_command(
        parse_cli_args(["--project-root", str(tmp_path), *follow_tokens])
    )
    assert rc == 0
    rerun = cast(dict[str, object], json.loads(rerun_out))
    assert rerun["passed"] is True and rerun["exit_code"] == 0


def _collect_top_level_test_decorators(path: Path) -> dict[str, tuple[str, ...]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: dict[str, tuple[str, ...]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found[node.name] = tuple(ast.unparse(dec) for dec in node.decorator_list)
    return found


def verify_ac10_mirror_cleanup_and_unique_coverage() -> None:
    """Verify mirror theme tests are removed, unique tests kept, and CLI fixtures valid."""
    for rel in _REMOVED_MIRROR_TESTS:
        assert not (REPO_ROOT / rel).exists(), f"镜像重复测试未删除：{rel}"

    for rel, required_funcs in _REQUIRED_UNIQUE_TARGETS.items():
        decorators = _collect_top_level_test_decorators(REPO_ROOT / rel)
        for func_name in required_funcs:
            assert func_name in decorators, f"{rel} 缺少目标测试函数 {func_name}"
            decs = decorators[func_name]
            assert all("parametrize" not in d for d in decs), f"{func_name} 禁止使用 parametrize"
            assert all("skip" not in d and "xfail" not in d for d in decs), (
                f"{func_name} 禁止跳过标记"
            )

    e2e_cli_src = (REPO_ROOT / "tests/unit/test_e2e_cli_full_loop.py").read_text(encoding="utf-8")
    for token in (
        "test_registration.json",
        '"test_files"',
        '"registered_tc_ids"',
        "doc_sync_summary.json",
        '"updated_docs"',
        '"removed_future_phrases"',
    ):
        assert token in e2e_cli_src, f"test_e2e_cli_full_loop.py 缺少合规夹具字段 {token}"

    for test_dir in ("tests/unit", "tests/qa"):
        for py_file in sorted((REPO_ROOT / test_dir).glob("test_*.py")):
            decs_map = _collect_top_level_test_decorators(py_file)
            for fn, decs in decs_map.items():
                assert all("skip" not in d and "xfail" not in d for d in decs), (
                    f"{py_file.name}::{fn} 禁止跳过标记"
                )
