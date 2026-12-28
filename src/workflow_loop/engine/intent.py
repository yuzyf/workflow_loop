"""Two-stage intent router enforcing 10 mutually exclusive strategies and anti-misfire rules."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import StrategyId
from workflow_loop.engine.session import StatusSnapshot, inspect_status


@dataclass(frozen=True, slots=True)
class StrategySpec:
    """Single strategy specification in the 10-strategy catalog."""

    strategy_id: StrategyId
    title: str
    category: str
    stop_count: int
    use_when: str
    forbidden_when: str


@dataclass(frozen=True, slots=True)
class RouteOptions:
    """Typed structured options submitted during stage-2 route verification."""

    confirm_clean: bool = False
    keep_spec: bool = False
    touches_code_or_rules: bool = False
    needs_product_rule_change: bool = False
    bug_descriptions: tuple[str, ...] = ()
    manual_reason: str = ""


STRATEGY_CATALOG: tuple[StrategySpec, ...] = (
    StrategySpec(
        StrategyId.STATUS_QUERY,
        "查进度",
        "shortcut",
        0,
        "只想查看当前安装状态或轮次进展",
        "需要改文件或推进状态时",
    ),
    StrategySpec(
        StrategyId.RETURN_UPSTREAM,
        "退回重做",
        "shortcut",
        1,
        "活跃研发轮中需退回更早环节并局部重做（含仅取消单个功能）",
        "无活跃研发轮或整轮放弃时",
    ),
    StrategySpec(
        StrategyId.ABORT_RUN,
        "整轮作废",
        "shortcut",
        1,
        "用户明确整轮不要、需按双备份还原现场",
        "仅想取消某个功能时",
    ),
    StrategySpec(
        StrategyId.MAINTAIN_TOOL,
        "工具维护",
        "shortcut",
        1,
        "体检、升级、旧架构拆分迁移或独立卸载",
        "日常业务开发需求",
    ),
    StrategySpec(
        StrategyId.FROM_SCRATCH,
        "从零做",
        "dev",
        4,
        "从零搭建全新产品或彻底重写整个仓库",
        "仅增量改动已有产品部分功能",
    ),
    StrategySpec(
        StrategyId.PRODUCT_CHANGE,
        "改产品",
        "dev",
        4,
        "已有产品新增、调整或删除部分功能，或修改已定稿产品规则",
        "不改产品代码与规则的轻任务",
    ),
    StrategySpec(
        StrategyId.BUGFIX,
        "修缺陷",
        "dev",
        3,
        "已有行为偏离已确认产品设计（支持同轮多缺陷隔离）",
        "查明根因需改动产品规则时",
    ),
    StrategySpec(
        StrategyId.CLOSE_MANUAL,
        "授权提前收工",
        "dev_special",
        1,
        "写码完成并确认后，用户原话授权跳过剩余测试或验收直接保留代码收工",
        "尚未完成写码或无用户原话依据",
    ),
    StrategySpec(
        StrategyId.LIGHT_TASK,
        "无需开发轻任务",
        "light",
        2,
        "纯改普通文档、Git 提交推送、发布等完全不碰产品规则/代码/测试/运行配置的任务",
        "修改正式产品规则、产品代码、测试代码或运行构建依赖配置",
    ),
    StrategySpec(
        StrategyId.INIT_DESIGN_ONLY,
        "老仓只补基线",
        "init",
        2,
        "已有老项目只想只读摸底补齐双层设计与流程图、一行业务代码都不改",
        "本轮同步要改业务代码",
    ),
)

_EXACT_SHORTCUTS: dict[str, tuple[StrategyId, str]] = {
    "查进度": (StrategyId.STATUS_QUERY, "workflow status --json"),
    "查看进度": (StrategyId.STATUS_QUERY, "workflow status --json"),
    "当前状态": (StrategyId.STATUS_QUERY, "workflow status --json"),
    "状态": (StrategyId.STATUS_QUERY, "workflow status --json"),
    "整轮作废": (StrategyId.ABORT_RUN, "workflow abort --dry-run --json"),
    "放弃本轮": (StrategyId.ABORT_RUN, "workflow abort --dry-run --json"),
    "退回重做": (StrategyId.RETURN_UPSTREAM, "workflow return --help"),
    "工具体检": (StrategyId.MAINTAIN_TOOL, "workflow maintain doctor --json"),
    "检查升级": (StrategyId.MAINTAIN_TOOL, "workflow maintain update --check --json"),
}

_NEGATION_OR_COMPOUND_MARKERS = (
    "不",
    "别",
    "不要",
    "并非",
    "除非",
    "如果",
    "但是",
    "但",
    "先",
    "再",
    "并且",
    "同时",
)
_OUT_OF_SCOPE_MARKERS = ("后台守护进程", "常驻网页服务器", "直连大模型", "自动绕过确认")
_NEW_RUN_STRATEGIES = frozenset(
    {
        StrategyId.FROM_SCRATCH,
        StrategyId.PRODUCT_CHANGE,
        StrategyId.BUGFIX,
        StrategyId.LIGHT_TASK,
        StrategyId.INIT_DESIGN_ONLY,
    }
)


def route_utterance(utterance: str, project_root: Path) -> dict[str, object]:
    """Stage 1 routing: exact shortcut detection with negation guard or 10-strategy guide."""
    cleaned = utterance.strip().rstrip("。！？!?.,")
    status = inspect_status(project_root)
    unsupported = [m for m in _OUT_OF_SCOPE_MARKERS if m in cleaned]
    if unsupported:
        return {
            "stage": "unsupported",
            "reason": "需求命中产品明确不支持范围，已列出清单退出",
            "unsupported_items": unsupported,
            "next_cli": "",
        }
    has_guard = any(marker in cleaned for marker in _NEGATION_OR_COMPOUND_MARKERS)
    if not has_guard and cleaned in _EXACT_SHORTCUTS:
        strategy_id, cli = _EXACT_SHORTCUTS[cleaned]
        return {
            "stage": "shortcut_matched",
            "strategy": strategy_id.value,
            "next_cli": cli,
            "status": status.to_dict(),
        }
    return {
        "stage": "needs_confirmation",
        "status": status.to_dict(),
        "strategies": [
            {
                "id": item.strategy_id.value,
                "title": item.title,
                "stop_count": item.stop_count,
                "use_when": item.use_when,
                "forbidden_when": item.forbidden_when,
            }
            for item in STRATEGY_CATALOG
        ],
        "next_cli": "workflow route --strategy <策略ID> --json",
    }


def route_confirmed_strategy(
    strategy: StrategyId,
    project_root: Path,
    options: RouteOptions | None = None,
) -> dict[str, object]:
    """Stage 2 routing: verify mutual exclusion, preconditions, old-repo init, and multi-bug IDs."""
    opts = options or RouteOptions()
    if opts.confirm_clean and opts.keep_spec:
        raise WorkflowError("ROUTE_CONFLICT", "--confirm-clean 与 --keep-spec 互斥，不能同时指定")
    if strategy == StrategyId.LIGHT_TASK and opts.touches_code_or_rules:
        raise WorkflowError(
            "LIGHT_TASK_FORBIDDEN",
            "任务涉及修改正式产品规则、业务代码、测试代码或运行配置，禁止走轻任务",
            "请改选 from_scratch、product_change 或 bugfix",
        )
    if strategy == StrategyId.BUGFIX and opts.needs_product_rule_change:
        raise WorkflowError(
            "BUGFIX_NEEDS_PRODUCT_CHANGE",
            "缺陷根因需要修改已定稿产品规则，禁止继续留在修缺陷路线",
            "请改选 product_change（改产品）走完整设计确认链路",
        )
    status = inspect_status(project_root)
    return _build_confirmed_route_plan(strategy, status, opts)


def _build_confirmed_route_plan(
    strategy: StrategyId,
    status: StatusSnapshot,
    opts: RouteOptions,
) -> dict[str, object]:
    if strategy in _NEW_RUN_STRATEGIES and status.active_run_id:
        raise WorkflowError(
            "ACTIVE_RUN_EXISTS",
            f"当前存在未完结轮次 {status.active_run_id}，禁止双开第二轮",
            "请先执行 workflow next --json 原位续跑，或先作废/收工当前轮次",
        )
    if strategy == StrategyId.CLOSE_MANUAL:
        return _route_close_manual(status, opts.manual_reason)
    prepend_init = (
        strategy in {StrategyId.PRODUCT_CHANGE, StrategyId.BUGFIX} and not status.design_initialized
    )
    bug_ids = _assign_bug_ids(strategy, opts.bug_descriptions)
    bug_flags = "".join(f" --bug-id {bug_id}" for bug_id in bug_ids)
    flags = (
        (" --confirm-clean" if opts.confirm_clean else "")
        + (" --keep-spec" if opts.keep_spec else "")
        + bug_flags
    )
    return {
        "stage": "route_confirmed",
        "strategy": strategy.value,
        "prepend_design_init": prepend_init,
        "bug_ids": list(bug_ids),
        "next_cli": f"workflow start --intent {strategy.value}{flags} --json",
    }


def _route_close_manual(status: StatusSnapshot, manual_reason: str) -> dict[str, object]:
    if not status.active_run_id:
        raise WorkflowError("CLOSE_MANUAL_NO_RUN", "当前无活跃研发轮，无法执行提前收工")
    if not manual_reason.strip():
        raise WorkflowError("CLOSE_MANUAL_NO_REASON", "授权提前收工必须提供用户原话依据 --reason")
    return {
        "stage": "route_confirmed",
        "strategy": StrategyId.CLOSE_MANUAL.value,
        "next_cli": f'workflow close-manual --reason "{manual_reason.strip()}" --json',
    }


def _assign_bug_ids(strategy: StrategyId, bug_descriptions: tuple[str, ...]) -> tuple[str, ...]:
    if strategy != StrategyId.BUGFIX:
        return ()
    if not bug_descriptions:
        return ("BUG-01",)
    return tuple(f"BUG-{idx:02d}" for idx in range(1, len(bug_descriptions) + 1))
