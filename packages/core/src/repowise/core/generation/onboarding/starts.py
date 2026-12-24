"""What starts this code: a run's entry points as How It Works lists them, by kind."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any

from repowise.core.code_origin import UNMAINTAINED_ORIGINS
from repowise.core.entries.model import (
    API,
    FUNCTION,
    KIND_LABELS,
    KINDS,
    PROGRAM,
    ROUTE,
    Entry,
    EntryList,
)

from ..flow_titles import in_markdown
from .slots import _FOOTER

if TYPE_CHECKING:
    from ..flow_pages import FlowPlan

STARTS_HEADING = "What starts this code"
#: Page metadata: the groups the page shows, for a run that cannot list the entries.
STARTS_KEY = "starts"
# A kind with more entries than this is told by its areas.
_LISTED = 10
_AREAS = 8


@dataclass(frozen=True)
class Start:
    """One entry, on its own or speaking for the *size* entries of its area."""

    name: str
    file: str
    node: str
    program: str | None
    area: str = ""
    size: int = 1
    #: The walkthrough that follows it, "" when none does.
    title: str = ""


@dataclass(frozen=True)
class StartGroup:
    """The entries of one kind: how many there are, and what the page shows of them."""

    kind: str
    count: int
    starts: tuple[Start, ...]


def run_starts(
    graph_builder: Any, parsed_files: Sequence[Any], page_metadata: Mapping[str, Any]
) -> list[StartGroup]:
    """What starts the code in this run, else what the stored page shows (*page_metadata*).

    A run that holds no routes cannot say what starts the code, and a list
    without them would read as if the routes were gone. When an entry of the
    stored list has left the index, the page's numbers are wrong too, also for
    one it does not name: then the stored list speaks, without what is gone.
    """
    from repowise.core.entries.collect import entries_of_run

    listed = entries_of_run(graph_builder, parsed_files)
    if listed is not None:
        return start_groups(listed)
    groups = [
        StartGroup(g["kind"], g["count"], tuple(Start(**s) for s in g["starts"]))
        for g in page_metadata.get(STARTS_KEY) or ()
    ]
    graph = graph_builder.graph() if groups else {}
    # Asked too when there is a stored list: it may be cut before a file the page names.
    named = all(s.file in graph for g in groups for s in g.starts)
    stored = getattr(graph_builder, "stored_entries", None)
    if stored is None:
        return groups if named else []
    left = _still_there(stored, graph_builder, parsed_files)
    if groups and named and len(left.entries) == len(stored.entries):
        return groups
    return start_groups(left)


def _still_there(listed: EntryList, graph_builder: Any, parsed_files: Sequence[Any]) -> EntryList:
    """*listed* without the entries of files that are gone or no longer ours, nor their numbers.

    Entries cut from a stored list (over 5,000) still count: their files are not known.
    """
    from repowise.core.run_origins import origins_of_build

    graph = graph_builder.graph()
    origins = origins_of_build(graph_builder, parsed_files)

    def there(entry: Entry) -> bool:
        # A route is where the server registers it, wherever its function is.
        declared = entry.source.rpartition(":")[0] if entry.kind == ROUTE else ""
        path = declared or entry.file
        return (
            path in graph and entry.file in graph and origins.get(path) not in UNMAINTAINED_ORIGINS
        )

    kept = tuple(e for e in listed.entries if there(e))
    gone = Counter(e.kind for e in listed.entries)
    gone.subtract(e.kind for e in kept)
    return EntryList(kept, {kind: n - gone[kind] for kind, n in listed.counts.items()})


def start_groups(listed: EntryList) -> list[StartGroup]:
    """Each kind found, in the kinds' order. No links yet (:func:`linked`)."""
    by_kind: dict[str, list[Entry]] = {}
    for entry in listed.entries:
        by_kind.setdefault(entry.kind, []).append(entry)
    return [
        StartGroup(kind, listed.counts[kind], tuple(_shown(by_kind[kind], listed.counts[kind])))
        for kind in KINDS
        if kind in by_kind
    ]


def linked(groups: Iterable[StartGroup], plans: Sequence[FlowPlan]) -> list[StartGroup]:
    """*groups* with the walkthrough of each entry: the one told by its name.

    A run without routes tells a route's walkthrough by its function alone:
    the first entry of that function gets the link.
    """
    by_name = {(p.kind, p.public, p.steps[0].path): p.title for p in reversed(plans)}
    by_node = {p.entry_id: p.title for p in plans if p.kind == FUNCTION}
    return [
        replace(
            group,
            starts=tuple(
                replace(
                    s, title=by_name.get((group.kind, s.name, s.file)) or by_node.pop(s.node, "")
                )
                for s in group.starts
            ),
        )
        for group in groups
    ]


