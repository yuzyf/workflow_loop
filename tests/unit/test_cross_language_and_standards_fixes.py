"""End-to-end verification tests for AC-01..AC-07 cross-language and builtin standards fixes."""

from __future__ import annotations

import json
import sys
import tomllib
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from tests.unit._bugfix_e2e_helpers import (
    REPO_ROOT,
    FailGateProc,
    OkProc,
    cli_json,
    seed_acceptance,
    seed_closure_pair,
    write_two_rule_specs,
)

from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.process_ctl import SubprocessRunner
from workflow_loop.adapters.vcs import InPlaceBaselineVcs, scan_workspace_files
from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import (
    FailureClass,
    GateId,
    ProjectConfig,
    QualityGateSpec,
    RunStatus,
    StrategyId,
)
from workflow_loop.core.project_rules import (
    TestPathPolicy as PathPolicy,
)
from workflow_loop.core.project_rules import (
    is_test_path,
    load_quality_gates,
    load_test_path_policy,
)
from workflow_loop.core.prompting import load_manifest, load_standard_doc
from workflow_loop.domains.ledger.closure import verify_full_closure
from workflow_loop.domains.ledger.impl_gate import run_quality_gates
from workflow_loop.domains.spec_checker.product_boundary import check_product_boundary
from workflow_loop.domains.spec_checker.sync_checker import check_tech_sync_fidelity
from workflow_loop.domains.test_runner.planner import verify_test_only_changes
from workflow_loop.domains.test_runner.runner import run_registered_test
from workflow_loop.engine.repair import classify_failure
from workflow_loop.engine.session import load_active_session, save_session
from workflow_loop.engine.state_machine import advance_next, confirm_gate, start_run
from workflow_loop.interfaces.cli.hook_cmd import handle_pre_tool_hook
from workflow_loop.interfaces.cli.main import main as cli_main
from workflow_loop.interfaces.installer.install import apply_install, plan_install, run_self_checks


def _seed_cpp_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.20)\n", encoding="utf-8")
    (root / "src").mkdir(exist_ok=True)
    (root / "src/main.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")
    apply_install(root, plan_install(root, LocalOsRuntime(), host_ids=("antigravity",)))


def _gate_pairs(root: Path) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return tuple((gate.name, gate.argv) for gate in load_quality_gates(root))


def test_ac01_non_python_gates_no_fallback_cli_config_and_self_repo_eight_gates(
    tmp_path: Path,
) -> None:
    cpp_repo = tmp_path / "cpp_repo"
    _seed_cpp_repo(cpp_repo)
    assert load_quality_gates(cpp_repo) == ()
    assert run_quality_gates(cpp_repo, SubprocessRunner(), "d-cpp", gates=()).report.passed

    view = cli_json(cpp_repo, "maintain", "set-quality-gates")
    assert view["configured"] is False and view["quality_gates"] == []

    ok_gates = json.dumps(
        [{"name": "cpp_ok", "argv": [sys.executable, "-c", "print('cpp-ok')"]}],
        ensure_ascii=False,
    )
    updated = cli_json(cpp_repo, "maintain", "set-quality-gates", "--gates-json", ok_gates)
    assert updated["updated"] is True
    resolved_ok = _gate_pairs(cpp_repo)
    assert len(resolved_ok) == 1 and resolved_ok[0][0] == "cpp_ok"
    assert run_quality_gates(cpp_repo, SubprocessRunner(), "d-cpp", gates=resolved_ok).report.passed

    cli_json(
        cpp_repo,
        "maintain",
        "set-quality-gates",
        "--name",
        "cpp_fail",
        "--replace",
        "--",
        sys.executable,
        "-c",
        "import sys; sys.exit(2)",
    )
    fail_out = run_quality_gates(cpp_repo, SubprocessRunner(), "d-cpp", gates=_gate_pairs(cpp_repo))
    assert not fail_out.report.passed and fail_out.report.items[0].code == "GATE_CPP_FAIL_FAILED"

    cleared = cli_json(cpp_repo, "maintain", "set-quality-gates", "--gates-json", "[]")
    assert cleared["quality_gates"] == [] and load_quality_gates(cpp_repo) == ()
    assert run_quality_gates(cpp_repo, SubprocessRunner(), "d-cpp", gates=()).report.passed

    self_gates = load_quality_gates(REPO_ROOT)
    expected_names = (
        "ruff_format",
        "ruff_lint",
        "code_hygiene",
        "mypy_strict",
        "vulture_dead_code",
        "import_linter",
        "prompt_lint",
        "pytest_unit",
    )
    assert tuple(gate.name for gate in self_gates) == expected_names
    cfg = ProjectConfig(
        schema_version=2,
        installed_version="2.0.0",
        design_initialized=True,
        enabled_hosts=("antigravity",),
        drawio_mcp_mode="configured",
        test_entry={},
        quality_gates=(QualityGateSpec("g1", ("echo", "ok")),),
        test_paths=("spec_tests/",),
        test_globs=("*.e2e.ts",),
    )
    dumped = cfg.to_dict()
    assert dumped["quality_gates"] == [{"name": "g1", "argv": ["echo", "ok"]}]
    assert dumped["test_paths"] == ["spec_tests/"] and dumped["test_globs"] == ["*.e2e.ts"]


