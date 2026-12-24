"""Which matchers of a rule file cover nothing, or were written for a name that has changed.

A rule that names a service or component nobody has guards nothing, and reads the
same as a rule nothing broke. Every check of declared rules asks here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

T = TypeVar("T")

_GLOB = re.compile(r"[*?\[]")


def is_pattern(text: str) -> bool:
    """Whether a matcher is a glob, which can cover several things."""
    return bool(_GLOB.search(text))


@dataclass(frozen=True)
class Renaming:
    """A name in a rule, and what had it before the names changed."""

    #: What had it: the current name and the folder of each.
    was: tuple[tuple[str, str], ...]
    #: What has it now, written so that it can mean nothing else.
    now: tuple[str, ...] = ()
    #: The name covers what had it before. Else it covers what has it now,
    #: because nothing stored says which one the rule was written for.
    kept: bool = True

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> Renaming | None:
        if not data:
            return None
        return cls(tuple((n, at) for n, at in data["was"]), tuple(data["now"]), data["kept"])

    def sentence(self, where: str, text: str) -> str:
        names = listed([f"'{name}'" for name, _ in self.was])
        was = listed([f"'{name}'" + (f" ({at})" if at else "") for name, at in self.was])
        if not self.now:
            return (
                f"{where}: '{text}' is now called {was}. "
                "It still covers that. Write the new name."
            )
        now = listed([f"'{one}'" for one in self.now])
        write = f"Write {names} for the first, or {now} for the other."
        if self.kept:
            return (
                f"{where}: '{text}' meant {was} before the names changed, and it still "
                f"covers that. The name now belongs to {now}. {write}"
            )
        return (
            f"{where}: '{text}' could be either {was}, by the name it had up to 0.65, or {now}, "
            f"by the name it has now. It covers the second. {write}"
        )


def listed(names: list[str]) -> str:
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return ", ".join(names[:3]) + more


@dataclass(frozen=True)
class Matcher(Generic[T]):
    """One matcher as written, with the test it applies."""

    where: str
    text: str
    covers: Callable[[T], bool]
    #: The names a matcher of this form can take, for a suggestion.
    known: Collection[str] = ()
    #: What it was written for, when that has another name now.
    renaming: Renaming | None = None


@dataclass(frozen=True)
class EmptyMatcher:
    where: str
    text: str
    suggestion: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"where": self.where, "matcher": self.text, "suggestion": self.suggestion or None}

    def sentence(self, noun: str) -> str:
        hint = f" Did you mean '{self.suggestion}'?" if self.suggestion else ""
        return f"{self.where}: '{self.text}' matches no {noun}.{hint}"


@dataclass(frozen=True)
class RenamedMatcher:
    where: str
    text: str
    renaming: Renaming

    def to_dict(self) -> dict[str, Any]:
        return {
            "where": self.where,
            "matcher": self.text,
            "suggestion": ", ".join(name for name, _ in self.renaming.was),
            "covers": "earlier" if self.renaming.kept else "current",
            "message": self.sentence(),
        }

    def sentence(self) -> str:
        return self.renaming.sentence(self.where, self.text)


@dataclass(frozen=True)
class MatcherCheck:
    #: What a matcher should cover: ``service``, ``component``.
    noun: str
    empty: tuple[EmptyMatcher, ...] = ()
    #: Why a matcher that covers nothing could not be told from one whose
    #: target was not loaded. ``empty`` is then empty.
    not_checked: str | None = None
    #: Matchers written for the name an earlier release gave something.
    renamed: tuple[RenamedMatcher, ...] = ()

    def lines(self) -> list[str]:
        out = [one.sentence() for one in self.renamed]
        if self.not_checked:
            why = f"Not checked whether every rule name matches a {self.noun}: {self.not_checked}."
            return [*out, why]
        return [*out, *(one.sentence(self.noun) for one in self.empty)]

    def to_dict(self) -> dict[str, Any]:
        return {
            "empty_matchers": [one.to_dict() for one in self.empty],
            "matchers_not_checked": self.not_checked,
            "renamed_matchers": [one.to_dict() for one in self.renamed],
        }


def check_matchers(
    matchers: Iterable[Matcher[T]], items: Collection[T], *, noun: str, missing: str | None = None
) -> MatcherCheck:
    """The *matchers* that cover none of *items*.

    *missing* says why *items* may not be all there are. A matcher that covers
    nothing then proves nothing, so none is named.
    """
    matchers = list(matchers)
    renamed = tuple(RenamedMatcher(m.where, m.text, m.renaming) for m in matchers if m.renaming)
    empty = [m for m in matchers if not any(m.covers(item) for item in items)]
    if not empty:
        return MatcherCheck(noun, renamed=renamed)
    if missing or not items:
        return MatcherCheck(noun, not_checked=missing or f"no {noun} is known", renamed=renamed)
    named = tuple(EmptyMatcher(m.where, m.text, _meant(m.text, m.known)) for m in empty)
    return MatcherCheck(noun, named, renamed=renamed)


def _meant(text: str, known: Collection[str]) -> str:
    """The one known name *text* probably stands for, or ``""``."""
    from repowise.core.analysis.doc_drift.suggest import unique_close_match

    if _GLOB.search(text):
        return ""
    names = {name.lower(): name for name in sorted(known)}
    text = text.lower()
    # A name that gained a folder still ends in the old one.
    ending = [name for name in names if re.split(r"[/:]", name)[-1] == text]
    if ending:
        return names[ending[0]] if len(ending) == 1 else ""
    return names.get(unique_close_match(text, set(names)), "")
