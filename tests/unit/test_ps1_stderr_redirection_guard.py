"""Scoped PowerShell stderr/all-stream redirection guard tests (AC-01 & AC-02)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from tests.unit._v2_release_helpers import REPO_ROOT

_PS1_SCRIPTS: tuple[tuple[str, int], ...] = (
    ("install.ps1", 2),
    ("update.ps1", 1),
    ("uninstall.ps1", 2),
)
_PS1_LEX_RE = re.compile(r"<#[\s\S]*?(?:#>|$)|#[^\n]*|'(?:''|[^'])*'|\"(?:`[\s\S]|[^`\"])*\"")
_REDIR_RE = re.compile(r"(?<![\w$])(2|\*)>")
_TRY_KW_RE = re.compile(r"\btry\b", re.IGNORECASE)
_EAP_SET_RE = re.compile(r"\$ErrorActionPreference\s*=\s*([^\r\n;#]+)", re.IGNORECASE)
_EAP_SAVE_RE = re.compile(r"\$(?P<var>[A-Za-z_]\w*)\s*=\s*\$ErrorActionPreference\b", re.IGNORECASE)
_CONTINUE_LITERAL_RE = re.compile(r"""^["']Continue["']$""", re.IGNORECASE)

_VALID_GUARD_PREFIX = (
    '$ErrorActionPreference = "Stop"\n'
    "if ($wfExe) {\n"
    '    $prevEap = $ErrorActionPreference; $ErrorActionPreference = "Continue"\n'
    "    try { & $wfExe maintain --help *> $null } catch {} "
    "finally { $ErrorActionPreference = $prevEap }\n"
    "}\n"
    '# comment mentioning 2>$null and "*>$null" must be ignored\n'
    'Write-Host "literal 2>$null *>$null"\n'
)


@dataclass(frozen=True, slots=True)
class TryBlock:
    """Matched PowerShell try/[catch]/[finally] block with enclosing scope metadata."""

    try_kw_start: int
    try_body_start: int
    try_body_end: int
    has_catch: bool
    finally_body_start: int | None
    finally_body_end: int | None
    parent_body_start: int


@dataclass(frozen=True, slots=True)
class RedirectionHit:
    """Single 2> or *> redirection occurrence and its verified guard status."""

    label: str
    line: int
    operator: str
    line_text: str
    guard_block: TryBlock | None
    reason: str


def _blank_non_newlines(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def _scan_ps1_views(source: str) -> tuple[str, str]:
    """Produce equal-length (code_only, no_comments) views preserving offsets and newlines."""

    def mask_code(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok[0] in ("'", '"'):
            return tok[0] + _blank_non_newlines(tok[1:-1]) + tok[-1]
        return _blank_non_newlines(tok)

    def mask_comments(match: re.Match[str]) -> str:
        tok = match.group(0)
        return tok if tok[0] in ("'", '"') else _blank_non_newlines(tok)

    return _PS1_LEX_RE.sub(mask_code, source), _PS1_LEX_RE.sub(mask_comments, source)


def _map_braces(code_only: str) -> tuple[dict[int, int], list[tuple[int, int]]]:
    stack: list[int] = []
    open_to_close: dict[int, int] = {}
    pairs: list[tuple[int, int]] = []
    for idx, ch in enumerate(code_only):
        if ch == "{":
            stack.append(idx)
            continue
        if ch != "}":
            continue
        assert stack, f"Unbalanced closing brace at offset {idx}"
        open_idx = stack.pop()
        open_to_close[open_idx] = idx
        pairs.append((open_idx, idx))
    assert not stack, f"Unbalanced opening braces at offsets {stack}"
    return open_to_close, pairs


def _skip_ws(text: str, pos: int) -> int:
    return len(text) - len(text[pos:].lstrip())


def _consume_catch_clauses(
    code_only: str, pos: int, open_to_close: dict[int, int]
) -> tuple[int, bool]:
    has_catch = False
    while True:
        cur = _skip_ws(code_only, pos)
        if not re.match(r"catch\b", code_only[cur:], re.IGNORECASE):
            return cur, has_catch
        brace_open = code_only.find("{", cur + 5)
        if brace_open == -1 or brace_open not in open_to_close:
            return cur, has_catch
        has_catch = True
        pos = open_to_close[brace_open] + 1


def _extract_try_blocks(code_only: str) -> list[TryBlock]:
    open_to_close, pairs = _map_braces(code_only)
    blocks: list[TryBlock] = []
    for match in _TRY_KW_RE.finditer(code_only):
        brace_open = _skip_ws(code_only, match.end())
        if brace_open >= len(code_only) or code_only[brace_open] != "{":
            continue
        try_close = open_to_close[brace_open]
        after_catch, has_catch = _consume_catch_clauses(code_only, try_close + 1, open_to_close)
        fin_start: int | None = None
        fin_end: int | None = None
        if re.match(r"finally\b", code_only[after_catch:], re.IGNORECASE):
            fin_open = _skip_ws(code_only, after_catch + 7)
            if fin_open < len(code_only) and code_only[fin_open] == "{":
                fin_start, fin_end = fin_open + 1, open_to_close[fin_open]
        enclosing = [o + 1 for o, c in pairs if o < match.start() < c]
        parent_start = max(enclosing) if enclosing else 0
        blocks.append(
            TryBlock(
                match.start(),
                brace_open + 1,
                try_close,
                has_catch,
                fin_start,
                fin_end,
                parent_start,
            )
        )
    return blocks


def _immediate_prefix(no_comments: str, code_only: str, start: int, end: int) -> str:
    """Slice statements immediately preceding try inside the same enclosing block."""
    depth, cut = 0, start
    for idx in range(start, end):
        ch = code_only[idx]
        if ch == "{":
            depth += 1
            continue
        if ch != "}":
            continue
        depth -= 1
        if depth == 0:
            cut = idx + 1
    return no_comments[cut:end]


def _is_valid_continue_guard(
    no_comments: str, code_only: str, block: TryBlock, redir_pos: int
) -> bool:
    if block.finally_body_start is None or block.finally_body_end is None:
        return False
    prefix = _immediate_prefix(no_comments, code_only, block.parent_body_start, block.try_kw_start)
    eap_sets = list(_EAP_SET_RE.finditer(prefix))
    if not eap_sets or not _CONTINUE_LITERAL_RE.match(eap_sets[-1].group(1).strip()):
        return False
    saved_vars = {
        m.group("var").lower() for m in _EAP_SAVE_RE.finditer(prefix[: eap_sets[-1].start()])
    }
    if not saved_vars:
        return False
    for override in _EAP_SET_RE.finditer(no_comments[block.try_body_start : redir_pos]):
        if not _CONTINUE_LITERAL_RE.match(override.group(1).strip()):
            return False
    finally_body = no_comments[block.finally_body_start : block.finally_body_end]
    for restore in _EAP_SET_RE.finditer(finally_body):
        rhs = restore.group(1).strip()
        if rhs.startswith("$") and rhs[1:].lower() in saved_vars:
            return True
    return False


def analyze_ps1_redirections(source: str, label: str) -> list[RedirectionHit]:
    """Scan every 2> or *> redirection in a PowerShell script and verify its scoped guard."""
    code_only, no_comments = _scan_ps1_views(source)
    try_blocks = _extract_try_blocks(code_only)
    lines = source.splitlines()
    hits: list[RedirectionHit] = []
    for match in _REDIR_RE.finditer(code_only):
        pos = match.start()
        line_no = source.count("\n", 0, pos) + 1
        line_text = lines[line_no - 1].strip() if 0 < line_no <= len(lines) else ""
        enclosing = [b for b in try_blocks if b.try_body_start <= pos < b.try_body_end]
        valid = next(
            (b for b in enclosing if _is_valid_continue_guard(no_comments, code_only, b, pos)),
            None,
        )
        reason = "" if valid is not None else "未处于独立的 Continue + try/finally 保护块内"
        hits.append(RedirectionHit(label, line_no, match.group(0), line_text, valid, reason))
    return hits


def _extract_global_branch(source: str) -> str:
    code_only, _ = _scan_ps1_views(source)
    open_to_close, _ = _map_braces(code_only)
    match = re.search(r'if\s*\(\s*\$Scope\s*-eq\s*"project"\s*\)\s*\{', source)
    assert match is not None, 'uninstall.ps1 缺少 $Scope -eq "project" 分支'
    return source[open_to_close[match.end() - 1] + 1 :]


def _write_stub_uv(tmp_path: Path, marker: Path) -> Path:
    stub_dir = tmp_path / "stub_bin"
    stub_dir.mkdir()
    uv_py = tmp_path / "stub_uv.py"
    uv_py.write_text(
        "import sys\nfrom pathlib import Path\n"
        f"m = Path({str(marker)!r})\n"
        "if m.exists():\n"
        "    m.unlink()\n"
        "    sys.stderr.write('Uninstalled 1 executable: workflow\\n')\n"
        "    raise SystemExit(0)\n"
        "sys.stderr.write('error: `workflow-loop` is not installed\\n')\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        (stub_dir / "uv.cmd").write_text(
            f'@echo off\n"{sys.executable}" "{uv_py}" %*\n', encoding="utf-8"
        )
    else:
        uv_sh = stub_dir / "uv"
        uv_sh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{uv_py}" "$@"\n', encoding="utf-8")
        uv_sh.chmod(0o755)
    return stub_dir


def _run_ps1_global_uninstall_if_available(tmp_path: Path) -> None:
    ps_bin = shutil.which("powershell") or shutil.which("pwsh")
    if ps_bin is None:
        return
    marker = tmp_path / "installed.marker"
    marker.write_text("installed\n", encoding="utf-8")
    stub_dir = _write_stub_uv(tmp_path, marker)
    env = {
        **os.environ,
        "PATH": f"{stub_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "UV_TOOL_DIR": str(tmp_path / "uv_tools"),
        "UV_TOOL_BIN_DIR": str(tmp_path / "uv_bin"),
        "UV_CACHE_DIR": str(tmp_path / "uv_cache"),
    }
    ps_args = [
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(REPO_ROOT / "uninstall.ps1"),
    ]
    cmd = [ps_bin, *ps_args, "-Scope", "global", "-Yes"]
    for attempt in (1, 2):
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        assert proc.returncode == 0, f"第 {attempt} 次卸载失败: {proc.returncode} {proc.stderr}"
        assert "全局卸载完成" in proc.stdout, proc.stdout
    assert not marker.exists()


def test_ac01_uninstall_ps1_global_uv_guard_and_idempotent_exit(tmp_path: Path) -> None:
    raw_bytes = (REPO_ROOT / "uninstall.ps1").read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf"), "uninstall.ps1 必须保留 UTF-8 BOM"
    source = raw_bytes.decode("utf-8-sig")
    required_init = (
        '$ErrorActionPreference = "Stop"',
        "System.Text.UTF8Encoding($false)",
        "$OutputEncoding =",
        "[Console]::InputEncoding =",
        "[Console]::OutputEncoding =",
    )
    for token in required_init:
        assert token in source, f"uninstall.ps1 缺少初始化语句：{token}"

    global_branch = _extract_global_branch(source)
    for forbidden in (".workflow_loop", "SetEnvironmentVariable", "$env:PATH =", "$env:Path ="):
        assert forbidden not in global_branch, f"全局卸载分支禁止包含：{forbidden}"

    global_hits = analyze_ps1_redirections(global_branch, "uninstall.ps1[global]")
    uv_hits = [h for h in global_hits if "& uv tool uninstall $ProductName" in h.line_text]
    assert len(uv_hits) == 1, f"全局卸载分支应有且仅有 1 处受保护 uv 卸载调用：{global_hits}"
    uv_hit = uv_hits[0]
    assert uv_hit.label == "uninstall.ps1[global]" and uv_hit.operator in ("2>", "*>")
    assert uv_hit.guard_block is not None, uv_hit.reason
    assert uv_hit.guard_block.has_catch, "全局卸载保护块必须包含 catch 容错"
    assert re.search(r"(?:2|\*)>\s*\$null", uv_hit.line_text), uv_hit.line_text

    _, no_comments = _scan_ps1_views(global_branch)
    trailing = [ln.strip() for ln in no_comments.splitlines() if ln.strip()]
    assert trailing[-1] == "exit 0", f"全局卸载分支末尾必须显式 exit 0：{trailing[-3:]}"
    assert "Write-Host" in trailing[-2] and "全局卸载完成" in trailing[-2]
    _run_ps1_global_uninstall_if_available(tmp_path)


def test_ac02_all_ps1_stderr_redirections_scoped_guard_and_negative_cases() -> None:
    total_hits = 0
    for script_name, min_expected in _PS1_SCRIPTS:
        source = (REPO_ROOT / script_name).read_bytes().decode("utf-8-sig")
        assert '$ErrorActionPreference = "Stop"' in source, f"{script_name} 缺少顶层 Stop"
        hits = analyze_ps1_redirections(source, script_name)
        assert len(hits) >= min_expected, f"{script_name} 命中数不足：{hits}"
        violations = [h for h in hits if h.guard_block is None]
        assert not violations, f"{script_name} 存在未受保护重定向：{violations}"
        total_hits += len(hits)
    assert total_hits >= 5

    base_lines = _VALID_GUARD_PREFIX.count("\n")
    neg_cases: tuple[tuple[str, str], ...] = (
        ("bare_2", "if (Get-Command uv) {\n    & uv tool uninstall workflow-loop 2>$null\n}\n"),
        ("bare_star", "if (Get-Command uv) {\n    & uv tool uninstall workflow-loop *>$null\n}\n"),
        (
            "stale_try_no_continue",
            "try { & uv tool uninstall workflow-loop 2>$null }\n"
            "catch {} finally { $ErrorActionPreference = $prevEap }\n",
        ),
        (
            "missing_finally",
            '$p2 = $ErrorActionPreference; $ErrorActionPreference = "Continue"\n'
            "try { & uv tool uninstall workflow-loop *>$null } catch {}\n",
        ),
        (
            "wrong_restore_var",
            '$p2 = $ErrorActionPreference; $ErrorActionPreference = "Continue"\n'
            "try { & uv tool uninstall workflow-loop *>$null } "
            "finally { $ErrorActionPreference = $otherVar }\n",
        ),
        (
            "commented_restore",
            '$p2 = $ErrorActionPreference; $ErrorActionPreference = "Continue"\n'
            "try { & uv tool uninstall workflow-loop *>$null }\n"
            "finally {\n    # $ErrorActionPreference = $p2\n}\n",
        ),
    )
    for case_name, tail in neg_cases:
        hits = analyze_ps1_redirections(_VALID_GUARD_PREFIX + tail, case_name)
        assert len(hits) == 2, (
            f"合成反例 {case_name} 应仅命中 1 处前缀合规 + 1 处尾部重定向：{hits}"
        )
        violations = [h for h in hits if h.guard_block is None]
        assert len(violations) == 1, f"合成反例 {case_name} 应检出 1 处裸重定向：{hits}"
        hit = violations[0]
        assert hit.label == case_name and hit.operator in ("2>", "*>")
        assert hit.line > base_lines and "uv tool uninstall" in hit.line_text
