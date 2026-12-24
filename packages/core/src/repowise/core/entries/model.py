"""One thing a user or another program calls, and the kinds it comes in."""

from __future__ import annotations

from dataclasses import dataclass

CLI = "CLI command"
TOOL = "Agent tool"
ROUTE = "HTTP route"
API = "Public API"
FUNCTION = "Function"


@dataclass(frozen=True)
class Entry:
    """Something a user or another program calls, and the function that runs it."""

    node: str
    kind: str
    public: str
