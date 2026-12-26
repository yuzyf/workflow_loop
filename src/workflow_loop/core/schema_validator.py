"""Zero-dependency JSON Schema subset validator and built-in schema loader."""

from __future__ import annotations

import json
from importlib import resources
from typing import cast

from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity, WorkflowError

_TYPE_CHECKERS: dict[str, tuple[type[object], ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "null": (type(None),),
}


def _matches_type(value: object, expected_type: str) -> bool:
    if expected_type == "integer" and isinstance(value, bool):
        return False
    if expected_type == "number" and isinstance(value, bool):
        return False
    allowed = _TYPE_CHECKERS.get(expected_type)
    return bool(allowed and isinstance(value, allowed))


def _check_type_rule(
    value: object,
    schema: dict[str, object],
    path: str,
    findings: list[DiagnosticItem],
) -> bool:
    expected = schema.get("type")
    if isinstance(expected, str):
        if _matches_type(value, expected):
            return True
        findings.append(_make_item(path, f"类型为 {expected}", type(value).__name__))
        return False
    if isinstance(expected, list):
        names = [str(item) for item in expected]
        if any(_matches_type(value, item) for item in names):
            return True
        findings.append(_make_item(path, f"类型为 {'/'.join(names)}", type(value).__name__))
        return False
    return True


def _make_item(path: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code="SCHEMA_VIOLATION",
        severity=DiagnosticSeverity.ERROR,
        location=path or "$",
        expected=expected,
        actual=actual,
        evidence=f"{path or '$'} = {actual}",
        impact="当前结构化账本或子代理输出不符合约定契约，无法进入下一步",
        next_action="按字段预期补全或修正对应 JSON 字段后重试",
    )


def _validate_object_node(
    value: dict[str, object],
    schema: dict[str, object],
    path: str,
    findings: list[DiagnosticItem],
) -> None:
    required = schema.get("required")
    if isinstance(required, list):
        for req_key in required:
            key_str = str(req_key)
            if key_str not in value:
                findings.append(_make_item(f"{path}.{key_str}", "必填字段存在", "缺失"))
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for prop_key, prop_schema in properties.items():
            if prop_key in value and isinstance(prop_schema, dict):
                _validate_node(
                    value[prop_key],
                    cast(dict[str, object], prop_schema),
                    f"{path}.{prop_key}",
                    findings,
                )


def _validate_array_node(
    value: list[object],
    schema: dict[str, object],
    path: str,
    findings: list[DiagnosticItem],
) -> None:
    min_items = schema.get("minItems")
    if isinstance(min_items, int) and len(value) < min_items:
        findings.append(_make_item(path, f"数组长度 ≥ {min_items}", str(len(value))))
    item_schema = schema.get("items")
    if isinstance(item_schema, dict):
        typed_schema = cast(dict[str, object], item_schema)
        for idx, elem in enumerate(value):
            _validate_node(elem, typed_schema, f"{path}[{idx}]", findings)


def _validate_node(
    value: object,
    schema: dict[str, object],
    path: str,
    findings: list[DiagnosticItem],
) -> None:
    if not _check_type_rule(value, schema, path, findings):
        return
    enum_vals = schema.get("enum")
    if isinstance(enum_vals, list) and value not in enum_vals:
        findings.append(_make_item(path, f"取值属于 {enum_vals}", repr(value)))
    min_len = schema.get("minLength")
    if isinstance(value, str) and isinstance(min_len, int) and len(value.strip()) < min_len:
        findings.append(_make_item(path, f"非空文本长度 ≥ {min_len}", str(len(value.strip()))))
    if isinstance(value, dict):
        _validate_object_node(cast(dict[str, object], value), schema, path, findings)
    elif isinstance(value, list):
        _validate_array_node(value, schema, path, findings)


def validate_json_schema(
    data: object,
    schema: dict[str, object],
    check_name: str = "schema",
) -> CheckReport:
    """Validate parsed JSON data against a JSON Schema subset and return all findings."""
    findings: list[DiagnosticItem] = []
    _validate_node(data, schema, "$", findings)
    return CheckReport(check_name=check_name, items=tuple(findings))


def load_builtin_schema(schema_name: str) -> dict[str, object]:
    """Load a packaged JSON Schema from `workflow_loop.core.schemas`."""
    try:
        resource = resources.files("workflow_loop.core.schemas").joinpath(schema_name)
        parsed = json.loads(resource.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError) as exc:
        raise WorkflowError(
            "SCHEMA_LOAD_FAILED",
            f"无法加载内置 Schema：{schema_name} ({exc})",
            "请检查包完整性并重新安装 workflow-loop",
        ) from exc
    if not isinstance(parsed, dict):
        raise WorkflowError("SCHEMA_INVALID", f"Schema 顶层不是对象：{schema_name}")
    return {str(k): v for k, v in parsed.items()}
