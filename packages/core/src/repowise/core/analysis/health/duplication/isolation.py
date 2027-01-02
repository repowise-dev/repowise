"""Process isolation for repository-scale duplicate detection.

The full scan creates millions of short-lived Python objects.  CPython frees
them when the scan finishes, but allocator fragmentation can keep gigabytes of
pages committed in the indexing process.  Running only large scans in a child
lets the operating system reclaim those pages before wiki generation starts.
"""

from __future__ import annotations

import threading
import traceback
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Any

import structlog

from repowise.core.cancellation import check_cancelled
from repowise.core.programs import spawn_context

from ..source_reader import reads_working_tree
from .detector import (
    DEFAULT_MIN_LINES,
    DEFAULT_WINDOW_TOKENS,
    DuplicationReport,
    detect_clones,
    splice_clones,
    splice_may_apply,
)
from .limits import DuplicationLimits
from .token_cache import _CACHE_FILENAME

log = structlog.get_logger(__name__)

# Process startup is needless overhead for the small repositories common in
# unit tests and editor workflows. Repositories above this size are where the
# detector's transient arenas become material compared with the base process.
_ISOLATION_FILE_THRESHOLD = 1_000

# The most changed files an update splices in this process. A splice reads only
# the cache entries its changed windows can pair with; more changes tokenize and
# read enough that the pages they leave committed outweigh a spawn.
_IN_PROCESS_SPLICE_MAX_CHANGED = 256
# The same bound for what a changed block pulls in: a few changed files can
# share windows with thousands. A typical edit reads a handful.
_IN_PROCESS_SPLICE_MAX_READ = 512

# Files, or rows of git data, in one message to the worker.
_ROWS_PER_MESSAGE = 1_000

_FileRow = tuple[str, str, str, bool | None]
_GitMeta = dict[str, dict[str, Any]]


def runs_apart(file_count: int, threshold: int = _ISOLATION_FILE_THRESHOLD) -> bool:
    """Whether a scan of *file_count* files is big enough for a process of its own."""
    return file_count >= threshold


@dataclass(frozen=True, slots=True)
class _FileInfo:
    path: str
    abs_path: str
    language: str
    is_test: bool | None = None


@dataclass(frozen=True, slots=True)
class _ParsedFile:
    file_info: _FileInfo


class ScanStop:
    """Ends an isolated scan from another thread, whatever its worker is doing."""

    def __init__(self) -> None:
        self._asked = threading.Event()
        self._process: Any = None

    @property
    def asked(self) -> bool:
        return self._asked.is_set()

    def watch(self, process: Any) -> None:
        """Take the started worker *process*; kill it if the stop came first."""
        self._process = process
        if self.asked:
            process.kill()

    def __call__(self) -> None:
        self._asked.set()
        # The scan's thread may be blocked on a worker that stalled while it
        # sent its report or exited, where it sees no flag.
        if self._process is not None:
            self._process.kill()


def _worker(
    sender: Any,
    inbox: Any,
    window_tokens: int,
    min_lines: int,
    limits: DuplicationLimits | None,
    cache_dir: Path | None,
    splice: bool,
) -> None:
    """Run in a fresh interpreter and return only the compact report."""
    try:
        from repowise.core.worker_logging import quiet_worker_logs

        quiet_worker_logs()
        sender.send(None)
        files, git_meta_map, changed_files = _receive_inputs(inbox)
        parsed_files = [_ParsedFile(_FileInfo(*file_info)) for file_info in files]
        report = detect_clones(
            parsed_files,
            git_meta_map,
            window_tokens=window_tokens,
            min_lines=min_lines,
            limits=limits,
            cache_dir=cache_dir,
            changed_files=changed_files,
            splice=splice,
        )
        sender.send((True, report))
    except BaseException:
        sender.send((False, traceback.format_exc()))
    finally:
        sender.close()


def _input_messages(
    files: list[_FileRow], git_meta_map: _GitMeta, changed_files: set[str] | None
) -> Iterator[Any]:
    """What :func:`_receive_inputs` reads, in parts so no second copy of it all is made."""
    yield changed_files
    for start in range(0, len(files), _ROWS_PER_MESSAGE):
        yield files[start : start + _ROWS_PER_MESSAGE]
    rows = iter(git_meta_map.items())
    while part := dict(islice(rows, _ROWS_PER_MESSAGE)):
        yield part
    yield None


