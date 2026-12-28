"""Embed pages so that one refused text costs one page, and remember what is owed.

:func:`embed_with_recovery` is the one place that decides what a failed embed
request means. A provider that refuses the *content* of a request (HTTP 400,
413, 422) is asked again page by page, with a text that is too long cut shorter.
A provider that is down, out of quota or refuses the key is not: one request per
page would multiply the outage.

:func:`embed_pages` is that for pages whose text is about to be stored. A page
that got no vector loses the one of its earlier text, whose snippet search would
quote as current; full-text search still finds the page.
``embedding-debt.json`` beside the store says that such pages exist, and
:func:`embed_owed` embeds them on a later run.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any

from ._base import (
    BatchChunkFailure,
    BatchEmbeddingError,
    EmbeddingItem,
    VectorStore,
    cap_embed_text,
    embed_text_max_chars,
)

logger = logging.getLogger(__name__)

DEBT_FILENAME = "embedding-debt.json"
_INPUT_TOO_LONG_RETRIES = 4
#: Pages per call when owed pages are embedded, and how many failed calls end it.
_OWED_SLICE = 32
_FAILED_SLICES = 2
_REFUSED_STATUSES = frozenset({400, 413, 422})
_TOO_LONG_MARKERS = (
    "maximum input length",
    "maximum context length",
    "input is too long",
    "input length exceeds",
    "too many tokens",
    "token limit",
)


@dataclass
class EmbedOutcome:
    """What became of the pages one embed was asked for."""

    embedded: int = 0
    #: Pages whose text the provider will not embed.
    refused: list[tuple[EmbeddingItem, Exception]] = field(default_factory=list)
    #: Pages the provider or the store failed on, with the stage; another try may work.
    failed: list[tuple[EmbeddingItem, str, Exception]] = field(default_factory=list)
    #: Ids refused by an earlier run with the same text, and not sent again.
    known_refused: list[str] = field(default_factory=list)

    @property
    def refused_ids(self) -> list[str]:
        return [item[0] for item, _ in self.refused] + self.known_refused

    @property
    def lost_ids(self) -> list[str]:
        return self.refused_ids + [item[0] for item, _, _ in self.failed]

    @property
    def provider_error(self) -> Exception | None:
        return next((exc for _, stage, exc in self.failed if stage == "embedding"), None)

    @property
    def error_type(self) -> str | None:
        """The class of the first failure, never its message."""
        return type(self.failed[0][2]).__name__ if self.failed else None

    def warnings(self) -> list[str]:
        """One line per kind of loss, for the user."""
        lines = []
        if self.failed:
            cause = self.failed[0][2]
            lines.append(
                f"Embedding failed for {len(self.failed)} page(s) ({type(cause).__name__}: "
                f"{cause}). Semantic search misses them until an update embeds them."
            )
        if self.refused_ids:
            why = f" ({self.refused[0][1]})" if self.refused else ""
            lines.append(
                f"The embedder refuses the text of {len(self.refused_ids)} page(s), for example "
                f"{self.refused_ids[0]}{why}. Only full-text search finds them."
            )
        return lines

    def add(self, other: EmbedOutcome) -> None:
        self.embedded += other.embedded
        self.refused += other.refused
        self.failed += other.failed
        self.known_refused += other.known_refused


async def embed_with_recovery(store: VectorStore, items: list[EmbeddingItem]) -> EmbedOutcome:
    """Embed *items*, isolating the texts the provider refuses."""
    out = EmbedOutcome()
    try:
        await store.embed_batch(items)
        out.embedded = len(items)
        return out
    except BatchEmbeddingError as exc:
        out.embedded, failures = exc.successful_count, exc.failures
    except Exception as exc:
        failures = (BatchChunkFailure(tuple(items), "embedding", exc),)

    down: Exception | None = None
    for failure in failures:
        if failure.stage != "embedding" or not _refuses_content(failure.cause):
            out.failed += [(item, failure.stage, failure.cause) for item in failure.items]
            continue
        if down is None and not out.embedded:
            # Nothing got through, so a wrong model or key may answer the same way.
            down = await _refuses_any_text(store)
        for item in failure.items:
            if down is not None:
                out.failed.append((item, "embedding", down))
                continue
            try:
                await _embed_one(store, item)
                out.embedded += 1
            except Exception as exc:
                if _refuses_content(exc):
                    out.refused.append((item, exc))
                else:
                    down = exc
                    out.failed.append((item, "embedding", exc))
    return out


async def _refuses_any_text(store: VectorStore) -> Exception | None:
    """The error a harmless text gets, or ``None`` when the provider embeds it."""
    try:
        await store.embed_texts(["repowise"])
    except Exception as exc:
        return exc
    return None


async def _embed_one(store: VectorStore, item: EmbeddingItem) -> None:
    """Embed one page, cutting a text the provider calls too long shorter."""
    page_id, text, metadata = item
    text = cap_embed_text(page_id, text, embedder=getattr(store, "_embedder", None))
    for attempt in range(_INPUT_TOO_LONG_RETRIES + 1):
        try:
            await store.embed_and_upsert(page_id, text, metadata)
            return
        except Exception as exc:
            if attempt == _INPUT_TOO_LONG_RETRIES or len(text) <= 1 or not _is_too_long(exc):
                raise
            text = text[: len(text) // 2]


def _causes(exc: BaseException) -> Iterable[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _http_status(exc: BaseException) -> int | None:
    """The HTTP status: OpenAI's ``status_code``, Gemini's ``code``, httpx's response."""
    response = getattr(exc, "response", None)
    for status in (
        getattr(exc, "status_code", None),
        getattr(response, "status_code", None),
        getattr(exc, "code", None),
    ):
        if isinstance(status, int):
            return status
    return None


