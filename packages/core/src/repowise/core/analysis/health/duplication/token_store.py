"""The token cache's base file: entries that are read one at a time.

An update needs the streams of the few files its changed windows can pair
with, so the file keeps every entry as its own block and every window hash in
one array that can be searched without reading a block::

    magic | header offset | entry blocks | window hashes | sealed header

The header is sealed like the other caches and carries the digest of every
block and of the hash array, so nothing is unpickled or trusted before it is
verified. The file is replaced whole, never patched.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import pickle
import struct
import tempfile
from collections.abc import Callable, Iterable
from functools import cached_property
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from repowise.core.cache_seal import seal, unseal
from repowise.core.fsutils import make_temp_file

from .token_entry import TokenEntry

# numpy is imported where it is used: this package loads at server start.
if TYPE_CHECKING:
    import numpy as np

_MAGIC = b"RWDT1"
_HEADER_AT = struct.Struct("<Q")
_PREFIX_LEN = len(_MAGIC) + _HEADER_AT.size
_HASH = "<u8"
_PLACE = "<u4"

#: One entry's blocks: its window hashes and everything else.
Packed = tuple[bytes, bytes]
# (first window, windows, block offset, block length, block digest, nloc)
_Record = tuple[int, int, int, int, bytes, int]
# (offset, length, digest) of the window hash array
_Span = tuple[int, int, bytes]


def pack(entry: TokenEntry) -> Packed:
    import numpy as np

    kinds, names, nloc, windows = entry
    rows = np.fromiter(chain.from_iterable(windows), _HASH, 4 * len(windows)).reshape(-1, 4)
    block = pickle.dumps(
        (kinds, names, nloc, rows[:, 1:].astype(_PLACE).tobytes()),
        protocol=pickle.HIGHEST_PROTOCOL,
    )
    return rows[:, 0].tobytes(), block


def _digest(hashes: bytes, block: bytes) -> bytes:
    digest = hashlib.sha256(hashes)
    digest.update(block)
    return digest.digest()


class TokenBase:
    """A verified base file. Every method returns ``None`` for a damaged entry."""

    def __init__(self, path: Path, records: dict[str, _Record], span: _Span) -> None:
        self.path = path
        self.records = records
        self._span = span
        self._handle: BinaryIO | None = None
        #: A block failed verification, so the file wants a rewrite.
        self.damaged = False

    @classmethod
    def open(cls, path: Path, *, domain: str) -> tuple[dict[str, Any], TokenBase]:
        """The header and reader of *path*; raises on anything that does not verify."""
        with path.open("rb") as fh:
            prefix = fh.read(_PREFIX_LEN)
            if len(prefix) != _PREFIX_LEN or not prefix.startswith(_MAGIC):
                raise ValueError("unsupported token cache format")
            header_at = _HEADER_AT.unpack_from(prefix, len(_MAGIC))[0]
            if not _PREFIX_LEN <= header_at < os.fstat(fh.fileno()).st_size:
                raise ValueError("truncated token cache")
            fh.seek(header_at)
            sealed = unseal(fh.read(), domain=domain)
            # Verified against the machine's key just above.
            header = pickle.loads(sealed)  # repowise-security-ignore: pickle_loads
        hashes_at = header["hashes_at"]
        span = (hashes_at, header_at - hashes_at, header["hashes_digest"])
        base = cls(path, header["files"], span)
        base._hashes  # noqa: B018 - read and verified now, so a bad array fails the load
        return header, base

    @cached_property
    def _hashes(self) -> np.ndarray:
        """Every window hash. A writer's reader loads this only if it is used."""
        import numpy as np

        at, length, digest = self._span
        with self.path.open("rb") as fh:
            fh.seek(at)
            raw = fh.read(length)
        if hashlib.sha256(raw).digest() != digest:
            raise ValueError("token cache window hashes do not match")
        return np.frombuffer(raw, _HASH)

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None

    def packed(self, key: str) -> Packed | None:
        """The stored blocks of *key*; a damaged one leaves :attr:`records`."""
        first, count, offset, length, digest, _nloc = self.records[key]
        hashes = block = b""
        # ValueError: the hash array, loaded on first use, no longer verifies.
        with contextlib.suppress(OSError, ValueError):
            hashes = self._hashes[first : first + count].tobytes()
            if self._handle is None:
                self._handle = self.path.open("rb")
            self._handle.seek(offset)
            block = self._handle.read(length)
        if _digest(hashes, block) != digest:
            del self.records[key]
            self.damaged = True
            return None
        return hashes, block

    def read(self, key: str) -> TokenEntry | None:
        import numpy as np

        packed = self.packed(key)
        if packed is None:
            return None
        hashes, block = packed
        # Its digest matched the one in the sealed header, on these same bytes.
        kinds, names, nloc, places = pickle.loads(block)  # repowise-security-ignore: pickle_loads
        columns = np.frombuffer(places, _PLACE).reshape(-1, 3).T.tolist()
        windows = list(zip(np.frombuffer(hashes, _HASH).tolist(), *columns, strict=True))
        return kinds, names, nloc, windows

    def sharing(self, keys: Iterable[str], wanted: set[int]) -> dict[str, tuple[int, bool]]:
        """``key -> (nloc, has a window hash in *wanted*)`` without reading a block."""
        import numpy as np

        if wanted and len(self._hashes):
            targets = np.sort(np.fromiter(wanted, _HASH, len(wanted)))
            nearest = np.minimum(np.searchsorted(targets, self._hashes), len(targets) - 1)
            found = np.flatnonzero(targets[nearest] == self._hashes)
        else:
            found = np.empty(0, dtype=np.intp)
        out: dict[str, tuple[int, bool]] = {}
        for key in keys:
            first, count, *_, nloc = self.records[key]
            at = int(found.searchsorted(first))
            out[key] = (nloc, at < len(found) and bool(found[at] < first + count))
        return out


def write_base(
    path: Path,
    header: dict[str, Any],
    entries: Iterable[tuple[str, int, Packed]],
    *,
    domain: str,
    before_replace: Callable[[], None],
) -> TokenBase:
    """Atomically write *entries* as ``(key, nloc, blocks)`` and return the reader.

    The window hashes follow the blocks, so they wait in a scratch file and are
    never held in memory together.

    *before_replace* closes the reader *entries* may copy from: Windows cannot
    replace an open file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = make_temp_file(path.parent, prefix=path.name, suffix=".pkltmp")
    try:
        records: dict[str, _Record] = {}
        digest = hashlib.sha256()
        first = 0
        with os.fdopen(fd, "wb") as out, tempfile.TemporaryFile(dir=path.parent) as spill:
            out.write(_MAGIC + _HEADER_AT.pack(0))
            for key, nloc, (hashes, block) in entries:
                count = len(hashes) // 8
                records[key] = (first, count, out.tell(), len(block), _digest(hashes, block), nloc)
                out.write(block)
                spill.write(hashes)
                first += count
            hashes_at = out.tell()
            spill.seek(0)
            while chunk := spill.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
            header_at = out.tell()
            sealed = {
                **header,
                "files": records,
                "hashes_at": hashes_at,
                "hashes_digest": digest.digest(),
            }
            out.write(seal(pickle.dumps(sealed, protocol=pickle.HIGHEST_PROTOCOL), domain=domain))
            out.seek(len(_MAGIC))
            out.write(_HEADER_AT.pack(header_at))
        before_replace()
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return TokenBase(path, records, (hashes_at, header_at - hashes_at, digest.digest()))
