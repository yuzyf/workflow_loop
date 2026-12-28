#!/usr/bin/env bash
# Workflow Loop v2.0 independent project/global uninstaller for macOS and Linux.
set -euo pipefail

PRODUCT_NAME="workflow-loop"
PRODUCT_VERSION="2.0.0"
SCOPE="project"
PROJECT_ROOT="$(pwd)"
AUTO_YES="false"

usage() {
  cat <<EOF
Workflow Loop v${PRODUCT_VERSION} 卸载脚本（macOS / Linux）
用法：
  ./uninstall.sh [--scope project|global] [--project DIR] [--yes]
边界说明：
  - project：无论是否存在进行中轮次均允许卸载；仅删独占受管文件与 .workflow_loop/，对合并配置仅剥离本工具注入项并保留用户原有配置、业务代码、测试代码与 spec/ 设计文档。
  - global：仅卸载全局 workflow 命令；不扫描其他项目、不删除用户原有 PATH 与宿主配置；重复卸载安全通过。
EOF
}

require_opt_arg() {
  local opt="$1"
  local argc="$2"
  local val="${3:-}"
  if [[ "${argc}" -lt 2 || -z "${val}" ]]; then
    echo "错误：选项 ${opt} 缺少参数值。" >&2
    usage >&2
    exit 2
  fi
}

resolve_workflow_bin() {
  if command -v workflow >/dev/null 2>&1; then
    command -v workflow
  elif [[ -n "${UV_TOOL_BIN_DIR:-}" && -x "${UV_TOOL_BIN_DIR}/workflow" ]]; then
    echo "${UV_TOOL_BIN_DIR}/workflow"
  else
    echo "${HOME}/.local/bin/workflow"
  fi
}

confirm_action() {
  local prompt="$1"
  local cancel_msg="$2"
  if [[ "${AUTO_YES}" == "true" ]]; then
    return 0
  fi
  # 通过管道执行时 stdin 为脚本正文，必须校验并从控制终端 /dev/tty 读取确认。
  if ! (: </dev/tty) 2>/dev/null; then
    echo "错误：无法打开交互终端（/dev/tty），无法读取确认；未做任何修改。请在交互终端运行确认，或传入 --yes 跳过确认。" >&2
    exit 1
  fi
  printf "%s" "${prompt}"
  local answer=""
  IFS= read -r answer </dev/tty || true
  answer="${answer%$'\r'}"
  if [[ "${answer}" != "yes" ]]; then
    echo "${cancel_msg}"
    exit 0
  fi
}

