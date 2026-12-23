"""Answers the calls of one language from the facts its files were parsed to."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Iterable
from functools import cached_property
from typing import Any

import structlog

from ..models import CallSite
from ..resolved_call import ResolvedCall
from .evaluate import Answer
from .facts import Body, Header, unpack_bodies, unpack_header
from .frontend import LIBRARY, FrontEnd
from .index import Index, MemberInfo
from .limits import make_room
from .reads import Key, NoLog, ReadLog

log = structlog.get_logger(__name__)

_NOT_READ = Answer(unknown="too_large")
#: Ways a call can end without the engine having made up its mind about it.
_UNDECIDED = frozenset({"overload", "limit", "too_large", "error"})


class TypeEngine:
    """The :class:`~..call_language_strategies.CallEngine` of a language with facts."""

    def __init__(
        self,
        lang: FrontEnd,
        library: Header,
        files: Iterable[tuple[str, bytes]],
        home_of: Callable[[str], str],
        neighbours: Iterable[tuple[str, Header]] = (),
        reads: ReadLog | None = None,
    ) -> None:
        self.reads = reads or NoLog()
        self.index = Index(lang, self.reads)
        self.index.add_file(LIBRARY, library, LIBRARY)
        for path, header in neighbours:
            self.index.add_file(path, header, home_of(path))
        self._packed = dict(sorted(files))
        known: dict[Any, Any] = {}
        self._members: dict[str, list[MemberInfo]] = {
            path: [
                member
                for member in self.index.add_file(path, unpack_header(packed, known), home_of(path))
                if member.decl.body is not None
            ]
            for path, packed in self._packed.items()
        }
        #: The answers of the file asked last, by the start byte of the called name.
        self._held: tuple[str, dict[int, Answer]] = ("", {})
        #: How the calls asked for ended, for the build's timings.
        self.outcomes: Counter[str] = Counter()
        self.seconds = 0.0

    def edges(self, file_path: str, call: CallSite) -> tuple[ResolvedCall, ...]:
        answer = self.answers(file_path).get(call.start_byte, _NOT_READ)
        self.outcomes[answer.unknown or ("declared" if answer.symbols else "outside")] += 1
        return tuple(
            ResolvedCall(call.caller_symbol_id or "", symbol, 0.93, call.line, origin="type_engine")
            for symbol in answer.symbols
        )

    def refused(self, file_path: str, call: CallSite) -> tuple[str, ...]:
        return self.answers(file_path).get(call.start_byte, _NOT_READ).candidates

    def undecided(self, file_path: str, call: CallSite) -> bool:
        """Whether *call* may run something of the repo: it was weighed between some of
        its symbols or never read, or it is not known and one of them has its name."""
        answer = self.answers(file_path).get(call.start_byte, _NOT_READ)
        if answer.candidates or answer.unknown in _UNDECIDED:
            return True
        return answer.unknown is not None and call.target_name in self._names

    @cached_property
    def _names(self) -> frozenset[str]:
        """The names of what the repo's own code can call."""
        return self.index.own_names()

    def rests_on(self, file_path: str) -> frozenset[Key]:
        """The declarations what was answered for the file rests on (:mod:`.stored_reads`)."""
        return self.reads.leaves(file_path)

    def answers(self, file_path: str) -> dict[int, Answer]:
        """What each called name of the file runs."""
        if self._held[0] != file_path:
            started = time.perf_counter()
            self._held = (file_path, self._read(file_path))
            self.seconds += time.perf_counter() - started
        return self._held[1]

    def _read(self, path: str) -> dict[int, Answer]:
        packed = self._packed.get(path)
        if packed is None:
            return {}
        make_room()
        bodies = unpack_bodies(packed)
        self.reads.reads.pop(path, None)
        self.reads.enter(path)
        try:
            return self._read_bodies(path, bodies)
        finally:
            self.reads.leave()

    def _read_bodies(self, path: str, bodies: tuple[Body, ...]) -> dict[int, Answer]:
        """What each called name in *bodies* runs, by its start byte."""
        found: dict[int, Answer] = {}
        for member in self._members[path]:
            body = bodies[member.decl.body or 0]
            try:
                answers = self.index.lang.reader(self.index, member).walk(body)
            except Exception as exc:
                # One body that breaks a rule costs its own calls, not the file's.
                log.warning("type_engine_body_failed", member=member.id, error=repr(exc))
                answers = dict.fromkeys(range(len(body.sites)), Answer(unknown="error"))
            for site, (start, _line) in enumerate(body.sites):
                found[start] = answers[site]
        return found
