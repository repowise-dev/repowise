"""The per-input embedding cap reports what it drops.

``EMBED_TEXT_MAX_CHARS`` silently truncates any text past it. That is the
right thing to do — the embedder rejects an oversized input outright, and one
page must not sink the whole batch it travels in — but until now the drop
left no trace at all. A page whose tail is missing from its vector is
indistinguishable, at every later stage, from a page that never contained
those words: search does not find it, and nothing reports a fault.
"""

from __future__ import annotations

import logging

import pytest

from repowise.core.persistence.vector_store._base import (
    EMBED_TEXT_MAX_CHARS,
    consume_truncated_embed_count,
    iter_embed_chunks,
    reset_truncated_embed_count,
    truncated_embed_count,
)

LOGGER = "repowise.core.persistence.vector_store._base"


@pytest.fixture(autouse=True)
def _reset_truncation_counter():
    reset_truncated_embed_count()
    yield
    reset_truncated_embed_count()


def _drain(items: list[tuple[str, str, dict]]) -> list[str]:
    """Consume the generator and return every capped text it yielded."""
    out: list[str] = []
    for _chunk, capped in iter_embed_chunks(items):
        out.extend(capped)
    return out


def _reports(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if "embed_text_truncated" in r.getMessage()]


def test_an_over_cap_text_reports_the_page_and_the_characters_dropped(caplog):
    over_by = 1_234
    text = "x" * (EMBED_TEXT_MAX_CHARS + over_by)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        capped = _drain([("file_page:a/b.py", text, {})])

    assert capped == ["x" * EMBED_TEXT_MAX_CHARS]
    assert truncated_embed_count() == 1

    reports = _reports(caplog)
    assert len(reports) == 1
    message = reports[0].getMessage()
    assert "page_id=file_page:a/b.py" in message
    assert f"chars={EMBED_TEXT_MAX_CHARS + over_by}" in message
    assert f"chars_dropped={over_by}" in message
    assert f"cap={EMBED_TEXT_MAX_CHARS}" in message


def test_per_page_log_drops_below_error_while_count_is_preserved(caplog):
    """Quiet runs count capped inputs without flooding stderr with ERROR lines.

    ``repowise init`` and ``repowise update`` pin ``repowise.core`` to ``ERROR``
    unless ``-v`` is passed, so logging per page at ``WARNING`` suppresses raw
    per-page stderr lines while preserving the count for one closing summary
    and full ``page_id`` details under ``-v``.
    """
    with caplog.at_level(logging.ERROR, logger=LOGGER):
        capped = _drain([("file_page:a.py", "x" * (EMBED_TEXT_MAX_CHARS + 1), {})])

    assert capped == ["x" * EMBED_TEXT_MAX_CHARS]
    assert _reports(caplog) == []
    assert truncated_embed_count() == 1


def test_an_under_cap_text_reports_nothing(caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        capped = _drain([("file_page:a/b.py", "short body", {})])

    assert capped == ["short body"]
    assert _reports(caplog) == []
    assert truncated_embed_count() == 0


def test_a_text_exactly_at_the_cap_reports_nothing(caplog):
    """The cap is the largest size that survives whole, not the first casualty."""
    text = "x" * EMBED_TEXT_MAX_CHARS

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        capped = _drain([("file_page:a/b.py", text, {})])

    assert capped == [text]
    assert _reports(caplog) == []
    assert truncated_embed_count() == 0


def test_each_over_cap_page_is_named_separately(caplog):
    """Under verbose logging, every truncated page emits its own record and increments count."""
    items = [
        ("file_page:one.py", "x" * (EMBED_TEXT_MAX_CHARS + 10), {}),
        ("file_page:two.py", "small", {}),
        ("file_page:three.py", "x" * (EMBED_TEXT_MAX_CHARS + 20), {}),
    ]

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        _drain(items)

    named = [r.getMessage() for r in _reports(caplog)]
    assert len(named) == 2
    assert "page_id=file_page:one.py" in named[0]
    assert "page_id=file_page:three.py" in named[1]
    assert consume_truncated_embed_count() == 2
    assert truncated_embed_count() == 0


def test_pages_are_named_across_chunk_boundaries(caplog):
    """Truncation is per item, and the batching must not hide a later chunk.

    ``iter_embed_chunks`` slices into batches; an over-cap page in the second
    slice is exactly as invisible as one in the first, and is reported the
    same way.
    """
    items: list[tuple[str, str, dict]] = [(f"file_page:{i}.py", "small", {}) for i in range(20)]
    items[19] = ("file_page:last.py", "x" * (EMBED_TEXT_MAX_CHARS + 5), {})

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        _drain(items)

    named = [r.getMessage() for r in _reports(caplog)]
    assert len(named) == 1
    assert "page_id=file_page:last.py" in named[0]
    assert truncated_embed_count() == 1


@pytest.mark.asyncio
async def test_embed_texts_reports_truncation_too(caplog):
    """The loose-string path shares the cap, so it shares the report.

    It embeds text belonging to no page, so ``page_id`` is empty — an honest
    blank rather than a fabricated id.
    """
    from repowise.core.persistence.vector_store.in_memory import InMemoryVectorStore
    from repowise.core.providers.embedding.base import MockEmbedder

    store = InMemoryVectorStore(MockEmbedder())

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        vectors = await store.embed_texts(["x" * (EMBED_TEXT_MAX_CHARS + 7)])

    assert vectors is not None and len(vectors) == 1
    reports = _reports(caplog)
    assert len(reports) == 1
    assert "page_id= " in reports[0].getMessage() + " "
    assert "chars_dropped=7" in reports[0].getMessage()
    assert truncated_embed_count() == 1


def test_the_cap_follows_the_max_chars_setting(monkeypatch):
    """A model with a short input window gets pages cut to the size it accepts."""
    monkeypatch.setenv("REPOWISE_EMBEDDING_MAX_CHARS", "1000")

    capped = _drain([("file_page:a.py", "x" * 1_500, {}), ("file_page:b.py", "y" * 900, {})])

    assert capped == ["x" * 1_000, "y" * 900]
    assert truncated_embed_count() == 1


@pytest.mark.parametrize("raw", ["0", "-5", "lots", "\u00b2", "32000", ""])
def test_an_unusable_max_chars_setting_keeps_the_default(monkeypatch, raw):
    monkeypatch.setenv("REPOWISE_EMBEDDING_MAX_CHARS", raw)

    capped = _drain([("file_page:a.py", "x" * (EMBED_TEXT_MAX_CHARS + 1), {})])

    assert capped == ["x" * EMBED_TEXT_MAX_CHARS]
