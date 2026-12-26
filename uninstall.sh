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
  - project：无论是否存在进行中轮次均允许卸载；仅删受管文件与 .workflow_loop/，保留全部业务代码、测试代码与 spec/ 设计文档。
  - global：仅卸载全局 workflow 命令；不扫描其他项目、不删除用户原有 PATH 与宿主配置；重复卸载安全通过。
EOF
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
    --scope)
      SCOPE="$2"
      shift 2
      ;;
    --project)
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
  PROJECT_ROOT="$(cd "${PROJECT_ROOT}" && pwd)"
  echo "=== 项目侧卸载预览（仅删受管清单文件与 .workflow_loop/，完整保留业务代码与 spec/）==="
  echo "- 目标项目：${PROJECT_ROOT}"
  confirm_action \
    "确认从当前项目卸载 Workflow Loop 吗？输入 yes 继续：" \
    "已取消卸载。"
  WORKFLOW_BIN="$(resolve_workflow_bin)"
  if [[ -x "${WORKFLOW_BIN}" ]]; then
    "${WORKFLOW_BIN}" --project-root "${PROJECT_ROOT}" maintain uninstall --confirm --json
  elif [[ -d "${PROJECT_ROOT}/.workflow_loop" ]]; then
    rm -rf "${PROJECT_ROOT}/.workflow_loop"
    echo "已移除 ${PROJECT_ROOT}/.workflow_loop（未动任何业务代码与 spec/）。"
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
