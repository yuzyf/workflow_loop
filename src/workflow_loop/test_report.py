"""Minimal pytest plugin hook recording exact pytest nodeid into JUnit XML properties."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

PYTEST_NODEID_PROPERTY = "workflow_loop_nodeid"


class _PytestItemLike(Protocol):
    nodeid: str
    user_properties: list[tuple[str, object]]


def pytest_collection_modifyitems(items: Sequence[_PytestItemLike]) -> None:
    """Attach each collected item's exact nodeid to JUnit XML user_properties."""
    for item in items:
        filtered = [
            (name, value) for name, value in item.user_properties if name != PYTEST_NODEID_PROPERTY
        ]
        filtered.append((PYTEST_NODEID_PROPERTY, item.nodeid))
        item.user_properties = filtered