fallback_cleanup_project() {
  local root_dir="$1"
  if command -v python3 >/dev/null 2>&1; then
    python3 - "${root_dir}" <<'PY'
import json, re, shutil, sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
wf_dir = root / ".workflow_loop"
managed_path = wf_dir / "managed_files.json"
KNOWN_MERGED = {
    ".agents/hooks.json": "antigravity_hooks",
    ".claude/settings.json": "claude_settings_hooks",
    ".codex/hooks.json": "codex_hooks",
    ".mcp.json": "mcp_json_drawio",
    "opencode.json": "opencode_mcp_drawio",
    ".codex/config.toml": "codex_toml_drawio",
}

def prune_empty(parent: Path) -> None:
    cur = parent
    while cur.resolve() != root and cur.exists():
        if any(cur.iterdir()):
            return
        cur.rmdir()
        cur = cur.parent

def is_wf_hook(entry: object, host: str) -> bool:
    if not isinstance(entry, dict):
        return False
    cmd = entry.get("command")
    if isinstance(cmd, str) and "workflow _hook " in cmd and f"--host {host}" in cmd:
        return True
    if isinstance(cmd, list):
        toks = [str(x) for x in cmd]
        if toks[:2] == ["workflow", "_hook"] and host in toks:
            return True
    nested = entry.get("hooks")
    return isinstance(nested, list) and bool(nested) and all(is_wf_hook(x, host) for x in nested)

def strip_events(mapping: dict, host: str) -> bool:
    changed = False
    for ev in ("PreToolUse", "Stop"):
        if ev in mapping and isinstance(mapping[ev], list):
            orig = mapping[ev]
            kept = [x for x in orig if not is_wf_hook(x, host)]
            if len(kept) != len(orig):
                changed = True
                if kept:
                    mapping[ev] = kept
                else:
                    del mapping[ev]
    return changed

def clean_json(target: Path, kind: str) -> None:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return
    if not isinstance(data, dict):
        return
    changed = False
    if kind == "antigravity_hooks":
        for k in ("workflow-loop", "workflow_loop_pre_tool", "workflow_loop_stop_guard"):
            if k in data:
                del data[k]
                changed = True
    elif kind == "claude_settings_hooks" and isinstance(data.get("hooks"), dict):
        changed = strip_events(data["hooks"], "claude_code")
        if changed and not data["hooks"]:
            del data["hooks"]
    elif kind == "codex_hooks":
        changed = strip_events(data, "codex")
    elif kind == "mcp_json_drawio" and isinstance(data.get("mcpServers"), dict) and "drawio" in data["mcpServers"]:
        del data["mcpServers"]["drawio"]
        if not data["mcpServers"]:
            del data["mcpServers"]
        changed = True
    elif kind == "opencode_mcp_drawio" and isinstance(data.get("mcp"), dict) and "drawio" in data["mcp"]:
        del data["mcp"]["drawio"]
        if not data["mcp"]:
            del data["mcp"]
        changed = True
    if not changed:
        return
    if not data:
        target.unlink()
        prune_empty(target.parent)
    else:
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def clean_toml(target: Path) -> None:
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    kept, skipping, removed = [], False, False
    for line in lines:
        if re.match(r"^\s*\[mcp_servers\.drawio\]\s*(?:#.*)?$", line):
            skipping, removed = True, True
            continue
        if skipping and re.match(r"^\s*(?:\[\[[^\]]+\]\]|\[[^\]]+\])\s*(?:#.*)?$", line):
            skipping = False
        if not skipping:
            kept.append(line)
    if not removed:
        return
    cleaned = "\n".join(kept).strip()
    if not cleaned:
        target.unlink()
        prune_empty(target.parent)
    else:
        target.write_text(cleaned + "\n", encoding="utf-8")

if managed_path.is_file():
    try:
        manifest = json.loads(managed_path.read_text(encoding="utf-8"))
        files = manifest.get("files", []) if isinstance(manifest, dict) else []
    except Exception:
        files = []
    for rec in files:
        if not isinstance(rec, dict):
            continue
        rel = str(rec.get("rel_path", "")).strip()
        if not rel:
            continue
        target = (root / rel).resolve()
        if target != root and root not in target.parents:
            continue
        if not target.is_file():
            continue
        mode = str(rec.get("mode", "")).strip()
        kind = str(rec.get("merge_kind", "")).strip() or KNOWN_MERGED.get(rel, "")
        if mode == "merged" or (not mode and kind):
            if kind == "codex_toml_drawio":
                clean_toml(target)
            elif kind:
                clean_json(target, kind)
        else:
            target.unlink()
            prune_empty(target.parent)

if wf_dir.exists():
    shutil.rmtree(wf_dir)
PY
    echo "已依据受管清单清理 ${root_dir} 的受管文件与 .workflow_loop（已保留用户原有配置、业务代码与 spec/）。"
  else
    rm -rf "${root_dir}/.workflow_loop"
    echo "已移除 ${root_dir}/.workflow_loop（未动任何业务代码与 spec/）。"
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --scope)
      require_opt_arg "$1" "$#" "${2:-}"
      SCOPE="$2"
      shift 2
      ;;
    --project)
      require_opt_arg "$1" "$#" "${2:-}"
      PROJECT_ROOT="$2"
      shift 2
      ;;
    --yes)
      AUTO_YES="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "错误：未知参数 $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "${SCOPE}" != "project" && "${SCOPE}" != "global" ]]; then
  echo "错误：--scope 仅支持 project 或 global" >&2
  exit 2
fi

if [[ "${SCOPE}" == "project" ]]; then
  if [[ ! -d "${PROJECT_ROOT}" ]]; then
    echo "错误：项目目录不存在：${PROJECT_ROOT}" >&2
    exit 1
  fi
  PROJECT_ROOT="$(cd "${PROJECT_ROOT}" && pwd)"
  echo "=== 项目侧卸载预览（仅删独占受管文件、剥离合并注入项并删 .workflow_loop/，完整保留业务代码与 spec/）==="
  echo "- 目标项目：${PROJECT_ROOT}"
  confirm_action \
    "确认从当前项目卸载 Workflow Loop 吗？输入 yes 继续：" \
    "已取消卸载。"
  WORKFLOW_BIN="$(resolve_workflow_bin)"
  if [[ -x "${WORKFLOW_BIN}" ]] && "${WORKFLOW_BIN}" maintain --help >/dev/null 2>&1; then
    "${WORKFLOW_BIN}" --project-root "${PROJECT_ROOT}" maintain uninstall --confirm --json
  elif [[ -d "${PROJECT_ROOT}/.workflow_loop" ]]; then
    fallback_cleanup_project "${PROJECT_ROOT}"
  else
    echo "项目已处于未安装状态，无需清理。"
  fi
  exit 0
fi

echo "=== 全局侧卸载预览（仅删受管 workflow 全局命令，不扫描其他项目、不动用户原有 PATH）==="
confirm_action \
  "确认卸载电脑全局 workflow 命令吗？输入 yes 继续：" \
  "已取消全局卸载。"

if command -v uv >/dev/null 2>&1; then
  uv tool uninstall "${PRODUCT_NAME}" >/dev/null 2>&1 || true
fi
echo "全局卸载完成（重复执行幂等通过，未改动用户原有 PATH 或其他项目）。"
