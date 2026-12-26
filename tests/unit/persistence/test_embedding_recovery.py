"""One refused text costs one page, and what is owed is embedded later."""

from __future__ import annotations

from typing import Any

import pytest

from repowise.core.persistence.vector_store import (
    EmbeddingDebt,
    InMemoryVectorStore,
    NumpyVectorStore,
    debt_path,
    embed_owed,
    embed_pages,
    embed_with_recovery,
    owed_page_ids,
    read_debt,
)
from repowise.core.persistence.vector_store._base import EMBED_TEXT_MAX_CHARS


class HttpError(Exception):
    def __init__(self, status: int, message: str = "invalid input") -> None:
        super().__init__(message)
        self.status_code = status


class Embedder:
    """Fails a request that holds a refused text, or every one while ``down``."""

    _model_name = "m1"
    dimensions = 4

    def __init__(self) -> None:
        self.requests: list[list[str]] = []
        self.refuses = "POISON"
        self.down: Exception | None = None
        self.longest = 10**9

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        self.requests.append(texts)
        if self.down is not None:
            raise self.down
        if any(self.refuses in text for text in texts):
            raise HttpError(400)
        if max(map(len, texts)) > self.longest:
            raise HttpError(400, "maximum input length is 8192 tokens")
        return [[float(len(text)), 1.0, 0.0, 0.0] for text in texts]


@pytest.fixture
def embedder() -> Embedder:
    return Embedder()


@pytest.fixture
def store(tmp_path, embedder) -> NumpyVectorStore:
    (tmp_path / ".repowise").mkdir()
    return NumpyVectorStore(tmp_path / ".repowise" / "vectors", embedder=embedder)


def _item(page_id: str, text: str = "text") -> tuple[str, str, dict]:
    meta = {"title": page_id, "page_type": "file_page", "target_path": page_id, "content": text}
    return page_id, text, meta


def _items(count: int = 32, **texts: str) -> list[tuple[str, str, dict]]:
    return [_item(f"p{i}", texts.get(f"p{i}", "text")) for i in range(count)]


async def test_a_refused_text_costs_only_its_page(store, embedder) -> None:
    out = await embed_with_recovery(store, _items(p20="POISON"))

    assert (out.embedded, out.refused_ids, out.failed) == (31, ["p20"], [])
    # Two chunks, then the refused chunk page by page.
    assert len(embedder.requests) == 2 + 16


@pytest.mark.parametrize(
    "error", [HttpError(429), HttpError(401), HttpError(500), ConnectionError("down")]
)
async def test_a_provider_failure_is_not_multiplied(store, embedder, error) -> None:
    embedder.down = error
    out = await embed_with_recovery(store, _items())

    assert (out.embedded, out.refused_ids, len(out.failed)) == (0, [], 32)
    assert out.provider_error is error
    assert len(embedder.requests) == 2


async def test_a_setting_every_text_is_refused_for_is_a_provider_failure(store, embedder) -> None:
    embedder.down = HttpError(400, "unknown model")
    out = await embed_with_recovery(store, _items())

    assert (out.refused_ids, len(out.failed)) == ([], 32)
    # Two chunks, then one harmless text.
    assert len(embedder.requests) == 3


async def test_a_failed_write_is_not_embedded_again(store, embedder, monkeypatch) -> None:
    def full(*_: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "_commit", full)
    out = await embed_with_recovery(store, _items(16))

    assert {stage for _, stage, _ in out.failed} == {"persistence"}
    assert out.provider_error is None
    assert len(embedder.requests) == 1


async def test_a_too_long_text_is_cut_until_it_fits(store, embedder) -> None:
    embedder.longest = EMBED_TEXT_MAX_CHARS // 2
    out = await embed_with_recovery(
        store, [_item("long", "x" * (EMBED_TEXT_MAX_CHARS * 3)), _item("p1")]
    )

    assert (out.embedded, out.lost_ids) == (2, [])
    assert max(len(t) for t in embedder.requests[-2]) == EMBED_TEXT_MAX_CHARS // 2


async def test_a_page_whose_new_text_is_refused_loses_the_old_vector(store, embedder) -> None:
    await embed_pages(store, _items(4))
    assert read_debt(debt_path(store)) is None

    await embed_pages(store, [_item("p1", "POISON")])

    assert await store.list_page_ids() == {"p0", "p2", "p3"}
    assert set(read_debt(debt_path(store)).refused) == {"p1"}


