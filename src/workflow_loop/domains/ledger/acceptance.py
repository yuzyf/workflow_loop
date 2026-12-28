"""Spec challenge verification, AC 5-rule validation, stop-2 hard lock, and 3-6 file slicing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from workflow_loop.core.atomic_io import atomic_write_json, read_json_object
from workflow_loop.core.errors import CheckReport, DiagnosticItem, DiagnosticSeverity
from workflow_loop.core.models import AcceptanceMode
from workflow_loop.core.schema_validator import load_builtin_schema, validate_json_schema
from workflow_loop.domains.spec_checker.link_checker import extract_explicit_anchors

_VAGUE_PHRASES = ("功能正常", "正确处理", "符合预期", "工作正常", "正常运行")
_RULE_ANCHOR_RE = re.compile(r"^r-\d+$", re.IGNORECASE)
_INLINE_ANCHOR_RE = re.compile(r'<a\s+id=["\']([^"\']+)["\']\s*>', re.IGNORECASE)
MIN_SLICE_FILES = 3
MAX_SLICE_FILES = 6


@dataclass(frozen=True, slots=True)
class SliceSpec:
    """Single ordered implementation slice covering 3-6 files (or 1 slice for small tasks)."""

    slice_id: str
    title: str
    files: tuple[str, ...]
    ac_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Serialize slice spec for `tasks.json`."""
        return {
            "slice_id": self.slice_id,
            "title": self.title,
            "files": list(self.files),
            "ac_ids": list(self.ac_ids),
        }


def verify_spec_challenge(
    report_path: Path,
    expected_ticket_id: str,
    before_tree_digest: str,
    after_tree_digest: str,
) -> CheckReport:
    """Verify readonly design challenge ticket match, zero blocking issues, and zero repo edits."""
    items: list[DiagnosticItem] = []
    if before_tree_digest != after_tree_digest:
        items.append(
            _ledger_err(
                "CHALLENGE_REPO_MUTATED",
                str(report_path),
                "只读设计挑刺期间仓库一字未改",
                f"目录指纹变更：{before_tree_digest[:12]} -> {after_tree_digest[:12]}",
            )
        )
    if not report_path.is_file():
        items.append(_ledger_err("CHALLENGE_MISSING", str(report_path), "存在挑刺报告", "文件缺失"))
        return CheckReport(check_name="spec_challenge", items=tuple(items))
    data = read_json_object(report_path)
    schema_report = validate_json_schema(data, load_builtin_schema("spec_challenge.schema.json"))
    items.extend(schema_report.items)
    if str(data.get("ticket_id", "")) != expected_ticket_id:
        items.append(
            _ledger_err(
                "TICKET_MISMATCH",
                str(report_path),
                f"ticket_id == {expected_ticket_id}",
                str(data.get("ticket_id", "")),
            )
        )
    blocking = cast(list[object], data.get("blocking_issues", []))
    if blocking:
        details = _summarize_blocking_issues(blocking)
        items.append(
            _ledger_err(
                "CHALLENGE_BLOCKING_ISSUES",
                str(report_path),
                "blocking_issues 数量为 0",
                f"尚有 {len(blocking)} 项未解决阻断矛盾：{details}",
            )
        )
    return CheckReport(check_name="spec_challenge", items=tuple(items))


def _summarize_blocking_issues(blocking: list[object]) -> str:
    parts: list[str] = []
    for raw in blocking[:3]:
        if isinstance(raw, dict):
            loc, prob = str(raw.get("location", "")).strip(), str(raw.get("problem", "")).strip()
            parts.append(f"{loc}:{prob}" if loc else prob)
        else:
            parts.append(str(raw))
    return "; ".join(p for p in parts if p) or "存在未解阻断项"