def test_ac02_env_missing_classifies_a_waiting_env_and_stack_aware_doctor(tmp_path: Path) -> None:
    env_errors = (
        "error: No `pyproject.toml` found in current directory or any parent directory",
        (
            "python: can't open file 'tests/arch/check_code_hygiene.py': "
            "[Errno 2] No such file or directory"
        ),
        "FileNotFoundError: [Errno 2] No such file or directory: 'pytest'",
    )
    for err in env_errors:
        assert classify_failure(err) == FailureClass.ENV_A
    assert classify_failure("AssertionError: expected 3 got 2") == FailureClass.CODE_B

    cpp_repo = tmp_path / "cpp_doctor"
    _seed_cpp_repo(cpp_repo)
    before_files = sorted(p.relative_to(cpp_repo).as_posix() for p in cpp_repo.rglob("*"))
    cpp_doc = cli_json(cpp_repo, "maintain", "doctor")
    after_files = sorted(p.relative_to(cpp_repo).as_posix() for p in cpp_repo.rglob("*"))
    assert before_files == after_files
    assert "pytest" not in cast(dict[str, object], cpp_doc["tools"])

    py_repo = tmp_path / "py_doctor"
    py_repo.mkdir()
    (py_repo / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    apply_install(py_repo, plan_install(py_repo, LocalOsRuntime(), host_ids=("antigravity",)))
    py_doc = cli_json(py_repo, "maintain", "doctor")
    assert "pytest" in cast(dict[str, object], py_doc["tools"])

    vcs = InPlaceBaselineVcs()
    os_rt = LocalOsRuntime()
    proj_path = cpp_repo / ".workflow_loop/project.json"
    pdata = read_json_object(proj_path)
    pdata["quality_gates"] = [{"name": "missing_script", "argv": ["python3", "missing.py"]}]
    atomic_write_json(proj_path, pdata)
    state = start_run(cpp_repo, StrategyId.FROM_SCRATCH, vcs)
    run_dir = cpp_repo / ".workflow_loop/runs" / state.run_id
    confirm_gate(cpp_repo, GateId.DESIGN, vcs, os_rt)
    seed_acceptance(run_dir, [{"ac_id": "AC-01", "mode": "auto"}])
    confirm_gate(cpp_repo, GateId.AC, vcs, os_rt, slice_files=("src/main.cpp",))
    save_session(
        cpp_repo,
        replace(
            load_active_session(cpp_repo),
            current_node="impl",
            sub_phase="run_quality_gates",
            active_ticket=None,
        ),
    )
    env_ticket = advance_next(cpp_repo, vcs, FailGateProc([env_errors[0]]))
    assert env_ticket.action == "waiting_env"
    env_state = load_active_session(cpp_repo)
    assert env_state.status == RunStatus.WAITING_ENV and env_state.repair.same_error_count == 0

    save_session(cpp_repo, replace(env_state, status=RunStatus.ACTIVE))
    code_ticket = advance_next(cpp_repo, vcs, FailGateProc(["AssertionError: expected 3 got 2"]))
    assert code_ticket.action == "dispatch_subagent" and code_ticket.role == "implementer"
    assert load_active_session(cpp_repo).repair.same_error_count == 1


def test_ac03_cross_language_junit_xml_custom_pytest_path_and_pytest11(tmp_path: Path) -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pytest11 = pyproject["project"]["entry-points"]["pytest11"]
    assert "workflow_loop.test_report" in pytest11.values()

    script = tmp_path / "emit_junit.py"
    script.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "out = Path(sys.argv[1])\n"
        "out.parent.mkdir(parents=True, exist_ok=True)\n"
        "out.write_text("
        '\'<testsuite tests="3" failures="0" errors="0" skipped="0">\''
        '\'<testcase classname="pkg.calc" name="TestAdd"/>\''
        '\'<testcase classname="com.example.AppTest" name="testRun"/>\''
        '\'<testcase classname="src/math.test.ts" name="adds"/>\''
        "'</testsuite>', encoding='utf-8')\n",
        encoding="utf-8",
    )
    run_dir = tmp_path / ".workflow_loop/runs/r-ac03"
    runner = SubprocessRunner()
    targets = (
        "pkg/calc",
        "pkg/calc::TestAdd",
        "com.example.AppTest",
        "com/example/AppTest",
        "src/math.test.ts::adds",
    )
    rec_x = run_registered_test(
        tmp_path,
        run_dir,
        "TC-X",
        "junit_xml",
        (sys.executable, str(script), "reports/cross.xml"),
        targets,
        "c1",
        "t1",
        runner,
    )
    assert rec_x.passed and rec_x.exit_code == 0 and rec_x.executed_count == 3
    assert rec_x.skipped_count == 0
    assert not any(t.endswith(".py") for t in rec_x.executed_targets)

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_sample.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    custom_rel = "custom_reports/my.xml"
    rec_py = run_registered_test(
        tmp_path,
        run_dir,
        "TC-PY",
        "pytest_junit",
        (sys.executable, "-m", "pytest", "tests/test_sample.py", f"--junitxml={custom_rel}"),
        ("tests/test_sample.py::test_ok",),
        "c1",
        "t1",
        runner,
    )
    assert rec_py.passed and rec_py.executed_count == 1 and rec_py.skipped_count == 0
    xml_text = (tmp_path / custom_rel).read_text(encoding="utf-8")
    assert 'name="workflow_loop_nodeid"' in xml_text


def test_ac04_cross_language_test_paths_guard_hook_and_closure_digest(tmp_path: Path) -> None:
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    proj_path = tmp_path / ".workflow_loop/project.json"
    pdata = read_json_object(proj_path)
    pdata["test_paths"] = ["spec_tests/"]
    atomic_write_json(proj_path, pdata)

    prod_files = ("src/calc.ts", "src/main.cpp", "pkg/foo.go")
    test_files = (
        "test/calc.test.ts",
        "__tests__/app.spec.tsx",
        "autotests/tst_main.cpp",
        "pkg/foo_test.go",
        "spec_tests/case1.cpp",
    )
    for rel in (*prod_files, *test_files):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("// initial\n", encoding="utf-8")

    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    save_session(
        tmp_path, replace(state, current_node="test_run", sub_phase="dispatch_write_tests")
    )

    for rel in test_files:
        assert verify_test_only_changes((rel,), project_root=tmp_path).passed
        assert handle_pre_tool_hook(tmp_path, "antigravity", rel).allowed
    for rel in prod_files:
        rep = verify_test_only_changes((rel,), project_root=tmp_path)
        assert not rep.passed and rep.items[0].code == "QA_MODIFIED_PRODUCT_CODE"
        assert not handle_pre_tool_hook(tmp_path, "antigravity", rel).allowed

    digest_before = vcs.compute_tree_digest(
        tmp_path, exclude_prefixes=("spec/",), exclude_tests=True
    )
    seed_closure_pair(run_dir, digest_before)
    for rel in test_files:
        (tmp_path / rel).write_text("// edited test\n", encoding="utf-8")
    digest_after_tests = vcs.compute_tree_digest(
        tmp_path, exclude_prefixes=("spec/",), exclude_tests=True
    )
    assert digest_after_tests == digest_before
    assert verify_full_closure(run_dir, digest_after_tests).passed

    (tmp_path / "src/main.cpp").write_text("int main() { return 1; }\n", encoding="utf-8")
    digest_after_prod = vcs.compute_tree_digest(
        tmp_path, exclude_prefixes=("spec/",), exclude_tests=True
    )
    assert digest_after_prod != digest_before
    assert not verify_full_closure(run_dir, digest_after_prod).passed


