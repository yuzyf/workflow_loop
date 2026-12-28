#!/usr/bin/env bash
# Workflow Loop v2.0 upgrader for macOS and Linux.
set -euo pipefail

PRODUCT_NAME="workflow-loop"
SCRIPT_VERSION="2.0.0"
PROJECT_ROOT="$(pwd)"
PACKAGE_SPEC="workflow-loop==${SCRIPT_VERSION}"
CHECK_ONLY="false"
AUTO_YES="false"
HOSTS=()

usage() {
  cat <<EOF
Workflow Loop v${SCRIPT_VERSION} 升级脚本（macOS / Linux）
用法：
  ./update.sh [--project DIR] [--host HOST ...] [--package-spec SPEC] [--check-only] [--yes]
说明：存在未结束旧版轮次时自动阻断；拒绝降级；仅刷新受管文件并保留设计、历史记录、穿刺资产与业务代码。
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

while [[ $# -gt 0 ]]; do
  case "$1" in
    --project)
      require_opt_arg "$1" "$#" "${2:-}"
      PROJECT_ROOT="$2"
      shift 2
      ;;
    --host)
      require_opt_arg "$1" "$#" "${2:-}"
      HOSTS+=("$2")
      shift 2
      ;;
    --package-spec)
      require_opt_arg "$1" "$#" "${2:-}"
      PACKAGE_SPEC="$2"
      shift 2
      ;;
    --check-only)
      CHECK_ONLY="true"
      shift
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

if [[ ! -d "${PROJECT_ROOT}" ]]; then
  echo "错误：项目目录不存在：${PROJECT_ROOT}" >&2
  exit 1
fi
PROJECT_ROOT="$(cd "${PROJECT_ROOT}" && pwd)"

if ! command -v python3 >/dev/null 2>&1; then
  echo "错误：未检测到 python3，请先安装 Python 3.11 或以上版本。" >&2
  exit 1
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || {
  echo "错误：需要 Python 3.11 或以上版本。" >&2
  exit 1
}

if ! command -v uv >/dev/null 2>&1; then
  echo "错误：未检测到 uv，无法更新全局工具包。" >&2
  exit 1
fi

HOST_ARGS=()
for h in "${HOSTS[@]+"${HOSTS[@]}"}"; do
  HOST_ARGS+=(--host "${h}")
done

WORKFLOW_BIN="$(resolve_workflow_bin)"
echo "=== 执行只读升级前置检查（检测未结旧轮次与版本方向）==="
if [[ -x "${WORKFLOW_BIN}" ]] && "${WORKFLOW_BIN}" maintain --help >/dev/null 2>&1; then
  CHECK_JSON="$("${WORKFLOW_BIN}" --project-root "${PROJECT_ROOT}" maintain update --check --json)"
  echo "${CHECK_JSON}"
  python3 -c 'import json, sys; d = json.loads(sys.argv[1]); sys.exit(0 if d.get("allowed") else 1)' "${CHECK_JSON}" || {
    echo "升级前置检查未通过，已阻断且未改动任何文件。" >&2
    exit 1
  }
else
  python3 - "${PROJECT_ROOT}" "${SCRIPT_VERSION}" <<'PY' || {
import json, sys
from pathlib import Path

def _parse_ver(raw: str) -> tuple[int, ...] | None:
    core = raw.strip().lstrip("vV").split("-")[0].split("+")[0]
    parts = core.split(".")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)

def _is_downgrade(cur_v: str, tgt_v: str) -> bool:
    try:
        from packaging.version import Version
        return Version(tgt_v) < Version(cur_v)
    except Exception:
        c, t = _parse_ver(cur_v), _parse_ver(tgt_v)
        return c is not None and t is not None and t < c

root, target = Path(sys.argv[1]), sys.argv[2]
proj_path = root / ".workflow_loop/project.json"
if not proj_path.is_file():
    print("当前项目尚未安装 Workflow Loop，请改用 install.sh 安装。", file=sys.stderr)
    sys.exit(1)
proj = json.loads(proj_path.read_text(encoding="utf-8"))
cur = str(proj.get("installed_version") or proj.get("installer_version") or "0.0.0")
state_path = root / ".workflow_loop/state.json"
if proj.get("schema_version") != 2 and state_path.is_file():
    st = json.loads(state_path.read_text(encoding="utf-8"))
    run_st = str(st.get("run_status") or st.get("status") or "")
    if run_st not in {"completed", "done", "aborted", "closed_manually", ""}:
        wf_id = st.get("workflow_id", "unknown")
        stage = st.get("current_stage") or st.get("stage") or "unknown"
        print(f"检测到未结束的旧版轮次（workflow_id={wf_id}, stage={stage}, status={run_st}），请先在旧版收工或作废后再升级。", file=sys.stderr)
        sys.exit(1)
if _is_downgrade(cur, target):
    print(f"禁止从高版本 {cur} 降级到低版本 {target}。", file=sys.stderr)
    sys.exit(1)
print(json.dumps({"allowed": True, "current_version": cur, "target_version": target, "mode": "legacy_preflight"}, ensure_ascii=False))
PY
    echo "升级前置检查未通过，已阻断且未改动任何文件。" >&2
    exit 1
  }
fi

if [[ "${CHECK_ONLY}" == "true" ]]; then
  echo "只读升级检查完成，未修改任何文件。"
  exit 0
fi

confirm_action \
  "确认将全局命令与当前项目受管文件升级至 v${SCRIPT_VERSION} 吗？输入 yes 继续：" \
  "已取消升级，未做任何修改。"

echo "正在更新全局命令 workflow（${PACKAGE_SPEC}）..."
uv tool install --upgrade "${PACKAGE_SPEC}"

WORKFLOW_BIN="$(resolve_workflow_bin)"
echo "正在刷新项目受管文件（保留旧设计、历史记录、穿刺资产与业务代码）..."
"${WORKFLOW_BIN}" --project-root "${PROJECT_ROOT}" maintain update \
  "${HOST_ARGS[@]+"${HOST_ARGS[@]}"}" --confirm --json

echo "升级完成。如项目仍保留旧版 spec/代码架构设计.md，可按需运行："
echo "  workflow --project-root \"${PROJECT_ROOT}\" maintain migrate-spec --dry-run --json"
