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

while [[ $# -gt 0 ]]; do
  case "$1" in
    --project)
      PROJECT_ROOT="$2"
      shift 2
      ;;
    --host)
      HOSTS+=("$2")
      shift 2
      ;;
    --package-spec)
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

PROJECT_ROOT="$(cd "${PROJECT_ROOT}" && pwd)"
if ! command -v uv >/dev/null 2>&1; then
  echo "错误：未检测到 uv，无法更新全局工具包。" >&2
  exit 1
fi

HOST_ARGS=()
for h in "${HOSTS[@]+"${HOSTS[@]}"}"; do
  HOST_ARGS+=(--host "${h}")
done

WORKFLOW_BIN="$(command -v workflow || echo "${HOME}/.local/bin/workflow")"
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
    if run_st not in {"done", "aborted", "closed_manually", ""}:
        wf_id = st.get("workflow_id", "unknown")
        stage = st.get("current_stage") or st.get("stage") or "unknown"
        print(f"检测到未结束的旧版轮次（workflow_id={wf_id}, stage={stage}, status={run_st}），请先在旧版收工或作废后再升级。", file=sys.stderr)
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

if [[ "${AUTO_YES}" != "true" ]]; then
  printf "确认将全局命令与当前项目受管文件升级至 v%s 吗？输入 yes 继续：" "${SCRIPT_VERSION}"
  read -r answer
  if [[ "${answer}" != "yes" ]]; then
    echo "已取消升级，未做任何修改。"
    exit 0
  fi
fi

echo "正在更新全局命令 workflow（${PACKAGE_SPEC}）..."
uv tool install --upgrade "${PACKAGE_SPEC}"

WORKFLOW_BIN="$(command -v workflow || echo "${HOME}/.local/bin/workflow")"
echo "正在刷新项目受管文件（保留旧设计、历史记录、穿刺资产与业务代码）..."
"${WORKFLOW_BIN}" --project-root "${PROJECT_ROOT}" maintain update \
  "${HOST_ARGS[@]+"${HOST_ARGS[@]}"}" --confirm --json

echo "升级完成。如项目仍保留旧版 spec/代码架构设计.md，可按需运行："
echo "  workflow --project-root \"${PROJECT_ROOT}\" maintain migrate-spec --dry-run --json"