def stored_starts(groups: Iterable[StartGroup]) -> list[dict[str, Any]]:
    """*groups* as page metadata, which :func:`run_starts` reads back."""
    return [asdict(group) for group in groups]


def _start(entry: Entry, area: str = "", size: int = 1) -> Start:
    # A program is not inside another one.
    program = None if entry.kind == PROGRAM else entry.program
    return Start(entry.name, entry.file, entry.node, program, area, size)


def _shown(entries: list[Entry], count: int) -> list[Start]:
    """All of a short list, else its largest areas, at least one of each program while there is room."""
    if count <= _LISTED:
        # Two that read the same are one row: a file can register a route twice.
        alike = Counter((e.program, e.name, e.file) for e in entries)
        first = {(e.program, e.name, e.file): e for e in reversed(entries)}
        return [_start(first[key], size=n) for key, n in alike.items()]
    areas: dict[tuple[str | None, str], list[Entry]] = {}
    for entry in entries:
        areas.setdefault((entry.program, _area(entry.name)), []).append(entry)
    starts = [
        _start(min(members, key=_spokesman), area, len(members))
        for (_, area), members in areas.items()
    ]
    starts.sort(key=lambda s: -s.size)
    first = {s.program: s for s in reversed(starts)}
    starts.sort(key=lambda s: first[s.program] is not s)
    return sorted(starts[:_AREAS], key=lambda s: -s.size)


def _spokesman(entry: Entry) -> tuple[int, bool]:
    """The shortest path speaks for its area, and reading it before changing it."""
    return entry.name.count("/"), not entry.name.startswith("GET ")


# Segments that say nothing of what a route is for.
_COMMON_SEGMENT = re.compile(r"\{.*|api|v\d+|")


def _area(name: str) -> str:
    """What *name* belongs to: a route's first segment, a command's group or verb, a class."""
    words = name.split()
    if "/" in words[-1]:
        parts = words[-1].split("/")
        named = next((i for i, s in enumerate(parts) if not _COMMON_SEGMENT.fullmatch(s)), 0)
        return "/".join(parts[: named + 1]) or "/"
    # The first word of a command is the program.
    return words[1].partition("-")[0] if len(words) > 1 else words[0].partition(".")[0]


def starts_section(groups: Sequence[StartGroup], repo_name: str) -> str:
    """The section's Markdown, "" when nothing was found."""
    if not groups:
        return ""
    lines = [f"## {STARTS_HEADING}"]
    for group in groups:
        label = KIND_LABELS[group.kind] + ("" if group.kind == API else "s")
        noun = "names" if group.kind == API else label.split()[-1].lower()
        lines += ["", f"### {label} ({group.count:,})", ""]
        programs = sorted({s.program for s in group.starts}, key=lambda p: p or "")
        for program in programs:
            indent = ""
            if len(programs) > 1:
                lines.append(f"- {_code(program or repo_name)}")
                indent = "  "
            lines += [f"{indent}- {_row(s, noun)}" for s in group.starts if s.program == program]
        if (more := group.count - sum(s.size for s in group.starts)) > 0:
            lines.append(f"- and {more:,} more")
    return "\n".join(lines) + "\n"


def _row(start: Start, noun: str) -> str:
    if start.title:
        link = f"**{in_markdown(start.title)}**"
        text = link if start.name in start.title else f"{_code(start.name)}: {link}"
    elif start.name == start.file:
        text = _code(start.file)
    else:
        text = f"{_code(start.name)} in {_code(start.file)}"
    if start.size == 1:
        return text
    if not start.area:
        return f"{text} ({start.size} times)"
    return f"{_code(start.area)} ({start.size:,} {noun}), such as {text}"


def _code(text: str) -> str:
    return f"`{' '.join(text.replace('`', '').split())}`"


# The section ends at the next one, the Next line, the footer or the page's end.
_SECTION = re.compile(
    rf"\n*^## {STARTS_HEADING}$.*?(?=\n## |\nNext: \*\*|\n---\n|\Z)", re.MULTILINE | re.DOTALL
)


def with_starts(content: str, section: str) -> str:
    """*content* with *section* as its last one, in place of an earlier run's."""
    body = _SECTION.sub("\n", content)
    if not section:
        return body
    cut = body.rfind(_FOOTER)
    head, tail = (body, "") if cut == -1 else (body[:cut], body[cut:])
    return f"{head.rstrip()}\n\n{section}{tail}"
