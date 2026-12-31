from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger(__name__)


class PageCheckpointer:
    """Save finished pages serially until the final batch write."""

    def __init__(
        self,
        repo_path: Path,
        repo_name: str,
        *,
        session_factory: Any | None = None,
        repo_id: str | None = None,
    ) -> None:
        self.repo_path = repo_path
        self.repo_name = repo_name
        self.failure: str | None = None
        self.persisted = 0
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._engine: Any | None = None
        self._session_factory = session_factory
        self._repo_id = repo_id

    async def start(self) -> None:
        try:
            if self._session_factory is None:
                from repowise.core.persistence import create_engine, create_session_factory
                from repowise.core.persistence.database import resolve_db_url

                self._engine = create_engine(resolve_db_url(self.repo_path))
                self._session_factory = create_session_factory(self._engine)
            self._task = asyncio.create_task(self._drain())
        except Exception as exc:
            self.failure = str(exc)

    def on_page_ready(self, page: Any) -> None:
        if self._task is not None and self.failure is None:
            self._queue.put_nowait(page)

    async def _drain(self) -> None:
        from repowise.core.persistence import (
            get_session,
            upsert_page_from_generated,
            upsert_repository,
        )

        repo_id = self._repo_id
        while True:
            page = await self._queue.get()
            if page is None:
                return
            if self.failure is not None:
                continue
            try:
                async with get_session(self._session_factory) as session:
                    if repo_id is None:
                        repo = await upsert_repository(
                            session, name=self.repo_name, local_path=str(self.repo_path)
                        )
                        repo_id = repo.id
                    await upsert_page_from_generated(session, page, repo_id)
                self.persisted += 1
            except Exception as exc:
                self.failure = str(exc)
                log.warning("page_checkpoint_disabled", error=str(exc))

    async def close(self) -> None:
        if self._task is not None:
            self._queue.put_nowait(None)
            await self._task
        if self._engine is not None:
            await self._engine.dispose()
