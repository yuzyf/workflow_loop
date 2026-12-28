"""Strategy-based structured test report adapters (JUnit XML and explicit target output)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.project_rules import SOURCE_CODE_EXTENSIONS

_TARGET_LINE_RE = re.compile(r"^WORKFLOW_TARGET:\s*(.+)$", re.MULTILINE)
_COUNT_LINE_RE = re.compile(
    r"^WORKFLOW_COUNTS:\s*executed=(\d+)\s+skipped=(\d+)\s+failed=(\d+)$", re.MULTILINE
)
_PYTEST_NODEID_PROPERTY = "workflow_loop_nodeid"
_KNOWN_FILE_SUFFIXES = tuple(f".{ext}" for ext in SOURCE_CODE_EXTENSIONS)


@dataclass(frozen=True, slots=True)
class ParsedTestReport:
    """Normalized machine-readable counts and executed targets from a test run."""

    executed_count: int
    skipped_count: int
    failed_count: int
    executed_targets: tuple[str, ...]


ReportAdapterFn = Callable[[Path | None, str], ParsedTestReport]


def parse_junit_xml_report(xml_path: Path | None, stdout: str) -> ParsedTestReport:
    """Parse JUnit XML emitted by pytest or cross-language runners into exact counts and targets."""
    _ = stdout
    if xml_path is None or not xml_path.is_file():
        return ParsedTestReport(
            executed_count=0, skipped_count=0, failed_count=1, executed_targets=()
        )
    try:
        root = ET.parse(xml_path).getroot()
    except (ET.ParseError, OSError):
        return ParsedTestReport(
            executed_count=0, skipped_count=0, failed_count=1, executed_targets=()
        )
    cases = root.findall(".//testcase")
    skipped = 0
    failed = 0
    targets: list[str] = []
    for case in cases:
        if case.find("skipped") is not None:
            skipped += 1
        if case.find("failure") is not None or case.find("error") is not None:
            failed += 1
        targets.extend(_extract_case_targets(case))
    executed = len(cases) - skipped
    return ParsedTestReport(
        executed_count=max(0, executed),
        skipped_count=skipped,
        failed_count=failed,
        executed_targets=tuple(sorted(set(targets))),
    )


def _extract_case_targets(case: ET.Element) -> list[str]:
    found: list[str] = []
    for prop in case.findall("./properties/property"):
        if prop.attrib.get("name") == _PYTEST_NODEID_PROPERTY:
            nodeid = prop.attrib.get("value", "").strip()
            if nodeid:
                found.append(nodeid)
    classname = case.attrib.get("classname", "").strip()
    name = case.attrib.get("name", "").strip()
    file_attr = case.attrib.get("file", "").strip().replace("\\", "/")
    if file_attr:
        found.append(file_attr)
        if name:
            found.append(f"{file_attr}::{name}")
    if classname:
        found.extend(_targets_from_classname(classname, name))
    if name:
        found.append(name)
    return found


def _targets_from_classname(classname: str, name: str) -> list[str]:
    norm_cls = classname.replace("\\", "/")
    targets = [norm_cls]
    if name:
        targets.append(f"{norm_cls}::{name}")
    looks_like_file = "/" in norm_cls or norm_cls.lower().endswith(_KNOWN_FILE_SUFFIXES)
    if not looks_like_file and "." in norm_cls:
        slash_path = norm_cls.replace(".", "/")
        targets.append(slash_path)
        if name:
            targets.append(f"{slash_path}::{name}")
    return targets


def parse_exit_code_target_report(xml_path: Path | None, stdout: str) -> ParsedTestReport:
    """Parse explicit machine markers emitted by custom test scripts."""
    _ = xml_path
    targets = tuple(sorted({m.group(1).strip() for m in _TARGET_LINE_RE.finditer(stdout)}))
    count_match = _COUNT_LINE_RE.search(stdout)
    if count_match is None:
        return ParsedTestReport(
            executed_count=len(targets),
            skipped_count=0,
            failed_count=0,
            executed_targets=targets,
        )
    return ParsedTestReport(
        executed_count=int(count_match.group(1)),
        skipped_count=int(count_match.group(2)),
        failed_count=int(count_match.group(3)),
        executed_targets=targets,
    )


REPORT_ADAPTERS: dict[str, ReportAdapterFn] = {
    "pytest_junit": parse_junit_xml_report,
    "junit_xml": parse_junit_xml_report,
    "exit_code_with_target": parse_exit_code_target_report,
}


def get_report_adapter(adapter_name: str) -> ReportAdapterFn:
    """Look up a registered test report adapter by name."""
    adapter = REPORT_ADAPTERS.get(adapter_name)
    if adapter is None:
        raise WorkflowError(
            "TEST_ADAPTER_UNKNOWN",
            f"未知测试报告适配器：{adapter_name}",
            f"可用适配器：{', '.join(sorted(REPORT_ADAPTERS))}",
        )
    return adapter
