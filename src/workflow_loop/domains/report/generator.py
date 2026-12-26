"""Generate a clear single-page plain-Chinese delivery report (`report.md`) from run ledgers."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import atomic_write_text, read_json_object


def generate_delivery_report(run_dir: Path, run_id: str, goal: str) -> Path:
    """Compile run ledgers into a single readable plain-Chinese `report.md` without jargon."""
    changes = _load_optional(run_dir / "changes.json")
    review = _load_optional(run_dir / "review.json")
    regression = _load_optional(run_dir / "regression.json")
    doc_sync = _load_optional(run_dir / "doc_sync_summary.json")
    acceptance = _load_optional(run_dir / "acceptance.json")
    passes = _load_optional(run_dir / "test_runs/active_passes.json")

    lines: list[str] = [
        f"# 交付验收报告（{run_id}）",
        "",
        f"- **本轮目标**：{goal}",
        f"- **当前代码指纹**：`{str(changes.get('code_digest', '未采集'))[:16]}`",
        "",
        "## 1. 实际改动文件",
        "",
        *_format_change_lines(changes),
        "",
        "## 2. 静态体检与只读代码审查结论",
        "",
        f"- 审查总结：{review.get('summary', '暂无记录')}",
        f"- 阻断问题数：{len(cast(list[object], review.get('blocking_issues', [])))}",
        "",
        "## 3. 机器真跑测试与全量回归证据",
        "",
        f"- 已通过自动化测试项：{len(cast(dict[str, object], passes.get('passes', {})))} 项",
        f"- 最终全量回归状态：{regression.get('status', '未运行')}"
        f"（{regression.get('reason', '')}）",
        "",
        "## 4. 设计文档同步变化",
        "",
        f"- 同步摘要：{doc_sync.get('summary', '无需同步或尚未记录')}",
        *_format_doc_sync_list(doc_sync),
        "",
        "## 5. 待你亲自核对的人工验收步骤",
        "",
        *_format_manual_steps(acceptance),
        "",
    ]
    report_path = run_dir / "report.md"
    atomic_write_text(report_path, "\n".join(lines))
    return report_path


def _load_optional(path: Path) -> dict[str, object]:
    return read_json_object(path) if path.is_file() else {}


def _format_change_lines(changes: dict[str, object]) -> list[str]:
    added = [str(x) for x in cast(list[object], changes.get("added", []))]
    modified = [str(x) for x in cast(list[object], changes.get("modified", []))]
    deleted = [str(x) for x in cast(list[object], changes.get("deleted", []))]
    if not (added or modified or deleted):
        return ["- 本轮无源码或配置改动。"]
    out: list[str] = []
    if added:
        out.append(f"- 新增（{len(added)}）：" + "、".join(f"`{p}`" for p in added[:15]))
    if modified:
        out.append(f"- 修改（{len(modified)}）：" + "、".join(f"`{p}`" for p in modified[:15]))
    if deleted:
        out.append(f"- 删除（{len(deleted)}）：" + "、".join(f"`{p}`" for p in deleted[:15]))
    return out


def _format_doc_sync_list(doc_sync: dict[str, object]) -> list[str]:
    docs = [str(x) for x in cast(list[object], doc_sync.get("updated_docs", []))]
    if not docs:
        return ["- 无受影响技术文档改动。"]
    return [f"- 更新文档：`{doc}`" for doc in docs]


def _format_manual_steps(acceptance: dict[str, object]) -> list[str]:
    rows = cast(list[dict[str, object]], acceptance.get("criteria", []))
    manual_rows = [r for r in rows if str(r.get("mode", "auto")) in {"manual", "mixed"}]
    if not manual_rows:
        return ["- 本轮全部验收标准已由机器自动测试证明，无额外人工手测项，确认报告即可收工。"]
    lines: list[str] = []
    for row in manual_rows:
        ac_id = str(row.get("ac_id", ""))
        title = str(row.get("title", ""))
        lines.append(f"### {ac_id}：{title}")
        for idx, step in enumerate(cast(list[object], row.get("manual_steps", [])), start=1):
            lines.append(f"{idx}. {step}")
        lines.append(f"- 通过标准：{row.get('pass_rule', '')}")
    return lines
