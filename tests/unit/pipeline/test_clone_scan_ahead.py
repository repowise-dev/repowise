"""The clone scan started beside the index checkpoint ends with its run, and changes no result."""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.analysis.health import HealthAnalyzer
from repowise.core.analysis.health.duplication import DuplicationReport, detect_clones, isolation
from repowise.core.analysis.health.duplication.isolation import CloneScanAhead
from repowise.core.ingestion.git_indexer import indexer
from repowise.core.pipeline import run_pipeline
from repowise.core.pipeline._run import analysis as analysis_phase
from repowise.core.pipeline._run import index as index_phase
from repowise.core.pipeline.phases.analysis import start_clone_scan


@pytest.fixture
def files(tmp_path: Path) -> list[SimpleNamespace]:
    """Two files holding the same thirty statements."""
    body = "\n".join(f"value_{i} = source_{i} + other_{i} * 2" for i in range(30))
    out = []
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text(body)
        info = SimpleNamespace(path=name, abs_path=str(tmp_path / name), language="python")
        out.append(SimpleNamespace(file_info=info))
    return out


def _replace_worker(monkeypatch, target, *args) -> list:
    """Run *target* in place of the scan's worker; returns the processes started."""
    real = multiprocessing.get_context("spawn")
    started: list = []

    def pipe(duplex):
        receiver, sender = real.Pipe(duplex)
        # *target* never gets the sender, so it stays open here instead.
        return receiver, SimpleNamespace(open=sender, send=sender.send, close=lambda: None)

    def process(**_kwargs):
        started.append(real.Process(target=target, args=args))
        return started[-1]

    context = SimpleNamespace(Pipe=pipe, Process=process)
    monkeypatch.setattr(isolation, "spawn_context", lambda: context)
    return started


def _pairs(report) -> list[tuple]:
    return sorted((p.file_a, p.file_b, p.a_start_line, p.a_end_line) for p in report.pairs)


def _clone_pass(files, scan: CloneScanAhead):
    from repowise.core.analysis.health.file_evaluator import _RunConfig

    analyzer = HealthAnalyzer(None, parsed_files=files, clone_scan=scan)
    return analyzer._duplication(_RunConfig.read(None), None, None)


def test_the_health_pass_reads_the_scan_already_running(tmp_path, files, monkeypatch) -> None:
    scan = CloneScanAhead(files, {}, tmp_path / ".repowise")
    monkeypatch.setattr(
        "repowise.core.analysis.health.engine.detect_clones",
        lambda *_a, **_k: pytest.fail("scanned twice"),
    )
    try:
        assert _pairs(_clone_pass(files, scan)) == _pairs(detect_clones(files)) != []
    finally:
        scan.stop()


def _wait_until_running(started: list) -> None:
    deadline = time.monotonic() + 30
    while not (started and started[0].is_alive()) and time.monotonic() < deadline:
        time.sleep(0.01)


def _die(*_args) -> None:
    os._exit(3)


def _failed_scan(files, monkeypatch) -> CloneScanAhead:
    """A scan whose worker died; the next worker is a real one."""
    with monkeypatch.context() as patch:
        patch.setattr(isolation, "_worker", _die)
        scan = CloneScanAhead(files, {}, None)
        assert isinstance(scan._report.exception(60), RuntimeError)
    return scan


def test_a_scan_whose_worker_dies_is_made_again(files, monkeypatch) -> None:
    scan = _failed_scan(files, monkeypatch)
    assert _pairs(_clone_pass(files, scan)) == _pairs(detect_clones(files)) != []


def test_a_second_scan_that_fails_too_leaves_an_empty_report(files, monkeypatch) -> None:
    started = _replace_worker(monkeypatch, os._exit, 3)
    assert _clone_pass(files, CloneScanAhead(files, {}, None)).pairs == []
    assert len(started) == 2


def test_a_stopped_scan_is_not_made_again(files, monkeypatch) -> None:
    started = _replace_worker(monkeypatch, time.sleep, 600)
    scan = CloneScanAhead(files, {}, None)
    scan.stop()
    assert _clone_pass(files, scan).pairs == []
    assert len(started) == 1


def test_a_stop_that_comes_after_the_failure_starts_no_second_scan(files, monkeypatch) -> None:
    scan = _failed_scan(files, monkeypatch)
    started = _replace_worker(monkeypatch, time.sleep, 600)
    monkeypatch.setattr(isolation.log, "warning", lambda *_a, **_k: scan.stop())
    assert _clone_pass(files, scan).pairs == []
    assert started == []


