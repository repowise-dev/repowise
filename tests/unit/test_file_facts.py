"""Per-file facts: what a second run reuses, and what makes it start cold."""

from __future__ import annotations

import os
import pickle
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from repowise.core.file_facts import FileFacts, fact_fingerprint, text_digest

NAME = "sample_facts.pkl"


def _run(root: Path | None, facts: dict, fingerprint: str | None = "code-1") -> list:
    """Look *facts* up in a new run; return the keys it had to compute."""
    store: FileFacts = FileFacts(root, NAME, fingerprint)
    computed = []
    for key, value in facts.items():
        got = store.fact(key, lambda k=key, v=value: computed.append(k) or v)
        assert got == value
    store.save()
    return computed


def test_a_second_run_computes_only_what_changed(tmp_path: Path) -> None:
    assert _run(tmp_path, {"a": 1, "b": None}) == ["a", "b"]
    assert _run(tmp_path, {"a": 1, "b": None, "c": 3}) == ["c"]


def test_a_fact_no_run_used_is_dropped(tmp_path: Path) -> None:
    _run(tmp_path, {"a": 1, "b": 2})
    _run(tmp_path, {"a": 1})
    assert _run(tmp_path, {"a": 1, "b": 2}) == ["b"]


def test_a_run_that_changed_nothing_leaves_the_file(tmp_path: Path) -> None:
    _run(tmp_path, {"a": 1})
    before = (tmp_path / NAME).stat().st_mtime_ns
    _run(tmp_path, {"a": 1})
    assert (tmp_path / NAME).stat().st_mtime_ns == before


def test_other_code_or_an_unsealed_file_starts_cold(tmp_path: Path) -> None:
    _run(tmp_path, {"a": 1})
    assert _run(tmp_path, {"a": 1}, "code-2") == ["a"]
    (tmp_path / NAME).write_bytes(pickle.dumps({"fingerprint": "code-2", "entries": {"a": 9}}))
    assert _run(tmp_path, {"a": 1}, "code-2") == ["a"]


def test_no_place_or_no_fingerprint_keeps_nothing(tmp_path: Path) -> None:
    assert _run(None, {"a": 1}) == ["a"]
    assert _run(tmp_path, {"a": 1}, None) == ["a"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("broken", ["dump", "replace"])
def test_a_failed_write_costs_only_the_cache(tmp_path: Path, monkeypatch, broken: str) -> None:
    """A full disk or a locked file: the run goes on and the old file stays whole."""
    _run(tmp_path, {"a": 1})

    def no_space(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(pickle if broken == "dump" else os, broken, no_space)
        assert _run(tmp_path, {"a": 1, "b": 2}) == ["b"]
    assert [p.name for p in tmp_path.iterdir()] == [NAME]
    assert _run(tmp_path, {"a": 1, "b": 2}) == ["b"]


def test_two_runs_writing_at_once_leave_one_whole_file(tmp_path: Path) -> None:
    runs = [{f"{run}-{i}": i for i in range(300)} for run in range(4)]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda facts: _run(tmp_path, facts), runs * 5))
    assert [p.name for p in tmp_path.iterdir()] == [NAME]
    assert FileFacts(tmp_path, NAME, "code-1")._stored in runs


def test_a_text_and_its_bytes_have_the_stored_key() -> None:
    # Pinned: another value would orphan every key already on disk.
    assert text_digest("caf\u00e9") == text_digest("caf\u00e9".encode())
    assert text_digest("caf\u00e9").hex() == "f424452a9673918c6f09b0cdd35b20be8e6ae7d7"
    assert text_digest("\ud800") == text_digest(b"\xed\xa0\x80")


def test_the_fingerprint_follows_the_named_sources() -> None:
    assert (
        fact_fingerprint("ids.py") == fact_fingerprint("ids.py") != fact_fingerprint("pyparse.py")
    )
    assert fact_fingerprint("no_such_module.py") is None
