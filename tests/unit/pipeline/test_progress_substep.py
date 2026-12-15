"""A long write names its parts on screen, and the screen never breaks the write."""

from __future__ import annotations

import pytest

from repowise.cli.ui.progress import _PHASE_LABELS
from repowise.core.pipeline.progress import substep


class _Display:
    def __init__(self, *, broken: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self._broken = broken

    def on_phase_start(self, phase: str, total: int | None) -> None:
        self.calls.append(("start", phase))
        if self._broken:
            raise RuntimeError("display gone")

    def on_phase_done(self, phase: str) -> None:
        self.calls.append(("done", phase))
        if self._broken:
            raise RuntimeError("display gone")

    def on_phase_failed(self, phase: str) -> None:
        self.calls.append(("failed", phase))


def test_a_part_that_finishes_gets_a_done_row() -> None:
    display = _Display()
    with substep(display, "checkpoint.graph"):
        pass
    assert display.calls == [("start", "checkpoint.graph"), ("done", "checkpoint.graph")]


def test_a_part_that_raises_is_closed_as_failed_and_the_error_goes_on() -> None:
    display = _Display()
    with pytest.raises(ValueError), substep(display, "checkpoint.git"):
        raise ValueError("write failed")
    assert display.calls == [("start", "checkpoint.git"), ("failed", "checkpoint.git")]


def test_a_broken_display_never_breaks_the_write() -> None:
    ran = []
    with substep(_Display(broken=True), "persist.sites"):
        ran.append(True)
    with substep(None, "persist.sites"):
        ran.append(True)
    assert ran == [True, True]


@pytest.mark.parametrize(
    "phase",
    [
        "checkpoint.graph",
        "checkpoint.git",
        "checkpoint.symbols",
        "checkpoint.analysis_rows",
        "persist.sites",
    ],
)
def test_every_part_has_a_sub_step_label(phase: str) -> None:
    assert _PHASE_LABELS[phase].startswith("  ↳ ")