def _receive_inputs(inbox: Any) -> tuple[list[_FileRow], _GitMeta, set[str] | None]:
    changed_files = inbox.recv()
    files: list[_FileRow] = []
    git_meta_map: _GitMeta = {}
    while (part := inbox.recv()) is not None:
        if isinstance(part, list):
            files += part
        else:
            git_meta_map.update(part)
    return files, git_meta_map, changed_files


def _send_inputs(outbox: Any, messages: Iterator[Any]) -> None:
    try:
        for message in messages:
            outbox.send(message)
    except OSError:
        pass  # the worker is gone, which the thread that watches it reports
    finally:
        outbox.close()


def _splices_in_process(
    parsed_files: list[Any], cache_dir: Path, changed_files: set[str] | None
) -> bool:
    """An update whose splice is cheaper here than a spawned interpreter."""
    if changed_files is None:
        return False
    paths = {pf.file_info.path for pf in parsed_files}
    # A deleted file is not among *paths*, and its cached entry is read all the same.
    if len(changed_files) > _IN_PROCESS_SPLICE_MAX_CHANGED:
        return False
    if not splice_may_apply(len(changed_files & paths), len(paths)):
        return False
    # Without a cache to splice against, a full scan follows.
    return (Path(cache_dir) / _CACHE_FILENAME).exists()


def detect_clones_with_isolation(
    parsed_files: list[Any],
    git_meta_map: dict[str, dict[str, Any]] | None = None,
    *,
    window_tokens: int = DEFAULT_WINDOW_TOKENS,
    min_lines: int = DEFAULT_MIN_LINES,
    limits: DuplicationLimits | None = None,
    cache_dir: Path | None = None,
    changed_files: set[str] | None = None,
    source_reader: Any | None = None,
    isolation_file_threshold: int = _ISOLATION_FILE_THRESHOLD,
    stop: ScanStop | None = None,
) -> DuplicationReport:
    """Detect clones, isolating repository-scale transient allocations.

    Only the file-info fields the detector reads cross the process
    boundary. The full parsed AST/model graph remains in the parent, and the
    child returns the comparatively small final report.

    Isolation is taken only for a working-tree read, which is the case it was
    measured on and the only one whose reader survives a spawn. Any other
    *source_reader* runs the detector in process; see the comment below.

    Calling *stop* ends an isolated scan: its worker is killed and the call
    raises.
    """
    # A reader that is not the working tree cannot cross the spawn boundary.
    # ``MappingSourceReader`` holds every file's bytes, so shipping it would
    # send the exact memory this isolation exists to avoid; and letting the
    # worker fall back to disk would report working-tree findings as the
    # revision's, which that reader documents as the thing it must not do.
    # Those callers (the base side of a diff, a historical commit) analyse a
    # changed-file set, not a repository, so the bound is not what they need.
    reader_is_working_tree = reads_working_tree(source_reader)

    if not (reader_is_working_tree and runs_apart(len(parsed_files), isolation_file_threshold)):
        return detect_clones(
            parsed_files,
            git_meta_map,
            window_tokens=window_tokens,
            min_lines=min_lines,
            limits=limits,
            cache_dir=cache_dir,
            changed_files=changed_files,
            source_reader=source_reader,
        )

    splice = True
    if cache_dir is not None and _splices_in_process(parsed_files, cache_dir, changed_files):
        report = splice_clones(
            parsed_files,
            git_meta_map,
            cache_dir,
            window_tokens=window_tokens,
            min_lines=min_lines,
            limits=limits,
            changed_files=changed_files,
            source_reader=source_reader,
            max_entries_read=_IN_PROCESS_SPLICE_MAX_READ,
        )
        if report is not None:
            return report
        splice = False  # the child would only repeat the miss
    return _detect_in_worker(
        parsed_files,
        git_meta_map,
        window_tokens,
        min_lines,
        limits,
        cache_dir,
        changed_files,
        splice,
        stop,
    )


