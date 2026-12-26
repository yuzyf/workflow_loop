#!/usr/bin/env python3
"""SP-001 reusable read-only probe for 5 coding host CLIs, hooks, subagent permissions, and MCP config formats."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any

SECRET_TOKENS = ("key", "token", "secret", "auth", "pass", "cookie", "session")


def _run(
    cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None, timeout: int = 20
) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", f"TIMEOUT({timeout}s)"
    except FileNotFoundError:
        return 127, "", "NOT_FOUND"


def _redact_keys(obj: Any, depth: int = 0) -> Any:
    if depth >= 3:
        return type(obj).__name__
    if isinstance(obj, dict):
        return {
            k: _redact_keys(v, depth + 1)
            for k, v in obj.items()
            if not any(tok in k.lower() for tok in SECRET_TOKENS)
        }
    if isinstance(obj, list):
        return f"list[{len(obj)}]"
    return type(obj).__name__


def _probe_versions() -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for cmd in ("agy", "claude", "codex", "opencode", "dsh"):
        exe = shutil.which(cmd)
        if not exe:
            result[cmd] = {"installed": "no", "version": ""}
            continue
        rc, out, err = _run([cmd, "--version"], timeout=10)
        ver = (out or err).splitlines()[0] if (out or err) else f"rc={rc}"
        result[cmd] = {"installed": "yes", "version": ver}
    return result


def _probe_codex_features() -> dict[str, str]:
    rc, out, _ = _run(["codex", "features", "list"], timeout=15)
    if rc != 0:
        return {"error": f"rc={rc}"}
    picked: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[0] in ("hooks", "multi_agent", "multi_agent_v2", "skill_search"):
            picked[parts[0]] = " ".join(parts[1:])
    return picked


def _probe_opencode_isolated_readonly_agent() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="wf_sp001_oc_") as td:
        root = Path(td)
        cfg_dir = root / "cfg"
        (cfg_dir / "agents").mkdir(parents=True)
        (cfg_dir / "agents" / "wf-reviewer.md").write_text(
            "---\n"
            "description: Read-only code reviewer\n"
            "mode: subagent\n"
            "permission:\n"
            '  "*": deny\n'
            "  read: allow\n"
            "  glob: allow\n"
            "  grep: allow\n"
            "  list: allow\n"
            "---\n"
            "Strict read-only reviewer.\n",
            encoding="utf-8",
        )
        (cfg_dir / "opencode.json").write_text(
            json.dumps(
                {
                    "mcp": {
                        "drawio": {
                            "type": "local",
                            "command": ["npx", "-y", "@next-ai-drawio/mcp-server@latest"],
                            "enabled": True,
                        }
                    }
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["OPENCODE_CONFIG_DIR"] = str(cfg_dir)
        env["PWD"] = str(root)
        rc, out, err = _run(["opencode", "agent", "list", "--pure"], cwd=root, env=env, timeout=20)
        found = "wf-reviewer (subagent)" in out
        deny_ok = False
        read_ok = False
        if found:
            tail = out[out.find("wf-reviewer (subagent)") :]
            # Slice until next top-level agent header (non-indented, non-bracket line after line 0)
            block_lines = tail.splitlines()
            end_i = len(block_lines)
            for idx_l in range(1, len(block_lines)):
                ln = block_lines[idx_l]
                if ln and not ln.startswith((" ", "\t", "[", "]")):
                    end_i = idx_l
                    break
            block = "\n".join(block_lines[:end_i])
            deny_ok = '"permission": "*"' in block and '"action": "deny"' in block
            read_ok = '"permission": "read"' in block and '"action": "allow"' in block
        return {
            "rc": rc,
            "agent_discovered": found,
            "deny_wildcard_parsed": deny_ok,
            "allow_read_parsed": read_ok,
            "stderr_tail": err[-200:],
        }


def _probe_agy_docs_and_config() -> dict[str, Any]:
    hooks_doc = Path.home() / ".gemini/antigravity/builtin/skills/agy-customizations/docs/hooks.md"
    mcp_doc = (
        Path.home() / ".gemini/antigravity/builtin/skills/agy-customizations/docs/mcp_servers.md"
    )
    mcp_cfg = Path.home() / ".gemini/antigravity/mcp_config.json"
    info: dict[str, Any] = {
        "hooks_doc_exists": hooks_doc.exists(),
        "mcp_doc_exists": mcp_doc.exists(),
        "mcp_config_keys": None,
    }
    if hooks_doc.exists():
        text = hooks_doc.read_text(encoding="utf-8")
        info["supports_pretooluse"] = "PreToolUse" in text and '"decision": "deny"' in text
        info["supports_stop_continue"] = (
            '"decision": "continue"' in text and "continuationActive" in text
        )
        info["workspace_hooks_path"] = (
            ".agents/hooks.json" if ".agents/hooks.json" in text else "unknown"
        )
    if mcp_cfg.exists():
        data = json.loads(mcp_cfg.read_text(encoding="utf-8"))
        info["mcp_config_keys"] = _redact_keys(data)
    return info


def _probe_local_config_schemas() -> dict[str, Any]:
    out: dict[str, Any] = {}
    checks = [
        ("opencode_user_json", Path.home() / ".config/opencode/opencode.json"),
        ("codex_user_toml", Path.home() / ".codex/config.toml"),
        ("claude_user_settings", Path.home() / ".claude/settings.json"),
    ]
    for name, path in checks:
        if not path.exists():
            out[name] = "NOT_FOUND"
            continue
        if path.suffix == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
            out[name] = list(_redact_keys(data, depth=0).keys())
            if name == "opencode_user_json" and isinstance(data.get("mcp"), dict):
                out["opencode_mcp_top_shape"] = {
                    k: sorted(v.keys()) for k, v in data["mcp"].items() if isinstance(v, dict)
                }
        elif path.suffix == ".toml":
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            out[name] = list(_redact_keys(data, depth=0).keys())
    # dsh headless schema check (read-only)
    rc, schema_txt, err = _run(["dsh", "--profile", "headless", "--dump-config-schema"], timeout=15)
    out["dsh_headless_schema_rc"] = rc
    if rc == 0:
        schema = json.loads(schema_txt)
        out["dsh_schema_title"] = schema.get("title", "")
    else:
        out["dsh_schema_err"] = err[:200]
    rc2, help_txt, _ = _run(["dsh", "--profile", "headless", "--help"], timeout=15)
    out["dsh_has_permission_mode"] = rc2 == 0 and "--permission-mode" in help_txt
    out["dsh_skills_dir_exists"] = (Path.home() / ".dsh/skills").exists()
    return out


def main() -> None:
    report = {
        "versions": _probe_versions(),
        "antigravity": _probe_agy_docs_and_config(),
        "codex_features": _probe_codex_features(),
        "opencode_isolated_readonly": _probe_opencode_isolated_readonly_agent(),
        "local_config_shapes": _probe_local_config_schemas(),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
