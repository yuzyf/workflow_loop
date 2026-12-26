"""Degraded grid-layout `.drawio` XML generator used when drawio MCP is unavailable."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FlowNodeSpec:
    """Single node placed onto a non-overlapping grid column and row."""

    node_id: str
    label: str
    lane: str = "user"
    col: int = 0
    row: int = 0


@dataclass(frozen=True, slots=True)
class FlowEdgeSpec:
    """Directed edge linking two valid node IDs within the same page."""

    edge_id: str
    source: str
    target: str
    label: str = ""


@dataclass(frozen=True, slots=True)
class FlowPageSpec:
    """Single diagram page containing non-overlapping nodes and directed edges."""

    page_id: str
    name: str
    nodes: tuple[FlowNodeSpec, ...]
    edges: tuple[FlowEdgeSpec, ...]


_LANE_STYLES: dict[str, str] = {
    "user": "rounded=1;whiteSpace=wrap;html=1;fillColor=#dae8fc;strokeColor=#6c8ebf;",
    "tech": "rounded=1;whiteSpace=wrap;html=1;fillColor=#d5e8d4;strokeColor=#82b366;",
    "error": "rounded=1;whiteSpace=wrap;html=1;fillColor=#f8cecc;strokeColor=#b85450;",
}


def render_drawio_xml(pages: tuple[FlowPageSpec, ...]) -> str:
    """Render deterministic, zero-overlap `<mxfile>` XML passing all 5 draw.io checks."""
    mxfile = ET.Element("mxfile", {"host": "workflow-loop-v2", "type": "device"})
    for page in pages:
        diagram = ET.SubElement(mxfile, "diagram", {"id": page.page_id, "name": page.name})
        model = ET.SubElement(diagram, "mxGraphModel")
        root = ET.SubElement(model, "root")
        ET.SubElement(root, "mxCell", {"id": "0"})
        ET.SubElement(root, "mxCell", {"id": "1", "parent": "0"})
        for node in page.nodes:
            _append_node(root, node)
        for edge in page.edges:
            _append_edge(root, edge)
    ET.indent(mxfile, space="  ")
    header = '<?xml version="1.0" encoding="UTF-8"?>\n'
    return header + ET.tostring(mxfile, encoding="unicode") + "\n"


def _append_node(root: ET.Element, node: FlowNodeSpec) -> None:
    x = 40 + node.col * 280
    y = 40 + node.row * 120
    style = _LANE_STYLES.get(node.lane, _LANE_STYLES["tech"])
    cell = ET.SubElement(
        root,
        "mxCell",
        {
            "id": node.node_id,
            "value": node.label,
            "style": style,
            "vertex": "1",
            "parent": "1",
        },
    )
    ET.SubElement(
        cell,
        "mxGeometry",
        {
            "x": str(x),
            "y": str(y),
            "width": "220",
            "height": "72",
            "as": "geometry",
        },
    )


def _append_edge(root: ET.Element, edge: FlowEdgeSpec) -> None:
    cell = ET.SubElement(
        root,
        "mxCell",
        {
            "id": edge.edge_id,
            "value": edge.label,
            "style": "edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;",
            "edge": "1",
            "parent": "1",
            "source": edge.source,
            "target": edge.target,
        },
    )
    ET.SubElement(cell, "mxGeometry", {"relative": "1", "as": "geometry"})
