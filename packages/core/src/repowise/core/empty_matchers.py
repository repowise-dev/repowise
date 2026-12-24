"""Which matchers of a rule file cover nothing, or were written for a name that has changed.

A rule that names a service or component nobody has guards nothing, and reads the
same as a rule nothing broke. Every check of declared rules asks here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

T = TypeVar("T")

_GLOB = re.compile(r"[*?\[]")


@dataclass(frozen=True)
class Matcher(Generic[T]):
    """One matcher as written, with the test it applies."""

    where: str
    text: str
    covers: Callable[[T], bool]
    #: The names a matcher of this form can take, for a suggestion.
    known: Collection[str] = ()
    #: The current names of what an earlier release called this.
    now: str = ""
    #: Whether it still covers those: not when it now covers something else.
    still: bool = True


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
    """A matcher written for what is now called *now*."""

    where: str
    text: str
    now: str
    still: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "where": self.where,
            "matcher": self.text,
            "suggestion": self.now,
            "still_covered": self.still,
        }

    def sentence(self) -> str:
        if self.still:
            return (
                f"{self.where}: '{self.text}' is now called {self.now}. "
                "The rule still covers it. Write the new name."
            )
        return (
            f"{self.where}: '{self.text}' no longer covers {self.now}, which it covered by "
            "folder name before. Add a rule with the new name if it should."
        )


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
    renamed = tuple(RenamedMatcher(m.where, m.text, m.now, m.still) for m in matchers if m.now)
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
