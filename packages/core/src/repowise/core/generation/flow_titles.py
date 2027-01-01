"""What a walkthrough is called: the thing a person types, or what the code says it does."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from repowise.core.entries.model import API, CLI, PROGRAM, ROUTE, TOOL, Entry

from .flow_entries import route_path
from .flow_trace import FlowStep

if TYPE_CHECKING:
    from .flow_pages import FlowPlan

# "CreateUser creates a user", as Go comments open. Not "IsOpen is false", whose
# verb needs its subject, nor "Send emails", where a one-word name is the verb.
_COMPOUND_NAME = re.compile(r"[a-z0-9][A-Z]|\w_\w")
_NAME_THEN_VERB = re.compile(r"(?!(?:is|was|has|does)\b)[a-z]+s\b")
# A word whose stars or outer underscores Markdown would read as emphasis.
_MARKUP_WORD = re.compile(r"[^\s()]*(?:\*|(?<!\w)_|_(?!\w))[^\s()]*")
# A longer sentence is a description, not a name to list and link by.
_TITLE_CHARS = 72
# Markup, a tag, a signature or a section label ("Args:", "Deprecated:"): text
# that does not say what the function does.
_NOT_PROSE = re.compile(r"[*\[\]<>{}|@=]|\b_\w+_\b|^\W|^\w+:")


def joined_route(names: Sequence[str]) -> str:
    """One name for a path under every method: ``GET or POST /orders``."""
    methods = [name.rpartition(" ")[0] for name in names]
    path = route_path(names[0])
    if not all(methods):  # a name without a method is the path under all of them
        return path
    return f"{' or '.join(filter(None, (', '.join(methods[:-1]), methods[-1])))} {path}"


_ROUTE_PREFIX = "How a request to "


def changed_route_pages(entries: Iterable[Entry], kept: Mapping[str, str]) -> set[str]:
    """A mount can move outside the walk, even costing a route its selected slot."""
    previous = {
        pid: title
        for pid, title in kept.items()
        if pid.startswith("flow_page:") and title.startswith(_ROUTE_PREFIX)
    }
    routes = _routes_by_page_and_path(entries, previous)
    for (pid, _), names in routes.items():
        current = f"{_ROUTE_PREFIX}{joined_route(tuple(dict.fromkeys(names)))} is handled"
        title = previous.get(pid, "")
        if title == current or title.startswith(current + " ("):
            del previous[pid]
    return set(previous)


def _routes_by_page_and_path(
    entries: Iterable[Entry], kept: Mapping[str, str]
) -> dict[tuple[str, str], list[str]]:
    routes: dict[tuple[str, str], list[str]] = {}
    for entry in entries:
        pid = f"flow_page:{entry.node}"
        if entry.kind == ROUTE and pid in kept:
            routes.setdefault((pid, route_path(entry.name)), []).append(entry.name)
    return routes


def public_title(entry: Entry) -> str | None:
    """The title a declared entry reads by: what the user types or calls."""
    if entry.kind == TOOL:
        return f"How the {entry.name} tool answers a call"
    if entry.kind == ROUTE:
        return f"{_ROUTE_PREFIX}{entry.name} is handled"
    if entry.kind in (PROGRAM, CLI, API):
        return f"How {entry.name} works"
    return None


def doc_line(attrs: Mapping[str, Any]) -> str:
    """The first sentence of a function's docstring as plain text, "" when it has none."""
    from .page_generator.file_facts import first_sentence

    text = first_sentence(attrs.get("docstring")).replace("`", "").rstrip(".")
    name = str(attrs.get("name") or "")
    head, _, rest = text.partition(" ")
    if name and head == name and _COMPOUND_NAME.search(name) and _NAME_THEN_VERB.match(rest):
        text = rest
    if _NOT_PROSE.search(text):
        return ""
    return text[:1].upper() + text[1:]


def _does(attrs: Mapping[str, Any]) -> str:
    """:func:`doc_line` when it can stand as a title."""
    line = doc_line(attrs)
    return line if len(line) <= _TITLE_CHARS and " " in line else ""


def _code_title(head: FlowStep, attrs: Mapping[str, Any], *, with_path: bool = False) -> str:
    """The title of an operation no framework declares: what it does, and where."""
    # A method is known by its class; a plain function by its file.
    where = f" in {head.path}" if with_path else ""
    if does := _does(attrs):
        return f"{does} ({head.name}{where})"
    if not where and "." not in head.name:
        where = f" in {PurePosixPath(head.path).name}"
    return f"How {head.name}{where} works"


def _with_place(public: str | None, head: FlowStep, attrs: Mapping[str, Any]) -> str:
    if public:
        return f"{public} ({head.name} in {head.path})"
    return _code_title(head, attrs, with_path=True)


def flow_titles(entries: Sequence[Entry], heads: Sequence[FlowStep], graph: Any) -> list[str]:
    """One title per flow, naming the full path wherever two would read the same."""
    rows = [
        (public_title(entry), head, graph.nodes.get(head.symbol_id) or {})
        for entry, head in zip(entries, heads, strict=True)
    ]
    plain = [public or _code_title(head, attrs) for public, head, attrs in rows]
    return [
        title if plain.count(title) == 1 else _with_place(public, head, attrs)
        for title, (public, head, attrs) in zip(plain, rows, strict=True)
    ]


def titled(plans: Iterable[FlowPlan], titles: Mapping[str, str]) -> list[FlowPlan]:
    """*plans* under the names their pages carry (*titles*, by page id).

    A page that is not written again keeps its title, and other pages link by it.
    """
    return [replace(plan, title=titles.get(plan.page_id) or plan.title) for plan in plans]


def in_markdown(title: str) -> str:
    """*title* for bold prose, which still reads, and links, as the title."""
    return _MARKUP_WORD.sub(lambda m: f"`{m[0]}`", title)