def _refuses_content(exc: Exception) -> bool:
    return any(_http_status(cause) in _REFUSED_STATUSES for cause in _causes(exc))


def _is_too_long(exc: Exception) -> bool:
    return any(
        _http_status(cause) in _REFUSED_STATUSES
        and any(marker in str(cause).lower() for marker in _TOO_LONG_MARKERS)
        for cause in _causes(exc)
    )


# -- what is owed -------------------------------------------------------------


def debt_path(store: object) -> Path | None:
    """The debt file of a store on disk; ``None`` for the others."""
    folder = getattr(store, "path", None)
    return folder.parent / DEBT_FILENAME if isinstance(folder, Path) else None


@dataclass(frozen=True)
class EmbeddingDebt:
    """Pages of one store that got no vector of their latest text."""

    #: Pages the embedder refused, with the :func:`_fingerprint` of the text it saw.
    refused: dict[str, str] = field(default_factory=dict)
    #: Pages the provider or the store failed on, or a run had no embedder for.
    #: Named, because a change past the stored opening of a page does not show in
    #: its row.
    failed: frozenset[str] = frozenset()


def read_debt(path: Path | None) -> EmbeddingDebt | None:
    """What a store owes; ``None`` when nothing is."""
    if path is None:
        return None
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        refused = {str(page_id): str(text) for page_id, text in stored["refused"].items()}
        return EmbeddingDebt(refused, frozenset(map(str, stored["failed"])))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # Something is owed, but not which pages were refused: they are asked once more.
        return EmbeddingDebt()


def write_debt(path: Path | None, debt: EmbeddingDebt | None) -> None:
    """Record what is owed, or with ``None`` that nothing is."""
    if path is None:
        return
    from repowise.core.fsutils import atomic_write_text

    try:
        if debt is None:
            path.unlink(missing_ok=True)
        elif path.parent.is_dir():
            stored = {"refused": debt.refused, "failed": sorted(debt.failed)}
            atomic_write_text(path, json.dumps(stored, sort_keys=True))
    except OSError as exc:
        # Never in place of the outcome the caller has to report.
        logger.warning("%s was not saved: %s", path, exc)


def owe_pages(path: Path, page_ids: Iterable[str]) -> None:
    """Add pages a run stored without embedding them to what the store owes."""
    debt = read_debt(path) or EmbeddingDebt()
    write_debt(path, EmbeddingDebt(debt.refused, debt.failed | set(page_ids)))


