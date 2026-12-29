"""End-to-end regression tests for Windows UTF-8 stdio and PowerShell encoding (AC-01~AC-03)."""

from __future__ import annotations

import ast
import inspect
import io
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
import scripts.release as release_script
from tests.unit._v2_release_helpers import (
    REPO_ROOT,
    copy_release_carriers,
    extract_workflow_step_run,
)

from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.models import StrategyId
from workflow_loop.engine.session import save_session
from workflow_loop.engine.state_machine import start_run
from workflow_loop.interfaces.cli import main as cli_main
from workflow_loop.interfaces.installer.install import apply_install, plan_install


def _install_cp1252_stdio(
    monkeypatch: pytest.MonkeyPatch,
    stdin_bytes: bytes = b"",
) -> tuple[io.BytesIO, io.BytesIO]:
    raw_in, raw_out, raw_err = io.BytesIO(stdin_bytes), io.BytesIO(), io.BytesIO()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(raw_in, encoding="cp1252", errors="strict"))
    monkeypatch.setattr(
        sys, "stdout", io.TextIOWrapper(raw_out, encoding="cp1252", errors="strict")
    )
    monkeypatch.setattr(
        sys, "stderr", io.TextIOWrapper(raw_err, encoding="cp1252", errors="strict")
    )
    return raw_out, raw_err


def _flush_and_decode(raw_out: io.BytesIO, raw_err: io.BytesIO) -> tuple[str, str]:
    sys.stdout.flush()
    sys.stderr.flush()
    return raw_out.getvalue().decode("utf-8"), raw_err.getvalue().decode("utf-8")


