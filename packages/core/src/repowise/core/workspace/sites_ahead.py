"""Reading a repository's statement sites in a process of its own, while the run
that needs them does other work.

The read is handed everything it uses, so where it runs cannot change what it
finds. The run asks for the answer with the inputs it holds by then: another
input, a failed or slow process, or a reader that gave up answers None, and the
caller reads the sites itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import signal
import sys
import threading
from collections.abc import Collection, Mapping
from concurrent.futures import Future
from multiprocessing import parent_process
from multiprocessing.connection import Connection, wait
from typing import Any, NamedTuple

from repowise.core.evidence.statement_join import StatementSite
from repowise.core.procutils import available_memory_bytes

_log = logging.getLogger("repowise.workspace.statement_sites")

#: Bytes of source a read must have used last time to be worth a process, whose
#: start costs about 1 s of CPU: this much Python reads in 2 to 4 s.
_WORTH_BYTES = 1_500_000
#: Memory that must be free: the process takes up to about 50 bytes per byte read.
_SPARE_BYTES = 1 << 30
_BYTES_PER_SOURCE_BYTE = 60
#: How long the run waits for a read that is not done when it asks. Long, as reading
#: again takes longer than the rest of a read that moves: this ends one that does not.
_LATE_S = 300.0
_POLL_S = 0.25


class SiteInputs(NamedTuple):
    """All a read of the sites uses."""

    texts: dict[str, str]
    graph: Mapping[tuple[str, int], frozenset[str]]
    origins: dict[str, str]
    #: The run's recursion limit: how deep a file may nest before it cannot be read.
    depth: int

    def digest(self) -> bytes:
        """The same for the same inputs; the order of the files counts, as some
        readers take the first that names a thing."""
        found = hashlib.blake2b(str(self.depth).encode(), digest_size=20)
        for path, text in self.texts.items():
            body = text.encode("utf-8", "surrogatepass")
            head = f"{path}\0{self.origins.get(path)}\0{len(body)}\0"
            found.update(head.encode("utf-8", "surrogatepass"))
            found.update(body)
        for call in sorted((key, sorted(targets)) for key, targets in self.graph.items()):
            found.update(repr(call).encode("utf-8", "surrogatepass"))
        return found.digest()


def worth_a_process(sizes: Mapping[str, int], used: Collection[str]) -> bool:
    """Whether reading the files the last read *used* takes long enough to run beside
    the rest, on a machine with a core and the memory to spare."""
    source = sum(sizes.get(path, 0) for path in used)
    if source < _WORTH_BYTES or (os.cpu_count() or 1) < 2:
        return False
    free = available_memory_bytes()
    return free is not None and free >= _SPARE_BYTES + source * _BYTES_PER_SOURCE_BYTE


class SitesAhead:
    """One read under way. :meth:`stop` ends its process, and must be called.

    Not a process pool: a pool whose worker is killed while it is handed much source
    can keep the interpreter from ever exiting.
    """

    def __init__(self, given: SiteInputs) -> None:
        from repowise.core.pipeline.parse_pool import MP_SPAWN

        self._digest = given.digest()
        self._answer: Future[tuple[list[StatementSite], dict[str, Any]]] = Future()
        ours, theirs = MP_SPAWN.Pipe()
        # No cap on its memory: a file that fails for it would drop out of the answer.
        self._process = MP_SPAWN.Process(target=_read, args=(theirs,), daemon=True)
        # In a list, so the texts are not held for as long as the read takes.
        handed = [given]
        try:
            self._process.start()
            exchange = (self._process, ours, handed, self._answer)
            threading.Thread(target=_exchange, args=exchange, daemon=True).start()
        except BaseException:
            self.stop()
            ours.close()
            raise
        finally:
            theirs.close()  # so the end of the process ends the exchange

    async def take(self, given: SiteInputs) -> tuple[list[StatementSite], dict[str, Any]] | None:
        """The sites of *given* and what the read noted, or None: read them yourself."""
        from repowise.core.cancellation import check_cancelled

        try:
            if given.digest() != self._digest:
                _log.debug("statement sites: the files or the graph moved since the read began")
                return None
            waited = 0.0
            while not self._answer.done() and waited < _LATE_S:
                check_cancelled()
                await asyncio.sleep(_POLL_S)
                waited += _POLL_S
            if not self._answer.done():
                _log.debug("statement sites: the process is late")
                return None
            try:
                sites, noted = self._answer.result()
            except Exception as exc:
                _log.debug("statement sites: the process failed", exc_info=exc)
                return None
            # What that process could not read, this one may.
            return None if noted["given_up"] or noted["unread"] else (sites, noted)
        finally:
            self.stop()

    def stop(self) -> None:
        with contextlib.suppress(Exception):
            self._process.kill()
            self._process.join(timeout=5)


def _exchange(process: Any, ours: Connection, handed: list[SiteInputs], answer: Future) -> None:
    """Hand the process its input and wait for what it says, in a thread of the run."""
    try:
        with ours:
            # Until it says it is there, only its sentinel tells that it died.
            if ours not in wait([ours, process.sentinel]):
                raise EOFError("the process did not start")
            ours.recv()
            ours.send(handed.pop())
            said = ours.recv()
        if isinstance(said, str):
            raise RuntimeError(said)
    except Exception as exc:
        answer.set_exception(exc)
    else:
        answer.set_result(said)


def _read(theirs: Connection) -> None:
    """In the process. Of what a run changes in its own process only the recursion limit
    reaches a reader; the environment and the folder come along by themselves. The run
    handles Ctrl-C and says what could not be read."""
    from .statement_sites import read_sites

    with contextlib.suppress(ValueError):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    logging.disable(logging.CRITICAL)
    threading.Thread(target=_end_with_the_run, daemon=True).start()
    with contextlib.suppress(EOFError, OSError), theirs:
        theirs.send(None)
        given: SiteInputs = theirs.recv()
        sys.setrecursionlimit(given.depth)
        noted: dict[str, Any] = {}
        try:
            answer = (read_sites(given.texts, noted, given.graph, given.origins), noted)
        except Exception as exc:
            answer = repr(exc)
        theirs.send(answer)


def _end_with_the_run() -> None:
    """A run that is killed cannot stop its process."""
    run = parent_process()
    if run is not None:
        run.join()
        os._exit(1)


__all__ = ["SiteInputs", "SitesAhead", "worth_a_process"]