def test_ac05_cross_language_tech_fidelity_and_seven_product_leak_extensions(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    for rel, body in (
        ("src/real.ts", "export const x = 1;\n"),
        ("src/real.cpp", "int run() { return 0; }\n"),
        ("src/real.go", "package main\nfunc Run() {}\n"),
        ("src/real.rs", "pub fn init() {}\n"),
        ("src/real.py", "def real_fn() -> int:\n    return 1\n"),
    ):
        (tmp_path / rel).write_text(body, encoding="utf-8")

    (tmp_path / "spec/tech").mkdir(parents=True)
    tech_doc = tmp_path / "spec/tech/技01.md"
    tech_doc.write_text(
        "# 技01\n- `src/missing.ts`\n- `src/missing.cpp`\n"
        "- `src/missing.go::Run`\n- `src/missing.rs::init`\n",
        encoding="utf-8",
    )
    bad = check_tech_sync_fidelity(tmp_path, is_final_sync=True)
    assert not bad.passed and len(bad.items) >= 4
    joined = "\n".join(i.actual + " " + i.expected for i in bad.items)
    for missing in ("src/missing.ts", "src/missing.cpp", "src/missing.go", "src/missing.rs"):
        assert missing in joined

    tech_doc.write_text(
        "# 技01\n- `src/real.ts`\n- `src/real.cpp`\n"
        "- `src/real.go::Run`\n- `src/real.rs::init`\n- `src/real.py::real_fn`\n",
        encoding="utf-8",
    )
    assert check_tech_sync_fidelity(tmp_path, is_final_sync=True).passed

    (tmp_path / "spec/功能_跨语言.md").write_text(
        "# 跨语言\n"
        "- src/a.hpp\n- src/b.cc\n- src/c.tsx\n- src/d.jsx\n"
        "- src/e.qml\n- src/f.java\n- src/g.kt\n"
        "- 允许用户格式：flow.drawio、JSON、YAML、Markdown。\n",
        encoding="utf-8",
    )
    leak_rep = check_product_boundary(tmp_path)
    assert not leak_rep.passed and len(leak_rep.items) == 7
    assert all(i.code == "PRODUCT_DOC_CODE_LEAK" for i in leak_rep.items)
    assert check_tech_sync_fidelity(REPO_ROOT, is_final_sync=True).passed


def _dispatch_order_text(root: Path, vcs: InPlaceBaselineVcs, proc: OkProc) -> str:
    ticket = advance_next(root, vcs, proc)
    assert ticket.action == "dispatch_subagent" and ticket.work_order_path
    return (root / ticket.work_order_path).read_text(encoding="utf-8")


def _collect_four_code_orders(root: Path, slice_file: str) -> dict[str, str]:
    vcs = InPlaceBaselineVcs()
    os_rt = LocalOsRuntime()
    proc = OkProc()
    state = start_run(root, StrategyId.FROM_SCRATCH, vcs)
    run_dir = root / ".workflow_loop/runs" / state.run_id
    confirm_gate(root, GateId.DESIGN, vcs, os_rt)
    seed_acceptance(run_dir, [{"ac_id": "AC-01", "mode": "auto"}])
    confirm_gate(root, GateId.AC, vcs, os_rt, slice_files=(slice_file,))

    orders: dict[str, str] = {}
    orders["build"] = _dispatch_order_text(root, vcs, proc)

    cur = load_active_session(root)
    save_session(
        root, replace(cur, current_node="impl", sub_phase="run_quality_gates", active_ticket=None)
    )
    orders["review"] = _dispatch_order_text(root, vcs, proc)

    cur = load_active_session(root)
    save_session(
        root, replace(cur, current_node="impl", sub_phase="dispatch_repair", active_ticket=None)
    )
    orders["repair"] = _dispatch_order_text(root, vcs, proc)

    cur = load_active_session(root)
    save_session(
        root,
        replace(cur, current_node="test_run", sub_phase="dispatch_write_tests", active_ticket=None),
    )
    orders["qa_write"] = _dispatch_order_text(root, vcs, proc)
    return orders


def test_ac06_dynamic_five_standards_injection_across_six_roles(tmp_path: Path) -> None:
    py_marker = "Python 3.11+ 专项设计与自动门禁规范"
    gen_marker = "通用跨语言代码架构与反坏代码规范"
    pe_marker = "提示词分层编写与评测规范"

    cpp_repo = tmp_path / "cpp_std"
    _seed_cpp_repo(cpp_repo)
    cpp_orders = _collect_four_code_orders(cpp_repo, "src/main.cpp")
    for key in ("build", "repair", "review", "qa_write"):
        assert gen_marker in cpp_orders[key]
        assert py_marker not in cpp_orders[key]
        assert pe_marker not in cpp_orders[key]

    py_repo = tmp_path / "py_std"
    py_repo.mkdir()
    (py_repo / "pyproject.toml").write_text("[project]\nname='py'\n", encoding="utf-8")
    (py_repo / "src").mkdir()
    (py_repo / "src/app.py").write_text("X = 1\n", encoding="utf-8")
    apply_install(py_repo, plan_install(py_repo, LocalOsRuntime(), host_ids=("antigravity",)))
    py_orders = _collect_four_code_orders(py_repo, "src/app.py")
    for key in ("build", "repair", "review", "qa_write"):
        assert gen_marker in py_orders[key] and py_marker in py_orders[key]
        assert pe_marker not in py_orders[key]

    prompt_repo = tmp_path / "prompt_std"
    prompt_repo.mkdir()
    (prompt_repo / "pyproject.toml").write_text("[project]\nname='pr'\n", encoding="utf-8")
    (prompt_repo / "prompts/roles/qa").mkdir(parents=True)
    (prompt_repo / "prompts/roles/qa/write_tests.md").write_text("# test\n", encoding="utf-8")
    apply_install(
        prompt_repo, plan_install(prompt_repo, LocalOsRuntime(), host_ids=("antigravity",))
    )
    pr_orders = _collect_four_code_orders(prompt_repo, "prompts/roles/qa/write_tests.md")
    for key in ("build", "repair", "review"):
        assert pe_marker in pr_orders[key]

    spec_repo = tmp_path / "spec_std"
    spec_repo.mkdir()
    apply_install(spec_repo, plan_install(spec_repo, LocalOsRuntime(), host_ids=("antigravity",)))
    write_two_rule_specs(spec_repo, final_tech=False)
    vcs = InPlaceBaselineVcs()
    proc = OkProc()
    state = start_run(spec_repo, StrategyId.FROM_SCRATCH, vcs, keep_spec=True)
    critic_text = _dispatch_order_text(spec_repo, vcs, proc)
    assert "# 双层设计文档核心模板（先图后文）" in critic_text
    assert "# 全局直白写作与对抗自检规范" in critic_text

    save_session(
        spec_repo,
        replace(state, current_node="doc_sync", sub_phase="dispatch_doc_sync", active_ticket=None),
    )
    doc_sync_text = _dispatch_order_text(spec_repo, vcs, proc)
    assert "# 全局直白写作与对抗自检规范" in doc_sync_text


def test_ac07_cli_show_standard_self_check_five_standards_and_docstring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ext_cpp = tmp_path / "uninstalled_cpp"
    ext_cpp.mkdir()
    (ext_cpp / "CMakeLists.txt").write_text("project(demo)\n", encoding="utf-8")
    before = sorted(p.relative_to(ext_cpp).as_posix() for p in ext_cpp.rglob("*"))

    listing = cli_json(ext_cpp, "maintain", "show-standard")
    for key in (
        "code_general",
        "code_python",
        "prompt_engineering",
        "writing_plain",
        "spec_templates",
    ):
        assert key in cast(list[object], listing["standards"])
        doc = cli_json(ext_cpp, "maintain", "show-standard", "--name", key)
        assert doc["kind"] == "standard" and len(str(doc["content"]).strip()) > 50

    generic = cli_json(ext_cpp, "maintain", "show-standard", "--name", "generic_subagent")
    assert generic["kind"] == "host_template" and "{{work_order_path}}" in str(generic["content"])
    after = sorted(p.relative_to(ext_cpp).as_posix() for p in ext_cpp.rglob("*"))
    assert before == after

    rc = cli_main(
        ["--project-root", str(ext_cpp), "maintain", "show-standard", "--name", "unknown_doc"]
    )
    captured = capsys.readouterr()
    assert rc != 0 and "code_general" in captured.err and "generic_subagent" in captured.err

    fresh = tmp_path / "fresh_install"
    fresh.mkdir()
    apply_install(fresh, plan_install(fresh, LocalOsRuntime(), host_ids=("antigravity",)))
    assert run_self_checks(fresh).passed

    real_manifest = load_manifest()
    four_only = dict(list(real_manifest.standard_files.items())[:4])
    monkeypatch.setattr(
        "workflow_loop.interfaces.installer.install.load_manifest",
        lambda: replace(real_manifest, standard_files=four_only),
    )
    rep = run_self_checks(fresh)
    assert not rep.passed
    assert any(
        i.code == "SELF_CHECK_PROMPTS_INCOMPLETE"
        and i.expected == "5 份内置标准规范与 11 份角色模板"
        for i in rep.items
    )

    doc_str = load_standard_doc.__doc__ or ""
    assert "five" in doc_str.lower() and "four" not in doc_str.lower()


def test_regression_src_python_product_file_not_treated_as_test(tmp_path: Path) -> None:
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))

    prod_rel = "src/workflow_loop/test_report.py"
    prod_path = tmp_path / prod_rel
    prod_path.parent.mkdir(parents=True, exist_ok=True)
    prod_path.write_text("VALUE = 1\n", encoding="utf-8")

    assert is_test_path(prod_rel, project_root=tmp_path) is False
    assert is_test_path("src/pkg/foo_test.py", project_root=tmp_path) is False
    assert is_test_path("pkg/test_util.py", project_root=tmp_path) is True
    assert is_test_path("src/pkg/tests/test_inner.py", project_root=tmp_path) is True
    assert is_test_path("src/app/calc.test.ts", project_root=tmp_path) is True

    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    run_dir = tmp_path / ".workflow_loop/runs" / state.run_id
    save_session(
        tmp_path, replace(state, current_node="test_run", sub_phase="dispatch_write_tests")
    )

    guard_rep = verify_test_only_changes((prod_rel,), project_root=tmp_path)
    assert not guard_rep.passed and guard_rep.items[0].code == "QA_MODIFIED_PRODUCT_CODE"
    assert not handle_pre_tool_hook(tmp_path, "antigravity", prod_rel).allowed

    scanned = scan_workspace_files(tmp_path, exclude_prefixes=("spec/",), exclude_tests=True)
    assert prod_rel in scanned
    assert prod_rel in scan_workspace_files(
        REPO_ROOT, exclude_prefixes=("spec/",), exclude_tests=True
    )

    digest_before = vcs.compute_tree_digest(
        tmp_path, exclude_prefixes=("spec/",), exclude_tests=True
    )
    seed_closure_pair(run_dir, digest_before)
    prod_path.write_text("VALUE = 2\n", encoding="utf-8")
    digest_after = vcs.compute_tree_digest(
        tmp_path, exclude_prefixes=("spec/",), exclude_tests=True
    )
    assert digest_after != digest_before
    assert not verify_full_closure(run_dir, digest_after).passed

    proj_path = tmp_path / ".workflow_loop/project.json"
    pdata = read_json_object(proj_path)
    pdata["test_globs"] = ["src/custom/**/test_*.py"]
    atomic_write_json(proj_path, pdata)
    assert is_test_path("src/custom/test_explicit.py", project_root=tmp_path) is True
    assert is_test_path(prod_rel, project_root=tmp_path) is False