class CloneScanAhead:
    """A full isolated scan already running, for a health pass that starts later.

    Whoever starts one calls :meth:`stop` when the run ends, however it ends:
    no worker outlives the run that asked for it.
    """

    def __init__(
        self,
        parsed_files: list[Any],
        git_meta_map: dict[str, dict[str, Any]] | None,
        cache_dir: Path | None,
    ) -> None:
        self._stop = ScanStop()
        self._thread = ThreadPoolExecutor(1, thread_name_prefix="clone-scan")
        self._scan = partial(
            detect_clones_with_isolation,
            parsed_files,
            git_meta_map,
            cache_dir=cache_dir,
            isolation_file_threshold=0,  # whoever starts one asked :func:`runs_apart`
            stop=self._stop,
        )
        self._report = self._thread.submit(self._scan)

    def report(self) -> DuplicationReport:
        """The scan's report once it is done.

        One that failed is made again: beside the checkpoint a worker can run
        out of memory that is free by now. :meth:`stop` ends that one too, or keeps
        it from starting.
        """
        try:
            return self._report.result()
        except Exception as exc:
            if self._stop.asked:
                raise
            log.warning("clone_scan_ahead_failed", error=str(exc))
        return self._thread.submit(self._scan).result()

    def stop(self) -> None:
        """End the scan if it still runs, and wait until its worker is gone."""
        self._stop()
        self._thread.shutdown(wait=True)


def _detect_in_worker(
    parsed_files: list[Any],
    git_meta_map: dict[str, dict[str, Any]] | None,
    window_tokens: int,
    min_lines: int,
    limits: DuplicationLimits | None,
    cache_dir: Path | None,
    changed_files: set[str] | None,
    splice: bool,
    stop: ScanStop | None = None,
) -> DuplicationReport:
    """Run :func:`detect_clones` in a spawned interpreter and return its report."""
    files = [
        (
            pf.file_info.path,
            str(pf.file_info.abs_path),
            pf.file_info.language,
            getattr(pf.file_info, "is_test", None),
        )
        for pf in parsed_files
    ]
    # Clone weighting only reads this field. Avoid serializing the much larger
    # Git metadata records into the worker.
    compact_git_meta = {
        path: {"co_change_partners_json": meta.get("co_change_partners_json")}
        for path, meta in (git_meta_map or {}).items()
        if meta.get("co_change_partners_json")
    }

    context = spawn_context()
    receiver, sender = context.Pipe(duplex=False)
    inbox, outbox = context.Pipe(duplex=False)
    # Small arguments only. ``start`` writes them into a pipe whose other end this
    # process holds too, so with more than the pipe takes it would wait for ever on a
    # worker that died; the inputs follow on a pipe that breaks with the worker.
    process = context.Process(
        target=_worker,
        args=(
            sender,
            inbox,
            window_tokens,
            min_lines,
            limits,
            cache_dir,
            splice,
        ),
        name="repowise-duplication",
    )
    try:
        process.start()
    except BaseException:
        for end in (receiver, sender, inbox, outbox):
            end.close()
        raise
    sender.close()
    inbox.close()
    # A thread, as a worker that lives but does not read blocks the write.
    feeder = threading.Thread(
        target=_send_inputs,
        args=(outbox, _input_messages(files, compact_git_meta, changed_files)),
        name="clone-scan-inputs",
        daemon=True,
    )

    try:
        if stop is not None:
            stop.watch(process)
        answer = _next_answer(receiver, process, stop)
        if answer is None:  # not before: until a worker takes it, Windows holds its end open here
            feeder.start()
            answer = _next_answer(receiver, process, stop)
        succeeded, result = answer
        process.join()
        if not succeeded:
            raise RuntimeError(f"duplication worker failed:\n{result}")
        return result
    finally:
        receiver.close()
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join()
        if feeder.ident is None:
            outbox.close()
        else:
            feeder.join(timeout=5)  # its pipe broke with the worker


def _next_answer(receiver: Any, process: Any, stop: ScanStop | None) -> Any:
    """What the worker sends next: ``None`` once it can read its inputs, then its report."""
    while not _answered(receiver):
        check_cancelled()
        if stop is not None and stop.asked:
            raise RuntimeError("duplication scan stopped")
        # It can have sent its report and ended since the poll.
        if not process.is_alive() and not _answered(receiver, 0):
            process.join()
            raise RuntimeError(
                f"duplication worker exited without a result (exit code {process.exitcode})"
            )
    try:
        return receiver.recv()
    except (EOFError, OSError) as exc:
        process.join(timeout=5)
        raise RuntimeError(
            f"duplication worker exited without a result (exit code {process.exitcode})"
        ) from exc


def _answered(receiver: Any, timeout: float = 0.1) -> bool:
    """Whether the worker sent its report, or closed its end, which ``recv`` tells apart."""
    try:
        return receiver.poll(timeout)
    except OSError:  # Windows raises for a closed end
        return True
