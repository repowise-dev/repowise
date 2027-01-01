"""Answers the calls of one language from the facts its files were parsed to."""

from __future__ import annotations

from collections.abc import Callable, Iterable

import structlog

from ..models import UNPLACED, CallSite
from ..open_calls import Undecided
from ..resolved_call import InitializerSite, ResolvedCall
from .evaluate import Answer, Receiver
from .facts import Body, Header, SiteKey, shared_parts, unpack_bodies, unpack_header
from .frontend import LIBRARY, FrontEnd
from .index import Index, MemberInfo
from .limits import make_room
from .reads import Key, NoLog, ReadLog

log = structlog.get_logger(__name__)

_NOT_READ = Answer(unknown="too_large")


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
        known = shared_parts(len(self._packed))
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
        caller = call.caller_symbol_id or ""
        if answer.past_unread:
            return tuple(
                ResolvedCall(caller, symbol, 0.90, call.line, origin="self_inherited")
                for symbol in answer.symbols
            )
        initializer = None
        if answer.initializer_id and call.start_byte != UNPLACED and call.edge_type == "calls":
            initializer = InitializerSite(call.start_byte, answer.initializer_id)
        return tuple(
            ResolvedCall(
                caller, symbol, 0.93, call.line, origin="type_engine", initializer=initializer
            )
            for symbol in answer.symbols
        )

    def undecided(self, file_path: str, call: CallSite) -> Undecided | None:
        """Why *call* has no answer, None for one that has and for one outside the repo."""
        answer = self._answer(file_path, call)
        if answer.unknown is None:
            return None
        return Undecided(answer.unknown, answer.candidates, answer.closed)

    def outside(self, file_path: str, call: CallSite) -> tuple[str, ...]:
        """The full names of what *call* runs outside the repo, none where that is not known."""
        return self._answer(file_path, call).outside

    def receiver(self, file_path: str, call: CallSite) -> Receiver | None:
        """The library type *call* is on, where that is known."""
        return self._answer(file_path, call).receiver

    def _answer(self, file_path: str, call: CallSite) -> Answer:
        key: SiteKey = call.start_byte
        if key == UNPLACED:
            key = (call.caller_symbol_id or "", call.target_name)
        return self.answers(file_path).get(key, _NOT_READ)

    def take_reads(self, file_path: str) -> tuple[Key, ...]:
        """The declarations what was answered for the file rests on (:mod:`.stored_reads`).
        Given once: the log lets go of what the file asked."""
        rests_on = self.reads.leaves(file_path)
        self.reads.reads.pop(file_path, None)
        return rests_on

    def close(self) -> None:
        """Free the declarations. Nothing can be asked from here on."""
        self.index.unlink()
        self._members.clear()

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
            self.index.leave(path)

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