def check_bug_reproduce_coverage(
    report_path: Path,
    required_bug_ids: tuple[str, ...],
) -> tuple[CheckReport, tuple[str, ...]]:
    """Check bug_reproduce.json covers every bug_id and flag any product-rule change."""
    bugs = cast(list[dict[str, object]], read_json_object(report_path).get("bugs", []))
    reported_ids = {str(row.get("bug_id", "")).strip() for row in bugs}
    items = [
        _ledger_err("BUG_REPRODUCE_MISSING_ID", bid, f"复现报告覆盖 {bid}", f"遗漏缺陷 {bid}")
        for bid in required_bug_ids
        if bid not in reported_ids
    ]
    rule_change_ids = tuple(
        str(row.get("bug_id", "")).strip()
        for row in bugs
        if bool(row.get("needs_product_rule_change", False))
    )
    return CheckReport(check_name="bug_reproduce_coverage", items=tuple(items)), rule_change_ids


def collect_affected_rule_anchors(
    project_root: Path,
    baseline_dir: Path | None = None,
    *,
    include_all_when_unchanged: bool = True,
) -> tuple[str, ...]:
    """Collect `spec/功能_*.md#r-N` rule anchors affected since baseline (or all when unchanged)."""
    root = project_root.resolve()
    spec_dir = root / "spec"
    if not spec_dir.is_dir():
        return ()
    feature_docs = sorted(spec_dir.glob("功能_*.md"))
    blobs_dir = baseline_dir / "blobs" if baseline_dir is not None else None
    has_baseline = blobs_dir is not None and blobs_dir.is_dir()
    affected: list[str] = []
    for doc in feature_docs:
        rel = doc.relative_to(root).as_posix()
        old_doc = blobs_dir / rel if has_baseline and blobs_dir is not None else None
        affected.extend(_extract_doc_affected_anchors(doc, rel, old_doc))
    if affected or not include_all_when_unchanged:
        return tuple(dict.fromkeys(affected))
    fallback = [
        anchor
        for doc in feature_docs
        for anchor in _extract_doc_affected_anchors(doc, doc.relative_to(root).as_posix(), None)
    ]
    return tuple(dict.fromkeys(fallback))


def _extract_doc_affected_anchors(doc: Path, rel: str, old_doc: Path | None) -> list[str]:
    all_anchors = [
        f"{rel}#{a}" for a in sorted(extract_explicit_anchors(doc)) if _RULE_ANCHOR_RE.match(a)
    ]
    if old_doc is None or not old_doc.is_file():
        return all_anchors
    new_text = doc.read_text(encoding="utf-8")
    old_text = old_doc.read_text(encoding="utf-8")
    if new_text == old_text:
        return []
    old_lines = _map_rule_anchor_lines(old_text)
    new_lines = _map_rule_anchor_lines(new_text)
    changed = [f"{rel}#{a}" for a, line in sorted(new_lines.items()) if old_lines.get(a) != line]
    return changed or all_anchors


def _map_rule_anchor_lines(text: str) -> dict[str, str]:
    mapped: dict[str, str] = {}
    for line in text.splitlines():
        for anchor in _INLINE_ANCHOR_RE.findall(line):
            if _RULE_ANCHOR_RE.match(anchor):
                mapped[anchor] = line.strip()
    return mapped


def verify_acceptance_criteria(
    project_root: Path,
    ac_path: Path,
    expected_ticket_id: str,
    before_tree_digest: str,
    after_tree_digest: str,
    required_rule_anchors: tuple[str, ...] = (),
    required_bug_ids: tuple[str, ...] = (),
) -> CheckReport:
    """Validate AC ticket, zero edits, multi-bug isolation, and all 5 violation classes at once."""
    items: list[DiagnosticItem] = []
    if before_tree_digest != after_tree_digest:
        items.append(
            _ledger_err(
                "AC_DRAFT_REPO_MUTATED",
                str(ac_path),
                "起草验收标准期间仓库一字未改",
                "检测到非法文件改动",
            )
        )
    if not ac_path.is_file():
        items.append(
            _ledger_err("AC_FILE_MISSING", str(ac_path), "存在 acceptance.json", "文件缺失")
        )
        return CheckReport(check_name="acceptance_criteria", items=tuple(items))
    data = read_json_object(ac_path)
    items.extend(validate_json_schema(data, load_builtin_schema("acceptance.schema.json")).items)
    if str(data.get("ticket_id", "")) != expected_ticket_id:
        items.append(
            _ledger_err(
                "TICKET_MISMATCH", str(ac_path), expected_ticket_id, str(data.get("ticket_id", ""))
            )
        )
    criteria = cast(list[dict[str, object]], data.get("criteria", []))
    _check_five_ac_rules(project_root, criteria, required_rule_anchors, required_bug_ids, items)
    return CheckReport(check_name="acceptance_criteria", items=tuple(items))


