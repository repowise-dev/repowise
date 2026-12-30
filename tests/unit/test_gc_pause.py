"""The pause of the cyclic garbage collector during one large build."""

from __future__ import annotations

import gc

import pytest

from repowise.core.gc_pause import cyclic_gc_paused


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
