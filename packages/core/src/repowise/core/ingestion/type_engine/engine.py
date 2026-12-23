"""Answers the calls of one language from the facts its files were parsed to."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import cached_property
from typing import Any

import structlog

from ..models import UNPLACED, CallSite
from ..resolved_call import ResolvedCall
from .evaluate import Answer
from .facts import Body, Header, SiteKey, unpack_bodies, unpack_header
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
        #: The answers of the file asked last, by the key of the called name.
        self._held: tuple[str, dict[SiteKey, Answer]] = ("", {})

    def edges(self, file_path: str, call: CallSite) -> tuple[ResolvedCall, ...]:
        answer = self._answer(file_path, call)
        return tuple(
            ResolvedCall(call.caller_symbol_id or "", symbol, 0.93, call.line, origin="type_engine")
            for symbol in answer.symbols
        )

    def refused(self, file_path: str, call: CallSite) -> tuple[str, ...]:
        return self._answer(file_path, call).candidates

    def refused_name(self, file_path: str, call: CallSite) -> str | None:
        """The name of the functions any of which *call* may run."""
        answer = self._answer(file_path, call)
        if answer is _NOT_READ and self.index.lang.by_name and call.edge_type == "calls":
            name: str | None = call.target_name
        else:
            name = answer.named
        return name if name in self._names else None

    def undecided(self, file_path: str, call: CallSite) -> bool:
        """Whether *call* may run something of the repo: it was weighed between some of
        its symbols or never read, or it is not known and one of them has its name."""
        answer = self._answer(file_path, call)
        if answer.candidates or answer.unknown in _UNDECIDED:
            return True
        return (
            answer.unknown is not None and self.index.lang.called(call.target_name) in self._names
        )

    def outside(self, file_path: str, call: CallSite) -> tuple[str, ...]:
        """The full names of what *call* runs outside the repo, none where that is not known."""
        return self._answer(file_path, call).outside

    def _answer(self, file_path: str, call: CallSite) -> Answer:
        key: SiteKey = call.start_byte
        if key == UNPLACED:
            key = (call.caller_symbol_id or "", call.target_name)
        return self.answers(file_path).get(key, _NOT_READ)

    @cached_property
    def _names(self) -> frozenset[str]:
        """The names of what the repo's own code can call."""
        return self.index.own_names()

    def rests_on(self, file_path: str) -> frozenset[Key]:
        """The declarations what was answered for the file rests on (:mod:`.stored_reads`)."""
        return self.reads.leaves(file_path)

    def answers(self, file_path: str) -> dict[SiteKey, Answer]:
        """What each called name of the file runs."""
        if self._held[0] != file_path:
            self._held = (file_path, self._read(file_path))
        return self._held[1]

    def _read(self, path: str) -> dict[SiteKey, Answer]:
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

    def _read_bodies(self, path: str, bodies: tuple[Body, ...]) -> dict[SiteKey, Answer]:
        """What each called name in *bodies* runs, by its key."""
        found: dict[SiteKey, Answer] = {}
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
