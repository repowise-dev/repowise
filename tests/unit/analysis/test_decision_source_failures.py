"""A decision source that fails is reported as failed, not as empty.

Every source swallows its own exceptions and returns ``[]``, and the CLI pins
``repowise.core`` to ERROR, so a source that died reached the user as the same
zero a repository with genuinely no ADRs produces. The two are now distinct:
``DecisionExtractionReport.failures`` names the sources that raised.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.core.analysis.decisions.extractor import (
    DecisionExtractor,
    DecisionSourceError,
    _collect_batches,
)


async def _boom() -> list:
    raise RuntimeError("provider exploded")


async def _empty() -> list:
    return []


def _extractor(tmp_path) -> DecisionExtractor:
    return DecisionExtractor(repo_path=tmp_path, provider=SimpleNamespace())


async def test_failed_source_is_named_in_failures(tmp_path, monkeypatch):
    ex = _extractor(tmp_path)
    monkeypatch.setattr(ex, "mine_git_archaeology", _boom)
    monkeypatch.setattr(ex, "scan_inline_markers", _empty)
    monkeypatch.setattr(ex, "discover_adrs", _empty)
    monkeypatch.setattr(ex, "mine_pr_bodies", _empty)
    monkeypatch.setattr(ex, "mine_comment_archaeology", _empty)

    report = await ex.extract_all()

    assert report.by_source["git_archaeology"] == 0
    assert "git_archaeology" in report.failures
    assert "provider exploded" in report.failures["git_archaeology"]
    # A source that honestly found nothing is not in the failure map.
    assert "adr" not in report.failures


async def test_all_sources_succeeding_reports_no_failures(tmp_path, monkeypatch):
    ex = _extractor(tmp_path)
    for name in (
        "scan_inline_markers",
        "mine_git_archaeology",
        "discover_adrs",
        "mine_pr_bodies",
        "mine_comment_archaeology",
    ):
        monkeypatch.setattr(ex, name, _empty)

    report = await ex.extract_all()

    assert report.failures == {}


def test_partial_batch_failure_keeps_what_survived():
    """Losing some batches degrades the source; it does not fail it."""
    kept = _collect_batches("pr", [["a", "b"], RuntimeError("one batch died")])
    assert kept == ["a", "b"]


def test_every_batch_failing_is_a_failed_source():
    with pytest.raises(DecisionSourceError):
        _collect_batches("pr", [RuntimeError("a"), RuntimeError("b")])


def test_no_batches_is_not_a_failure():
    assert _collect_batches("pr", []) == []


async def test_a_failed_call_in_a_source_that_went_on_is_counted(tmp_path):
    """Markers fall back to their raw text and one lost batch is dropped; the report says so."""

    class _Flaky:
        async def generate(self, _system, prompt, **_kwargs):
            raise RuntimeError("429")

    extractor = DecisionExtractor(
        tmp_path, provider=_Flaky(), source_map={"a.py": b"# WHY: ints are exact\nx = 1\n"}
    )
    report = await extractor.extract_all(enabled_sources=("inline_marker",))

    assert report.by_source == {"inline_marker": 1}
    assert report.failures == {}
    assert report.failed_calls == {"inline_marker": 1}


async def test_one_lost_batch_is_counted():
    from collections import Counter

    from repowise.core.analysis.decisions.model_answers import _run_batches

    async def process(batch):
        if 1 in batch:
            raise RuntimeError("429")
        return batch

    failed: Counter[str] = Counter()
    assert await _run_batches("pr", [1, 2, 3], 1, process, failed) == [2, 3]
    assert failed == {"pr": 1}
