"""Shared ledger validator for ticket-bound JSON artifacts backed by builtin schemas."""

from __future__ import annotations

from pathlib import Path

from workflow_loop.core.atomic_io import read_json_object
from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity
from workflow_loop.core.schema_validator import load_builtin_schema, validate_json_schema


def verify_ticketed_json_artifact(
    artifact_path: Path,
    schema_name: str,
    expected_ticket_id: str,
    *,
    check_name: str,
    missing_code: str,
    impact: str,
    next_action: str,
) -> CheckReport:
    """Validate artifact existence, builtin JSON schema compliance, and active ticket_id match."""
    if not artifact_path.is_file():
        return CheckReport(
            check_name=check_name,
            items=(
                _artifact_err(
                    missing_code,
                    str(artifact_path),
                    f"存在 {artifact_path.name}",
                    "文件缺失",
                    impact=impact,
                    next_action=next_action,
                ),
            ),
        )
    data = read_json_object(artifact_path)
    items = list(validate_json_schema(data, load_builtin_schema(schema_name)).items)
    if str(data.get("ticket_id", "")) != expected_ticket_id:
        items.append(
            _artifact_err(
                "TICKET_MISMATCH",
                artifact_path.name,
                expected_ticket_id,
                str(data.get("ticket_id", "")),
                impact=impact,
                next_action=next_action,
            )
        )
    return CheckReport(check_name=check_name, items=tuple(items))


def _artifact_err(
    code: str,
    location: str,
    expected: str,
    actual: str,
    *,
    impact: str,
    next_action: str,
) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location}: {actual}",
        impact=impact,
        next_action=next_action,
    )
