"""Let a step go on with the next file when one file makes it fail."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)


@contextmanager
def only_this_file(step: str, path: str | Path) -> Iterator[None]:
    """*step*'s turn with *path*: a failure costs that file alone, and the log names both.

    Running out of memory and a database error are not the file's fault: they pass.
    """
    from sqlalchemy.exc import SQLAlchemyError

    try:
        yield
    except (MemoryError, sqlite3.Error, SQLAlchemyError):
        raise
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        log.warning("file_skipped", step=step, path=Path(path).as_posix(), reason=reason)


__all__ = ["only_this_file"]