def test_regression_code_file_not_found_classifies_as_code_b(tmp_path: Path) -> None:
    code_b_errors = (
        (
            "FAILED tests/unit/test_export.py::test_save - "
            "FileNotFoundError: [Errno 2] No such file or directory: '/tmp/pytest-0/output.json'"
        ),
        "E   FileNotFoundError: [Errno 2] No such file or directory: 'build/missing_artifact.txt'",
        "FileNotFoundError: [Errno 2] No such file or directory: 'output.json'",
        (
            "Traceback (most recent call last):\n"
            '  File "src/app.py", line 10, in load\n'
            "FileNotFoundError: [Errno 2] No such file or directory: 'missing_cache'\n"
            "FAILED tests/unit/test_app.py::test_load\n"
        ),
    )
    for err in code_b_errors:
        assert classify_failure(err) == FailureClass.CODE_B
    assert (
        classify_failure("FileNotFoundError: [Errno 2] No such file or directory: 'cmake'")
        == FailureClass.ENV_A
    )

    cpp_repo = tmp_path / "code_b_repo"
    _seed_cpp_repo(cpp_repo)
    proj_path = cpp_repo / ".workflow_loop/project.json"
    pdata = read_json_object(proj_path)
    pdata["quality_gates"] = [{"name": "export_test", "argv": ["python3", "-m", "pytest"]}]
    atomic_write_json(proj_path, pdata)

    vcs = InPlaceBaselineVcs()
    os_rt = LocalOsRuntime()
    state = start_run(cpp_repo, StrategyId.FROM_SCRATCH, vcs)
    run_dir = cpp_repo / ".workflow_loop/runs" / state.run_id
    confirm_gate(cpp_repo, GateId.DESIGN, vcs, os_rt)
    seed_acceptance(run_dir, [{"ac_id": "AC-01", "mode": "auto"}])
    confirm_gate(cpp_repo, GateId.AC, vcs, os_rt, slice_files=("src/main.cpp",))
    save_session(
        cpp_repo,
        replace(
            load_active_session(cpp_repo),
            current_node="impl",
            sub_phase="run_quality_gates",
            active_ticket=None,
        ),
    )
    ticket = advance_next(cpp_repo, vcs, FailGateProc([code_b_errors[0]]))
    assert ticket.action == "dispatch_subagent" and ticket.role == "implementer"
    repaired_state = load_active_session(cpp_repo)
    assert repaired_state.status == RunStatus.ACTIVE
    assert repaired_state.repair.same_error_count == 1


