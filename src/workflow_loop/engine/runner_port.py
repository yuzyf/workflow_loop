"""Minimal protocol reserved for future offline CI/CD execution engines."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from workflow_loop.core.models import DispatchTicket


class OfflineRunnerPort(Protocol):
    """Reserved extension point (<=30 lines) for non-interactive CI runners."""

    def execute_ticket(self, project_root: Path, ticket: DispatchTicket) -> tuple[bool, str]:
        """Run a single dispatched work order outside an interactive chat window."""
        ...
