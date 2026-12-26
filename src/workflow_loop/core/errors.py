"""Structured errors and deterministic diagnostic report primitives."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class DiagnosticSeverity(StrEnum):
    """Severity level for a single check finding."""

    ERROR = "error"
    UNCHECKED = "unchecked"


@dataclass(frozen=True, slots=True)
class DiagnosticItem:
    """Single deterministic check finding with actionable details."""

    code: str
    severity: DiagnosticSeverity
    location: str
    expected: str
    actual: str
    evidence: str
    impact: str
    next_action: str
    depends_on: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize diagnostic finding to a JSON-compatible mapping."""
        data: dict[str, object] = {
            "code": self.code,
            "severity": self.severity.value,
            "location": self.location,
            "expected": self.expected,
            "actual": self.actual,
            "evidence": self.evidence,
            "impact": self.impact,
            "next_action": self.next_action,
        }
        if self.depends_on:
            data["depends_on"] = list(self.depends_on)
        return data


@dataclass(frozen=True, slots=True)
class CheckReport:
    """Aggregated deterministic check report sorted in stable order."""

    check_name: str
    items: tuple[DiagnosticItem, ...] = ()
    next_cli: str = ""

    @property
    def passed(self) -> bool:
        """Return True when zero errors and zero unchecked dependencies exist."""
        return not any(
            item.severity in {DiagnosticSeverity.ERROR, DiagnosticSeverity.UNCHECKED}
            for item in self.items
        )

    @property
    def error_count(self) -> int:
        """Count hard errors in this report."""
        return sum(1 for item in self.items if item.severity == DiagnosticSeverity.ERROR)

    @property
    def unchecked_count(self) -> int:
        """Count unchecked prerequisite items in this report."""
        return sum(1 for item in self.items if item.severity == DiagnosticSeverity.UNCHECKED)

    def sorted_items(self) -> tuple[DiagnosticItem, ...]:
        """Return items in deterministic stable order by code and location."""
        return tuple(sorted(self.items, key=lambda x: (x.code, x.location, x.actual)))

    def to_dict(self) -> dict[str, object]:
        """Serialize full report to a JSON-compatible mapping."""
        return {
            "check_name": self.check_name,
            "passed": self.passed,
            "error_count": self.error_count,
            "unchecked_count": self.unchecked_count,
            "items": [item.to_dict() for item in self.sorted_items()],
            "next_cli": self.next_cli,
        }


def merge_reports(
    check_name: str, reports: tuple[CheckReport, ...], next_cli: str = ""
) -> CheckReport:
    """Combine multiple check reports while preserving every independent finding."""
    merged: list[DiagnosticItem] = []
    for report in reports:
        merged.extend(report.items)
    return CheckReport(check_name=check_name, items=tuple(merged), next_cli=next_cli)


class WorkflowError(Exception):
    """Domain error with explicit code and human-readable remediation hint."""

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