def _check_five_ac_rules(
    project_root: Path,
    criteria: list[dict[str, object]],
    required_rule_anchors: tuple[str, ...],
    required_bug_ids: tuple[str, ...],
    items: list[DiagnosticItem],
) -> None:
    covered_anchors: set[str] = set()
    covered_bugs: set[str] = set()
    seen_ids: set[str] = set()
    for row in criteria:
        ac_id = str(row.get("ac_id", "unknown"))
        if ac_id in seen_ids:
            items.append(
                _ledger_err("AC_DUPLICATE_ID", ac_id, "验收标准编号唯一", f"重复编号 {ac_id}")
            )
        seen_ids.add(ac_id)
        _check_single_ac_row(project_root, ac_id, row, covered_anchors, covered_bugs, items)
    for req_anchor in required_rule_anchors:
        if req_anchor not in covered_anchors:
            items.append(
                _ledger_err(
                    "AC_MISSING_RULE_COVERAGE", req_anchor, "被至少一条 AC 覆盖", "遗漏未覆盖"
                )
            )
    for bug_id in required_bug_ids:
        if bug_id not in covered_bugs:
            items.append(
                _ledger_err(
                    "AC_MISSING_BUG_COVERAGE", bug_id, "多缺陷各自独立 AC 覆盖", "缺少该缺陷 AC"
                )
            )


def _check_single_ac_row(
    project_root: Path,
    ac_id: str,
    row: dict[str, object],
    covered_anchors: set[str],
    covered_bugs: set[str],
    items: list[DiagnosticItem],
) -> None:
    text_blob = f"{row.get('pass_rule', '')} {row.get('fail_rule', '')}"
    for vague in _VAGUE_PHRASES:
        if vague in text_blob:
            items.append(
                _ledger_err(
                    "AC_VAGUE_PHRASE", ac_id, "可客观判定标准，禁用空话", f"包含空话：{vague}"
                )
            )
    mode = str(row.get("mode", ""))
    manual_steps = cast(list[object], row.get("manual_steps", []))
    if mode in {AcceptanceMode.MANUAL.value, AcceptanceMode.MIXED.value} and not manual_steps:
        items.append(
            _ledger_err(
                "AC_MANUAL_STEPS_MISSING",
                ac_id,
                "人工或混合项必须提供分步操作清单",
                "manual_steps 为空",
            )
        )
    if not str(row.get("action", "")).strip():
        items.append(_ledger_err("AC_ACTION_MISSING", ac_id, "明确触发入口与动作", "action 为空"))
    bug_id = str(row.get("bug_id", "")).strip()
    if bug_id:
        covered_bugs.add(bug_id)
    for raw_anchor in cast(list[object], row.get("spec_anchors", [])):
        anchor_str = str(raw_anchor)
        covered_anchors.add(anchor_str)
        _verify_ac_anchor(project_root, ac_id, anchor_str, items)


def _verify_ac_anchor(
    project_root: Path,
    ac_id: str,
    anchor_str: str,
    items: list[DiagnosticItem],
) -> None:
    file_part, _, frag = anchor_str.partition("#")
    target = project_root / file_part
    if not target.is_file() or not frag:
        items.append(
            _ledger_err("AC_BAD_ANCHOR", ac_id, "指向真实 spec 文件及 #r-N 锚点", anchor_str)
        )
        return
    if frag not in extract_explicit_anchors(target):
        items.append(_ledger_err("AC_ANCHOR_NOT_FOUND", ac_id, f"存在显式锚点 #{frag}", anchor_str))


