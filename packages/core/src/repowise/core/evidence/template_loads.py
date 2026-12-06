"""Which relationship's lazy load a template line's time is: a look through Jinja.

A template line whose time is in Jinja's attribute access
(``Environment.getattr``) spends it in whatever that access ran; for an ORM
object it is often a relationship's lazy load (``{{ department.incidents |
length }}`` loads every incident to count them). The profile stops at the
access, so its row read "which no rule reads yet". The production statement
window names the relationship whose own loads sent statements
(``evidence.statement_join``, issuer ``relationship``); this joins the two
when the line itself says which one it reads.

Precision first, so a line names a load only when all of these hold:

* the line's time is mostly in Jinja's attribute access
  (:data:`ATTRIBUTE_ACCESS`, at least :data:`~.next_step.DOMINANT`);
* the line reads ``receiver.attr`` inside its own ``{{ }}`` / ``{% %}``
  (the first two names of a dotted path, never a method call), where
  ``attr`` is the relationship's attribute and ``receiver`` spells its owner
  class in snake case (``department`` for ``Department``, ``license_plate``
  for ``LicensePlate``);
* the relationship loads on access (``lazy="select"``, no ``subqueryload``
  option naming it), so every statement the window put on it is its lazy
  load (``SiteRelationship.on_access``);
* exactly one relationship of the window matches.

Ceiling: the receiver's class is read from its name, not from what the view
passed the template; a variable named after another class's table reads as
that class. Upgrade path: read the template's context from the
``render_template`` call that renders it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .next_step import DOMINANT, Silence

#: The frame Jinja's attribute access runs under, as profiles name it.
ATTRIBUTE_ACCESS = frozenset({"Environment.getattr", "jinja2.environment.Environment.getattr"})

#: A Jinja expression or statement on one line.
_JINJA_RE = re.compile(r"\{\{(.*?)\}\}|\{%-?(.*?)-?%\}", re.S)
#: ``receiver.attr`` at the start of a dotted path (not after another ``.``),
#: not a call (``a.items()``), not a string's content.
_READ_RE = re.compile(r"(?<![\w.'\"])([A-Za-z_]\w*)\s*\.\s*([A-Za-z_]\w*)(?!\s*\()(?!\w)")
_STRING_RE = re.compile(r"'[^']*'|\"[^\"]*\"")


@dataclass(frozen=True)
class RelationshipLoad:
    """One relationship's lazy loads in one statement window."""

    #: ``<file>::<Owner>::<attr>``, as the statement row names it.
    key: str
    calls: int
    #: Share of the window's stored statement time; None when the window has none.
    share: float | None
    workload: str | None

    @property
    def owner(self) -> str:
        return self.key.rsplit("::", 2)[-2]

    @property
    def attr(self) -> str:
        return self.key.rsplit("::", 1)[-1]

    @property
    def name(self) -> str:
        return f"{self.owner}.{self.attr}"


def attribute_reads(line: str) -> list[tuple[str, str]]:
    """``(receiver, attr)`` of each attribute a template line's Jinja reads, in order."""
    out = []
    for found in _JINJA_RE.finditer(line):
        code = _STRING_RE.sub(" ", found.group(1) if found.group(1) is not None else found.group(2))
        out.extend((m.group(1), m.group(2)) for m in _READ_RE.finditer(code))
    return out


def _snake(name: str) -> str:
    """``LicensePlate`` -> ``license_plate``."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def reads_attribute_access(found: object) -> bool:
    """Whether a template row's :func:`.next_step.explain` puts at least
    :data:`~.next_step.DOMINANT` of its time in Jinja's attribute access."""
    return (
        isinstance(found, Silence)
        and found.callee in ATTRIBUTE_ACCESS
        and (found.share or 0.0) >= DOMINANT
    )


def loaded_by(line: str, loads: Sequence[RelationshipLoad]) -> RelationshipLoad | None:
    """The one relationship lazy load of *loads* a template *line* reads, or None."""
    reads = set(attribute_reads(line))
    hits = {load.key: load for load in loads if (_snake(load.owner), load.attr) in reads}
    return next(iter(hits.values())) if len(hits) == 1 else None


def look_through(found: Silence, load: RelationshipLoad) -> str:
    """The verdict reason of a template row whose attribute access is *load*."""
    pct = "?" if found.share is None else f"{round(found.share * 100)}%"
    share = ""
    if load.share is not None:
        share = f", {'<1' if load.share < 0.005 else round(load.share * 100)}%"
        share += f" of `{load.workload}` statement time" if load.workload else ""
    return (
        f"{pct} of its time is in Environment.getattr reading `{_snake(load.owner)}.{load.attr}`: "
        f"the lazy load of relationship `{load.name}` ({load.calls:,} loads{share})"
    )


def window_loads(
    rows: Iterable[tuple[str, int, float | None, str | None]], on_access: Iterable[str]
) -> list[RelationshipLoad]:
    """The relationship rows of statement windows (``(key, calls, share,
    workload)``) whose relationship loads on access (*on_access*, keys)."""
    keys = set(on_access)
    return [RelationshipLoad(k, c, s, w) for k, c, s, w in rows if k in keys]


__all__ = [
    "ATTRIBUTE_ACCESS",
    "RelationshipLoad",
    "attribute_reads",
    "loaded_by",
    "look_through",
    "reads_attribute_access",
    "window_loads",
]