def _fingerprint(store: object, item: EmbeddingItem) -> str:
    """The text as it is sent, and who it is sent to: a change in either is worth a try."""
    from .numpy_store import embedder_identity

    text = item[1][: embed_text_max_chars()]
    identity = embedder_identity(getattr(store, "_embedder", None))
    return sha256(f"{identity}\0{text}".encode()).hexdigest()


def debt_of(store: object, outcome: EmbedOutcome) -> EmbeddingDebt | None:
    """What *outcome* leaves owed; ``None`` after a clean one."""
    if not outcome.lost_ids:
        return None
    return EmbeddingDebt(
        {item[0]: _fingerprint(store, item) for item, _ in outcome.refused},
        frozenset(item[0] for item, _, _ in outcome.failed),
    )


async def embed_pages(store: VectorStore, items: list[EmbeddingItem]) -> EmbedOutcome:
    """Embed pages whose text is about to be stored; see the module docstring."""
    path = debt_path(store)
    before = read_debt(path)
    known = before or EmbeddingDebt()
    fresh, out = [], EmbedOutcome()
    for item in items:
        if known.refused.get(item[0]) == _fingerprint(store, item):
            out.known_refused.append(item[0])
        else:
            fresh.append(item)
    if fresh:
        out.add(await embed_with_recovery(store, fresh))
    if path is None or (before is None and not out.lost_ids):
        return out
    # Before the pages are stored: a run stopped in between is still owed them.
    sent = {item[0] for item in fresh}
    new = debt_of(store, out) or EmbeddingDebt()
    refused = {k: v for k, v in known.refused.items() if k not in sent}
    write_debt(path, EmbeddingDebt({**refused, **new.refused}, known.failed - sent | new.failed))
    try:
        await _drop_stale(store, items, set(out.lost_ids))
    except Exception as exc:
        logger.warning("old vectors of %d pages were not dropped: %s", len(out.lost_ids), exc)
    return out


async def _drop_stale(store: Any, items: list[EmbeddingItem], lost: set[str]) -> None:
    """Delete the vectors of *lost* pages, but for those that embed the same text."""
    stored = await store.stored_texts(lost)
    current = {page_id: (meta["title"], meta["content"]) for page_id, _, meta in items}
    await store.delete_many([p for p, text in stored.items() if text != current[p]])


async def owed_page_ids(
    store: Any, openings: Mapping[str, tuple[str, str]]
) -> set[str] | None:
    """The pages *store* has no vector for, or one of another text, or that a run named.

    *openings* is ``page id -> (title, first STORED_SNIPPET_CHARS of the content)``
    for every page that belongs in the store. ``None`` for a store that holds
    another model's vectors: replacing those is a rebuild, not a repair.
    """
    if await store.list_page_ids() and not await store.holds_current_vectors():
        return None
    stored = await store.stored_texts(set(openings))
    debt = read_debt(debt_path(store)) or EmbeddingDebt()
    return {
        page_id
        for page_id, text in openings.items()
        if stored.get(page_id) != text or page_id in debt.failed or page_id in debt.refused
    }


async def embed_owed(store: VectorStore, items: list[EmbeddingItem]) -> EmbedOutcome:
    """Embed *items*, every page the store still owes, and settle the debt file."""
    path = debt_path(store)
    out, failed_slices = EmbedOutcome(), 0
    for start in range(0, len(items), _OWED_SLICE):
        result = await embed_pages(store, items[start : start + _OWED_SLICE])
        out.add(result)
        failed_slices = failed_slices + 1 if result.failed else 0
        if failed_slices == _FAILED_SLICES:
            break
    if not out.lost_ids:
        write_debt(path, None)
        return out
    # Without the pages that left the wiki since.
    debt, ids = read_debt(path) or EmbeddingDebt(), {item[0] for item in items}
    refused = {k: v for k, v in debt.refused.items() if k in ids}
    write_debt(path, EmbeddingDebt(refused, debt.failed & ids))
    return out