def test_a_stop_ends_the_second_scan(files, monkeypatch) -> None:
    scan = _failed_scan(files, monkeypatch)
    started = _replace_worker(monkeypatch, time.sleep, 600)
    with ThreadPoolExecutor(1) as health_pass:
        report = health_pass.submit(scan.report)
        _wait_until_running(started)
        scan.stop()
        assert not started[0].is_alive()
        with pytest.raises(RuntimeError, match="stopped"):
            report.result(30)


def test_a_scan_past_its_time_limit_reports_and_is_not_made_again(files, monkeypatch) -> None:
    scan = CloneScanAhead(files, {}, None)
    scan.stop()
    late = DuplicationReport(diagnostics={"timed_out": True})
    monkeypatch.setattr(scan, "_report", SimpleNamespace(result=lambda: late))
    monkeypatch.setattr(scan, "_scan", lambda: pytest.fail("scanned twice"))
    assert _clone_pass(files, scan) is late


def test_stopping_a_scan_ends_its_worker(files, monkeypatch) -> None:
    started = _replace_worker(monkeypatch, time.sleep, 600)
    scan = CloneScanAhead(files, {}, None)
    _wait_until_running(started)
    scan.stop()
    assert not started[0].is_alive()
    with pytest.raises(RuntimeError, match="stopped"):
        scan.report()


def _stall_after_sending(sender, *_args) -> None:
    sender.send((True, None))
    time.sleep(600)


def test_stopping_ends_a_worker_that_stalls_after_its_report(files, monkeypatch) -> None:
    reported = threading.Event()
    real = multiprocessing.get_context("spawn")
    pipes: list = []

    def pipe(duplex):
        receiver, sender = real.Pipe(duplex)
        pipes.append(receiver)
        if len(pipes) > 1:  # the inputs
            return receiver, sender

        def recv():
            answer = receiver.recv()
            reported.set()
            return answer

        return SimpleNamespace(poll=receiver.poll, recv=recv, close=receiver.close), sender

    context = SimpleNamespace(Pipe=pipe, Process=real.Process)
    monkeypatch.setattr(isolation, "spawn_context", lambda: context)
    monkeypatch.setattr(isolation, "_worker", _stall_after_sending)
    scan = CloneScanAhead(files, {}, None)
    assert reported.wait(60)
    before = time.monotonic()
    scan.stop()
    assert time.monotonic() - before < 30


def test_a_stop_that_comes_while_the_worker_starts_kills_it() -> None:
    killed: list[bool] = []
    stop = isolation.ScanStop()
    stop()
    stop.watch(SimpleNamespace(kill=lambda: killed.append(True)))
    assert killed == [True]


def test_switching_clones_off_stops_the_scan_before_its_caches_go(
    tmp_path, files, monkeypatch
) -> None:
    from repowise.core.analysis.health.file_evaluator import _RunConfig

    calls: list[str] = []
    monkeypatch.setattr(
        "repowise.core.analysis.health.engine.drop_clone_caches", lambda _dir: calls.append("drop")
    )
    analyzer = HealthAnalyzer(
        None,
        parsed_files=files,
        duplication_cache_dir=tmp_path,
        clone_scan=SimpleNamespace(stop=lambda: calls.append("stop")),
    )
    off = replace(
        _RunConfig.read(None), disabled=frozenset({"dry_violation"}), duplication_enabled=False
    )
    assert analyzer._duplication(off, None, None).pairs == []
    assert calls == ["stop", "drop"]


@pytest.fixture
def scans(monkeypatch) -> list[int]:
    """The file count of every scan started ahead; none really runs."""
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    monkeypatch.setattr(os, "process_cpu_count", lambda: 4, raising=False)
    monkeypatch.setattr(indexer, "_available_memory_bytes", lambda: 8 << 30)
    started: list[int] = []
    monkeypatch.setattr(
        CloneScanAhead, "__init__", lambda _self, files, *_a: started.append(len(files))
    )
    return started


def _parsed(count: int) -> list[SimpleNamespace]:
    return [SimpleNamespace(file_info=SimpleNamespace(path=f"f{i}.py")) for i in range(count)]


def test_a_repo_that_isolates_its_scan_starts_it_ahead(tmp_path, scans) -> None:
    assert start_clone_scan(tmp_path, _parsed(1000), {}) is not None
    assert start_clone_scan(tmp_path, _parsed(999), {}) is None
    assert scans == [1000]