def test_regression_qt_test_dual_dash_o_and_mixed_junit_flags(tmp_path: Path) -> None:
    qt_script = tmp_path / "fake_qt_test.py"
    qt_script.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "xml_target = ''\n"
        "for i, tok in enumerate(args):\n"
        "    if tok == '-o' and i + 1 < len(args) and args[i + 1].endswith(',junitxml'):\n"
        "        xml_target = args[i + 1][:-len(',junitxml')]\n"
        "    elif tok.startswith('--junitxml='):\n"
        "        xml_target = tok.split('=', 1)[1]\n"
        "out = Path(xml_target)\n"
        "out.parent.mkdir(parents=True, exist_ok=True)\n"
        "out.write_text("
        '\'<testsuite tests="2" failures="0" errors="0" skipped="0">\''
        '\'<testcase classname="WidgetTest" name="testResize"/>\''
        '\'<testcase classname="WidgetTest" name="testPaint"/>\''
        "'</testsuite>', encoding='utf-8')\n",
        encoding="utf-8",
    )
    run_dir = tmp_path / ".workflow_loop/runs/r-qt"
    runner = SubprocessRunner()

    decoy_txt = tmp_path / "-,txt"
    decoy_txt.write_text("keep-me\n", encoding="utf-8")
    rec_qt = run_registered_test(
        tmp_path,
        run_dir,
        "TC-QT",
        "junit_xml",
        (sys.executable, str(qt_script), "-o", "-,txt", "-o", "reports/qt.xml,junitxml"),
        ("WidgetTest::testResize", "WidgetTest::testPaint"),
        "c1",
        "t1",
        runner,
    )
    assert rec_qt.passed and rec_qt.executed_count == 2 and rec_qt.skipped_count == 0
    assert decoy_txt.is_file() and (tmp_path / "reports/qt.xml").is_file()

    decoy_verbose = tmp_path / "verbose"
    decoy_verbose.write_text("do-not-delete\n", encoding="utf-8")
    rec_mixed = run_registered_test(
        tmp_path,
        run_dir,
        "TC-MIX",
        "junit_xml",
        (sys.executable, str(qt_script), "-o", "verbose", "--junitxml=reports/out.xml"),
        ("WidgetTest::testResize",),
        "c1",
        "t1",
        runner,
    )
    assert rec_mixed.passed and rec_mixed.executed_count == 2 and rec_mixed.skipped_count == 0
    assert decoy_verbose.is_file() and (tmp_path / "reports/out.xml").is_file()


