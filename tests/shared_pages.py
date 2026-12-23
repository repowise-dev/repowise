"""Two repositories holding pages under the same ids, for tests of what keeps them apart."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import AsyncEngine

from repowise.core.persistence.models import Page


async def key_pages_by_repository(engine: AsyncEngine) -> None:
    """Let two repositories hold one page id, where ``wiki_pages`` does not yet."""
    key = "PRIMARY KEY (repository_id, id)"
    async with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            await conn.execute(text("ALTER TABLE wiki_pages DROP CONSTRAINT wiki_pages_pkey CASCADE"))
            await conn.execute(text(f"ALTER TABLE wiki_pages ADD {key}"))
            return
        for table, old, new in (
            ("wiki_pages", "PRIMARY KEY (id)", key),
            (
                "wiki_page_versions",
                "FOREIGN KEY(page_id) REFERENCES wiki_pages (id)",
                "FOREIGN KEY(repository_id, page_id) REFERENCES wiki_pages (repository_id, id)",
            ),
        ):
            ddl = await conn.scalar(
                text("SELECT sql FROM sqlite_master WHERE name = :name"), {"name": table}
            )
            await conn.execute(text(f"DROP TABLE {table}"))
            await conn.execute(text(ddl.replace(old, new)))


async def add_page(engine: AsyncEngine, repository_id: str, path: str, **values: Any) -> str:
    """Store one file page row and return its id. Plain SQL: no lookup by id alone."""
    page_id = f"file_page:{path}"
    now = datetime.now(UTC)
    row = {
        "id": page_id,
        "repository_id": repository_id,
        "page_type": "file_page",
        "title": f"File: {path}",
        "content": "",
        "summary": "",
        "target_path": path,
        "source_hash": "h",
        "model_name": "mock",
        "provider_name": "mock",
        "created_at": now,
        "updated_at": now,
        **values,
    }
    async with engine.begin() as conn:
        await conn.execute(insert(Page), [row])
    return page_id
