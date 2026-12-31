"""Which fields of a ``git_metadata`` row a pass measured.

Some fields come from a repository-wide read that not every pass makes. Their empty value
then means "not read", and the store keeps what it has. A row lists the fields that were
read, so that a measured zero replaces an older value.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["MEASURED_KEY", "add_measured"]

MEASURED_KEY = "measured_fields"


def add_measured(row: dict[str, Any], fields: Mapping[str, Any]) -> None:
    """Put *fields* in *row* as values that were read, empty ones included."""
    if not fields:
        return
    row.update(fields)
    row[MEASURED_KEY] = sorted({*row.get(MEASURED_KEY, ()), *fields})
