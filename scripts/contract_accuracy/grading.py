"""How extracted contracts are graded against the hand labels.

Nothing here extracts a contract or reads a repository, so a rule is tested on
small literal inputs. The rules:

- A label is *found* when a contract of its file, type and side names it. Its line
  may differ: a call through a wrapper is reported where the wrapper is called. An
  HTTP contract answers one label, the nearest; a topic or a table has one row a
  file, which answers every label of that name.
- It is *wrong* when nothing names it and an HTTP contract that answers no other
  label sits within ``NEAR_LINES`` of it: the call was read as another path.
- Otherwise it is *missed*.
- A label whose path cannot be read (``?``) is *refused* when no such contract is
  near it, and *guessed* when one is.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

FOUND, MISSED, WRONG = "found", "missed", "wrong"
REFUSED, GUESSED = "refused", "guessed"

#: Best first. A label fails the run when its verdict moves down its own list.
_NAMED_ORDER = (FOUND, MISSED, WRONG)
_UNNAMED_ORDER = (REFUSED, GUESSED)

#: How far a call's reported line may be from its label: a chained call spans lines.
NEAR_LINES = 4

_HOLE = re.compile(r"\{[^}]*\}")


@dataclass(frozen=True, slots=True)
class Label:
    """One call read by hand from the source of a pinned repository."""

    repo: str
    file: str
    line: int
    type: str
    expected: str
    why: str

    @property
    def key(self) -> str:
        return f"{self.repo} {self.file}:{self.line} {self.expected}"

    @property
    def unnamed(self) -> bool:
        return self.expected.endswith(" ?")


@dataclass(frozen=True, slots=True, order=True)
class Found:
    """What the grader reads of an extracted contract."""

    file: str
    line: int
    type: str
    role: str
    contract_id: str


def parse_labels(text: str) -> list[Label]:
    labels = []
    for row in text.splitlines():
        if row and not row.startswith("#"):
            repo, file, line, kind, expected, why = row.split(" | ")
            labels.append(Label(repo, file, int(line), kind, expected, why))
    return labels


def normal_path(path: str) -> str:
    """*path* without case, query, slashes at its ends, or the names of its holes."""
    return "/" + _HOLE.sub("{}", path.partition("?")[0].lower()).strip("/")


def names(label: Label, contract: Found) -> bool:
    """Whether *contract* is the call *label* describes, its line aside."""
    if label.unnamed or (label.file, label.type) != (contract.file, contract.type):
        return False
    name = contract.contract_id.partition("::")[2]
    if label.type == "http":
        method, _, path = name.partition("::")
        want_method, _, want_path = label.expected.partition(" ")
        return (
            contract.role == "consumer"
            and method == want_method
            and normal_path(path) == normal_path(want_path)
        )
    if label.type == "topic":
        side, _, topic = label.expected.partition(" ")
        role = "provider" if side == "pub" else "consumer"
        return contract.role == role and name.lower().rpartition("::")[2] == topic.lower()
    return name.lower().rpartition("::")[2] == label.expected


def grade(labels: Iterable[Label], contracts: Iterable[Found]) -> dict[str, str]:
    """The verdict of each of one repository's *labels*, by its key."""
    labels, free = list(labels), set(contracts)
    answered = _answer(labels, free)
    return {
        label.key: FOUND if label.key in answered else _unanswered(label, free) for label in labels
    }


def _answer(labels: list[Label], free: set[Found]) -> set[str]:
    """The keys of the *labels* a contract names; an HTTP one that does leaves *free*."""
    pairs = sorted(
        (abs(label.line - c.line), at, c)
        for at, label in enumerate(labels)
        for c in free
        if names(label, c)
    )
    answered: set[str] = set()
    for _, at, contract in pairs:
        if contract in free and labels[at].key not in answered:
            answered.add(labels[at].key)
            if contract.type == "http":
                free.remove(contract)
    return answered


def _unanswered(label: Label, free: set[Found]) -> str:
    """The verdict of a *label* nothing names, by the HTTP calls read near it."""
    guess = label.type == "http" and any(
        (c.file, c.type, c.role) == (label.file, "http", "consumer")
        and abs(c.line - label.line) <= NEAR_LINES
        for c in free
    )
    if label.unnamed:
        return GUESSED if guess else REFUSED
    return WRONG if guess else MISSED


def moves(before: Mapping[str, str], after: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """``(better, worse)``: the labels whose verdict changed, a line for each."""
    better, worse = [], []
    for key in after.keys() & before.keys():
        old, new = before[key], after[key]
        if old != new:
            order = _UNNAMED_ORDER if new in _UNNAMED_ORDER else _NAMED_ORDER
            side = better if order.index(new) < order.index(old) else worse
            side.append(f"{key}: {old} -> {new}")
    if new_labels := after.keys() - before.keys():
        worse.append(f"{len(new_labels)} labels are not in the baseline")
    return sorted(better), sorted(worse)
