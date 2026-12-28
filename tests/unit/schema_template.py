"""A fresh in-memory store per test, without building the schema per test."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine

from repowise.core.persistence.database import init_db

_template: bytes | None = None


async def init_memory_db(engine: AsyncEngine) -> None:
    """``init_db`` for a new ``:memory:`` engine on a ``StaticPool``.

    The first call in a process builds the schema and keeps its bytes, and
    later calls load them. ``init_db`` still runs each time: the bytes carry its
    stamp, so it reads two headers, and rebuilds if the schema has moved on.
    """
    global _template
    async with engine.connect() as conn:
        driver = (await conn.get_raw_connection()).driver_connection
        # aiosqlite wraps neither call; both must run on its own thread.
        if _template is not None:
            await driver._execute(driver._conn.deserialize, _template)
    await init_db(engine)
    if _template is None:
        _template = await driver._execute(driver._conn.serialize)
