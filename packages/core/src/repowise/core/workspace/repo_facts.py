"""What the statement site reader decides from the text of every Python file.

Whether a hook filters every query, whether a wrapper may stand in for ``execute``: one
file nobody would read for its queries can change such an answer, and with it the sites
of other files. A read notes what each file adds to each answer it asked for (a fact),
and a file whose text alone keeps an answer open (a witness: it hands a helper on, say),
so an update can tell whether its changed files may give another one.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repowise.core.code_origin import code_origin

#: Origins that never issue a production statement: their files are not read.
NEVER_READ = frozenset({"test", "docs_example", "vendored", "build"})


@dataclass(frozen=True)
class RepoFact:
    """One answer taken from every Python file."""

    name: str
    #: What a file's text adds to the answer, as JSON holds it; falsy for nothing.
    adds: Callable[[str], Any]
    #: The answer, from what the files add.
    answer: Callable[[Iterable[Any]], Any]
    #: The origins of the files left out.
    without: Collection[str] = ("test", "docs_example")


class RepoFacts:
    """The facts of one read, each found when it is first asked for."""

    def __init__(self, texts: Mapping[str, str], origin: Callable[[str], str]) -> None:
        self._texts = texts
        self._origin = origin
        self._answers: dict[str, Any] = {}
        #: Per fact asked for, what each file adds to it. Kept as JSON in the sites' stamp.
        self.noted: dict[str, dict[str, Any]] = {}
        #: Per file, what an answer rests on: a kind and the name it is about, and the
        #: file's origin, which may decide whether the file is asked at all.
        self.witnesses: dict[str, set[tuple[str, str]]] = {}

    def get(self, fact: RepoFact) -> Any:
        if fact.name not in self._answers:
            self.noted[fact.name] = added = {
                path: found
                for path, text in self._texts.items()
                if path.endswith(".py")
                and self._origin(path) not in fact.without
                and (found := fact.adds(text))
            }
            self._answers[fact.name] = fact.answer(added.values())
        return self._answers[fact.name]

    def rests_on(self, path: str, kind: str, name: str) -> None:
        if path not in self.witnesses:
            self.witnesses[path] = {("origin", code_origin(path, self._texts[path]))}
        self.witnesses[path].add((kind, name))


def facts_moved(
    texts: Mapping[str, str], noted: Mapping[str, Mapping[str, Any]], facts: Iterable[RepoFact]
) -> bool:
    """Whether changed files, now with *texts* ("" when gone), may give one of the *noted*
    facts another answer.

    A noted file that adds something else always may: a file added since the read may say
    the same without a note, so what is left of the notes is not the whole answer.
    Ceiling: an origin rests on the path and the text here, not on the repo's settings.
    """
    for fact in facts:
        before = noted.get(fact.name)
        if before is None:
            continue  # the read never asked
        after = dict(before)
        for path, text in texts.items():
            origin = code_origin(path, text)
            left_out = origin in NEVER_READ or origin in fact.without
            added = None if left_out else fact.adds(text)
            if path in before and added != before[path]:
                return True
            if added:
                after[path] = added
        if fact.answer(after.values()) != fact.answer(before.values()):
            return True
    return False


def witness_gone(
    texts: Mapping[str, str],
    witnesses: Mapping[str, Iterable[tuple[str, str]]],
    says: Mapping[str, Callable[[str, str], bool]],
) -> bool:
    """Whether a changed file no longer says what the read noted it for (*says*: per kind,
    whether a text says it of a name), or has another origin."""
    return any(
        code_origin(path, text) != name if kind == "origin" else not says[kind](text, name)
        for path, text in texts.items()
        for kind, name in witnesses.get(path, ())
    )


def changed_texts(repo_path: Path, changed: Iterable[str]) -> dict[str, str]:
    """The text of each changed Python file, empty for one that is gone."""
    texts: dict[str, str] = {}
    for path in changed:
        if path.endswith(".py"):
            try:
                texts[path] = (repo_path / path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                texts[path] = ""
    return texts