def test_regression_quality_gates_strict_cli_and_malformed_config_validation(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cpp_repo = tmp_path / "strict_gates_repo"
    _seed_cpp_repo(cpp_repo)

    invalid_cli_cases = (
        ("maintain", "set-quality-gates", "--name", "cpp_lint", "--replace"),
        ("maintain", "set-quality-gates", "--name", "cpp_lint"),
        ("maintain", "set-quality-gates", "--replace"),
        ("maintain", "set-quality-gates", "--clear", "--gates-json", "[]"),
        ("maintain", "set-quality-gates", "--clear", "--", "echo", "ok"),
        ("maintain", "set-quality-gates", "--remove", "cpp_lint", "--", "echo", "ok"),
    )
    for argv in invalid_cli_cases:
        rc = cli_main(["--project-root", str(cpp_repo), *argv])
        captured = capsys.readouterr()
        assert rc != 0 and "QUALITY_GATES_INVALID" in captured.err

    proj_path = cpp_repo / ".workflow_loop/project.json"
    bad_payloads: tuple[object, ...] = (
        [{"name": "bad_str_argv", "argv": "ruff check ."}],
        [{"name": "", "argv": ["echo", "ok"]}],
        [{"name": "bad_empty_argv", "argv": []}],
        {"name": "not_a_list", "argv": ["echo", "ok"]},
    )
    for bad in bad_payloads:
        pdata = read_json_object(proj_path)
        pdata["quality_gates"] = bad
        atomic_write_json(proj_path, pdata)
        with pytest.raises(WorkflowError) as exc_info:
            load_quality_gates(cpp_repo)
        assert exc_info.value.code == "QUALITY_GATES_INVALID"

        rc = cli_main(["--project-root", str(cpp_repo), "maintain", "set-quality-gates"])
        captured = capsys.readouterr()
        assert rc != 0 and "QUALITY_GATES_INVALID" in captured.err


def test_regression_test_path_dot_empty_slash_boundaries_and_pre_tool_hook(
    tmp_path: Path,
) -> None:
    empty_or_root_inputs = ("", "   ", ".", "./", "./.", "/", "///", "///././//.", "..")
    for raw in empty_or_root_inputs:
        assert is_test_path(raw) is False

    assert is_test_path(".", PathPolicy(test_globs=("*",))) is False
    assert is_test_path("tests//test_ok.py") is True
    assert is_test_path("src//workflow_loop/test_report.py") is False
    assert is_test_path("src/./workflow_loop//test_report.py") is False

    noisy_policy = PathPolicy(
        test_paths=(".", "./", "spec_tests//sub/"),
        test_globs=(".", "./", "///", "src/custom/**/test_*.py"),
    )
    assert is_test_path("spec_tests//sub//case1.cpp", noisy_policy) is True
    assert is_test_path("src/custom//test_explicit.py", noisy_policy) is True
    assert is_test_path("src/app.py", noisy_policy) is False

    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    save_session(
        tmp_path, replace(state, current_node="test_run", sub_phase="dispatch_write_tests")
    )

    for blocked_target in (str(tmp_path), ".", "./.", "///"):
        decision = handle_pre_tool_hook(tmp_path, "antigravity", blocked_target)
        assert decision.allowed is False
        assert json.loads(decision.stdout_json)["decision"] == "deny"

    allowed_decision = handle_pre_tool_hook(tmp_path, "antigravity", "tests//test_ok.py")
    assert allowed_decision.allowed is True


def test_regression_traceback_file_not_found_without_failed_line_classifies_code_b(
    tmp_path: Path,
) -> None:
    traceback_no_failed = (
        "Traceback (most recent call last):\n"
        '  File "src/app.py", line 10, in load\n'
        "FileNotFoundError: [Errno 2] No such file or directory: 'missing_cache'"
    )
    prefixed_truncated = f"TC-01: {traceback_no_failed}"
    unittest_error = (
        "======================================================================\n"
        "ERROR: test_load (tests.test_app.TestApp)\n"
        "----------------------------------------------------------------------\n"
        f"{traceback_no_failed}\n"
    )
    frame_only = (
        '  File "src/app.py", line 10, in load\n'
        "FileNotFoundError: [Errno 2] No such file or directory: 'missing_cache'"
    )
    for err in (traceback_no_failed, prefixed_truncated, unittest_error, frame_only, "", "   "):
        assert classify_failure(err) == FailureClass.CODE_B

    traceback_missing_dep = (
        "Traceback (most recent call last):\n"
        '  File "tests/test_app.py", line 1, in <module>\n'
        "ModuleNotFoundError: No module named 'missing_dep'"
    )
    assert classify_failure(traceback_missing_dep) == FailureClass.ENV_A
    for env_err in (
        "FileNotFoundError: [Errno 2] No such file or directory: 'pytest'",
        "[Errno 2] No such file or directory: 'cmake'",
        "[Errno 2] No such file or directory: 'python3.11'",
        "[Errno 2] No such file or directory: 'ruff.exe'",
    ):
        assert classify_failure(env_err) == FailureClass.ENV_A

    cpp_repo = tmp_path / "traceback_code_b_repo"
    _seed_cpp_repo(cpp_repo)
    proj_path = cpp_repo / ".workflow_loop/project.json"
    pdata = read_json_object(proj_path)
    pdata["quality_gates"] = [{"name": "app_script", "argv": ["python3", "run_app.py"]}]
    atomic_write_json(proj_path, pdata)

    vcs = InPlaceBaselineVcs()
    os_rt = LocalOsRuntime()
    state = start_run(cpp_repo, StrategyId.FROM_SCRATCH, vcs)
    run_dir = cpp_repo / ".workflow_loop/runs" / state.run_id
    confirm_gate(cpp_repo, GateId.DESIGN, vcs, os_rt)
    seed_acceptance(run_dir, [{"ac_id": "AC-01", "mode": "auto"}])
    confirm_gate(cpp_repo, GateId.AC, vcs, os_rt, slice_files=("src/main.cpp",))
    save_session(
        cpp_repo,
        replace(
            load_active_session(cpp_repo),
            current_node="impl",
            sub_phase="run_quality_gates",
            active_ticket=None,
        ),
    )
    ticket = advance_next(cpp_repo, vcs, FailGateProc([traceback_no_failed]))
    assert ticket.action == "dispatch_subagent" and ticket.role == "implementer"
    repaired = load_active_session(cpp_repo)
    assert repaired.status == RunStatus.ACTIVE and repaired.repair.same_error_count == 1


def test_regression_test_path_blocks_absolute_unc_traversal_null_and_hook_escape(
    tmp_path: Path,
) -> None:
    blocked_paths = (
        "/tmp/other_repo/tests/test_evil.py",
        "/tmp/other_repo/src/test_report.py",
        "/tmp/foo_test.go",
        "/tests/test_a.py",
        "C:/other/tests/a.py",
        "C:\\other\\tests\\test_a.py",
        "d:tests/test_a.py",
        "./C:/other/tests/a.py",
        "\\\\server\\share\\tests\\test_evil.py",
        "//server/share/tests/test_evil.py",
        "\\\\?\\C:\\other\\tests\\test_evil.py",
        "\\tests\\test_evil.py",
        "../tests/test_evil.py",
        "tests/../src/main.cpp",
        "tests\\..\\src\\main.cpp",
        "./../tests/test_evil.py",
        "tests/sub/../../src/app.py",
        "tests/test_ok.py\x00",
        "tests/\x00test_ok.py",
    )
    for bad in blocked_paths:
        assert is_test_path(bad) is False

    for valid in (
        "tests/test_ok.py",
        "./tests/test_ok.py",
        "tests\\test_ok.py",
        "tests//sub/test_ok.py",
    ):
        assert is_test_path(valid) is True

    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    apply_install(tmp_path, plan_install(tmp_path, os_rt, host_ids=("antigravity",)))
    proj_path = tmp_path / ".workflow_loop/project.json"
    pdata = read_json_object(proj_path)
    dirty_paths = [
        "/tmp/tests",
        "C:/other/tests",
        "\\\\server\\share\\tests",
        "../tests",
        "tests/../src",
        "tests\x00/",
        "./spec_tests/",
    ]
    dirty_globs = [
        "/tmp/*.py",
        "C:/*.py",
        "\\\\server\\share\\*.py",
        "../**/*.py",
        "tests/../*.py",
        "tests/\x00*.py",
        "src/custom/**/test_*.py",
    ]
    pdata["test_paths"] = dirty_paths
    pdata["test_globs"] = dirty_globs
    atomic_write_json(proj_path, pdata)

    loaded_policy = load_test_path_policy(tmp_path)
    assert loaded_policy.test_paths == ("spec_tests",)
    assert loaded_policy.test_globs == ("src/custom/**/test_*.py",)

    raw_policy = PathPolicy(test_paths=tuple(dirty_paths), test_globs=tuple(dirty_globs))
    assert is_test_path("spec_tests/case1.cpp", raw_policy) is True
    assert is_test_path("src/custom/test_explicit.py", raw_policy) is True
    assert is_test_path("src/main.cpp", raw_policy) is False
    for bad in blocked_paths:
        assert is_test_path(bad, raw_policy) is False

    for bad_change in (
        "tests/../src/main.cpp",
        "/tmp/other_repo/tests/test_evil.py",
        "C:/other/tests/a.py",
        "\\\\server\\share\\tests\\test_evil.py",
        "tests/test_ok.py\x00",
    ):
        rep = verify_test_only_changes((bad_change,), project_root=tmp_path)
        assert not rep.passed and rep.items[0].code == "QA_MODIFIED_PRODUCT_CODE"
    assert verify_test_only_changes(
        ("tests/test_ok.py", "./spec_tests/case1.cpp"), project_root=tmp_path
    ).passed

    state = start_run(tmp_path, StrategyId.FROM_SCRATCH, vcs)
    save_session(
        tmp_path, replace(state, current_node="test_run", sub_phase="dispatch_write_tests")
    )
    hook_blocked = (
        "/tmp/other_repo/tests/test_evil.py",
        "/tmp/other_repo/src/test_report.py",
        "/tmp/foo_test.go",
        "C:/other/tests/a.py",
        "\\\\server\\share\\tests\\test_evil.py",
        "../tests/test_evil.py",
        "tests/../src/main.cpp",
        "tests/test_ok.py\x00",
        str(tmp_path / "src/biz.py"),
    )
    for target in hook_blocked:
        decision = handle_pre_tool_hook(tmp_path, "antigravity", target)
        assert decision.allowed is False
        assert json.loads(decision.stdout_json)["decision"] == "deny"

    for allowed in (
        str(tmp_path / "tests/test_ok.py"),
        "./tests/test_ok.py",
        "spec_tests/case1.cpp",
    ):
        assert handle_pre_tool_hook(tmp_path, "antigravity", allowed).allowed is True


def test_regression_prefixed_missing_exec_errno2_and_test_run_waiting_env(
    tmp_path: Path,
) -> None:
    env_a_cases = (
        "TC-01: [Errno 2] No such file or directory: 'nonexistent_ctest_bin_xyz'",
        "TC-01: [Errno 2] No such file or directory: 'ctest'",
        "TC-01: [Errno 2] No such file or directory: 'pytest'",
        "TC-01: FileNotFoundError: [Errno 2] No such file or directory: 'ctest'",
        "TC-01: FileNotFoundError: [Errno 2] No such file or directory: 'g++'",
        "TC-01: [Errno 2] No such file or directory: 'python3.11'",
        "TC-01: [Errno 2] No such file or directory: 'ruff.exe'",
    )
    for err in env_a_cases:
        assert classify_failure(err) == FailureClass.ENV_A

    code_b_cases = (
        (
            "TC-01: Traceback (most recent call last):\n"
            '  File "src/app.py", line 10, in load\n'
            "FileNotFoundError: [Errno 2] No such file or directory: 'missing_cache'"
        ),
        (
            'TC-01: File "src/app.py", line 10, in load\n'
            "FileNotFoundError: [Errno 2] No such file or directory: 'missing_cache'"
        ),
        (
            "TC-01: FAILED tests/unit/test_app.py::test_load - "
            "FileNotFoundError: [Errno 2] No such file or directory: 'ctest'"
        ),
        "TC-01: [Errno 2] No such file or directory: 'output.json'",
        "TC-01: [Errno 2] No such file or directory: 'build/missing_artifact.txt'",
        "TC-01: E   FileNotFoundError: [Errno 2] No such file or directory: 'missing_cache'",
    )
    for err in code_b_cases:
        assert classify_failure(err) == FailureClass.CODE_B

    cpp_repo = tmp_path / "test_run_missing_bin"
    _seed_cpp_repo(cpp_repo)
    vcs = InPlaceBaselineVcs()
    os_rt = LocalOsRuntime()
    state = start_run(cpp_repo, StrategyId.FROM_SCRATCH, vcs)
    run_dir = cpp_repo / ".workflow_loop/runs" / state.run_id
    confirm_gate(cpp_repo, GateId.DESIGN, vcs, os_rt)
    seed_acceptance(run_dir, [{"ac_id": "AC-01", "mode": "auto"}])
    confirm_gate(cpp_repo, GateId.AC, vcs, os_rt, slice_files=("src/main.cpp",))
    atomic_write_json(
        run_dir / "test_plan.json",
        {
            "ticket_id": "tk-test-plan",
            "full_test_entry": ["nonexistent_ctest_bin_xyz"],
            "test_cases": [
                {
                    "tc_id": "TC-01",
                    "ac_ids": ["AC-01"],
                    "adapter": "junit_xml",
                    "argv": ["nonexistent_ctest_bin_xyz", "--output-junit", "{junit_xml}"],
                    "targets": ["Suite::Case1"],
                }
            ],
            "manual_only_ac_ids": [],
        },
    )
    save_session(
        cpp_repo,
        replace(
            load_active_session(cpp_repo),
            current_node="test_run",
            sub_phase="execute_tests",
            active_ticket=None,
        ),
    )
    ticket = advance_next(cpp_repo, vcs, SubprocessRunner(), os_rt=os_rt)
    assert ticket.action == "waiting_env"
    after_state = load_active_session(cpp_repo)
    assert after_state.status == RunStatus.WAITING_ENV
    assert after_state.repair.same_error_count == 0


def test_regression_set_quality_gates_empty_derived_name_and_strict_write_boundaries(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cpp_repo = tmp_path / "gate_write_guard_repo"
    _seed_cpp_repo(cpp_repo)
    cli_json(
        cpp_repo,
        "maintain",
        "set-quality-gates",
        "--name",
        "cpp_ok",
        "--",
        "echo",
        "ok",
    )
    proj_path = cpp_repo / ".workflow_loop/project.json"
    snapshot_before = proj_path.read_text(encoding="utf-8")

    invalid_gate_cases: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--", ".")),
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--", "/")),
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--", "./")),
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--", "./.")),
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--", "..")),
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--", "///")),
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--", "\\")),
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--", "C:/")),
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--name", "", "--", "echo")),
        (
            "QUALITY_GATES_INVALID",
            ("maintain", "set-quality-gates", "--name", "   ", "--", "echo"),
        ),
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--gates-json", "")),
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--remove", "")),
        ("QUALITY_GATES_INVALID", ("maintain", "set-quality-gates", "--remove", "   ")),
        (
            "QUALITY_GATES_INVALID",
            (
                "maintain",
                "set-quality-gates",
                "--gates-json",
                '[{"name":"dup","argv":["echo","1"]},{"name":"dup","argv":["echo","2"]}]',
            ),
        ),
        (
            "ARGV_SHELL_CHAIN_FORBIDDEN",
            ("maintain", "set-quality-gates", "--name", "chain", "--", "echo", "ok", "&&", "ls"),
        ),
        (
            "ARGV_SHELL_CHAIN_FORBIDDEN",
            ("maintain", "set-test-entry", "--", "pytest", "&&", "ls"),
        ),
    )
    for expected_code, argv in invalid_gate_cases:
        rc = cli_main(["--project-root", str(cpp_repo), *argv])
        captured = capsys.readouterr()
        assert rc != 0 and expected_code in captured.err
        assert proj_path.read_text(encoding="utf-8") == snapshot_before
        assert load_quality_gates(cpp_repo) == (QualityGateSpec("cpp_ok", ("echo", "ok")),)


def test_regression_plain_text_maintain_show_standard_and_set_quality_gates(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cpp_repo = tmp_path / "plain_text_maintain"
    _seed_cpp_repo(cpp_repo)

    rc_std = cli_main(["--project-root", str(cpp_repo), "maintain", "show-standard"])
    out_std = capsys.readouterr().out
    assert rc_std == 0
    assert "命令已执行完成。" not in out_std
    for expected in (
        "内置标准规范",
        "code_general",
        "code_python",
        "prompt_engineering",
        "spec_templates",
        "writing_plain",
        "内置宿主模板",
        "generic_subagent",
    ):
        assert expected in out_std

    rc_doc = cli_main(
        ["--project-root", str(cpp_repo), "maintain", "show-standard", "--name", "code_general"]
    )
    out_doc = capsys.readouterr().out
    assert rc_doc == 0 and "通用跨语言代码架构与反坏代码规范" in out_doc

    rc_empty = cli_main(["--project-root", str(cpp_repo), "maintain", "set-quality-gates"])
    out_empty = capsys.readouterr().out
    assert rc_empty == 0
    assert "命令已执行完成。" not in out_empty
    assert "是否已配置质量门禁：否" in out_empty
    assert "已配置质量门禁（0 项）：无" in out_empty

    rc_self = cli_main(["--project-root", str(REPO_ROOT), "maintain", "set-quality-gates"])
    out_self = capsys.readouterr().out
    assert rc_self == 0
    assert "是否已配置质量门禁：是" in out_self
    assert "已配置质量门禁（8 项）" in out_self
    for gate_name in (
        "ruff_format",
        "ruff_lint",
        "code_hygiene",
        "mypy_strict",
        "vulture_dead_code",
        "import_linter",
        "prompt_lint",
        "pytest_unit",
    ):
        assert gate_name in out_self
