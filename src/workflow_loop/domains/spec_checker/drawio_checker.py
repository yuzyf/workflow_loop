"""Five-point deterministic draw.io XML integrity, overlap, and terminology checker."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import read_json_object
from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity

_TAG_STRIP_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True, slots=True)
class _BoxGeometry:
    cell_id: str
    parent_id: str
    x: float
    y: float
    width: float
    height: float


def check_drawio_file(
    drawio_path: Path,
    flow_rules_path: Path | None = None,
) -> CheckReport:
    """Validate one `.drawio` file against all 5 deterministic rules without stopping early."""
    items: list[DiagnosticItem] = []
    rel = str(drawio_path)
    if not drawio_path.is_file():
        items.append(_drawio_err("DRAWIO_MISSING", rel, "存在 .drawio 文件", "文件不存在"))
        return CheckReport(check_name="drawio_check", items=tuple(items))
    root = _parse_mxfile(drawio_path, rel, items)
    if root is None:
        return CheckReport(check_name="drawio_check", items=tuple(items))
    diagrams = root.findall("diagram")
    if not diagrams:
        items.append(_drawio_err("DRAWIO_EMPTY", rel, "至少包含 1 个 diagram 页面", "0 页"))
        return CheckReport(check_name="drawio_check", items=tuple(items))
    all_labels: list[tuple[str, str]] = []
    for page_idx, diagram in enumerate(diagrams, start=1):
        page_name = diagram.attrib.get("name", f"Page-{page_idx}")
        _check_single_page(rel, page_idx, page_name, diagram, items, all_labels)
    if flow_rules_path is not None and flow_rules_path.is_file():
        _check_flow_rules(rel, flow_rules_path, all_labels, items)
    return CheckReport(check_name="drawio_check", items=tuple(items))


def check_drawio_directory(project_root: Path) -> CheckReport:
    """Validate all `.drawio` files under `spec/flows/`."""
    flows_dir = project_root / "spec/flows"
    rules_path = project_root / ".workflow_loop/flow_rules.json"
    rules_arg = rules_path if rules_path.is_file() else None
    if not flows_dir.is_dir():
        return CheckReport(
            check_name="drawio_directory",
            items=(
                _drawio_err(
                    "DRAWIO_DIR_MISSING",
                    "spec/flows",
                    "存在至少 1 份 .drawio 流程图",
                    "spec/flows 目录不存在",
                ),
            ),
        )
    drawio_files = sorted(flows_dir.glob("*.drawio"))
    if not drawio_files:
        return CheckReport(
            check_name="drawio_directory",
            items=(
                _drawio_err(
                    "DRAWIO_NONE",
                    "spec/flows",
                    "存在至少 1 份 .drawio 流程图",
                    "0 份 .drawio 文件",
                ),
            ),
        )
    all_items: list[DiagnosticItem] = []
    for file_path in drawio_files:
        all_items.extend(check_drawio_file(file_path, rules_arg).items)
    return CheckReport(check_name="drawio_directory", items=tuple(all_items))


def _parse_mxfile(path: Path, rel: str, items: list[DiagnosticItem]) -> ET.Element | None:
    try:
        tree = ET.parse(path)
    except (ET.ParseError, OSError) as exc:
        items.append(_drawio_err("DRAWIO_XML_INVALID", rel, "良构 XML <mxfile>", str(exc)))
        return None
    root = tree.getroot()
    if root.tag != "mxfile":
        items.append(_drawio_err("DRAWIO_ROOT_INVALID", rel, "根节点为 mxfile", root.tag))
        return None
    return root


def _check_single_page(
    rel: str,
    page_idx: int,
    page_name: str,
    diagram: ET.Element,
    items: list[DiagnosticItem],
    all_labels: list[tuple[str, str]],
) -> None:
    page_loc = f"{rel}#page{page_idx}({page_name})"
    cells = diagram.findall(".//mxCell")
    if len(cells) <= 2:
        items.append(_drawio_err("DRAWIO_PAGE_EMPTY", page_loc, "包含业务或技术节点", "空白页"))
        return
    seen_ids: set[str] = set()
    vertex_ids: set[str] = set()
    connected_ids: set[str] = set()
    edges: list[ET.Element] = []
    boxes: list[_BoxGeometry] = []
    for cell in cells:
        _collect_cell_info(page_loc, cell, seen_ids, vertex_ids, edges, boxes, all_labels, items)
    _check_edges(page_loc, edges, seen_ids, connected_ids, items)
    for vid in sorted(vertex_ids - connected_ids):
        items.append(
            _drawio_err(
                "DRAWIO_ORPHAN_NODE", f"{page_loc}:{vid}", "至少 1 条入边或出边", "孤立节点"
            )
        )
    _check_overlaps(page_loc, boxes, items)


def _collect_cell_info(
    page_loc: str,
    cell: ET.Element,
    seen_ids: set[str],
    vertex_ids: set[str],
    edges: list[ET.Element],
    boxes: list[_BoxGeometry],
    all_labels: list[tuple[str, str]],
    items: list[DiagnosticItem],
) -> None:
    cell_id = cell.attrib.get("id", "")
    if not cell_id:
        items.append(_drawio_err("DRAWIO_CELL_NO_ID", page_loc, "每个 mxCell 含非空 id", "缺少 id"))
        return
    if cell_id in seen_ids:
        items.append(
            _drawio_err(
                "DRAWIO_DUPLICATE_ID", f"{page_loc}:{cell_id}", "同页单元格 id 唯一", "重复 id"
            )
        )
    seen_ids.add(cell_id)
    raw_val = cell.attrib.get("value", "")
    if raw_val:
        plain = html.unescape(_TAG_STRIP_RE.sub(" ", raw_val)).strip()
        if plain:
            all_labels.append((f"{page_loc}:{cell_id}", plain))
    if cell.attrib.get("edge") == "1":
        edges.append(cell)
        return
    if cell.attrib.get("vertex") == "1" and not _is_decorative_or_container(cell):
        vertex_ids.add(cell_id)
        geom = _extract_box_geometry(cell, cell_id)
        if geom is not None:
            boxes.append(geom)


def _is_decorative_or_container(cell: ET.Element) -> bool:
    style = cell.attrib.get("style", "")
    return any(
        token in style
        for token in ("text;", "swimlane", "container=1", "group;", "shape=umlLifeline")
    )


def _extract_box_geometry(cell: ET.Element, cell_id: str) -> _BoxGeometry | None:
    geom = cell.find("mxGeometry")
    if geom is None or geom.attrib.get("relative") == "1":
        return None
    try:
        x = float(geom.attrib.get("x", "0"))
        y = float(geom.attrib.get("y", "0"))
        width = float(geom.attrib.get("width", "0"))
        height = float(geom.attrib.get("height", "0"))
    except ValueError:
        return None
    if width <= 0 or height <= 0:
        return None
    return _BoxGeometry(
        cell_id=cell_id,
        parent_id=cell.attrib.get("parent", "1"),
        x=x,
        y=y,
        width=width,
        height=height,
    )


def _check_edges(
    page_loc: str,
    edges: list[ET.Element],
    seen_ids: set[str],
    connected_ids: set[str],
    items: list[DiagnosticItem],
) -> None:
    for edge in edges:
        eid = edge.attrib.get("id", "unknown")
        src = edge.attrib.get("source", "")
        tgt = edge.attrib.get("target", "")
        if not src or src not in seen_ids:
            items.append(
                _drawio_err(
                    "DRAWIO_DANGLING_EDGE",
                    f"{page_loc}:{eid}",
                    "连线 source 指向同页有效节点",
                    f"source={src or '空'}",
                )
            )
        else:
            connected_ids.add(src)
        if not tgt or tgt not in seen_ids:
            items.append(
                _drawio_err(
                    "DRAWIO_DANGLING_EDGE",
                    f"{page_loc}:{eid}",
                    "连线 target 指向同页有效节点",
                    f"target={tgt or '空'}",
                )
            )
        else:
            connected_ids.add(tgt)


def _check_overlaps(
    page_loc: str,
    boxes: list[_BoxGeometry],
    items: list[DiagnosticItem],
) -> None:
    for i, first in enumerate(boxes):
        for second in boxes[i + 1 :]:
            if first.parent_id != second.parent_id:
                continue
            if _boxes_overlap(first, second):
                items.append(
                    _drawio_err(
                        "DRAWIO_OVERLAP",
                        f"{page_loc}:{first.cell_id}&{second.cell_id}",
                        "同容器内业务节点零重叠",
                        f"节点 {first.cell_id} 与 {second.cell_id} 矩形区域重叠",
                    )
                )


def _boxes_overlap(a: _BoxGeometry, b: _BoxGeometry) -> bool:
    no_x_overlap = (a.x + a.width <= b.x) or (b.x + b.width <= a.x)
    no_y_overlap = (a.y + a.height <= b.y) or (b.y + b.height <= a.y)
    return not (no_x_overlap or no_y_overlap)


def _check_flow_rules(
    rel: str,
    rules_path: Path,
    all_labels: list[tuple[str, str]],
    items: list[DiagnosticItem],
) -> None:
    rules = read_json_object(rules_path)
    banned = [str(term) for term in cast(list[object], rules.get("banned_terms", []))]
    required = [str(phrase) for phrase in cast(list[object], rules.get("required_phrases", []))]
    combined_text = "\n".join(text for _, text in all_labels)
    for loc, label in all_labels:
        for term in banned:
            if term and term in label:
                items.append(_drawio_err("DRAWIO_BANNED_TERM", loc, f"不含废弃术语：{term}", label))
    for phrase in required:
        if phrase and phrase not in combined_text:
            items.append(
                _drawio_err("DRAWIO_REQUIRED_PHRASE", rel, f"包含必现规则短语：{phrase}", "未出现")
            )


def _drawio_err(code: str, location: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location} -> {actual}",
        impact="流程图结构或术语一致性不通过，无法进入设计定稿确认",
        next_action="修正对应页码节点、连线或坐标后重跑流程图校验",
    )
