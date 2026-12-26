"""The statement sites read in a process beside an update store what the update's own
read would, and whatever goes wrong in that process leaves the read to the update."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.persistence.crud.statement_sites import (
    list_statement_sites,
    stored_sites_stamp,
)
from repowise.core.pipeline.incremental import end_sites
from repowise.core.workspace import sites_ahead, statement_sites
from repowise.core.workspace.sites_ahead import SiteInputs, SitesAhead, worth_a_process
from repowise.core.workspace.statement_sites import read_ahead, refresh_statement_sites

from ._repo_index import make_repo_index

_CLIENT = """\
async def purge(client, edge):
    await client.table("pages").delete().lte("path", edge).execute()
"""


def _held(repo: Path) -> dict[str, bytes | None]:
    return {p.relative_to(repo).as_posix(): p.read_bytes() for p in sorted(repo.glob("*.py"))}


@pytest.fixture
async def stored(tmp_path: Path, monkeypatch):
    """A repository whose sites are stored, and where any read is worth a process."""
    repo = tmp_path / "svc"
    repo.mkdir()
    (repo / "db.py").write_text(_CLIENT)
    index = await make_repo_index(repo, {})
    session, repo_id = index.session, index.repo_id
    await refresh_statement_sites(session, repo_id, repo, held=_held(repo))
    monkeypatch.setattr(sites_ahead, "_WORTH_BYTES", 1)
    monkeypatch.setattr(sites_ahead, "available_memory_bytes", lambda: 4 << 30)
    monkeypatch.setattr(sites_ahead.os, "cpu_count", lambda: 2)
    yield SimpleNamespace(repo=repo, session=session, repo_id=repo_id)
    await index.close()


async def _begin(stored, changed: list[str]) -> SitesAhead | None:
    return await read_ahead(
        stored.session,
        stored.repo_id,
        stored.repo,
        changed_paths=changed,
        held=_held(stored.repo),
        calls=(),
        graph=None,
    )


async def _refresh(stored, ahead: SitesAhead | None = None) -> tuple[list, tuple]:
    await refresh_statement_sites(
        stored.session,
        stored.repo_id,
        stored.repo,
        changed_paths=["db.py"],
        held=_held(stored.repo),
        ahead=ahead,
    )
    return (
        await list_statement_sites(stored.session, stored.repo_id),
        await stored_sites_stamp(stored.session, stored.repo_id),
    )


def _own_reads(monkeypatch) -> list[int]:
    """Counts the reads this process does itself."""
    read, done = statement_sites.read_sites, []
    monkeypatch.setattr(
        statement_sites, "read_sites", lambda *args: (done.append(1), read(*args))[1]
    )
    return done


async def test_the_process_answers_what_the_update_would_read(stored, monkeypatch) -> None:
    (stored.repo / "db.py").write_text(_CLIENT.replace("pages", "chunks"))
    own = _own_reads(monkeypatch)

    ahead = await _begin(stored, ["db.py"])
    assert ahead is not None
    beside = await _refresh(stored, ahead)
    assert own == []
    assert {site.name for site in beside[0]} == {"chunks"}

    assert await _refresh(stored) == beside
    assert own == [1]


async def test_a_file_that_moved_since_is_read_by_the_update(stored, monkeypatch) -> None:
    own = _own_reads(monkeypatch)
    ahead = await _begin(stored, ["db.py"])
    (stored.repo / "db.py").write_text(_CLIENT.replace("pages", "chunks"))
    sites, _stamp = await _refresh(stored, ahead)
    assert own == [1]
    assert {site.name for site in sites} == {"chunks"}


async def test_a_killed_or_late_process_leaves_the_read_to_the_update(stored, monkeypatch) -> None:
    own = _own_reads(monkeypatch)
    expected = await _refresh(stored)

    ahead = await _begin(stored, ["db.py"])
    ahead.stop()
    assert await _refresh(stored, ahead) == expected

    monkeypatch.setattr(sites_ahead, "_LATE_S", 0)
    ahead = await _begin(stored, ["db.py"])
    assert await _refresh(stored, ahead) == expected
    assert own == [1, 1, 1]


async def test_a_reader_that_gave_up_is_not_an_answer(stored) -> None:
    ahead = await _begin(stored, ["db.py"])
    given = SiteInputs({}, {}, {}, 1000)
    ahead._digest = given.digest()
    ahead._answer = asyncio.Future()
    ahead._answer.set_result(([], {"given_up": ["python"], "unread": {}}))
    assert await ahead.take(given) is None


async def test_a_file_the_process_could_not_read_is_left_to_the_update(stored, monkeypatch) -> None:
    own = _own_reads(monkeypatch)
    (stored.repo / "db.py").write_text(_CLIENT + "def broken(:\n")
    await _refresh(stored, await _begin(stored, ["db.py"]))
    assert own == [1]
    # The next answer would be no use either: no process until all files read again.
    assert await _begin(stored, ["db.py"]) is None


async def test_the_process_reads_as_deep_as_the_run(stored, monkeypatch) -> None:
    """The parser raises the run's recursion limit, which a new process starts without."""
    branches = "".join(f"    elif edge == {n}:\n        pass\n" for n in range(700))
    (stored.repo / "db.py").write_text(_CLIENT + "    if edge:\n        pass\n" + branches)
    own = _own_reads(monkeypatch)
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(5000)
    try:
        sites, _stamp = await _refresh(stored, await _begin(stored, ["db.py"]))
    finally:
        sys.setrecursionlimit(limit)
    assert own == []
    assert {site.name for site in sites} == {"pages"}


