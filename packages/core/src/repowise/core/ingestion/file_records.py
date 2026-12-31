"""What a walk makes of a file, kept between runs by its git blob id.

A record follows from the file's path, its bytes and the project's test and
package configs. Git names the bytes without a read, so an update describes only
the files whose bytes or configs moved. The path rules are not part of a record:
the walk asks them of every file on every run.

Limits: a record is trusted where git calls the file clean and its size is the
blob's. That is wrong for an edit git cannot see (same size, old mtime put back),
and for a file a filter of equal length wrote before its attribute was removed.
Any later change of the file ends it, and a full index or ``update --full``
starts without records (:func:`drop_records`).
"""

from __future__ import annotations

import dataclasses
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from repowise.core.file_facts import FileFacts

from .graph_fingerprint import graph_fingerprint
from .models import FileInfo

if TYPE_CHECKING:
    import os

_CACHE_FILENAME = "file_records.pkl"
_NO_TIME = datetime.min


def drop_records(index_dir: Path) -> bool:
    """Have the next walk read every file. False when the records are still there."""
    try:
        (index_dir / _CACHE_FILENAME).unlink(missing_ok=True)
    except OSError:
        return False
    return True


class FileRecords:
    """The records of one walk of *repo_root*, kept in *cache_dir*.

    *configs* is a digest of the configs a record was judged by. *time_step* is
    how far apart, in seconds, two writes of a file must be to leave two times.
    """

    def __init__(self, repo_root: Path, cache_dir: Path, *, configs: str, time_step: float) -> None:
        from ..analysis.git_cli import blobs_on_disk

        # Taken first: a file written after this may not be what git compares next.
        self._settled_ns = int((time.time() - time_step) * 1e9)
        self._blobs = blobs_on_disk(str(repo_root))
        # The Python version counts: ``ast`` says whether a module only declares.
        self._facts: FileFacts[FileInfo] = FileFacts(
            cache_dir, _CACHE_FILENAME, f"{sys.version}|{graph_fingerprint()}|{configs}"
        )

    def key(self, rel_path: str, language: str | None, stat: os.stat_result) -> tuple | None:
        """The key of the file's record, or None when git does not vouch for its bytes.

        *language* is what the name says: a plugin may read any other file.
        """
        blob, size = self._blobs.get(rel_path, ("", -1))
        if language is None or size != stat.st_size or stat.st_mtime_ns >= self._settled_ns:
            return None
        return rel_path, blob, language

    def find(self, key: tuple, abs_path: Path, stat: os.stat_result) -> FileInfo | None:
        record = self._facts.kept(key)
        if record is None:
            return None
        return dataclasses.replace(
            record, abs_path=str(abs_path), last_modified=datetime.fromtimestamp(stat.st_mtime)
        )

    def keep(self, key: tuple, info: FileInfo, stat: os.stat_result) -> None:
        """Keep a copy, unless the file was written since *stat*, which *key* came from.

        A copy, as the walk's caller marks the launchers it finds on *info* itself.
        """
        try:
            now = Path(info.abs_path).stat()
        except OSError:
            return
        if (now.st_mtime_ns, now.st_size) != (stat.st_mtime_ns, stat.st_size):
            return
        self._facts.fact(key, lambda: dataclasses.replace(info, abs_path="", last_modified=_NO_TIME))

    def save(self) -> None:
        self._facts.save()