def plan_implementation_slices(
    target_files: tuple[str, ...],
    ac_ids: tuple[str, ...],
    file_to_acs: dict[str, tuple[str, ...]] | None = None,
) -> tuple[SliceSpec, ...]:
    """Build single slice S01 for <=6 files, or ordered 3-6 file slices covering 100% of ACs."""
    unique_files = tuple(dict.fromkeys(target_files))
    unique_acs = tuple(dict.fromkeys(ac_ids))
    if not unique_files:
        return (SliceSpec(slice_id="S01", title="单一实施切片", files=(), ac_ids=unique_acs),)
    if len(unique_files) <= MAX_SLICE_FILES:
        return (
            SliceSpec(slice_id="S01", title="单一实施切片", files=unique_files, ac_ids=unique_acs),
        )
    chunks = _partition_files(unique_files)
    slices: list[SliceSpec] = []
    for idx, chunk in enumerate(chunks, start=1):
        mapped_acs: list[str] = []
        if file_to_acs:
            for path in chunk:
                mapped_acs.extend(file_to_acs.get(path, ()))
        slice_acs = tuple(dict.fromkeys(mapped_acs)) or unique_acs
        slices.append(
            SliceSpec(
                slice_id=f"S{idx:02d}",
                title=f"实施切片 {idx}",
                files=tuple(chunk),
                ac_ids=slice_acs,
            )
        )
    return tuple(slices)


def _partition_files(files: tuple[str, ...]) -> list[list[str]]:
    chunks: list[list[str]] = []
    idx = 0
    total = len(files)
    while idx < total:
        remaining = total - idx
        if remaining <= MAX_SLICE_FILES:
            chunks.append(list(files[idx:]))
            break
        if remaining < MAX_SLICE_FILES + MIN_SLICE_FILES:
            split = remaining // 2
            chunks.append(list(files[idx : idx + split]))
            idx += split
            continue
        chunks.append(list(files[idx : idx + 5]))
        idx += 5
    return chunks


def write_tasks_plan(
    tasks_path: Path, slices: tuple[SliceSpec, ...], all_ac_ids: tuple[str, ...]
) -> CheckReport:
    """Validate 100% AC coverage across slices and persist `tasks.json`."""
    covered: set[str] = set()
    items: list[DiagnosticItem] = []
    for item in slices:
        if len(slices) > 1 and not (MIN_SLICE_FILES <= len(item.files) <= MAX_SLICE_FILES):
            items.append(
                _ledger_err(
                    "SLICE_SIZE_INVALID",
                    item.slice_id,
                    f"大任务每块 {MIN_SLICE_FILES}-{MAX_SLICE_FILES} 个文件",
                    f"{len(item.files)} 个文件",
                )
            )
        covered.update(item.ac_ids)
    missing = sorted(set(all_ac_ids) - covered)
    if missing:
        items.append(
            _ledger_err(
                "SLICE_AC_UNCOVERED", "tasks.json", "切片 100% 覆盖全部 AC", f"未覆盖：{missing}"
            )
        )
    report = CheckReport(check_name="tasks_plan", items=tuple(items))
    if report.passed:
        atomic_write_json(
            tasks_path,
            {"schema_version": 2, "slices": [item.to_dict() for item in slices]},
        )
    return report


def _ledger_err(code: str, location: str, expected: str, actual: str) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        severity=DiagnosticSeverity.ERROR,
        location=location,
        expected=expected,
        actual=actual,
        evidence=f"{location}: {actual}",
        impact="当前验收或切片校验未通过，无法放行至下一步",
        next_action="修正对应问题后重跑 workflow next",
    )