async def test_no_process_for_a_read_that_will_not_run_or_is_short(stored, monkeypatch) -> None:
    (stored.repo / "notes.md").write_text("notes")
    assert await _begin(stored, ["notes.md"]) is None
    monkeypatch.setattr(sites_ahead, "_WORTH_BYTES", 1_000_000)
    assert await _begin(stored, ["db.py"]) is None


def test_worth_a_process(monkeypatch) -> None:
    source = {"a.py": sites_ahead._WORTH_BYTES, "large.json": 1 << 30}
    monkeypatch.setattr(sites_ahead.os, "cpu_count", lambda: 2)
    monkeypatch.setattr(sites_ahead, "available_memory_bytes", lambda: 4 << 30)
    assert worth_a_process(source, ["a.py", "gone.py"])
    assert not worth_a_process(source, ["gone.py"])
    for free in (1 << 30, None):
        monkeypatch.setattr(sites_ahead, "available_memory_bytes", lambda free=free: free)
        assert not worth_a_process(source, ["a.py"])
    monkeypatch.setattr(sites_ahead, "available_memory_bytes", lambda: 4 << 30)
    monkeypatch.setattr(sites_ahead.os, "cpu_count", lambda: 1)
    assert not worth_a_process(source, ["a.py"])


async def test_end_sites_ends_the_process(stored) -> None:
    ahead = await _begin(stored, ["db.py"])
    builder = SimpleNamespace(sites_ahead=ahead)
    end_sites(builder)
    assert builder.sites_ahead is None
    assert not ahead._process.is_alive()
    end_sites(builder)
    end_sites(None)


async def test_the_process_ends_with_its_answer(stored) -> None:
    ahead = await _begin(stored, ["db.py"])
    ahead._answer.result(timeout=60)
    ahead._process.join(timeout=30)
    assert not ahead._process.is_alive()
    sites, _stamp = await _refresh(stored, ahead)
    assert {site.name for site in sites} == {"pages"}


_MUCH = {f"m{n}.py": "x = 1\n" * 20_000 for n in range(100)}


@pytest.mark.parametrize("after_s", [0, 1.0])
def test_a_process_killed_while_it_is_handed_the_files_reads_as_failed(after_s) -> None:
    ahead = SitesAhead(SiteInputs(_MUCH, {}, {}, 1000))
    time.sleep(after_s)
    ahead.stop()
    assert ahead._answer.exception(timeout=30) is not None


_KILLED_RUN = """
import os, time
from repowise.core.workspace.sites_ahead import SiteInputs, SitesAhead
ahead = SitesAhead(SiteInputs({f"m{n}.py": "x = 1\\n" * 20_000 for n in range(300)}, {}, {}, 1000))
time.sleep(1)
print(ahead._process.pid, ahead._answer.done(), flush=True)
os._exit(1)
"""


def test_the_process_does_not_outlive_a_killed_run() -> None:
    # The process shares the pipe of the output: `run` returns once both are gone.
    run = subprocess.run(
        [sys.executable, "-c", _KILLED_RUN], capture_output=True, text=True, timeout=60
    )
    assert run.stdout.split()[1] == "False"


def test_the_digest_sees_every_input_and_the_order_of_files() -> None:
    calls = {("a.py", 3): frozenset({"b.py::f"})}
    base = SiteInputs({"a.py": "x", "b.py": "y"}, calls, {"a.py": "test"}, 1000)
    assert base.digest() == base._replace(texts=dict(base.texts)).digest()
    others = [
        base._replace(texts={"b.py": "y", "a.py": "x"}),
        base._replace(texts={"a.py": "x", "b.py": "z"}),
        base._replace(graph={("a.py", 4): calls["a.py", 3]}),
        base._replace(origins={"b.py": "test"}),
        base._replace(depth=5000),
    ]
    assert len({given.digest() for given in (base, *others)}) == 6
