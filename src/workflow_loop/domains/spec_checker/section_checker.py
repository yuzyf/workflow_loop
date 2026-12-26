"""Deterministic core-section completeness checker for dual-layer `spec/` documents."""

from __future__ import annotations

from pathlib import Path

from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity

# Each tuple is (section_label, keywords_any_of) matched against Markdown `## ` headings.
_OVERVIEW_REQUIRED: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("背景与目标", ("背景", "目标", "目的")),
    ("用户与场景", ("用户", "场景")),
    ("产品边界", ("边界", "范围")),
    ("组成与主要流程", ("流程", "组成")),
    ("产品通用规则", ("规则",)),
)

_FEATURE_REQUIRED: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("背景或目的", ("背景", "目的", "目标")),
    ("使用场景", ("场景",)),
    ("功能边界", ("边界", "范围")),
    ("功能规则", ("规则",)),
    ("使用过程或流程", ("过程", "流程")),
    ("异常情况", ("异常",)),
)

_TECH_ARCH_REQUIRED: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("文档定位与依据", ("定位", "依据", "背景", "目标")),
    ("分层架构或结构", ("架构", "分层", "结构")),
    ("产品与技术映射", ("映射", "功能")),
)

_TECH_TOPIC_REQUIRED: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("支撑功能或目的", ("功能", "定位", "目的", "目标")),
    (
        "模块架构、契约、流程或核心逻辑",
        ("架构", "结构", "契约", "流程", "规范", "设计", "规则", "逻辑", "体系", "Schema", "模型"),
    ),
)


def check_spec_required_sections(project_root: Path) -> CheckReport:
    """Verify dual-layer specs contain essential background, goals, bounds, and error sections."""
    spec_dir = project_root / "spec"
    items: list[DiagnosticItem] = []
    if not spec_dir.is_dir():
        items.append(_section_err("spec", "存在 spec/ 设计目录", "spec/ 目录缺失"))
        return CheckReport(check_name="spec_sections", items=tuple(items))

    overview = spec_dir / "产品总说明.md"
    if overview.is_file():
        _verify_doc_sections(project_root, overview, _OVERVIEW_REQUIRED, items)

    for feature_doc in sorted(spec_dir.glob("功能_*.md")):
        _verify_doc_sections(project_root, feature_doc, _FEATURE_REQUIRED, items)

    tech_dir = spec_dir / "tech"
    if tech_dir.is_dir():
        arch_doc = tech_dir / "总架构.md"
        if arch_doc.is_file():
            _verify_doc_sections(project_root, arch_doc, _TECH_ARCH_REQUIRED, items)
        for tech_doc in sorted(tech_dir.glob("*.md")):
            if tech_doc.name == "总架构.md":
                continue
            _verify_doc_sections(project_root, tech_doc, _TECH_TOPIC_REQUIRED, items)

    return CheckReport(check_name="spec_sections", items=tuple(items))


def _extract_h2_headings(md_path: Path) -> tuple[str, ...]:
    headings: list[str] = []
    in_fence = False
    for raw_line in md_path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence and stripped.startswith("## "):
            headings.append(stripped[3:].strip())
    return tuple(headings)


def _verify_doc_sections(
    project_root: Path,
    md_path: Path,
    required_groups: tuple[tuple[str, tuple[str, ...]], ...],
    items: list[DiagnosticItem],
) -> None:
    rel = md_path.relative_to(project_root).as_posix()
    headings = _extract_h2_headings(md_path)
    for label, keywords in required_groups:
        if any(any(kw in heading for kw in keywords) for heading in headings):
            continue
        items.append(
            _section_err(
                rel,
                f"包含「{label}」核心二级章节（标题含 {'/'.join(keywords)}）",
                f"未找到「{label}」章节（现有二级标题：{list(headings)}）",
            )
        )


def _section_err(location: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code="SPEC_MISSING_REQUIRED_SECTION",
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location}: {actual}",
        impact="设计文档缺少关键上下文、边界或异常处理章节，易导致后续实现与验收跑偏",
        next_action="参照内置 standards/spec_templates.md 补全缺失的核心章节后重新校验",
    )
