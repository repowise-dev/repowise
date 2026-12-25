"""PostgreSQL/pgvector-backed vector store."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from repowise.core.providers.embedding.base import Embedder

from ..batches import chunked
from ..search import SearchResult
from ._base import VectorStore, cap_embed_text, iter_embed_chunks

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

__all__ = ["PgVectorStore"]


def _encode(vector: list[float]) -> str:
    """Encode a vector as the pgvector literal ``"[0.1,0.2,...]"``."""
    return "[" + ",".join(str(v) for v in vector) + "]"


def _summary_payload(content: object, metadata: object) -> dict:
    """Build the ``{'summary', 'key_exports'}`` payload from a wiki_pages row."""
    key_exports: list[str] = []
    if metadata and isinstance(metadata, dict):
        key_exports = list(metadata.get("exports", []))
    elif metadata and isinstance(metadata, str):
        import json

        try:
            meta = json.loads(metadata)
            key_exports = list(meta.get("exports", []))
        except (json.JSONDecodeError, AttributeError):
            pass

    return {"summary": str(content or "")[:500], "key_exports": key_exports}


# Every statement names the repository: the table holds all of them, and two can
# hold one page id or path.
_SET_EMBEDDING = (
    "UPDATE wiki_pages SET embedding = CAST(:emb AS vector) "
    "WHERE repository_id = :repo_id AND id = :pid"
)
_NEAREST = (
    "SELECT id, title, content, page_type, target_path, "
    "  1 - (embedding <=> CAST(:q AS vector)) AS score "
    "FROM wiki_pages "
    "WHERE repository_id = :repo_id AND embedding IS NOT NULL "
    "ORDER BY embedding <=> CAST(:q AS vector) "
    "LIMIT :lim"
)


class PgVectorStore(VectorStore):
    """One repository's embeddings, in the ``wiki_pages.embedding`` column.

    Requires:
    - PostgreSQL with the ``vector`` extension.
    - The Alembic migration ``0001_initial_schema`` has been applied.
    - The ``repowise-core[pgvector]`` extra.

    Uses raw SQL to avoid importing ``pgvector.sqlalchemy.Vector`` at module
    level (keeps the base package installable without the extra).
    """

    persists_across_runs = True

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        embedder: Embedder,
        *,
        repository_id: str,
    ) -> None:
        self._session_factory = session_factory
        self._embedder = embedder
        self._repository_id = repository_id

    def _results(self, rows: Iterable[Any]) -> list[SearchResult]:
        """Search results from the rows ``_NEAREST`` selects."""
        return [
            SearchResult(
                page_id=r[0],
                title=r[1],
                page_type=r[3],
                target_path=r[4],
                score=float(r[5]),
                snippet=str(r[2])[:200].rstrip(),
                search_type="vector",
                repository_id=self._repository_id,
            )
            for r in rows
        ]

    async def embed_and_upsert(self, page_id: str, text: str, metadata: dict) -> None:
        vectors = await self._embedder.embed(
            [cap_embed_text(page_id, text, embedder=self._embedder)]
        )
        vec_str = _encode(vectors[0])

        from sqlalchemy.sql import text as sa_text

        async with self._session_factory() as session:
            await session.execute(
                sa_text(_SET_EMBEDDING),
                {"emb": vec_str, "pid": page_id, "repo_id": self._repository_id},
            )
            await session.commit()

    async def embed_batch(self, items: list[tuple[str, str, dict]]) -> None:
        if not items:
            return

        from sqlalchemy.sql import text as sa_text

        stmt = sa_text(_SET_EMBEDDING)
        # Chunked: one embedder request per slice (a whole generation level
        # in one request blew OpenAI's 300k-token cap), then one executemany
        # round-trip per slice.
        for chunk, texts in iter_embed_chunks(items, embedder=self._embedder):
            vectors = await self._embedder.embed(texts)
            params = [
                {"emb": _encode(vector), "pid": page_id, "repo_id": self._repository_id}
                for (page_id, _text, _meta), vector in zip(chunk, vectors, strict=True)
            ]
            async with self._session_factory() as session:
                await session.execute(stmt, params)
                await session.commit()

    async def upsert_vectors(self, items: list[tuple[str, list[float], dict]]) -> bool:
        """Raw-vector counterpart of :meth:`embed_and_upsert`, same semantics:
        UPDATE-only against ``wiki_pages``, so ids without a row (e.g. the
        synthetic ``decision:`` namespace) are silently skipped — this backend
        stores embeddings on page rows, not as standalone vectors. Returning
        True means the statement ran, not that every id matched a row.
        """
        if not items:
            return True

        from sqlalchemy.sql import text as sa_text

        stmt = sa_text(_SET_EMBEDDING)
        params = [
            {
                "emb": _encode([float(v) for v in vector]),
                "pid": page_id,
                "repo_id": self._repository_id,
            }
            for page_id, vector, _meta in items
        ]
        async with self._session_factory() as session:
            await session.execute(stmt, params)
            await session.commit()
        return True

    async def search(
        self, query: str, limit: int = 10, *, kind: str = "query"
    ) -> list[SearchResult]:
        q_vecs = await self._embedder.embed([query], kind=kind)
        return await self.search_by_vector(q_vecs[0], limit)

    async def search_by_vector(self, vector: list[float], limit: int = 10) -> list[SearchResult]:
        vec_str = _encode([float(v) for v in vector])

        from sqlalchemy.sql import text as sa_text

        async with self._session_factory() as session:
            rows = await session.execute(
                sa_text(_NEAREST),
                {"q": vec_str, "lim": limit, "repo_id": self._repository_id},
            )
            return self._results(rows.fetchall())

    async def search_many(
        self, queries: list[str], limit: int = 10, *, kind: str = "query"
    ) -> list[list[SearchResult]]:
        """One embedder call for all queries; per-query SELECTs share a session."""
        if not queries:
            return []
        q_vecs = await self._embedder.embed(list(queries), kind=kind)

        from sqlalchemy.sql import text as sa_text

        stmt = sa_text(_NEAREST)
        out: list[list[SearchResult]] = []
        async with self._session_factory() as session:
            for q_vec in q_vecs:
                try:
                    rows = await session.execute(
                        stmt,
                        {"q": _encode(q_vec), "lim": limit, "repo_id": self._repository_id},
                    )
                    raw = rows.fetchall()
                except Exception:
                    out.append([])
                    continue
                out.append(self._results(raw))
        return out

    async def delete(self, page_id: str) -> None:
        from sqlalchemy.sql import text as sa_text

        async with self._session_factory() as session:
            await session.execute(
                sa_text(
                    "UPDATE wiki_pages SET embedding = NULL "
                    "WHERE repository_id = :repo_id AND id = :pid"
                ),
                {"pid": page_id, "repo_id": self._repository_id},
            )
            await session.commit()

    async def delete_many(self, page_ids: list[str]) -> None:
        if not page_ids:
            return
        from sqlalchemy import bindparam
        from sqlalchemy.sql import text as sa_text

        stmt = sa_text(
            "UPDATE wiki_pages SET embedding = NULL WHERE repository_id = :repo_id AND id IN :ids"
        ).bindparams(bindparam("ids", expanding=True))

        async with self._session_factory() as session:
            await session.execute(
                stmt, {"ids": list(page_ids), "repo_id": self._repository_id}
            )
            await session.commit()

    async def close(self) -> None:
        pass  # session_factory manages connection lifecycle

    async def list_page_ids(self) -> set[str]:
        from sqlalchemy.sql import text as sa_text

        async with self._session_factory() as session:
            rows = await session.execute(
                sa_text(
                    "SELECT id FROM wiki_pages "
                    "WHERE repository_id = :repo_id AND embedding IS NOT NULL"
                ),
                {"repo_id": self._repository_id},
            )
            return {r[0] for r in rows.fetchall()}

    async def existing_page_ids(self, page_ids: set[str]) -> set[str]:
        if not page_ids:
            return set()
        from sqlalchemy import bindparam
        from sqlalchemy.sql import text as sa_text

        stmt = sa_text(
            "SELECT id FROM wiki_pages "
            "WHERE repository_id = :repo_id AND embedding IS NOT NULL AND id IN :ids"
        )
        stmt = stmt.bindparams(bindparam("ids", expanding=True))
        present: set[str] = set()
        async with self._session_factory() as session:
            for batch in chunked(sorted(page_ids)):
                rows = await session.execute(
                    stmt, {"ids": list(batch), "repo_id": self._repository_id}
                )
                present.update(rows.scalars())
        return present

    async def get_page_summary_by_path(self, path: str) -> dict | None:
        """Return {'summary': str, 'key_exports': list[str]} for a previously-indexed page, or None.

        Reads the 'content' column (first 500 chars) from the wiki_pages table
        matched by target_path. 'key_exports' is derived from the page's
        ``exports`` if stored in a metadata JSON column; otherwise returns [].
        """
        from sqlalchemy.sql import text as sa_text

        async with self._session_factory() as session:
            rows = await session.execute(
                sa_text(
                    "SELECT content, metadata_json FROM wiki_pages "
                    "WHERE repository_id = :repo_id AND target_path = :path LIMIT 1"
                ),
                {"path": path, "repo_id": self._repository_id},
            )
            row = rows.fetchone()

        if row is None:
            return None

        return _summary_payload(row[0], row[1])

    async def get_page_summaries_by_paths(self, paths: list[str]) -> dict[str, dict]:
        """One ``IN``-filtered SELECT instead of one query per path.

        Like the single-path variant (``LIMIT 1`` with no ``ORDER BY``), when
        several pages share a ``target_path`` an arbitrary one wins — here the
        first row returned per path.
        """
        if not paths:
            return {}

        from sqlalchemy import bindparam
        from sqlalchemy.sql import text as sa_text

        stmt = sa_text(
            "SELECT target_path, content, metadata_json FROM wiki_pages "
            "WHERE repository_id = :repo_id AND target_path IN :paths"
        ).bindparams(bindparam("paths", expanding=True))

        async with self._session_factory() as session:
            rows = await session.execute(
                stmt, {"paths": list(paths), "repo_id": self._repository_id}
            )
            raw = rows.fetchall()

        out: dict[str, dict] = {}
        for r in raw:
            tp = str(r[0])
            if tp in out:
                continue
            payload = _summary_payload(r[1], r[2])
            if payload.get("summary"):
                out[tp] = payload
        return out
