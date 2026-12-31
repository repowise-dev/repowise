"""What each file gave the last statement site read, kept for the next one.

A file's sites rest on more than its text: the callers of a function in it, a module that
re-exports, how many files say a name. So a file's sites are kept with every other file
their reading opened and every name whose files it asked for. They are used again only
while none of those files changed and each of those names is in the same files. What they all
rest on (the schema, the set of files, the client's names) is compared as a whole: when
that moves, every file is read.

Kept beside the index in :data:`SITE_READS_FILENAME`, as :class:`~repowise.core.file_facts.FileFacts`.
Safe to delete: the next read is a full one.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeVar

from repowise.core.evidence.statement_join import StatementSite
from repowise.core.file_facts import FileFacts, fact_fingerprint, text_digest

T = TypeVar("T")

SITE_READS_FILENAME = "site_reads.pkl"
#: The code a kept site was read by (``test_kept_sites`` checks it against the imports).
SITE_SOURCES = (
    "evidence/statement_join.py",
    "file_facts.py",
    "gc_pause.py",
    "ingestion/parser/grammars.py",
    "workspace/kept_sites.py",
    "workspace/prisma_models.py",
    "workspace/prisma_queries.py",
    "workspace/sql_text.py",
    "workspace/statement_sites.py",
    "workspace/unread_files.py",
)


@dataclass
class Asked:
    """What a read looked at besides the text it started from."""

    #: The files it parsed.
    files: set[str] = field(default_factory=set)
    #: The names whose files it asked for.
    names: set[str] = field(default_factory=set)
    #: The names whose callers it looked for.
    helpers: set[str] = field(default_factory=set)

    def add(self, other: Asked) -> None:
        self.files |= other.files
        self.names |= other.names
        self.helpers |= other.helpers


class Listener:
    """Notes what is asked while a file is read, through answers given before too."""

    def __init__(self) -> None:
        #: The reads going on, the innermost last; the first is everything else.
        self._open: list[Asked] = [Asked()]
        self._answers: dict[Any, tuple[Any, Asked]] = {}

    @property
    def asked(self) -> Asked:
        """What the innermost read has asked so far."""
        return self._open[-1]

    def hear(self, read: Callable[[], T]) -> tuple[T, Asked]:
        """What *read* gives and what it asked, which the read around it asked with it."""
        self._open.append(Asked())
        try:
            found = read()
        finally:
            asked = self._open.pop()
        self.asked.add(asked)
        return found, asked

    def once(self, key: Any, read: Callable[[], T]) -> T:
        """What *read* gives, read once per *key*. Whoever is told it again asked the same."""
        if key not in self._answers:
            self._answers[key] = self.hear(read)
        found, asked = self._answers[key]
        self.asked.add(asked)
        return found


@dataclass
class FileSites:
    """One file's sites and what they rest on besides its text."""

    sites: tuple[StatementSite, ...]
    asked: Asked


@dataclass
class KeptRead:
    """One whole read of a repository."""

    #: Each file's text, as a digest.
    texts: dict[str, bytes]
    #: The files each name asked for stands in.
    holders: dict[str, frozenset[str]] = field(default_factory=dict)
    #: The client's names all files teach together, and those each file does.
    receivers: frozenset[str] = frozenset()
    taught: dict[str, frozenset[str]] = field(default_factory=dict)
    #: The files that make a client run code around its queries.
    hooks: frozenset[str] = frozenset()
    #: The sites of each file with a query, and those of each file that hands a model on.
    queries: dict[str, FileSites] = field(default_factory=dict)
    escapes: dict[str, tuple[StatementSite, ...]] = field(default_factory=dict)

    def standing(
        self, changed: Collection[str], held: Callable[[str, Collection[str]], set[str]]
    ) -> dict[str, FileSites]:
        """The :attr:`queries` nothing in *changed* can move. *held*: those of some names a
        path holds now."""
        if self.queries.keys() <= set(changed):
            return {}
        before: dict[str, set[str]] = {}
        for name, holders in self.holders.items():
            for path in holders.intersection(changed):
                before.setdefault(path, set()).add(name)
        names = self.holders.keys()
        moved = set().union(*(before.get(path, set()) ^ held(path, names) for path in changed))
        return {
            path: kept
            for path, kept in self.queries.items()
            if path not in changed
            and kept.asked.files.isdisjoint(changed)
            and kept.asked.names.isdisjoint(moved)
        }


@lru_cache(maxsize=1)
def _fingerprint() -> str | None:
    from repowise.core.ingestion.parser.grammars import parser_dependency_versions

    code = fact_fingerprint(*SITE_SOURCES)
    return f"{code}|{parser_dependency_versions()}" if code is not None else None


class SiteReads(FileFacts[KeptRead]):
    """The last read of the repository whose ``.repowise`` is *cache_dir*."""

    def __init__(self, cache_dir: Path) -> None:
        super().__init__(
            cache_dir if cache_dir.is_dir() else None, SITE_READS_FILENAME, _fingerprint()
        )

    def last(self, reader: str, rests_on: Iterable[str | bytes]) -> tuple[Any, KeptRead | None]:
        """The key of *reader*'s read of a repository like this, and that read when there is one."""
        key = (reader, text_digest(repr(list(rests_on))))
        return key, self._stored.get(key)

    def keep(self, key: Any, read: KeptRead) -> None:
        self._fresh[key] = read

    def forget(self) -> None:
        """Keep nothing of this run: it left something out."""
        self._fresh.clear()

    def save(self, *, spare: int = 0) -> None:
        """What this run kept; with nothing kept, the last read stays as it is stored."""
        if self._fresh:
            super().save(spare=spare)


__all__ = [
    "SITE_READS_FILENAME",
    "SITE_SOURCES",
    "Asked",
    "FileSites",
    "KeptRead",
    "Listener",
    "SiteReads",
]
