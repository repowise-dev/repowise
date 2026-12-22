"""The health phase's closing line names each average's population."""

from __future__ import annotations

from types import SimpleNamespace

from repowise.core.pipeline.phases.analysis import _health_summary


def _report(**kpis):
    return SimpleNamespace(findings=[object()] * 3, metrics=[], kpis=kpis)


def test_production_average_sits_beside_the_worst_when_populations_differ() -> None:
    # A large vendored library pulls the all-files average below the worst
    # production file. The line must not read "avg 5.29 · worst 7.45" alone.
    line = _health_summary(
        _report(
            average_health=5.29,
            production_average=9.39,
            production_file_count=107,
            file_count=118,
            worst_performer_score=7.45,
        ),
        {},
    )
    assert (
        line
        == "→ 3 health findings · code health 5.29/10 · production code 9.39/10 · worst 7.45/10"
    )


def test_one_average_when_every_scored_file_is_production() -> None:
    line = _health_summary(
        _report(
            average_health=8.1,
            production_average=8.1,
            production_file_count=10,
            file_count=10,
            worst_performer_score=6.0,
        ),
        {"src/a.py": {"is_hotspot": True}},
    )
    assert line == "→ 3 health findings · code health 8.1/10 · worst 6.0/10 · 1 hotspots"


def test_no_worst_without_a_production_file() -> None:
    line = _health_summary(
        _report(average_health=7.0, production_average=None, production_file_count=0, file_count=4),
        {},
    )
    assert line == "→ 3 health findings · code health 7.0/10"


def test_no_figure_when_no_file_was_scored() -> None:
    line = _health_summary(
        _report(
            average_health=None, production_average=None, production_file_count=0, file_count=0
        ),
        {},
    )
    assert line == "→ 3 health findings"
