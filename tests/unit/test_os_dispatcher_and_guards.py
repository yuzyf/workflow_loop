"""Cross-platform OS strategy dispatcher and low-level hardening tests."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from workflow_loop.adapters.os_runtime import (
    DarwinOsAdapter,
    LinuxOsAdapter,
    LocalOsRuntime,
    WindowsOsAdapter,
    get_os_adapter,
    terminate_process_tree,
)
from workflow_loop.adapters.process_ctl import SubprocessRunner, validate_safe_argv
from workflow_loop.adapters.vcs import InPlaceBaselineVcs, scan_workspace_files
from workflow_loop.core.atomic_io import file_lock
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.path_guard import normalize_rel_path, resolve_in_root
from workflow_loop.core.ports import ProcessResult
from workflow_loop.core.prompting import load_standard_doc
from workflow_loop.domains.spec_checker.section_checker import check_spec_required_sections
from workflow_loop.domains.test_runner.adapters import parse_junit_xml_report
from workflow_loop.test_report import PYTEST_NODEID_PROPERTY, pytest_collection_modifyitems


def test_os_dispatcher_routes_darwin_linux_windows_policies(tmp_path: Path) -> None:
    darwin = get_os_adapter("darwin", home_dir=tmp_path)
    assert isinstance(darwin, DarwinOsAdapter)
    assert darwin.platform_key() == "darwin"
    assert darwin.spawn_policy().start_new_session is True
    assert darwin.global_tool_paths().bin_path == (tmp_path / ".local/bin/workflow").resolve()
    assert (
        darwin.global_tool_paths().tool_dir
        == (tmp_path / ".local/share/uv/tools/workflow-loop").resolve()
    )

    linux = get_os_adapter(
        "linux", home_dir=tmp_path, env_map={"XDG_DATA_HOME": str(tmp_path / "xdg_data")}
    )
    assert isinstance(linux, LinuxOsAdapter)
    assert linux.platform_key() == "linux"
    assert linux.global_tool_paths().tool_dir == tmp_path / "xdg_data/uv/tools/workflow-loop"

    windows = get_os_adapter(
        "windows", home_dir=tmp_path, env_map={"APPDATA": str(tmp_path / "Roaming")}
    )
    assert isinstance(windows, WindowsOsAdapter)
    assert windows.platform_key() == "windows"
    assert windows.spawn_policy().start_new_session is False
    assert windows.spawn_policy().creationflags != 0
    assert windows.global_tool_paths().bin_path == (tmp_path / ".local/bin/workflow.exe").resolve()
    assert windows.global_tool_paths().tool_dir == tmp_path / "Roaming/uv/tools/workflow-loop"

    with pytest.raises(WorkflowError, match="不支持的操作系统平台"):
        get_os_adapter("solaris")
    terminate_process_tree(0)


def test_path_guard_stale_lock_build_dir_ignores_and_utf8_replace(tmp_path: Path) -> None:
    with pytest.raises(WorkflowError, match="空字节"):
        normalize_rel_path("src/a\x00.py")
    for bad in ("CON", "src/nul.txt", "docs/COM1.md", "LPT9"):
        with pytest.raises(WorkflowError, match="Windows 保留设备名"):
            normalize_rel_path(bad)

    # Dead-PID stale lock is automatically reclaimed without timing out
    lock_file = tmp_path / ".workflow_loop/.state.lock"
    lock_file.parent.mkdir(parents=True)
    lock_file.write_text("99999999\n", encoding="ascii")
    with file_lock(lock_file, timeout_s=0.5):
        assert lock_file.is_file()
    assert not lock_file.exists()

    # Build/cache dirs across JS/Rust/C++/Python are excluded from workspace scans
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("X = 1\n", encoding="utf-8")
    for ignored in (
        "dist",
        "build",
        "target",
        "out",
        ".next",
        "venv",
        "coverage",
        ".hypothesis",
        ".eggs",
        "htmlcov",
    ):
        d = tmp_path / ignored
        d.mkdir()
        (d / "artifact.bin").write_bytes(b"binary")
    linter_cache = tmp_path / ".import_linter_cache"
    linter_cache.mkdir()
    (linter_cache / "foo.json").write_text("{}", encoding="utf-8")
    scanned = scan_workspace_files(tmp_path)
    assert ".import_linter_cache/foo.json" not in scanned
    assert list(scanned) == ["src/app.py"]

    # Non-UTF-8 raw subprocess bytes do not crash with UnicodeDecodeError
    res = SubprocessRunner().run(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok-\\xff\\xfe-end')"],
        tmp_path,
        timeout_s=10.0,
    )
    assert res.exit_code == 0 and "ok-" in res.stdout and "-end" in res.stdout


def test_vcs_respects_gitignore_and_prunes_wildcard_caches(tmp_path: Path) -> None:
    repo = tmp_path / "git_repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    (repo / ".gitignore").write_text("my_custom_cache/\n*.mycache\n", encoding="utf-8")
    (repo / "my_custom_cache").mkdir()
    (repo / "my_custom_cache/data.bin").write_bytes(b"cached")
    (repo / "src").mkdir()
    (repo / "src/temp.mycache").write_text("ignore", encoding="utf-8")
    (repo / "src/tracked.py").write_text("A = 1\n", encoding="utf-8")
    (repo / ".workflow_loop").mkdir()
    (repo / ".workflow_loop/state.json").write_text("{}\n", encoding="utf-8")
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "add",
            "-f",
            ".gitignore",
            "src/tracked.py",
            ".workflow_loop/state.json",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=tester",
            "-c",
            "user.email=tester@example.com",
            "commit",
            "-m",
            "init",
        ],
        check=True,
        capture_output=True,
    )
    (repo / "src/untracked.py").write_text("B = 2\n", encoding="utf-8")
    (repo / "src/中文源码.py").write_text("C = 3\n", encoding="utf-8")

    git_scanned = scan_workspace_files(repo)
    assert "my_custom_cache/data.bin" not in git_scanned
    assert "src/temp.mycache" not in git_scanned
    assert ".workflow_loop/state.json" not in git_scanned
    assert list(git_scanned) == [
        ".gitignore",
        "src/tracked.py",
        "src/untracked.py",
        "src/中文源码.py",
    ]

    plain = tmp_path / "plain_dir"
    (plain / "demo.egg-info").mkdir(parents=True)
    (plain / "demo.egg-info/PKG-INFO").write_text("Name: demo\n", encoding="utf-8")
    (plain / ".coverage.1234").write_bytes(b"cov")
    (plain / "a.pyc").write_bytes(b"\x00\x01")
    (plain / "tsconfig.tsbuildinfo").write_text("{}\n", encoding="utf-8")
    (plain / "cmake-build-debug").mkdir()
    (plain / "cmake-build-debug/out.o").write_bytes(b"obj")
    (plain / "Thumbs.db").write_bytes(b"thumb")
    (plain / ".eslintcache").write_text("{}\n", encoding="utf-8")
    (plain / "src").mkdir()
    (plain / "src/ok.py").write_text("OK = True\n", encoding="utf-8")

    plain_scanned = scan_workspace_files(plain)
    assert list(plain_scanned) == ["src/ok.py"]


def test_diff_since_baseline_excludes_git_ignored_untracked_and_keeps_real_deletes(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "git_diff_repo"
    repo.mkdir()
    global_ignore = tmp_path / "global_ignore"
    global_ignore.write_text("", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "core.excludesFile", str(global_ignore)],
        check=True,
        capture_output=True,
    )
    (repo / ".gitignore").write_text("", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src/tracked.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "src/forced_tracked.log").write_text("tracked-log\n", encoding="utf-8")
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "add",
            "-f",
            ".gitignore",
            "src/tracked.py",
            "src/forced_tracked.log",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=tester",
            "-c",
            "user.email=tester@example.com",
            "commit",
            "-m",
            "init",
        ],
        check=True,
        capture_output=True,
    )

    (repo / "local").mkdir()
    (repo / "local/notes.local").write_text("keep on disk\n", encoding="utf-8")
    (repo / "src/中文缓存.local").write_text("keep cn on disk\n", encoding="utf-8")
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.local.json").write_text("{}\n", encoding="utf-8")
    (repo / "src/untracked_to_delete.py").write_text("DEL = True\n", encoding="utf-8")

    vcs = InPlaceBaselineVcs()
    baseline_dir = tmp_path / "baseline"
    baseline_files = vcs.capture_baseline(repo, baseline_dir)
    assert "local/notes.local" in baseline_files
    assert "src/中文缓存.local" in baseline_files
    assert ".claude/settings.local.json" in baseline_files

    (repo / ".gitignore").write_text("local/\n*.local\n*.log\n", encoding="utf-8")
    global_ignore.write_text("**/.claude/settings.local.json\n", encoding="utf-8")
    (repo / "src/untracked_to_delete.py").unlink()
    (repo / "src/forced_tracked.log").unlink()

    diff = vcs.diff_since_baseline(repo, baseline_dir)
    assert "local/notes.local" not in diff.deleted
    assert "src/中文缓存.local" not in diff.deleted
    assert ".claude/settings.local.json" not in diff.deleted
    assert diff.deleted == ("src/forced_tracked.log", "src/untracked_to_delete.py")
    assert ".gitignore" in diff.modified


def test_path_guard_and_argv_security(tmp_path: Path) -> None:
    assert normalize_rel_path("./src\\app\\main.py") == "src/app/main.py"
    resolved = resolve_in_root(tmp_path, "src/app.py")
    assert resolved == (tmp_path / "src/app.py").resolve()
    with pytest.raises(WorkflowError, match="越界"):
        normalize_rel_path("../secret.txt")
    with pytest.raises(WorkflowError, match="Shell"):
        validate_safe_argv(["echo", "hi", "&&", "rm", "-rf", "/"])
    local_os = LocalOsRuntime()
    assert local_os.platform_key() in {"darwin", "linux", "windows"}
    assert isinstance(local_os.env(), dict)
    runner = SubprocessRunner()
    res: ProcessResult = runner.run([sys.executable, "-c", "print('ok')"], tmp_path, timeout_s=10.0)
    assert res.exit_code == 0 and res.stdout.strip() == "ok" and res.duration_ms >= 0


def test_spec_templates_and_required_sections_checker(tmp_path: Path) -> None:
    tpl = load_standard_doc("spec_templates")
    for token in ("产品背景与目标", "功能边界", "异常情况", "总架构.md"):
        assert token in tpl

    repo_root = Path(__file__).resolve().parents[2]
    assert check_spec_required_sections(repo_root).passed

    spec = tmp_path / "spec"
    (spec / "tech").mkdir(parents=True)
    (spec / "产品总说明.md").write_text("# 产品\n## 1. 术语\n", encoding="utf-8")
    (spec / "功能_演示.md").write_text("# 演示\n## 1. 规则\n", encoding="utf-8")
    (spec / "tech/总架构.md").write_text("# 架构\n## 1. 杂项\n", encoding="utf-8")
    (spec / "tech/技01_演示.md").write_text("# 技01\n## 1. 杂项\n", encoding="utf-8")

    rep = check_spec_required_sections(tmp_path)
    assert not rep.passed
    assert all(item.code == "SPEC_MISSING_REQUIRED_SECTION" for item in rep.items)
    locs = {item.location for item in rep.items}
    assert locs == {
        "spec/产品总说明.md",
        "spec/功能_演示.md",
        "spec/tech/总架构.md",
        "spec/tech/技01_演示.md",
    }


def test_pytest_report_hook_and_junit_nodeid_parsing(tmp_path: Path) -> None:
    class _Item:
        def __init__(self, nodeid: str) -> None:
            self.nodeid = nodeid
            self.user_properties: list[tuple[str, object]] = [(PYTEST_NODEID_PROPERTY, "stale")]

    item = _Item("tests/qa/test_demo.py::test_exact[param]")
    pytest_collection_modifyitems([item])
    assert item.user_properties == [
        (PYTEST_NODEID_PROPERTY, "tests/qa/test_demo.py::test_exact[param]")
    ]

    xml_path = tmp_path / "junit.xml"
    xml_path.write_text(
        '<testsuite tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="tests.qa.test_demo" name="test_exact[param]">'
        "<properties>"
        '<property name="workflow_loop_nodeid" value="tests/qa/test_demo.py::test_exact[param]"/>'
        "</properties></testcase></testsuite>",
        encoding="utf-8",
    )
    parsed = parse_junit_xml_report(xml_path, "")
    assert parsed.executed_count == 1
    assert parsed.skipped_count == 0
    assert "tests/qa/test_demo.py::test_exact[param]" in parsed.executed_targets
