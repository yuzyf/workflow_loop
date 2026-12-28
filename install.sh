#!/usr/bin/env bash
# Workflow Loop v2.0 installer for macOS and Linux.
set -euo pipefail

PRODUCT_NAME="workflow-loop"
PRODUCT_VERSION="2.0.0"
PROJECT_ROOT="$(pwd)"
PACKAGE_SPEC="workflow-loop==${PRODUCT_VERSION}"
AUTO_YES="false"
PREVIEW_ONLY="false"
HOSTS=()

usage() {
  cat <<EOF
Workflow Loop v${PRODUCT_VERSION} 安装脚本（macOS / Linux）
用法：
  ./install.sh [--project DIR] [--host HOST ...] [--package-spec SPEC] [--preview-only] [--yes]
支持宿主：antigravity, claude_code, codex, opencode, deepseek_harness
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
    --preview-only)
      PREVIEW_ONLY="true"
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
  echo "错误：未检测到 uv，请先安装 uv（https://docs.astral.sh/uv/）后再重试。" >&2
  exit 1
fi

HOST_ARGS=()
for h in "${HOSTS[@]+"${HOSTS[@]}"}"; do
  HOST_ARGS+=(--host "${h}")
done

echo "=== Workflow Loop v${PRODUCT_VERSION} 安装预览（只读，未修改任何文件）==="
echo "- 电脑侧动作：通过 uv tool install 安装或更新全局命令 workflow（来源：${PACKAGE_SPEC}，不修改用户已有 PATH）"
echo "- 项目侧目录：${PROJECT_ROOT}"
EXISTING_WF_BIN="$(resolve_workflow_bin)"
if [[ -x "${EXISTING_WF_BIN}" ]] && "${EXISTING_WF_BIN}" maintain --help >/dev/null 2>&1; then
  "${EXISTING_WF_BIN}" --project-root "${PROJECT_ROOT}" maintain install "${HOST_ARGS[@]+"${HOST_ARGS[@]}"}" --json || true
else
  echo "- 项目侧动作：安装全局命令后，将在项目目录生成 AGENTS.md、.workflow_loop/ 及所选宿主受管文件并执行四项自检。"
fi

if [[ "${PREVIEW_ONLY}" == "true" ]]; then
  echo "仅预览模式结束，未修改任何文件。"
  exit 0
fi

confirm_action \
  "确认按以上预览执行安装吗？输入 yes 继续，其他内容取消：" \
  "已取消安装，电脑侧与项目侧均未做任何修改。"

echo "正在安装全局命令 workflow（${PACKAGE_SPEC}）..."
uv tool install --upgrade "${PACKAGE_SPEC}"

WORKFLOW_BIN="$(resolve_workflow_bin)"
if [[ ! -x "${WORKFLOW_BIN}" ]]; then
  echo "错误：全局命令安装后未在 PATH、UV_TOOL_BIN_DIR 或 ~/.local/bin 找到 workflow。" >&2
  exit 1
fi

echo "正在事务化部署项目受管骨架并执行四项自检（失败将自动完整回滚）..."
"${WORKFLOW_BIN}" --project-root "${PROJECT_ROOT}" maintain install \
  "${HOST_ARGS[@]+"${HOST_ARGS[@]}"}" --confirm --json

echo "安装完成：Workflow Loop v${PRODUCT_VERSION} 已就绪。"
