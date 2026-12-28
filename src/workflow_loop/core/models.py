"""Single-source-of-truth enums and immutable domain models for Workflow Loop v2.0."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class StrategyId(StrEnum):
    """Ten mutually exclusive workflow routing strategies."""

    STATUS_QUERY = "status_query"
    RETURN_UPSTREAM = "return_upstream"
    ABORT_RUN = "abort_run"
    MAINTAIN_TOOL = "maintain_tool"
    FROM_SCRATCH = "from_scratch"
    PRODUCT_CHANGE = "product_change"
    BUGFIX = "bugfix"
    CLOSE_MANUAL = "close_manual"
    LIGHT_TASK = "light_task"
    INIT_DESIGN_ONLY = "init_design_only"


class RunStatus(StrEnum):
    """Lifecycle status of a workflow run."""

    ACTIVE = "active"
    WAITING_ENV = "waiting_env"
    HANDOVER = "handover"
    DONE = "done"
    ABORTED = "aborted"
    CLOSED_MANUALLY = "closed_manually"


class GateId(StrEnum):
    """Explicit confirmation stop gates preventing accidental double-advance."""

    DESIGN = "design"
    AC = "ac"
    TEST_PLAN = "test_plan"
    FINAL = "final"
    LIGHT_DISCUSS = "light_discuss"
    LIGHT_DONE = "light_done"
    INIT_ENTRIES = "init_entries"
    INIT_BASELINE = "init_baseline"


class FailureClass(StrEnum):
    """Three-way classification for verification and test failures."""

    ENV_A = "A"
    CODE_B = "B"
    RULE_C = "C"


class PermissionTier(StrEnum):
    """Execution boundary tier assigned to each subagent role."""

    READONLY = "readonly"
    WRITE_SPIKE_ONLY = "write_spike_only"
    WRITE_IMPL = "write_impl"
    WRITE_TESTS_ONLY = "write_tests_only"
    WRITE_SPEC_ONLY = "write_spec_only"


class RoleId(StrEnum):
    """Six single-responsibility subagent roles."""

    EXPLORER = "explorer"
    SPIKER = "spiker"
    DESIGN_CRITIC = "design_critic"
    IMPLEMENTER = "implementer"
    QA = "qa"
    REVIEWER = "reviewer"
    DOC_SYNC = "doc_sync"


class AcceptanceMode(StrEnum):
    """Verification mode for an acceptance criterion."""

    AUTO = "auto"
    MANUAL = "manual"
    MIXED = "mixed"


@dataclass(frozen=True, slots=True)
class QualityGateSpec:
    """Single project-configured mechanical quality gate command."""

    name: str
    argv: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Serialize quality gate entry to JSON-ready mapping."""
        return {"name": self.name, "argv": list(self.argv)}


@dataclass(frozen=True, slots=True)
class ProjectConfig:
    """Parsed `.workflow_loop/project.json` configuration."""

    schema_version: int
    installed_version: str
    design_initialized: bool
    enabled_hosts: tuple[str, ...]
    drawio_mcp_mode: str
    test_entry: dict[str, tuple[str, ...]]
    extra_code_extensions: tuple[str, ...] = ()
    quality_gates: tuple[QualityGateSpec, ...] = ()
    test_paths: tuple[str, ...] = ()
    test_globs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize project configuration to JSON-ready mapping."""
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "installed_version": self.installed_version,
            "design_initialized": self.design_initialized,
            "enabled_hosts": list(self.enabled_hosts),
            "drawio_mcp_mode": self.drawio_mcp_mode,
            "test_entry": {k: list(v) for k, v in self.test_entry.items()},
            "extra_code_extensions": list(self.extra_code_extensions),
        }
        if self.quality_gates:
            payload["quality_gates"] = [gate.to_dict() for gate in self.quality_gates]
        if self.test_paths:
            payload["test_paths"] = list(self.test_paths)
        if self.test_globs:
            payload["test_globs"] = list(self.test_globs)
        return payload


@dataclass(frozen=True, slots=True)
class ActiveTicket:
    """Single-use ticket issued to a subagent with pre-dispatch tree digest."""

    ticket_id: str
    prompt_id: str
    role: RoleId
    permission: PermissionTier
    work_order_path: str
    prompt_sha256: str
    before_tree_digest: str
    expected_output_path: str

    def to_dict(self) -> dict[str, object]:
        """Serialize active ticket to JSON-ready mapping."""
        return {
            "ticket_id": self.ticket_id,
            "prompt_id": self.prompt_id,
            "role": self.role.value,
            "permission": self.permission.value,
            "work_order_path": self.work_order_path,
            "prompt_sha256": self.prompt_sha256,
            "before_tree_digest": self.before_tree_digest,
            "expected_output_path": self.expected_output_path,
        }


@dataclass(frozen=True, slots=True)
class RepairTracker:
    """Bounded auto-repair counters preventing infinite retry loops."""

    error_signature: str = ""
    same_error_count: int = 0
    no_progress_rounds: int = 0
    last_code_digest: str = ""
    history: tuple[dict[str, str], ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize repair counters to JSON-ready mapping."""
        return {
            "error_signature": self.error_signature,
            "same_error_count": self.same_error_count,
            "no_progress_rounds": self.no_progress_rounds,
            "last_code_digest": self.last_code_digest,
            "history": list(self.history),
        }


