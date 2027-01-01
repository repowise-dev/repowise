"""What an edit has to redo: the declarations each file's answers rest on, kept between
builds, and the declarations an edit moved.

A file's row holds the leaves of :class:`~.reads.ReadLog`, misses included. Nothing of a
cached answer is kept, so a file that is answered again replaces its own row and no
other changes. A row is right only for the import targets it was made with.
"""

from __future__ import annotations

import pickle
import zlib
from array import array
from collections.abc import Collection, Mapping
from typing import Any

from .facts import Header, Member
from .index import Index, head
from .reads import Key, ReadLog

#: The languages rows are kept for: those with an engine whose changed declarations an
#: update patches around. One that logs more kinds of keys (C#'s "ns" and
#: "project") needs them in :func:`changed_keys` first.
READS_KEPT = frozenset({"python", "typescript", "javascript", "rust", "cpp"})

#: Per file, each key once. Tuples, as a set takes three times the memory of one, or more.
Rows = Mapping[str, tuple[Key, ...]]


def pack_rows(rows: Rows) -> bytes:
    held: dict[Key, int] = {}
    packed = {
        path: array("I", sorted(held.setdefault(key, len(held)) for key in row)).tobytes()
        for path, row in rows.items()
    }
    # Pickle writes a string again for each object that holds it, and headers may be read apart.
    one: dict[Any, Any] = {}
    keys = tuple([tuple([one.setdefault(part, part) for part in key]) for key in held])
    return zlib.compress(pickle.dumps((keys, packed), 5), 1)


def unpack_rows(packed: bytes) -> dict[str, tuple[Key, ...]]:
    # The seal of the file they are kept in is checked before these bytes are read.
    keys, rows = pickle.loads(zlib.decompress(packed))  # repowise-security-ignore: pickle_loads
    out: dict[str, tuple[Key, ...]] = {}
    for path, raw in rows.items():
        numbers = array("I")
        numbers.frombytes(raw)
        out[path] = tuple([keys[i] for i in numbers])
    return out


def _bare(member: Member) -> Member:
    """*member* without where in its file it stands."""
    return member._replace(line=0, body=None if member.body is None else 0)


def _declared(path: str, header: Header | None) -> dict[Key, list[Any]]:
    """What *path* declares, under the keys a reader asks for it with."""
    out: dict[Key, list[Any]] = {}
    if header is None:
        return out
    # An index of this one file names its types and members as the engine's does.
    index = Index(None, ReadLog())  # type: ignore[arg-type]
    members = index.add_file(path, header, path)
    for info in index.types.values():
        out.setdefault(("type", info.name), []).append(
            (info.key, [f.decl._replace(line=0, members=()) for f in info.fragments])
        )
        out.setdefault(("callable", info.name), []).append(info.key)
        out.setdefault(("names", info.key), []).extend(sorted(info.members))
        for fragment in info.fragments:
            decl = fragment.decl
            if decl.kind == "impl":
                out.setdefault(("impl", head(decl.target, decl.tparams)), []).append(info.key)
            for base in decl.bases:
                out.setdefault(("derived", head(base, decl.tparams)), []).append(info.key)
    for member in members:
        owner = member.owner
        key = ("export", path) if owner is None else ("member", owner.key)
        out.setdefault((*key, member.name), []).append(_bare(member.decl))
        if owner is None:
            out["exporting", member.name] = [path]
        if member.is_function:
            out.setdefault(("callable", member.name.partition("(")[0].partition("#")[0]), []).append(key)
        if owner is not None:
            out.setdefault(("declaring", member.name), []).append(owner.key)
        if member.decl.receiver is not None:
            out.setdefault(("ext", member.name), []).append(_bare(member.decl))
    return out


def changed_keys(path: str, before: Header | None, after: Header | None) -> set[Key]:
    """The keys of what an edit to *path* declares differently. None: no such file.

    An import is a declaration too. That one leads elsewhere though nobody edited it is
    for the caller to say (``("import", path, module)``), and that the includes of a file
    do (``("reach", path)``) shows only once the graph is built."""
    old, new = _declared(path, before), _declared(path, after)
    changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    if before is None or after is None:
        # Whether the repo has that file, and a folder around it.
        parts = path.split("/")
        changed.add(("file", path))
        changed.update(("file", "/".join(parts[:n]) + "/") for n in range(1, len(parts)))
        changed.update(("file", "*/" + "/".join(parts[n:])) for n in range(len(parts)))
    return changed


def readers(rows: Rows, changed: Collection[Key]) -> set[str]:
    """The files with an answer that rests on one of *changed*."""
    wanted = frozenset(changed)
    return {path for path, row in rows.items() if not wanted.isdisjoint(row)}
