"""Per-file facts: what a second run reuses, and what makes it start cold."""

from __future__ import annotations

import pickle
from pathlib import Path

from repowise.core.file_facts import FileFacts, fact_fingerprint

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


def test_the_fingerprint_follows_the_named_sources() -> None:
    assert (
        fact_fingerprint("ids.py") == fact_fingerprint("ids.py") != fact_fingerprint("pyparse.py")
    )
    assert fact_fingerprint("no_such_module.py") is None