@dataclass(frozen=True, slots=True)
class SessionState:
    """Immutable snapshot of `.workflow_loop/runs/<run_id>/session.json`."""

    run_id: str
    strategy: StrategyId
    status: RunStatus
    current_node: str
    sub_phase: str
    progress_seq: int = 0
    confirmed_gates: tuple[str, ...] = ()
    current_slice_id: str = ""
    code_digest: str = ""
    impl_entry_baseline_id: str = ""
    start_baseline_id: str = ""
    active_ticket: ActiveTicket | None = None
    repair: RepairTracker = RepairTracker()
    bug_ids: tuple[str, ...] = ()
    hard_locked_paths: tuple[str, ...] = ()
    approved_actions: tuple[str, ...] = ()
    closing_prepared: bool = False
    manual_close_reason: str = ""
    skipped_stages: tuple[str, ...] = ()
    stop_hook_reentry: int = 0

    def to_dict(self) -> dict[str, object]:
        """Serialize session state to JSON-ready mapping."""
        return {
            "run_id": self.run_id,
            "strategy": self.strategy.value,
            "status": self.status.value,
            "current_node": self.current_node,
            "sub_phase": self.sub_phase,
            "progress_seq": self.progress_seq,
            "confirmed_gates": list(self.confirmed_gates),
            "current_slice_id": self.current_slice_id,
            "code_digest": self.code_digest,
            "impl_entry_baseline_id": self.impl_entry_baseline_id,
            "start_baseline_id": self.start_baseline_id,
            "active_ticket": self.active_ticket.to_dict() if self.active_ticket else None,
            "repair": self.repair.to_dict(),
            "bug_ids": list(self.bug_ids),
            "hard_locked_paths": list(self.hard_locked_paths),
            "approved_actions": list(self.approved_actions),
            "closing_prepared": self.closing_prepared,
            "manual_close_reason": self.manual_close_reason,
            "skipped_stages": list(self.skipped_stages),
            "stop_hook_reentry": self.stop_hook_reentry,
        }


@dataclass(frozen=True, slots=True)
class DispatchTicket:
    """Compact JSON payload emitted by `workflow next` for main-agent handoff."""

    action: str
    run_id: str
    current_node: str
    sub_phase: str
    summary: str
    next_cli: str
    role: str = ""
    permissions: str = ""
    work_order_path: str = ""
    ticket_id: str = ""
    stop_id: str = ""
    handoff_path: str = ""
    error_log_path: str = ""

    def to_dict(self) -> dict[str, object]:
        """Serialize compact dispatch payload omitting empty optional fields."""
        payload: dict[str, object] = {
            "action": self.action,
            "run_id": self.run_id,
            "current_node": self.current_node,
            "sub_phase": self.sub_phase,
            "summary": self.summary,
            "next_cli": self.next_cli,
        }
        optional_fields = (
            ("role", self.role),
            ("permissions", self.permissions),
            ("work_order_path", self.work_order_path),
            ("ticket_id", self.ticket_id),
            ("stop_id", self.stop_id),
            ("handoff_path", self.handoff_path),
            ("error_log_path", self.error_log_path),
        )
        for key, value in optional_fields:
            if value:
                payload[key] = value
        return payload
