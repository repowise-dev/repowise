"""A disposed engine is freed, so a process that opens one per update does not keep them all."""

from __future__ import annotations

import gc
import weakref
from pathlib import Path

from repowise.core.persistence.crud import upsert_repository
from repowise.core.persistence.database import (
    create_engine,
    create_session_factory,
    get_session,
    init_db,
)


async def _write_once(db: Path, name: str) -> weakref.ref:
    engine = create_engine(f"sqlite+aiosqlite:///{db.as_posix()}")
    try:
        await init_db(engine)
        # The flush puts its statements in the mapper's cache, keyed by this engine's dialect.
        async with get_session(create_session_factory(engine)) as session:
            await upsert_repository(session, name=name, local_path=str(db.parent))
        return weakref.ref(engine.sync_engine)
    finally:
        await engine.dispose()


async def test_engines_that_wrote_are_freed_once_disposed(tmp_path: Path) -> None:
    engines = [await _write_once(tmp_path / "wiki.db", name) for name in ("first", "second")]
    gc.collect()
    assert [engine() for engine in engines] == [None, None]
