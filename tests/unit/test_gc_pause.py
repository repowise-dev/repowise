"""The pause of the cyclic garbage collector during one large build."""

from __future__ import annotations

import asyncio
import gc
from unittest.mock import Mock

import pytest

from repowise.core.gc_pause import cyclic_gc_paused, full_gc_spaced


def test_cyclic_gc_pause_nests_and_keeps_a_disabled_collector_disabled() -> None:
    assert gc.isenabled()
    with cyclic_gc_paused():
        assert not gc.isenabled()
        with cyclic_gc_paused():
            assert not gc.isenabled()
        assert not gc.isenabled()
    assert gc.isenabled()

    gc.disable()
    try:
        with cyclic_gc_paused():
            pass
        assert not gc.isenabled()
    finally:
        gc.enable()


def test_cyclic_gc_pause_ends_with_the_request_that_started_it() -> None:
    first, second = cyclic_gc_paused(), cyclic_gc_paused()
    first.__enter__()
    second.__enter__()
    assert not gc.isenabled()
    # The first request ends while the second is still building: the
    # collector comes back now, not when the overlap finally drains.
    first.__exit__(None, None, None)
    assert gc.isenabled()
    second.__exit__(None, None, None)
    assert gc.isenabled()


def test_cyclic_gc_pause_ends_when_the_build_fails() -> None:
    with pytest.raises(RuntimeError), cyclic_gc_paused(), cyclic_gc_paused():
        raise RuntimeError
    assert gc.isenabled()
    with cyclic_gc_paused():
        assert not gc.isenabled()  # the failed one left nothing held
    assert gc.isenabled()


@pytest.fixture
def full_limit():
    """Reads the limit for full passes, 10 when the test starts."""
    before = gc.get_threshold()
    gc.set_threshold(700, 10, 10)
    if gc.get_threshold()[2] != 10:
        gc.set_threshold(*before)
        pytest.skip("this Python ignores the limit for full passes")
    yield lambda: gc.get_threshold()[2]
    gc.set_threshold(*before)


def test_full_gc_spacing_moves_only_the_full_limit(full_limit) -> None:
    with full_gc_spaced():
        assert gc.get_threshold() == (700, 10, 1_000)
    assert gc.get_threshold() == (700, 10, 10)


def test_overlapping_updates_restore_the_limit_when_the_last_one_ends(full_limit) -> None:
    first, second = full_gc_spaced(), full_gc_spaced()
    first.__enter__()
    second.__enter__()
    first.__exit__(None, None, None)
    assert full_limit() == 1_000
    second.__exit__(None, None, None)
    assert full_limit() == 10


def test_full_gc_spacing_ends_when_the_update_fails(full_limit) -> None:
    with full_gc_spaced():
        with pytest.raises(RuntimeError), full_gc_spaced():
            raise RuntimeError
        assert full_limit() == 1_000
    assert full_limit() == 10


def test_full_gc_spacing_and_the_pause_nest_either_way(full_limit) -> None:
    with full_gc_spaced():
        with cyclic_gc_paused():
            assert not gc.isenabled()
        assert gc.isenabled()
        assert full_limit() == 1_000
    with cyclic_gc_paused():
        with full_gc_spaced():
            assert full_limit() == 1_000
        assert not gc.isenabled()
    assert gc.isenabled()
    assert full_limit() == 10


def test_full_gc_spacing_leaves_a_rarer_setting_alone(full_limit) -> None:
    gc.set_threshold(700, 10, 5_000)
    with full_gc_spaced():
        assert full_limit() == 5_000
    assert full_limit() == 5_000


def test_both_update_paths_space_full_gc(full_limit, monkeypatch, tmp_path) -> None:
    from repowise.cli.commands.update_cmd import command
    from repowise.core.workspace.update import repo

    seen = []

    def reached(*_args, **_kwargs):
        seen.append(full_limit())
        raise RuntimeError("far enough")

    monkeypatch.setattr(command, "render_changed_files", reached)
    with pytest.raises(RuntimeError, match="far enough"):
        command._apply_update(Mock(), Mock())
    monkeypatch.setattr(repo, "_incremental_repo_update", reached)
    result = asyncio.run(repo._try_incremental_update(tmp_path, {}, "HEAD", None, False))
    assert result == (None, "RuntimeError: far enough")
    assert seen == [1_000, 1_000]
    assert full_limit() == 10
