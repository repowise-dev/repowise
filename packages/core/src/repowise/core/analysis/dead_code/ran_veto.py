"""A finding whose code stored runtime evidence saw run is not safe to delete.

The dead-code passes read the graph; a profile or an error stack reads what
ran. When stored evidence from a run that executes the product as it ships
(``evidence.hotness.LEAD_CLASSES``: production, entry point, load test) saw a
function run, the finding on it is contradicted: its confidence is scaled by
:data:`RAN_FACTOR`, ``safe_to_delete`` goes off and one evidence line names
what saw it. Unit-test and benchmark runs never count, since tests run dead
code too.

The join is by symbol id only. A finding is matched through the graph node it
was raised on (file, name and start line, as the node stores them): the node
whose id evidence named, or a node enclosing it (a class whose method ran).
An unreachable file is matched when a node of it ran, a zombie package when a
node under its folder did. An id the graph no longer holds (the function was
renamed or deleted since) matches nothing, not even its enclosing class.

Like the deletion gate (:mod:`.deletion_gate`), this only withholds: it never
raises a confidence and never turns ``safe_to_delete`` on.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass

from repowise.core.ingestion.symbol_identity import SYMBOL_SEP

#: What a sighting multiplies confidence by. Every finding then lands at 0.3 or
#: below: under ``RISK_CAP_CONFIDENCE`` (0.4), the floor of what an analysis
#: stores and of what is less certain, so no list shows it unless a caller asks for
#: less. The same factor the cross-repo cut applies when another
#: repo's contract link names the file (``serving._CONTRACT_FACTOR``), the
#: other observed use.
RAN_FACTOR = 0.3

#: Every line this module writes starts with it; a row carrying one is not cut twice.
RAN_LINE_PREFIX = "Runtime evidence saw this code run "

#: A finding's node: ``(file_path, symbol name, start line)``.
NodeKey = tuple[str, str, int]


def ran_line(where: str, what: str) -> str:
    """``Runtime evidence saw this code run <where> (<what>): not safe to delete``."""
    return f"{RAN_LINE_PREFIX}{where} ({what}): not safe to delete"


def enclosing_ids(symbol_id: str) -> list[str]:
    """*symbol_id* and the ids enclosing it: ``a.py::C::m`` -> ``[a.py::C::m, a.py::C]``."""
    path, sep, local = symbol_id.partition(SYMBOL_SEP)
    if not sep:
        return []
    parts = local.split(SYMBOL_SEP)
    return [SYMBOL_SEP.join((path, *parts[:n])) for n in range(len(parts), 0, -1)]


@dataclass(frozen=True)
class RanIndex:
    """The evidence line for each node and file stored evidence saw run."""

    by_node: Mapping[NodeKey, str]
    by_file: Mapping[str, str]

    @classmethod
    def build(
        cls,
        sightings: Mapping[str, str],
        nodes: Mapping[str, tuple[str, str | None, int | None]],
        shared: AbstractSet[NodeKey] = frozenset(),
    ) -> RanIndex:
        """*sightings*: ``{symbol id: line}``, best first. *nodes*: the stored
        graph node of each id that still exists, ``{id: (file, name, start)}``.
        *shared*: keys two nodes share (overloads declared on one line); a
        finding there cannot tell which one ran, so it is never matched."""
        by_node: dict[NodeKey, str] = {}
        by_file: dict[str, str] = {}
        for symbol_id, line in sightings.items():
            if symbol_id not in nodes:
                continue
            by_file.setdefault(nodes[symbol_id][0], line)
            for node_id in enclosing_ids(symbol_id):
                node = nodes.get(node_id)
                if node is None:
                    continue
                path, name, start = node
                if name and start is not None and (path, name, start) not in shared:
                    by_node.setdefault((path, name, start), line)
        return cls(by_node, by_file)

    def line_for(
        self, kind: str, file_path: str, symbol_name: str | None, start_line: int | None
    ) -> str | None:
        """The line that withholds this finding, or None."""
        if kind == "unreachable_file":
            return self.by_file.get(file_path)
        if kind == "zombie_package":
            folder = file_path.rstrip("/") + "/"
            return next(
                (self.by_file[p] for p in sorted(self.by_file) if p.startswith(folder)), None
            )
        if not symbol_name or start_line is None:
            return None
        return self.by_node.get((file_path, symbol_name, start_line))


def current_words(line: str) -> str:
    """A stored evidence line in today's words: an older index holds the earlier ones."""
    return line.replace("not deletion-ready", "not safe to delete")


def stored_ran_line(evidence_json: str | None) -> str | None:
    """The line a stored row's ``evidence_json`` carries from this rule, or None."""
    if not evidence_json or RAN_LINE_PREFIX not in evidence_json:
        return None
    try:
        lines = json.loads(evidence_json)
    except (TypeError, ValueError):
        return None
    return next(
        (current_words(x) for x in lines if isinstance(x, str) and x.startswith(RAN_LINE_PREFIX)),
        None,
    )


def withheld(
    confidence: float, evidence: Iterable[str], line: str
) -> tuple[float, list[str]] | None:
    """``(confidence, evidence)`` after the cut, or None when *evidence* already carries one."""
    lines = list(evidence)
    if any(existing.startswith(RAN_LINE_PREFIX) for existing in lines):
        return None
    return round(float(confidence or 0.0) * RAN_FACTOR, 2), [*lines, line]


__all__ = [
    "RAN_FACTOR",
    "RAN_LINE_PREFIX",
    "RanIndex",
    "enclosing_ids",
    "ran_line",
    "stored_ran_line",
    "withheld",
]