def _assert_cli_outputs_under_cp1252(idle_proj: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw_out, raw_err = _install_cp1252_stdio(monkeypatch)
    rc = cli_main.main(["--project-root", str(idle_proj), "maintain", "doctor", "--json"])
    out_text, err_text = _flush_and_decode(raw_out, raw_err)
    assert rc == 0 and err_text == ""
    assert "当前无进行中轮次" in str(json.loads(out_text)["status"]["handoff_summary"])

    raw_out, raw_err = _install_cp1252_stdio(monkeypatch)
    rc = cli_main.main(["--project-root", str(idle_proj), "maintain", "doctor"])
    out_text, err_text = _flush_and_decode(raw_out, raw_err)
    assert rc == 0 and err_text == ""
    assert "轮次状态" in out_text and "当前无进行中轮次" in out_text

    raw_out, raw_err = _install_cp1252_stdio(monkeypatch)
    rc = cli_main.main(
        [
            "--project-root",
            str(idle_proj),
            "maintain",
            "show-standard",
            "--name",
            "nonexistent",
            "--json",
        ]
    )
    out_text, err_text = _flush_and_decode(raw_out, raw_err)
    assert rc == 1 and out_text == ""
    assert "未找到内置规范或模板" in str(json.loads(err_text)["message"])

    raw_out, raw_err = _install_cp1252_stdio(monkeypatch)
    with pytest.raises(SystemExit) as help_exit:
        cli_main.main(["--help"])
    out_text, _ = _flush_and_decode(raw_out, raw_err)
    assert help_exit.value.code == 0 and "只读查询安装与当前轮次状态" in out_text


def _assert_hook_hard_lock_under_cp1252(
    lock_proj: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = start_run(lock_proj, StrategyId.BUGFIX, InPlaceBaselineVcs())
    assert "spec/产品总说明.md" in state.hard_locked_paths
    assert "spec/功能_*" in state.hard_locked_paths
    save_session(lock_proj, replace(state, current_node="impl", sub_phase="dispatch_impl"))

    path_with_0x81 = "spec/产品总说明.md"
    path_cp1252_decodable = "spec/功能_安装更新与宿主接入.md"
    assert b"\x81" in path_with_0x81.encode("utf-8")
    assert path_cp1252_decodable.encode("utf-8").decode("cp1252", errors="strict") != (
        path_cp1252_decodable
    )

    for locked_path in (path_with_0x81, path_cp1252_decodable):
        hook_stdin = json.dumps(
            {"tool_input": {"file_path": locked_path}}, ensure_ascii=False
        ).encode("utf-8")
        raw_out, raw_err = _install_cp1252_stdio(monkeypatch, hook_stdin)
        rc = cli_main.main(
            ["--project-root", str(lock_proj), "_hook", "pre-tool", "--host", "claude_code"]
        )
        out_text, err_text = _flush_and_decode(raw_out, raw_err)
        assert rc == 2 and err_text == "", (locked_path, rc, out_text, err_text)
        hook_body = json.loads(out_text)
        assert hook_body["decision"] == "block" and locked_path in str(hook_body["reason"])


def _assert_git_capture_uses_explicit_utf8() -> None:
    tree = ast.parse(inspect.getsource(release_script._run_git_capture))
    run_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "run"
    ]
    assert len(run_calls) == 1
    kw_map = {kw.arg: kw.value for kw in run_calls[0].keywords if kw.arg is not None}
    assert isinstance(kw_map.get("encoding"), ast.Constant)
    assert kw_map["encoding"].value == "utf-8"
    assert isinstance(kw_map.get("errors"), ast.Constant)
    assert kw_map["errors"].value == "replace"


def _assert_utf8_no_bom_init_before_calls(
    source: str,
    label: str,
    first_call_markers: tuple[str, ...],
) -> int:
    assert "[System.Text.Encoding]::UTF8" not in source, f"{label} 禁止使用带 BOM 的 Encoding::UTF8"
    ctor_match = re.search(
        r"\$(?P<var>[A-Za-z_]\w*)\s*=\s*(?:"
        r"New-Object\s+System\.Text\.UTF8Encoding\(\s*\$false\s*\)"
        r"|\[System\.Text\.UTF8Encoding\]::new\(\s*\$false\s*\))",
        source,
    )
    assert ctor_match is not None, f"{label} 缺少无 BOM System.Text.UTF8Encoding($false) 构造"
    var_name = re.escape(ctor_match.group("var"))

    required_assignments = (
        rf"\$OutputEncoding\s*=\s*\${var_name}\b",
        rf"\[Console\]::InputEncoding\s*=\s*\${var_name}\b",
        rf"\[Console\]::OutputEncoding\s*=\s*\${var_name}\b",
    )
    end_positions: list[int] = [ctor_match.end()]
    for pattern in required_assignments:
        match = re.search(pattern, source)
        assert match is not None, f"{label} 缺少编码初始化语句：{pattern}"
        assert match.start() > ctor_match.start(), f"{label} 编码赋值早于无 BOM 构造：{pattern}"
        end_positions.append(match.end())

    init_done_pos = max(end_positions)
    matched_marker = False
    for marker in first_call_markers:
        pos = source.find(marker)
        if pos == -1:
            continue
        matched_marker = True
        assert init_done_pos < pos, f"{label} 的 UTF-8 编码初始化必须早于外部调用：{marker}"
    assert matched_marker, f"{label} 未找到任何预期的外部命令调用标记：{first_call_markers}"
    return ctor_match.start()


def test_ac01_cli_main_utf8_stdio_and_hard_lock_under_cp1252(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    os_rt = LocalOsRuntime()

    idle_proj = tmp_path / "idle_proj"
    idle_proj.mkdir()
    assert apply_install(
        idle_proj, plan_install(idle_proj, os_rt, host_ids=("claude_code",))
    ).passed
    _assert_cli_outputs_under_cp1252(idle_proj, monkeypatch)

    lock_proj = tmp_path / "lock_proj"
    lock_proj.mkdir()
    assert apply_install(
        lock_proj, plan_install(lock_proj, os_rt, host_ids=("claude_code",))
    ).passed
    _assert_hook_hard_lock_under_cp1252(lock_proj, monkeypatch)

    stub_out, stub_err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(sys, "stdout", stub_out)
    monkeypatch.setattr(sys, "stderr", stub_err)
    rc_stub = cli_main.main(["--project-root", str(idle_proj), "maintain", "doctor", "--json"])
    assert rc_stub == 0 and stub_err.getvalue() == ""
    assert json.loads(stub_out.getvalue())["status"]["install_state"] == "ok"


def test_ac02_release_script_utf8_stdio_and_git_capture_under_cp1252(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    _assert_git_capture_uses_explicit_utf8()

    repo = tmp_path / "release_repo"
    copy_release_carriers(repo)

    raw_out, raw_err = _install_cp1252_stdio(monkeypatch)
    rc_invalid = release_script.main(["invalid-ver"], root=repo, existing_tags=("v2.0.0",))
    out_text, err_text = _flush_and_decode(raw_out, raw_err)
    assert rc_invalid == 1 and out_text == ""
    assert "错误：" in err_text and "版本号" in err_text

    dirty_cn = repo / "中文未提交变更.txt"
    dirty_cn.write_text("待提交内容\n", encoding="utf-8")
    raw_out, raw_err = _install_cp1252_stdio(monkeypatch)
    rc_dirty = release_script.main(["2.0.1"], root=repo, existing_tags=("v2.0.0",))
    out_text, err_text = _flush_and_decode(raw_out, raw_err)
    assert rc_dirty == 1 and out_text == ""
    assert "未提交或未跟踪变更" in err_text and "中文未提交变更.txt" in err_text
    dirty_cn.unlink()

    executed_steps: list[str] = []

    def noop_command_runner(step: str, _command: Sequence[str], target_root: Path) -> None:
        executed_steps.append(step)
        release_script.run_command(step, [sys.executable, "-c", "pass"], target_root)

    raw_out, raw_err = _install_cp1252_stdio(monkeypatch)
    rc_ok = release_script.main(
        ["2.0.1"],
        root=repo,
        runner=noop_command_runner,
        existing_tags=("v2.0.0",),
    )
    out_text, err_text = _flush_and_decode(raw_out, raw_err)
    assert rc_ok == 0 and err_text == ""
    assert len(executed_steps) == 6
    for step_title in ("[更新依赖锁定]", "[暂存版本更新文件]", "[创建发布提交]", "[推送版本标签]"):
        assert step_title in out_text


def test_ac03_windows_ps1_scripts_and_release_yml_enable_utf8_no_bom() -> None:
    ps1_targets: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("install.ps1", ("& $pythonCmd.Source", "& $existingWf", "& uv tool install", "& $wfExe")),
        ("update.ps1", ("& $pythonCmd.Source", "& $wfExe", "& uv tool install")),
        ("uninstall.ps1", ("& $wfExe", "& uv tool uninstall")),
    )
    for script_name, call_markers in ps1_targets:
        raw_bytes = (REPO_ROOT / script_name).read_bytes()
        assert raw_bytes.startswith(b"\xef\xbb\xbf"), (
            f"{script_name} 应保留 UTF-8 BOM 以兼容 PS 5.1"
        )
        source = raw_bytes.decode("utf-8-sig")
        param_match = re.search(r"(?s)\bparam\s*\(.*?\n\)", source)
        assert param_match is not None, f"{script_name} 缺少 param(...) 块"
        init_pos = _assert_utf8_no_bom_init_before_calls(source, script_name, call_markers)
        assert init_pos > param_match.end(), f"{script_name} 编码初始化必须位于 param(...) 之后"

    workflow_text = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    smoke_steps: tuple[tuple[str, str], ...] = (
        ("安装、升级与卸载脚本冒烟：PowerShell 7（Windows）", "pwsh"),
        ("安装、升级与卸载脚本冒烟：Windows PowerShell 5.1（Windows）", "powershell"),
    )
    required_smoke_tokens = (
        "-PreviewOnly",
        '"no"',
        '"yes"',
        "project.json",
        "AGENTS.md",
        "maintain doctor --json | Out-String | ConvertFrom-Json",
        "-CheckOnly",
        "-Yes",
        "business-sentinel",
        r"spec\产品总说明.md",
        "-Scope project",
        "-Scope global",
    )
    for step_name, shell_cmd in smoke_steps:
        run_block = extract_workflow_step_run(workflow_text, step_name)
        _assert_utf8_no_bom_init_before_calls(
            run_block,
            step_name,
            (
                f"{shell_cmd} -NoProfile",
                "install.ps1",
                "maintain doctor --json | Out-String | ConvertFrom-Json",
                "update.ps1",
                "uninstall.ps1",
            ),
        )
        for token in required_smoke_tokens:
            assert token in run_block, f"{step_name} 缺少既有冒烟检查：{token}"
