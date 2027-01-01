"""Large duplication scans release their transient allocator arenas."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.analysis.health.duplication import detect_clones, isolation
from repowise.core.analysis.health.duplication.isolation import (
    detect_clones_with_isolation,
)


@pytest.fixture
def shared_cache_key(monkeypatch):
    """One cache-seal key for this process and the workers it spawns.

    The key is cached per process, so a test that ran earlier on the same
    worker can leave this process sealing with a key that the spawned child,
    which reads the key afresh, does not share.
    """
    from repowise.core import cache_seal

    monkeypatch.setenv("REPOWISE_CACHE_HMAC_KEY", "ab" * 32)
    cache_seal.reset_key_cache_for_tests()
    yield
    cache_seal.reset_key_cache_for_tests()


def _parsed(path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        file_info=SimpleNamespace(
            path=path.name,
            abs_path=str(path),
            language="python",
        )
    )


def _key(report):
    return sorted(
        (
            pair.file_a,
            pair.file_b,
            pair.a_start_line,
            pair.a_end_line,
            pair.b_start_line,
            pair.b_end_line,
        )
        for pair in report.pairs
    )


def test_isolated_detection_matches_in_process(tmp_path: Path):
    body = "\n".join(f"value_{index} = source_{index} + 1" for index in range(30))
    first = tmp_path / "a.py"
    second = tmp_path / "b.py"
    first.write_text(body)
    second.write_text(body)
    parsed = [_parsed(first), _parsed(second)]

    expected = detect_clones(parsed, window_tokens=20, min_lines=4)
    actual = detect_clones_with_isolation(
        parsed,
        window_tokens=20,
        min_lines=4,
        cache_dir=tmp_path / ".repowise",
        isolation_file_threshold=0,
    )

    assert _key(actual) == _key(expected)
    assert actual.duplication_pct == expected.duplication_pct
    assert (tmp_path / ".repowise" / "duplication_cache.pkl").exists()


def test_a_custom_reader_is_honoured_not_ignored(tmp_path: Path):
    """The reader's bytes win over what is on disk.

    The engine routes every health read through a ``SourceReader`` so a pass
    can analyse content that is not the working tree. If the isolation wrapper
    dropped the reader, those callers would silently get working-tree results
    labelled as the revision's.
    """
    body = "\n".join(f"value_{index} = source_{index} + 1" for index in range(30))
    first = tmp_path / "a.py"
    second = tmp_path / "b.py"
    # On disk the two files differ, so a disk read finds no clone at all.
    first.write_text(body)
    second.write_text("unique = 0\n")
    parsed = [_parsed(first), _parsed(second)]

    served = {str(first): body.encode(), str(second): body.encode()}
    report = detect_clones_with_isolation(
        parsed,
        window_tokens=20,
        min_lines=4,
        source_reader=lambda abs_path: served.get(abs_path),
        isolation_file_threshold=0,
    )

    assert report.pairs, "the reader's identical bodies should clone-match"
    assert _key(report) == _key(detect_clones(parsed, window_tokens=20, min_lines=4,
                                             source_reader=lambda p: served.get(p)))


def test_a_custom_reader_stays_in_process(tmp_path: Path, monkeypatch):
    """A non-working-tree reader must not be shipped to a spawned worker.

    It cannot be pickled in the general case, and the one such reader in the
    tree holds every file's bytes, which is the memory the isolation exists to
    avoid moving. Falling back to a disk read in the worker would be wrong
    rather than merely slow, so the whole scan stays here.
    """
    import repowise.core.analysis.health.duplication.isolation as isolation

    def _fail(*args, **kwargs):
        raise AssertionError("a custom reader must not reach the spawned worker")

    monkeypatch.setattr(isolation, "spawn_context", _fail)

    body = "\n".join(f"value_{index} = source_{index} + 1" for index in range(30))
    first = tmp_path / "a.py"
    second = tmp_path / "b.py"
    first.write_text(body)
    second.write_text(body)
    parsed = [_parsed(first), _parsed(second)]

    served = {str(first): body.encode(), str(second): body.encode()}
    report = isolation.detect_clones_with_isolation(
        parsed,
        window_tokens=20,
        min_lines=4,
        source_reader=lambda abs_path: served.get(abs_path),
        isolation_file_threshold=0,
    )
    assert report.pairs


def test_the_default_reader_still_isolates(tmp_path: Path, monkeypatch):
    """The working-tree case keeps the spawn, which is where the win was measured."""
    import repowise.core.analysis.health.duplication.isolation as isolation
    from repowise.core.analysis.health.source_reader import disk_source_reader

    spawned: list[bool] = []
    real = isolation.spawn_context

    def _record(*args, **kwargs):
        spawned.append(True)
        return real(*args, **kwargs)

    monkeypatch.setattr(isolation, "spawn_context", _record)

    body = "\n".join(f"value_{index} = source_{index} + 1" for index in range(30))
    first = tmp_path / "a.py"
    second = tmp_path / "b.py"
    first.write_text(body)
    second.write_text(body)
    parsed = [_parsed(first), _parsed(second)]

    for reader in (None, disk_source_reader):
        spawned.clear()
        report = isolation.detect_clones_with_isolation(
            parsed,
            window_tokens=20,
            min_lines=4,
            source_reader=reader,
            isolation_file_threshold=0,
        )
        assert spawned, f"reader {reader!r} should still take the isolated path"
        assert report.pairs


def test_an_update_splice_stays_in_process_and_matches_a_full_scan(
    tmp_path: Path, monkeypatch, shared_cache_key
):
    """A small update splices the persisted index here, without a worker.

    The spawn costs seconds of interpreter start-up for a splice that reads a
    few files; the report must still equal a from-scratch scan of the new tree.
    """
    import repowise.core.analysis.health.duplication.isolation as isolation

    body = "\n".join(f"value_{index} = source_{index} + 1" for index in range(30))
    files = [tmp_path / name for name in ("a.py", "b.py", "c.py")]
    for path in files:
        path.write_text(body)
    parsed = [_parsed(path) for path in files]
    cache_dir = tmp_path / ".repowise"
    isolation.detect_clones_with_isolation(
        parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir, isolation_file_threshold=0
    )

    def _fail(*args, **kwargs):
        raise AssertionError("a spliceable update must not spawn a worker")

    monkeypatch.setattr(isolation, "spawn_context", _fail)
    files[2].write_text("unique = 0\n")
    report = isolation.detect_clones_with_isolation(
        parsed,
        window_tokens=20,
        min_lines=4,
        cache_dir=cache_dir,
        changed_files={"c.py"},
        isolation_file_threshold=0,
    )

    assert report.diagnostics.get("incremental") is True
    expected = detect_clones(parsed, window_tokens=20, min_lines=4)
    assert _key(report) == _key(expected)
    assert report.duplication_pct == expected.duplication_pct


def _record_spawns(isolation, monkeypatch) -> list[bool]:
    """The ``splice`` argument of every worker spawned, in order."""
    real_get_context = isolation.spawn_context
    splice_args: list[bool] = []

    def _recording_context():
        context = real_get_context()

        class _Context:
            Pipe = staticmethod(context.Pipe)

            @staticmethod
            def Process(*, target, args, name):
                splice_args.append(args[-1])
                return context.Process(target=target, args=args, name=name)

        return _Context()

    monkeypatch.setattr(isolation, "spawn_context", _recording_context)
    return splice_args


def _two_clones(tmp_path: Path) -> list[SimpleNamespace]:
    body = "\n".join(f"value_{index} = source_{index} + 1" for index in range(30))
    paths =[tmp_path / "a.py", tmp_path / "b.py"]
    for path in paths:
        path.write_text(body)
    return [_parsed(path) for path in paths]


def test_an_update_without_a_spliceable_index_still_isolates(
    tmp_path: Path, monkeypatch, shared_cache_key
):
    """A token cache but no pair index: the splice misses here, and the full
    scan runs in the worker, told not to repeat the miss."""
    import repowise.core.analysis.health.duplication.isolation as isolation

    spawns = _record_spawns(isolation, monkeypatch)
    parsed = _two_clones(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    (cache_dir / "duplication_cache.pkl").write_bytes(b"unreadable")

    report = isolation.detect_clones_with_isolation(
        parsed,
        window_tokens=20,
        min_lines=4,
        cache_dir=cache_dir,
        changed_files={"a.py"},
        isolation_file_threshold=0,
    )
    assert spawns == [False]
    assert _key(report) == _key(detect_clones(parsed, window_tokens=20, min_lines=4))


def test_an_update_of_many_files_splices_in_the_worker(
    tmp_path: Path, monkeypatch, shared_cache_key
):
    """Past the bound the pages the splice leaves committed cost more than the spawn."""
    import repowise.core.analysis.health.duplication.isolation as isolation

    parsed = _two_clones(tmp_path)
    cache_dir = tmp_path / ".repowise"
    isolation.detect_clones_with_isolation(
        parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir, isolation_file_threshold=0
    )
    spawns = _record_spawns(isolation, monkeypatch)
    monkeypatch.setattr(isolation, "_IN_PROCESS_SPLICE_MAX_CHANGED", 0)

    report = isolation.detect_clones_with_isolation(
        parsed,
        window_tokens=20,
        min_lines=4,
        cache_dir=cache_dir,
        changed_files={"a.py"},
        isolation_file_threshold=0,
    )
    assert spawns == [True]
    assert report.diagnostics.get("incremental") is True


def test_an_edit_shared_by_too_many_files_runs_the_full_scan(
    tmp_path: Path, monkeypatch, shared_cache_key
):
    import repowise.core.analysis.health.duplication.isolation as isolation

    parsed = _two_clones(tmp_path)
    cache_dir = tmp_path / ".repowise"
    isolation.detect_clones_with_isolation(
        parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir, isolation_file_threshold=0
    )
    spawns = _record_spawns(isolation, monkeypatch)
    monkeypatch.setattr(isolation, "_IN_PROCESS_SPLICE_MAX_READ", 0)

    report = isolation.detect_clones_with_isolation(
        parsed,
        window_tokens=20,
        min_lines=4,
        cache_dir=cache_dir,
        changed_files={"a.py"},
        isolation_file_threshold=0,
    )
    assert spawns == [False]
    assert "incremental" not in report.diagnostics
    assert _key(report) == _key(detect_clones(parsed, window_tokens=20, min_lines=4))


def test_deleted_files_count_against_the_in_process_bounds(
    tmp_path: Path, monkeypatch, shared_cache_key
):
    """Their old entries are loaded to take their windows out."""
    import repowise.core.analysis.health.duplication.isolation as isolation
    from repowise.core.analysis.health.duplication.detector import splice_clones

    parsed = _two_clones(tmp_path)
    gone = [tmp_path / name for name in ("c.py", "d.py")]
    for number, path in enumerate(gone):
        path.write_text("".join(f"total_{number}_{i} += weight_{i}\n" for i in range(30)))
    cache_dir = tmp_path / ".repowise"
    isolation.detect_clones_with_isolation(
        [*parsed, *map(_parsed, gone)],
        window_tokens=20,
        min_lines=4,
        cache_dir=cache_dir,
        isolation_file_threshold=0,
    )
    for path in gone:
        path.unlink()
    update = dict(window_tokens=20, min_lines=4, changed_files={"c.py", "d.py"})

    assert splice_clones(parsed, None, cache_dir, max_entries_read=1, **update) is None

    spawns = _record_spawns(isolation, monkeypatch)
    monkeypatch.setattr(isolation, "_IN_PROCESS_SPLICE_MAX_CHANGED", 1)
    report = isolation.detect_clones_with_isolation(
        parsed, cache_dir=cache_dir, isolation_file_threshold=0, **update
    )
    assert spawns == [True]
    assert report.diagnostics.get("incremental") is True
    assert _key(report) == _key(detect_clones(parsed, window_tokens=20, min_lines=4))


def _many(count: int) -> list[SimpleNamespace]:
    """Far more input than a pipe holds, so sending it has to wait for a reader."""
    return [_parsed(Path(f"folder/with/a/long/name/module_{n}.py")) for n in range(count)]


def _die(*_args) -> None:
    os._exit(7)


def _never_read(sender, *_args) -> None:
    sender.send(None)
    time.sleep(600)


def _die_while_it_is_sent(sender, *_args) -> None:
    sender.send(None)
    time.sleep(1)
    os._exit(7)


def _report_inputs(sender, inbox, *_args) -> None:
    sender.send(None)
    sender.send((True, isolation._receive_inputs(inbox)))


def _no_feeder_left() -> bool:
    return "clone-scan-inputs" not in {thread.name for thread in threading.enumerate()}


@pytest.mark.parametrize("worker", [_die, _die_while_it_is_sent])
def test_a_worker_that_dies_ends_the_scan(monkeypatch, worker):
    monkeypatch.setattr(isolation, "_worker", worker)
    before = time.monotonic()
    with pytest.raises(RuntimeError, match=r"exited without a result \(exit code 7\)"):
        detect_clones_with_isolation(_many(50_000))
    assert time.monotonic() - before < 60
    assert _no_feeder_left()


def test_a_worker_that_dies_before_it_reads_its_arguments_ends_the_scan(monkeypatch):
    """A script without the ``__main__`` guard, or a machine that kills the worker."""
    from multiprocessing import spawn

    monkeypatch.setattr(
        spawn, "get_command_line", lambda **_k: [sys.executable, "-c", "raise SystemExit(7)"]
    )
    before = time.monotonic()
    with pytest.raises(RuntimeError, match=r"exited without a result \(exit code 7\)"):
        detect_clones_with_isolation(_many(50_000))
    assert time.monotonic() - before < 60
    assert _no_feeder_left()


def test_a_report_sent_just_before_the_worker_ends_is_read():
    polls = iter([False, True, True])
    receiver = SimpleNamespace(poll=lambda _timeout: next(polls), recv=lambda: (True, "report"))
    ended = SimpleNamespace(is_alive=lambda: False, join=lambda *_a: None, exitcode=0)
    assert isolation._next_answer(receiver, ended, None) == (True, "report")


@pytest.mark.parametrize("how", ["stopped", "cancelled"])
def test_a_worker_that_never_reads_can_be_ended(monkeypatch, how):
    monkeypatch.setattr(isolation, "_worker", _never_read)
    sending = threading.Event()
    stop = isolation.ScanStop()
    send = isolation._send_inputs
    monkeypatch.setattr(isolation, "_send_inputs", lambda *a: (sending.set(), send(*a)))

    def check_cancelled():
        if how == "cancelled" and sending.is_set():
            raise KeyboardInterrupt

    monkeypatch.setattr(isolation, "check_cancelled", check_cancelled)
    if how == "stopped":
        threading.Thread(target=lambda: (sending.wait(60), stop()), daemon=True).start()
    with pytest.raises(RuntimeError if how == "stopped" else KeyboardInterrupt):
        detect_clones_with_isolation(_many(50_000), stop=stop)
    assert not stop._process.is_alive()
    assert _no_feeder_left()


@pytest.mark.parametrize("changed", [None, {"folder/gone.py"}])
def test_the_worker_gets_every_input_in_order(monkeypatch, changed):
    monkeypatch.setattr(isolation, "_worker", _report_inputs)
    parsed = _many(2_500)
    partners = {pf.file_info.path: {"co_change_partners_json": "[]"} for pf in parsed[::2]}
    files, git_meta, got = detect_clones_with_isolation(
        parsed, {**partners, "no_partners.py": {"churn": 1}}, changed_files=changed
    )
    assert [row[:2] for row in files] == [
        (pf.file_info.path, pf.file_info.abs_path) for pf in parsed
    ]
    assert list(git_meta.items()) == list(partners.items())
    assert got == changed
