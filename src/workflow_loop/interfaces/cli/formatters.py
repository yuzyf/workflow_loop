"""Compact JSON serializer and plain-Chinese terminal guidance formatter."""

from __future__ import annotations

import json
from collections.abc import Mapping

_FIELD_LABELS: tuple[tuple[str, str], ...] = (
    ("install_state", "安装状态"),
    ("installed_version", "已安装版本"),
    ("design_initialized", "设计基线已建"),
    ("active_run_id", "当前进行中轮次"),
    ("run_status", "运行状态"),
    ("strategy", "当前路线"),
    ("current_node", "当前环节"),
    ("sub_phase", "当前子步骤"),
    ("handoff_summary", "交接摘要"),
    ("stage", "路由结果"),
    ("run_id", "轮次编号"),
    ("status", "轮次状态"),
    ("action", "下一步动作"),
    ("role", "派发角色"),
    ("work_order_path", "派活单路径"),
    ("error_log_path", "错误日志"),
    ("python_version", "Python 版本"),
    ("python_ok", "Python 达标(>=3.11)"),
    ("platform", "当前平台"),
    ("configured", "是否已配置质量门禁"),
    ("spike_id", "穿刺项编号"),
    ("asset_dir", "穿刺资产目录"),
    ("preview_hash", "预览校验哈希"),
    ("inserted_count", "已补齐显式锚点数"),
    ("scope", "操作范围"),
    ("preserved_note", "保留说明"),
    ("summary", "结论说明"),
    ("message", "执行结果"),
)


def format_json_response(payload: Mapping[str, object]) -> str:
    """Serialize compact JSON output keeping stdout concise for chat-window safety."""
    return json.dumps(payload, ensure_ascii=False, indent=2)


def format_plain_guidance(title: str, summary: str, next_cli: str = "") -> str:
    """Format direct plain-Chinese terminal guidance free of buzzwords."""
    lines = [f"=== {title} ===", summary]
    if next_cli:
        lines.append(f"下一步命令：{next_cli}")
    return "\n".join(lines)


def format_plain_payload(title: str, payload: Mapping[str, object]) -> str:
    """Render structured command payloads into clean human-readable Chinese lines."""
    content = payload.get("content")
    if isinstance(content, str) and content.strip():
        return content.rstrip()
    lines: list[str] = []
    for key, label in _FIELD_LABELS:
        val = payload.get(key)
        if val is None or val == "":
            continue
        if isinstance(val, Mapping):
            val = val.get("handoff_summary") or val.get("run_status") or val.get("status")
            if not val:
                continue
        if isinstance(val, bool):
            val = "是" if val else "否"
        lines.append(f"- {label}：{val}")
    _append_list_highlights(payload, lines)
    body = "\n".join(lines) if lines else "命令已执行完成。"
    next_cli = str(payload.get("next_cli", ""))
    return format_plain_guidance(title, body, next_cli)


def _append_list_highlights(payload: Mapping[str, object], lines: list[str]) -> None:
    _append_strategy_highlights(payload.get("strategies"), lines)
    _append_quality_gate_highlights(payload.get("quality_gates"), lines)
    for key, label in (
        ("standards", "内置标准规范"),
        ("host_templates", "内置宿主模板"),
    ):
        items = payload.get(key)
        if isinstance(items, list) and items:
            lines.append(f"- {label}（{len(items)} 项）：" + "、".join(str(x) for x in items))
    for key, label in (
        ("will_remove", "待删除受管项"),
        ("restorable_old_files", "将还原旧文件"),
        ("deletable_new_files", "将删除本轮新建文件"),
        ("preserved_spikes", "将保留穿刺资产"),
        ("will_invalidate", "将作废旧记录"),
        ("will_preserve", "将保留无关证据"),
    ):
        items = payload.get(key)
        if isinstance(items, list) and items:
            lines.append(f"- {label}（{len(items)} 项）：" + "、".join(str(x) for x in items[:6]))


def _append_strategy_highlights(raw: object, lines: list[str]) -> None:
    if not isinstance(raw, list) or not raw:
        return
    names = [f"{item.get('id')}（{item.get('title')}）" for item in raw if isinstance(item, dict)]
    if names:
        lines.append("- 可选路线：" + "、".join(names))


def _append_quality_gate_highlights(raw: object, lines: list[str]) -> None:
    if not isinstance(raw, list):
        return
    names = [
        str(item.get("name", "")).strip()
        for item in raw
        if isinstance(item, dict) and str(item.get("name", "")).strip()
    ]
    if names:
        lines.append(f"- 已配置质量门禁（{len(names)} 项）：" + "、".join(names))
        return
    lines.append("- 已配置质量门禁（0 项）：无")
