"""One place a person, another program or a schedule starts the code, and the kinds it comes in."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

PROGRAM = "program"
ROUTE = "route"
CLI = "command"
TOOL = "tool"
JOB = "job"
CONSUMER = "consumer"
UI_PAGE = "ui_page"
ENGINE_CALLBACK = "engine_callback"
API = "public_api"

#: Every kind, in the order a list shows them.
KINDS = (PROGRAM, ROUTE, CLI, TOOL, JOB, CONSUMER, UI_PAGE, ENGINE_CALLBACK, API)

#: Not an entry: a function the call graph suggests, on a repository whose entries are unknown.
FUNCTION = "function"

KIND_LABELS = {
    PROGRAM: "Program",
    ROUTE: "HTTP route",
    CLI: "CLI command",
    TOOL: "Agent tool",
    JOB: "Background job",
    CONSUMER: "Message consumer",
    UI_PAGE: "UI page",
    ENGINE_CALLBACK: "Engine callback",
    API: "Public API",
    FUNCTION: "Function",
}


@dataclass(frozen=True)
class Entry:
    """Where the code is started from outside, and the function that runs."""

    #: Symbol id, or the file's path when no function is known.
    node: str
    kind: str
    #: What a person types or calls: ``GET /orders``, ``app sync``.
    name: str
    #: Where it was read: ``path:line``, or a path.
    source: str = ""
    #: The service it belongs to (``RepoServices.service_of``); None is the repository itself.
    program: str | None = None
    #: The function's file and first line, else the declaration's (:mod:`.collect` fills them).
    file: str = ""
    line: int | None = None


@dataclass(frozen=True)
class EntryList:
    """A repository's entries, in :data:`KINDS` order. Empty means none were found."""

    entries: tuple[Entry, ...] = ()
    #: How many of each kind there are, also when a stored list was cut. A kind
    #: missing here was not found, which is no proof that the repository has none.
    counts: Mapping[str, int] = field(default_factory=dict)
