"""Two repositories holding pages under the same ids, for tests of what keeps them apart."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from repowise.core.persistence.models import Page

PAGE_FTS_DDL_065 = (
    "CREATE VIRTUAL TABLE page_fts USING fts5("
    "page_id UNINDEXED, title, content, summary, target_path, vocabulary, digest)"
)


async def add_page(engine: AsyncEngine, repository_id: str, path: str, **values: Any) -> str:
    """Store one file page row and return its id."""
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
