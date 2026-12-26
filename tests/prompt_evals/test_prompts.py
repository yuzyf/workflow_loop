"""Prompt linting, standard docs loading, and work-order rendering regression tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.prompt_evals.prompt_lint import lint_prompts

from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.prompting import load_manifest, load_standard_doc, render_work_order

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_prompt_lint_zero_errors() -> None:
    assert lint_prompts(REPO_ROOT) == []


def test_four_builtin_standards_load_cleanly() -> None:
    manifest = load_manifest()
    assert len(manifest.roles) == 11
    for entry in manifest.roles.values():
        assert entry.owner_role and entry.model_tier in {"fast", "strong"}
        assert entry.output_schema.endswith(".schema.json")
    for key in (
        "code_general",
        "code_python",
        "prompt_engineering",
        "writing_plain",
        "spec_templates",
    ):
        doc = load_standard_doc(key)
        assert len(doc.strip()) > 100
        assert "鸿蒙" not in doc
    spec_tpl = load_standard_doc("spec_templates")
    assert "产品总说明" in spec_tpl and "背景" in spec_tpl and "异常情况" in spec_tpl


def test_render_work_order_injects_vars_and_blocks_missing_vars() -> None:
    rendered = render_work_order(
        "role.reviewer.audit",
        {
            "run_id": "2026-12-25-test",
            "ticket_id": "tk-abc123",
            "code_digest": "deadbeef1234",
            "changes_path": ".workflow_loop/runs/r1/changes.json",
            "spec_dir": "spec/",
            "ac_path": ".workflow_loop/runs/r1/acceptance.json",
            "output_path": ".workflow_loop/runs/r1/review.json",
        },
        extra_standards=("code_general", "code_python"),
    )
    assert "tk-abc123" in rendered.content
    assert "反 AI 坏代码 6 条硬红线" in rendered.content
    assert len(rendered.prompt_sha256) == 64
    assert rendered.estimated_tokens > 0

    with pytest.raises(WorkflowError, match="缺少必填变量"):
        render_work_order("role.reviewer.audit", {"run_id": "r1"})
