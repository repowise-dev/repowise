"""How the graph's ``calls`` edges are graded against a compiler's answer key.

Every grading rule and the pass or fail rule live here. Nothing here builds a
graph or reads the disk, so a rule is tested on small literal inputs.

An edge is ``(caller file, caller line, callee file, callee line)``, both lines
being where the function is declared. The rules:

- Only edges between files the compiler analysed are graded.
- An edge the key has is *correct*; an edge of the key we lack is *missed*.
- Another edge of ours is *wrong* only if the compiler read its caller, else it
  is *not judged*, as is an edge the key itself could not decide.
- Lines that declare one callee are equal: a class and its constructor, and every
  line of an overload set. Callers get this only from a key that files a
  constructor's calls under its class.
- A key that lists the call sites it read grades only the edges drawn from them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

Edge = tuple[str, int, str, int]
Declaration = tuple[str, int]

#: A repository fails when it loses this many correct edges or gains this many
#: wrong ones, or when either is this share of its edges.
MAX_EDGES = 3
MAX_SHARE = 0.003


@dataclass(frozen=True, slots=True)
class CallEdge:
    """One ``calls`` edge of the graph under test."""

    caller: Declaration
    callee: Declaration
    callee_name: str
    call_lines: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Counts:
    """What the gate stores and compares for one repository."""

    correct: int
    wrong: int
    expected: int  # edges in the key

    @property
    def precision(self) -> float:
        return self.correct / max(1, self.correct + self.wrong)

    @property
    def recall(self) -> float:
        return self.correct / max(1, self.expected)


@dataclass(frozen=True, slots=True)
class Grade:
    correct: frozenset[Edge]
    wrong: frozenset[Edge]
    missed: frozenset[Edge]
    not_judged: frozenset[Edge]

    @property
    def counts(self) -> Counts:
        return Counts(len(self.correct), len(self.wrong), len(self.correct) + len(self.missed))


class AnswerKey:
    """One repository's answer key; ``README.md`` describes the stored form."""

    def __init__(self, stored: Mapping[str, Any]) -> None:
        self._files = frozenset(stored["analysed_files"])
        self._callee_lines = _aliases(stored["callee_aliases"])
        self._caller_lines = _aliases(stored["caller_aliases"])
        undecided = {self._edge((a, b), (c, d)) for a, b, c, d in stored["unjudged"]}
        edges = {self._edge((a, b), (c, d)) for a, b, c, d in stored["edges"]}
        self._undecided = undecided
        self._edges = {edge for edge in edges - undecided if self._analysed(edge)}
        judged = {(file, line) for file, line in stored["judged_callers"]}
        self._judged_callers = {self._caller_lines.get(caller, caller) for caller in judged}
        sites = stored["call_sites"]
        self._sites: dict[str, set[tuple[int, str]]] | None = (
            None
            if sites is None
            else {file: {(line, name) for line, name in rows} for file, rows in sites.items()}
        )

    def grade(self, edges: Iterable[CallEdge]) -> Grade:
        ours = {self._edge(e.caller, e.callee) for e in edges if self._read_its_site(e)}
        ours = {edge for edge in ours - self._undecided if self._analysed(edge)}
        extra = ours - self._edges
        wrong = {edge for edge in extra if edge[:2] in self._judged_callers}
        return Grade(
            correct=frozenset(ours & self._edges),
            wrong=frozenset(wrong),
            missed=frozenset(self._edges - ours),
            not_judged=frozenset(extra - wrong),
        )

    def _edge(self, caller: Declaration, callee: Declaration) -> Edge:
        return (*self._caller_lines.get(caller, caller), *self._callee_lines.get(callee, callee))

    def _analysed(self, edge: Edge) -> bool:
        return edge[0] in self._files and edge[2] in self._files

    def _read_its_site(self, edge: CallEdge) -> bool:
        if self._sites is None or not edge.call_lines:
            return True
        read = self._sites.get(edge.caller[0], set())
        return any((line, edge.callee_name) in read for line in edge.call_lines)


def _aliases(stored: Mapping[str, Iterable[tuple[int, int]]]) -> dict[Declaration, Declaration]:
    return {
        (file, line): (file, read_as) for file, rows in stored.items() for line, read_as in rows
    }


def regressions(before: Counts, after: Counts) -> list[str]:
    """Why *after* fails against the stored *before*; empty when it passes."""
    found = []
    lost = before.correct - after.correct
    if _too_many(lost, before.expected):
        found.append(f"lost {lost} correct edges")
    gained = after.wrong - before.wrong
    if _too_many(gained, before.correct + before.wrong):
        found.append(f"gained {gained} wrong edges")
    return found


def _too_many(edges: int, of: int) -> bool:
    return edges > 0 and (edges >= MAX_EDGES or edges >= MAX_SHARE * of)
