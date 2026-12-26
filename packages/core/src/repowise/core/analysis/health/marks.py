"""How a finding a person marked counts in the health score.

The one place for the rule, so a full index and an update cannot disagree:
a false positive does not count, and every other finding the last analysis of
its file detected does, ``acknowledged`` and ``resolved`` ones included (a full
index opens a resolved finding again when it is still there).
"""

from __future__ import annotations

from typing import Any

from .rows import detail_map, field

NOT_DETECTED_KEY = "not_detected"
"""Detail key on a marked row whose finding the last analysis of its file did not
report. The row waits for the finding to return and carries nothing meanwhile."""


def is_detected(row: Any) -> bool:
    """Whether the code still holds the stored finding *row*. An open row always is
    one, since the writers delete it otherwise."""
    if (field(row, "status", None) or "open") == "open":
        return True
    return bool(field(row, "public_id", None)) and not detail_map(row).get(NOT_DETECTED_KEY)


def is_false_positive(row: Any) -> bool:
    """Whether a person marked *row* as not a real finding, so that no score counts it."""
    return field(row, "status", None) == "false_positive"


def counts_in_score(row: Any) -> bool:
    """Whether the stored score of its file counts *row*."""
    return is_detected(row) and not is_false_positive(row)