async def test_a_refused_text_is_asked_again_only_when_it_or_the_model_changes(
    store, embedder
) -> None:
    await embed_pages(store, _items(4, p1="POISON"))
    embedder.requests.clear()

    out = await embed_owed(store, [_item("p1", "POISON")])
    assert (embedder.requests, out.refused_ids) == ([], ["p1"])

    embedder._model_name = "m2"
    await embed_owed(store, [_item("p1", "POISON")])
    assert embedder.requests

    embedder.requests.clear()
    out = await embed_owed(store, [_item("p1", "fine now")])
    assert (len(embedder.requests), out.lost_ids) == (1, [])
    assert read_debt(debt_path(store)) is None


async def test_owed_pages_stop_at_a_dead_provider_and_stay_owed(store, embedder) -> None:
    await embed_pages(store, [_item("p0"), _item("p199", "POISON")])
    embedder.down = HttpError(429)
    embedder.requests.clear()
    items = [*_items(199)[1:], _item("p199", "POISON")]

    out = await embed_owed(store, items)

    assert len(out.failed) == 64
    assert len(embedder.requests) == 4
    # Not reached, so still known as refused.
    assert set(read_debt(debt_path(store)).refused) == {"p199"}


async def test_owed_ids_are_missing_or_of_another_text(store, embedder) -> None:
    await embed_pages(store, _items(3))
    openings = {
        "p0": ("p0", "text"),
        "p1": ("p1", "newer text"),
        "p2": ("another title", "text"),
        "p9": ("p9", "text"),
    }
    assert await owed_page_ids(store, openings) == {"p1", "p2", "p9"}

    # Another model's vectors are for a rebuild.
    embedder._model_name = "m2"
    assert await owed_page_ids(store, openings) is None


async def test_an_unreadable_debt_file_still_says_that_pages_are_owed(store) -> None:
    path = debt_path(store)
    path.write_text("{", encoding="utf-8")
    assert read_debt(path) == EmbeddingDebt()


async def test_a_store_without_a_folder_keeps_no_debt(embedder) -> None:
    store = InMemoryVectorStore(embedder)
    assert debt_path(store) is None
    out = await embed_pages(store, _items(2, p1="POISON"))
    assert out.refused_ids == ["p1"]


async def test_an_outage_keeps_the_vectors_of_unchanged_pages(store, embedder) -> None:
    await embed_pages(store, _items(40))
    embedder.down = HttpError(429)

    await embed_pages(store, _items(40, p3="new text"))

    assert await store.list_page_ids() == {f"p{i}" for i in range(40)} - {"p3"}


async def test_a_change_past_the_stored_opening_is_still_owed(store, embedder) -> None:
    """The row keeps the opening of a page, so a later change does not show in it."""
    opening = "x" * 2000
    old, new = (_item("p0", opening + tail) for tail in ("old", "new"))
    for item in (old, new):
        item[2]["content"] = opening
    await embed_pages(store, [old])
    embedder.down = HttpError(429)
    await embed_pages(store, [new])
    embedder.down = None

    assert await owed_page_ids(store, {"p0": ("p0", opening)}) == {"p0"}
    # Embedded again with its own page, so nothing is left for a later pass.
    await embed_pages(store, [new])
    assert await owed_page_ids(store, {"p0": ("p0", opening)}) == set()


async def test_a_refused_change_past_the_stored_opening_stays_owed(store, embedder) -> None:
    opening = "x" * 2000
    old, new = (_item("p0", opening + tail) for tail in ("old", "POISON"))
    for item in (old, new):
        item[2]["content"] = opening
    await embed_pages(store, [old])
    await embed_pages(store, [new])
    embedder.requests.clear()

    assert await owed_page_ids(store, {"p0": ("p0", opening)}) == {"p0"}
    assert (await embed_owed(store, [new])).refused_ids == ["p0"]
    assert embedder.requests == []


async def test_a_debt_that_cannot_be_saved_does_not_hide_the_failure(
    store, embedder, monkeypatch
) -> None:
    def full_disk(*_a: object, **_k: object) -> None:
        raise OSError("no space left")

    monkeypatch.setattr("repowise.core.fsutils.atomic_write_text", full_disk)
    embedder.down = HttpError(429)

    assert len((await embed_owed(store, _items(2))).failed) == 2
