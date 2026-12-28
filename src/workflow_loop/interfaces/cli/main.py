"""Unified 7-group CLI entrypoint assembling L2 adapters and dispatching L4 engine."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from workflow_loop import __version__
from workflow_loop.adapters.os_runtime import LocalOsRuntime
from workflow_loop.adapters.process_ctl import SubprocessRunner
from workflow_loop.adapters.vcs import InPlaceBaselineVcs
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import GateId, StrategyId
from workflow_loop.domains.spec_checker.link_checker import (
    apply_spec_anchor_repairs,
    plan_spec_anchor_repairs,
)
from workflow_loop.engine.intent import RouteOptions, route_confirmed_strategy, route_utterance
from workflow_loop.engine.invalidation import apply_return, preview_return
from workflow_loop.engine.light_task import (
    approve_irreversible_action,
    escalate_light_task_to_dev,
    record_light_task_failure,
)
from workflow_loop.engine.rollback import apply_abort, close_manual, preview_abort
from workflow_loop.engine.session import inspect_status
from workflow_loop.engine.spike_flow import dispatch_spike_task, rerun_historical_spike
from workflow_loop.engine.state_machine import advance_next, confirm_gate, start_run
from workflow_loop.interfaces.cli.formatters import format_json_response, format_plain_payload
from workflow_loop.interfaces.cli.hook_cmd import handle_pre_tool_hook, handle_stop_hook
from workflow_loop.interfaces.installer.doctor import (
    configure_test_entry,
    dispatch_uninstall_action,
    run_environment_doctor,
)
from workflow_loop.interfaces.installer.install import apply_install, plan_install
from workflow_loop.interfaces.installer.upgrade import (
    apply_migrate_spec,
    apply_upgrade,
    check_upgrade,
    plan_migrate_spec,
)


def build_parser() -> argparse.ArgumentParser:
    """Construct argparse parser exposing the 7 unified CLI groups plus internal `_hook`."""
    parser = argparse.ArgumentParser(prog="workflow", description="Workflow Loop v2.0 CLI")
    parser.add_argument("--version", action="version", version=f"workflow-loop {__version__}")
    parser.add_argument("--project-root", default=".", help="项目根目录路径")
    sub = parser.add_subparsers(dest="command", required=True)
    _register_core_subcommands(sub)
    _register_lifecycle_subcommands(sub)
    _register_maintain_and_hook(sub)
    return parser


def _register_core_subcommands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_status = sub.add_parser("status", help="只读查询安装与当前轮次状态")
    p_status.add_argument("--json", action="store_true", dest="as_json")

    p_route = sub.add_parser("route", help="两阶段十策略意图路由")
    p_route.add_argument("utterance", nargs="?", default="")
    p_route.add_argument("--strategy", default="")
    p_route.add_argument("--confirm-clean", action="store_true")
    p_route.add_argument("--keep-spec", action="store_true")
    p_route.add_argument("--touches-code-or-rules", action="store_true")
    p_route.add_argument("--needs-product-rule-change", action="store_true")
    p_route.add_argument("--bug", action="append", default=[])
    p_route.add_argument("--reason", default="")
    p_route.add_argument("--json", action="store_true", dest="as_json")

    p_start = sub.add_parser("start", help="启动新轮次并建立不可变基线")
    p_start.add_argument("--intent", required=True)
    p_start.add_argument("--confirm-clean", action="store_true")
    p_start.add_argument("--keep-spec", action="store_true")
    p_start.add_argument("--goal", default="")
    p_start.add_argument("--bug-id", action="append", default=[])
    p_start.add_argument("--json", action="store_true", dest="as_json")

    _register_next_and_confirm(sub)


def _register_next_and_confirm(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_next = sub.add_parser("next", help="推进状态机、派活与记录人工结果")
    p_next.add_argument("--resume", action="store_true")
    p_next.add_argument("--record-accept", action="store_true")
    p_next.add_argument("--ac", default="")
    p_next.add_argument("--result", default="")
    p_next.add_argument("--note", default="")
    p_next.add_argument("--approve-action", default="")
    p_next.add_argument("--escalate-dev", default="")
    p_next.add_argument("--recommend-strategy", default="product_change")
    p_next.add_argument("--record-failure", action="store_true")
    p_next.add_argument("--completed", action="append", default=[])
    p_next.add_argument("--pending", action="append", default=[])
    p_next.add_argument("--failed", action="append", default=[])
    p_next.add_argument("--spike-id", default="")
    p_next.add_argument("--spike-question", default="")
    p_next.add_argument("--rerun-spike", default="")
    p_next.add_argument("--confirm", action="store_true")
    p_next.add_argument("--json", action="store_true", dest="as_json")

    p_confirm = sub.add_parser("confirm", help="按关卡名幂等确认强制停车点")
    p_confirm.add_argument("--gate", required=True)
    p_confirm.add_argument("--note", default="")
    p_confirm.add_argument("--slice-file", action="append", default=[])
    p_confirm.add_argument("--json", action="store_true", dest="as_json")


def _register_lifecycle_subcommands(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    p_return = sub.add_parser("return", help="显式退回上游并精准局部失效")
    p_return.add_argument("--to", required=True)
    p_return.add_argument("--scope", nargs="*", default=["ALL"])
    p_return.add_argument("--reason", required=True)
    p_return.add_argument("--dry-run", action="store_true")
    p_return.add_argument("--json", action="store_true", dest="as_json")

    p_abort = sub.add_parser("abort", help="整轮作废预检与逐文件安全还原")
    p_abort.add_argument("--dry-run", action="store_true")
    p_abort.add_argument("--confirm", action="store_true")
    p_abort.add_argument("--exclude", action="append", default=[])
    p_abort.add_argument("--json", action="store_true", dest="as_json")

    p_close = sub.add_parser("close-manual", help="写码后经用户原话授权提前收工")
    p_close.add_argument("--reason", required=True)
    p_close.add_argument("--code-design-note", default="")
    p_close.add_argument("--confirm", action="store_true")
    p_close.add_argument("--json", action="store_true", dest="as_json")


def _register_maintain_and_hook(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_maint = sub.add_parser("maintain", help="体检、安装、升级、迁文档、修锚点、设测试入口与卸载")
    p_maint.add_argument(
        "action",
        choices=[
            "doctor",
            "install",
            "update",
            "migrate-spec",
            "uninstall",
            "repair-links",
            "set-test-entry",
        ],
    )
    p_maint.add_argument("--check", action="store_true")
    p_maint.add_argument("--dry-run", action="store_true")
    p_maint.add_argument("--apply", action="store_true")
    p_maint.add_argument("--apply-hash", default="")
    p_maint.add_argument("--apply-mcp", action="store_true")
    p_maint.add_argument("--global", action="store_true", dest="global_scope")
    p_maint.add_argument("--confirm", action="store_true")
    p_maint.add_argument("--host", action="append", default=[])
    p_maint.add_argument("--platform", default="")
    p_maint.add_argument("--json", action="store_true", dest="as_json")

    p_hook = sub.add_parser("_hook", help="编辑器原生 PreToolUse / Stop 物理墙回调")
    p_hook.add_argument("event", choices=["pre-tool", "stop"])
    p_hook.add_argument("--host", default="antigravity")
    p_hook.add_argument("--path", default="")
    p_hook.add_argument("--continuation-active", action="store_true")


def dispatch_command(args: argparse.Namespace) -> tuple[int, str]:
    """Dispatch parsed CLI arguments and return `(exit_code, formatted_stdout)`."""
    root = Path(str(args.project_root)).resolve()
    cmd = str(args.command)
    if cmd == "_hook":
        return _run_hook(root, args)
    if cmd == "maintain":
        return _run_maintain(root, args)
    if cmd in {"status", "route", "start", "next", "confirm"}:
        payload = _run_core_command(root, cmd, args)
    else:
        payload = _run_lifecycle_command(root, cmd, args)
    return 0, _emit(payload, bool(getattr(args, "as_json", False)), cmd)


def _run_core_command(root: Path, cmd: str, args: argparse.Namespace) -> dict[str, object]:
    os_rt = LocalOsRuntime()
    vcs = InPlaceBaselineVcs()
    proc = SubprocessRunner()
    if cmd == "status":
        return inspect_status(root).to_dict()
    if cmd == "route":
        return _handle_route_cmd(root, args)
    if cmd == "start":
        state = start_run(
            root,
            StrategyId(str(args.intent)),
            vcs,
            confirm_clean=bool(args.confirm_clean),
            keep_spec=bool(args.keep_spec),
            bug_ids=tuple(str(b) for b in cast(list[object], args.bug_id)),
            goal=str(args.goal),
        )
        return {
            "run_id": state.run_id,
            "strategy": state.strategy.value,
            "next_cli": "workflow next --json",
        }
    if cmd == "next":
        return _handle_next_cmd(root, args, vcs, proc, os_rt)
    slices = tuple(str(x) for x in cast(list[object], args.slice_file))
    state, msg = confirm_gate(
        root,
        GateId(str(args.gate)),
        vcs,
        os_rt,
        note=str(args.note),
        slice_files=slices,
        enforce_verified=True,
    )
    return {
        "run_id": state.run_id,
        "current_node": state.current_node,
        "status": state.status.value,
        "message": msg,
        "next_cli": "" if state.status.value == "done" else "workflow next --json",
    }


def _handle_route_cmd(root: Path, args: argparse.Namespace) -> dict[str, object]:
    if str(args.strategy):
        opts = RouteOptions(
            confirm_clean=bool(args.confirm_clean),
            keep_spec=bool(args.keep_spec),
            touches_code_or_rules=bool(args.touches_code_or_rules),
            needs_product_rule_change=bool(args.needs_product_rule_change),
            bug_descriptions=tuple(str(b) for b in cast(list[object], args.bug)),
            manual_reason=str(args.reason),
        )
        return route_confirmed_strategy(StrategyId(str(args.strategy)), root, opts)
    return route_utterance(str(args.utterance), root)


def _handle_next_cmd(
    root: Path,
    args: argparse.Namespace,
    vcs: InPlaceBaselineVcs,
    proc: SubprocessRunner,
    os_rt: LocalOsRuntime,
) -> dict[str, object]:
    if str(args.approve_action):
        updated = approve_irreversible_action(root, str(args.approve_action))
        return {"run_id": updated.run_id, "approved_actions": list(updated.approved_actions)}
    if str(args.escalate_dev):
        closed, info = escalate_light_task_to_dev(
            root, str(args.escalate_dev), StrategyId(str(args.recommend_strategy))
        )
        return {"run_id": closed.run_id, "status": closed.status.value, **info}
    if bool(args.record_failure):
        aborted = record_light_task_failure(
            root,
            tuple(str(x) for x in cast(list[object], args.completed)),
            tuple(str(x) for x in cast(list[object], args.pending)),
            tuple(str(x) for x in cast(list[object], args.failed)),
        )
        return {"run_id": aborted.run_id, "status": aborted.status.value}
    if str(args.spike_id):
        return dispatch_spike_task(
            root, str(args.spike_id), str(args.spike_question), vcs
        ).to_dict()
    if str(args.rerun_spike):
        argv = _extract_remainder_argv(args)
        return rerun_historical_spike(
            root, str(args.rerun_spike), argv, proc, confirm=bool(args.confirm)
        )
    rec = (str(args.ac), str(args.result), str(args.note)) if bool(args.record_accept) else None
    return advance_next(
        root, vcs, proc, os_rt=os_rt, resume=bool(args.resume), record_accept=rec
    ).to_dict()


def _run_lifecycle_command(root: Path, cmd: str, args: argparse.Namespace) -> dict[str, object]:
    if cmd == "return":
        scope = tuple(str(s) for s in cast(list[object], args.scope))
        if bool(args.dry_run):
            return preview_return(root, str(args.to), scope, str(args.reason)).to_dict()
        state, preview = apply_return(root, str(args.to), scope, str(args.reason))
        return {
            "run_id": state.run_id,
            "current_node": state.current_node,
            "preview": preview.to_dict(),
        }
    if cmd == "abort":
        excluded = tuple(str(x) for x in cast(list[object], args.exclude))
        if bool(args.confirm) and not bool(args.dry_run):
            aborted = apply_abort(root, exclude_user_paths=excluded)
            return {"run_id": aborted.run_id, "status": aborted.status.value}
        return preview_abort(root, exclude_user_paths=excluded).to_dict()
    closed = close_manual(root, str(args.reason), code_design_note=str(args.code_design_note))
    return {
        "run_id": closed.run_id,
        "status": closed.status.value,
        "skipped_stages": list(closed.skipped_stages),
    }


def _run_maintain(root: Path, args: argparse.Namespace) -> tuple[int, str]:
    action = str(args.action)
    hosts = tuple(str(h) for h in cast(list[object], args.host)) or None
    payload = _dispatch_maintain_action(root, action, hosts, args)
    return 0, _emit(payload, bool(getattr(args, "as_json", False)), f"maintain {action}")


def _dispatch_maintain_action(
    root: Path,
    action: str,
    hosts: tuple[str, ...] | None,
    args: argparse.Namespace,
) -> dict[str, object]:
    os_rt = LocalOsRuntime()
    if action == "doctor":
        return run_environment_doctor(root, os_rt, hosts)
    if action == "install":
        apply_mcp = bool(args.apply_mcp)
        plan = plan_install(root, os_rt, host_ids=hosts, apply_mcp_patches=apply_mcp)
        if bool(args.confirm):
            return {
                "installed": True,
                "self_check": apply_install(root, plan, apply_mcp_patches=apply_mcp).to_dict(),
            }
        return plan.to_dict()
    if action == "update":
        if bool(args.check) or not bool(args.confirm):
            return check_upgrade(root).to_dict()
        return apply_upgrade(root, os_rt, host_ids=hosts).to_dict()
    if action == "migrate-spec":
        return (apply_migrate_spec(root) if bool(args.apply) else plan_migrate_spec(root)).to_dict()
    if action == "repair-links":
        h = str(args.apply_hash)
        return apply_spec_anchor_repairs(root, h) if h else plan_spec_anchor_repairs(root)
    if action == "set-test-entry":
        return configure_test_entry(root, os_rt, str(args.platform), _extract_remainder_argv(args))
    return dispatch_uninstall_action(
        root, os_rt, global_scope=bool(args.global_scope), confirmed=bool(args.confirm)
    )


def _extract_remainder_argv(args: argparse.Namespace) -> tuple[str, ...]:
    tokens = [str(x) for x in cast(list[object], getattr(args, "command_argv", []))]
    if tokens and tokens[0] == "--":
        tokens = tokens[1:]
    return tuple(tokens)


def _run_hook(root: Path, args: argparse.Namespace) -> tuple[int, str]:
    host = str(args.host)
    if str(args.event) == "pre-tool":
        decision = handle_pre_tool_hook(root, host, str(args.path))
    else:
        decision = handle_stop_hook(root, host, continuation_active=bool(args.continuation_active))
    return decision.exit_code, decision.stdout_json


def _emit(payload: dict[str, object], as_json: bool, title: str) -> str:
    if as_json:
        return format_json_response(payload)
    return format_plain_payload(title, payload)


def parse_cli_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments while cleanly preserving any `-- <command_argv>` tail."""
    raw = list(sys.argv[1:] if argv is None else argv)
    if "--" in raw:
        idx = raw.index("--")
        left, tail = raw[:idx], raw[idx + 1 :]
    else:
        left, tail = raw, []
    args = build_parser().parse_args(left)
    args.command_argv = tail
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """CLI main entry point returning deterministic exit codes."""
    args = parse_cli_args(argv)
    try:
        code, output = dispatch_command(args)
    except WorkflowError as exc:
        err_payload = {"error": exc.code, "message": exc.message, "hint": exc.hint}
        print(format_json_response(err_payload), file=sys.stderr)
        return 1
    print(output)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
