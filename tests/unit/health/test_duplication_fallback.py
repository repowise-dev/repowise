"""A clone search that fails keeps the last one's findings, and a cut one says it is partial."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.core.analysis.health import engine
from repowise.core.analysis.health.duplication.fallback import (
    LAST_SEARCH_CUT,
    SEARCH_CUT,
    SEARCH_FAILED,
    SEARCH_FAILED_KEPT,
)
from repowise.core.analysis.health.duplication.limits import DuplicationLimits
from repowise.core.analysis.health.duplication.token_cache import _CACHE_FILENAME, _DELTA_FILENAME
from repowise.core.analysis.health.engine import HealthAnalyzer
from repowise.core.ingestion import ASTParser, FileTraverser
from repowise.core.pipeline.phases import analysis

_BLOCK = '''
def total_of(orders, rates, limit):
    total = 0
    for order in orders:
        if order.amount > limit and order.kind in rates:
            total += order.amount * rates[order.kind]
        elif order.amount < 0:
            total -= abs(order.amount) * limit
        else:
            total += order.amount
    if total > limit:
        total = limit + (total - limit) * rates["over"]
    while total > 1000 and limit:
        total = total - rates["step"] * limit
    return round(total, 2), len(orders), limit
'''


def _parsed(root: Path) -> list:
    parser = ASTParser()
    return [
        parser.parse_file(info, Path(info.abs_path).read_bytes())
        for info in FileTraverser(root).traverse()
        if info.language == "python"
    ]


def _report(root: Path):
    parsed = _parsed(root)
    return HealthAnalyzer(
        nx.DiGraph(), parsed_files=parsed, duplication_cache_dir=root / ".repowise", repo_root=root
    ).analyze()


def _clones(report) -> set[tuple]:
    return {
        (f.file_path, f.line_start, f.line_end, f.health_impact)
        for f in report.findings
        if f.biomarker_type == "dry_violation"
    }


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for name in ("a", "b", "c"):
        (tmp_path / f"{name}.py").write_text(f"{name.upper()} = 1\n{_BLOCK}", encoding="utf-8")
    return tmp_path


def _fails(monkeypatch) -> None:
    def fails(*_args, **_kwargs):
        raise MemoryError("no room")

    monkeypatch.setattr(engine, "detect_clones", fails)


def test_a_failed_search_keeps_the_last_ones_findings_and_scores(repo, monkeypatch) -> None:
    whole = _report(repo)
    assert {path for path, *_ in _clones(whole)} == {"a.py", "b.py", "c.py"}
    assert whole.clone_note == ""

    _fails(monkeypatch)
    failed = _report(repo)
    assert _clones(failed) == _clones(whole)
    assert [(m.file_path, m.score, m.duplication_pct) for m in failed.metrics] == [
        (m.file_path, m.score, m.duplication_pct) for m in whole.metrics
    ]
    assert failed.clone_note == SEARCH_FAILED_KEPT
    assert failed.incomplete == {"clone detection"}


def test_an_edited_file_keeps_no_pair_of_the_last_search(repo, monkeypatch) -> None:
    _report(repo)
    (repo / "c.py").write_text("# one line more\nC = 1\n" + _BLOCK, encoding="utf-8")
    _fails(monkeypatch)
    assert {path for path, *_ in _clones(_report(repo))} == {"a.py", "b.py"}


def test_a_failed_first_search_says_the_findings_are_missing(repo, monkeypatch) -> None:
    _fails(monkeypatch)
    report = _report(repo)
    assert not _clones(report)
    assert report.clone_note == SEARCH_FAILED


def test_a_search_cut_at_its_limit_is_partial_and_owes_nothing(repo, monkeypatch) -> None:
    real = engine.detect_clones
    limits = DuplicationLimits(time_budget_secs=1e-9)
    monkeypatch.setattr(engine, "detect_clones", lambda *a, **k: real(*a, limits=limits, **k))
    report = _report(repo)
    assert report.clone_note == SEARCH_CUT
    assert not report.incomplete

    # The kept findings are then a partial search's, and the note says so.
    _fails(monkeypatch)
    assert _report(repo).clone_note.endswith(LAST_SEARCH_CUT)


def test_the_last_findings_stay_without_the_token_cache(repo, monkeypatch) -> None:
    whole = _report(repo)
    for name in (_CACHE_FILENAME, _DELTA_FILENAME):
        (repo / ".repowise" / name).unlink(missing_ok=True)
    _fails(monkeypatch)
    assert _clones(_report(repo)) == _clones(whole)


@pytest.mark.parametrize(
    ("incomplete", "level"), [({"clone detection"}, "warning"), (set(), "notice")]
)
async def test_an_index_run_says_it(repo, monkeypatch, incomplete, level) -> None:
    report = SimpleNamespace(
        findings=[], metrics=[], kpis={}, clone_note="Duplicate search.", incomplete=incomplete
    )
    monkeypatch.setattr(HealthAnalyzer, "analyze", lambda *_args, **_kwargs: report)
    said: list[tuple[str, str]] = []
    progress = SimpleNamespace(
        on_phase_start=lambda *_: None,
        on_phase_done=lambda *_: None,
        on_item_done=lambda *_: None,
        on_message=lambda kind, text: said.append((kind, text)),
    )
    builder = SimpleNamespace(graph=nx.DiGraph, community_detection=dict, community_info=dict)
    await analysis._run_health_analysis(builder, {}, [], progress=progress)
    assert (level, "Duplicate search.") in said