def test_one_core_keeps_the_scan_in_the_health_pass(tmp_path, scans, monkeypatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 1)
    monkeypatch.setattr(os, "process_cpu_count", lambda: 1, raising=False)
    assert start_clone_scan(tmp_path, _parsed(1000), {}) is None


def test_low_memory_keeps_the_scan_in_the_health_pass(tmp_path, scans, monkeypatch) -> None:
    monkeypatch.setattr(indexer, "_available_memory_bytes", lambda: 600 << 20)
    assert start_clone_scan(tmp_path, _parsed(1000), {}) is None


def test_a_repo_that_disables_clones_starts_no_scan(tmp_path, scans) -> None:
    (tmp_path / ".repowise").mkdir()
    rules = {"disabled_biomarkers": ["dry_violation"]}
    (tmp_path / ".repowise" / "health-rules.json").write_text(json.dumps(rules))
    assert start_clone_scan(tmp_path, _parsed(1000), {}) is None
    assert scans == []


@pytest.mark.parametrize(
    ("resumed", "order"), [(False, ["scan", "checkpoint"]), (True, [])], ids=["fresh", "resumed"]
)
def test_the_scan_starts_before_the_checkpoint_of_a_computed_index(
    resumed, order, monkeypatch
) -> None:
    calls: list[str] = []

    async def checkpoint(**_kwargs) -> None:
        calls.append("checkpoint")

    async def answers(value, *_args) -> object:
        return value

    monkeypatch.setattr(index_phase, "emit_stage", lambda *_a: None)
    monkeypatch.setattr(index_phase, "_emit_index_summary", lambda _run: None)
    monkeypatch.setattr(index_phase, "_rehydrate_index", lambda _run: answers(resumed))
    monkeypatch.setattr(index_phase, "_compute_index", lambda _run: answers(None))
    monkeypatch.setattr(index_phase, "_extract_external_systems", lambda _run: answers([]))
    monkeypatch.setattr(index_phase, "start_clone_scan", lambda *_a: calls.append("scan"))
    run = SimpleNamespace(
        progress=None,
        limits_files=False,
        resume_controller=SimpleNamespace(checkpoint_index=checkpoint),
        **dict.fromkeys(
            ("repo_path", "parsed_files", "git_meta_map", "graph_builder", "git_metadata_list",
             "git_summary", "source_map")
        ),
    )  # fmt: skip
    asyncio.run(index_phase.run_index_phase(run))
    assert calls == order


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError, KeyboardInterrupt])
def test_a_run_that_ends_early_stops_its_scan(tmp_path, monkeypatch, error) -> None:
    stopped: list[bool] = []

    async def index(run) -> None:
        run.clone_scan = SimpleNamespace(stop=lambda: stopped.append(True))

    async def analysis(_run) -> None:
        raise error

    monkeypatch.setattr(index_phase, "run_index_phase", index)
    monkeypatch.setattr(analysis_phase, "run_analysis_phase", analysis)

    async def pipeline() -> None:
        with pytest.raises(error):
            await run_pipeline(tmp_path)

    asyncio.run(pipeline())
    assert stopped == [True]


class _Controller:
    """A resume controller that skips nothing and stores nothing."""

    index_persisted = analysis_persisted = False

    async def can_skip(self, _phase) -> bool:
        return False

    async def _store(self, *_args, **_kwargs) -> None:
        return None

    checkpoint_index = checkpoint_analysis = _store


def test_a_run_finds_the_same_clones_either_way(tmp_path, files, monkeypatch) -> None:
    async def duplicated(controller) -> dict[str, float]:
        result = await run_pipeline(tmp_path, resume_controller=controller)
        return {m.file_path: m.duplication_pct for m in result.health_report.metrics}

    read: list[int] = []
    real = CloneScanAhead.report

    def report(self):
        read.append(1)
        return real(self)

    monkeypatch.setattr(CloneScanAhead, "report", report)
    monkeypatch.setattr(isolation, "runs_apart", lambda files, threshold=1: files >= threshold)
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    monkeypatch.setattr(os, "process_cpu_count", lambda: 4, raising=False)
    monkeypatch.setattr(indexer, "_available_memory_bytes", lambda: 8 << 30)
    ahead = asyncio.run(duplicated(_Controller()))
    assert read == [1]
    assert ahead == asyncio.run(duplicated(None))
    assert ahead["a.py"] > 0
    assert read == [1]
