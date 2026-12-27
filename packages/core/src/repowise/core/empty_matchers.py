"""Which matchers of a rule file cover nothing, or were written for a name that has changed.

A rule that names a service or component nobody has guards nothing, and reads the
same as a rule nothing broke. Every check of declared rules asks here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Generic, Literal, TypeVar

T = TypeVar("T")

#: How a sentence says "both" and "neither" of three or more.
_OF_SEVERAL = {"both": "all of them", "neither": "none of them", "current": ""}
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
    #: ``earlier`` is what had it. The others are for when nothing stored says which one
    #: was meant: ``current`` is what has it now.
    covers: Literal["earlier", "current", "both", "neither"] = "earlier"
    #: What the name covers whichever was meant, such as the repo whose alias it is.
    always: tuple[str, ...] = ()

    @property
    def kept(self) -> bool:
        return self.covers == "earlier"

    def strict(self, *, exempts: bool) -> Renaming:
        """This name in a rule, when nothing says which one it means: a rule that forbids
        covers both, and one that *exempts* covers neither, until the full name is written.

        For names from before 0.66 only: to be removed in a later release, with the
        ``current`` reading.
        """
        return replace(self, covers="neither" if exempts else "both")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> Renaming | None:
        if not data:
            return None
        return cls(tuple((n, at) for n, at in data["was"]), tuple(data["now"]), data["covers"])

    def sentence(self, where: str, text: str) -> str:
        names = listed([f"'{name}'" for name, _ in self.was])
        was = listed([f"'{name}'" + (f" ({at})" if at else "") for name, at in self.was])
        now = listed([f"'{one}'" for one in self.now])
        write = f"Write {names} for the first, or {now} for the other."
        if not self.now:
            write = "Write the new name."
        if self.always:
            always = listed([f"'{one}'" for one in self.always])
            others = f"{names} or {now}" if self.now else names
            write = f"It covers {always} either way, so keep this rule and add one for {others}."
        if not self.now and self.kept:
            return f"{where}: '{text}' is now called {was}. It still covers that. {write}"
        if not self.now:
            does = "covers" if self.covers == "both" else "does not cover"
            return (
                f"{where}: '{text}' could also mean {was}, by the name it had up to 0.65. "
                f"It {does} that until you write it out. {write}"
            )
        if self.kept:
            return (
                f"{where}: '{text}' meant {was} before the names changed, and it still "
                f"covers that. The name now belongs to {now}. {write}"
            )
        covers = self.covers if len(self.was) + len(self.now) == 2 else _OF_SEVERAL[self.covers]
        covers = now if self.covers == "current" else f"{covers} until you write which one"
        return (
            f"{where}: '{text}' could be either {was}, by the name it had up to 0.65, or {now}, "
            f"by the name it has now. It covers {covers}. {write}"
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
            "covers": self.renaming.covers,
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
    # What a renamed one was written for is there, whatever it covers.
    empty = [m for m in matchers if not m.renaming and not any(m.covers(i) for i in items)]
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
