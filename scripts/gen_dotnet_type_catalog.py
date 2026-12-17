"""Build the .NET type catalog from Microsoft's MIT-licensed reference packages.

``using System.Web;`` names a namespace, not its types, so binding
``HttpContext`` to ``System.Web.HttpContext`` needs to know which namespace
holds it. This script reads the public types and members of the reference
assemblies in :data:`SOURCES` (plain zips from nuget.org) straight from their
ECMA-335 metadata and writes the catalog that
``repowise.core.ingestion.resolvers.dotnet.type_catalog`` loads. No .NET SDK
is needed and no code of the assemblies runs.

Only names, parameter counts and base types are kept. Each source's package,
version, licence and SHA-256 goes into the file's header. A package whose
licence is not MIT is refused, which is why ASP.NET MVC 5 and Web API 2
(``Microsoft.AspNet.*``, under the .NET Library EULA) are not in it.

Run ``python scripts/gen_dotnet_type_catalog.py --cache DIR`` after adding a
framework version to :data:`SOURCES`; DIR keeps the downloaded packages.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import struct
import urllib.request
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "packages/core/src/repowise/core/ingestion/resolvers/dotnet/_data/types.json.gz"
NUGET = "https://api.nuget.org/v3-flatcontainer"


@dataclass(frozen=True)
class Source:
    """One package of one *frame*: a framework version, or a package family's version."""

    frame: str
    package: str
    version: str
    #: Folder of the assemblies to read, for a package that holds several builds.
    folder: str = ""
    #: The licence text an older package only links to, where it was read.
    licence_url: str = ""


_EF_CORE = ("", ".Relational", ".Abstractions")
_SHARED_FRAMEWORKS = ("NETCore", "AspNetCore", "WindowsDesktop")

SOURCES: tuple[Source, ...] = (
    Source(
        "net48",
        "Microsoft.NETFramework.ReferenceAssemblies.net48",
        "1.0.3",
        licence_url="https://github.com/microsoft/dotnet/blob/main/LICENSE",
    ),
    Source("netstandard2.0", "NETStandard.Library", "2.0.3", "build/netstandard2.0/ref/"),
    Source("netstandard2.1", "NETStandard.Library.Ref", "2.1.0"),
    *(
        Source(f"net{v}.0", f"Microsoft.{name}.App.Ref", f"{v}.0.0", "ref/")
        for v in (6, 8, 10, 11)
        for name in _SHARED_FRAMEWORKS
    ),
    *(
        Source(f"efcore{v}", f"Microsoft.EntityFrameworkCore{name}", f"{v}.0.0", "lib/")
        for v in (6, 8, 10, 11)
        for name in _EF_CORE
    ),
    Source("ef6", "EntityFramework", "6.5.1", "lib/net45/"),
)

# ---------------------------------------------------------------------------
# ECMA-335 metadata
# ---------------------------------------------------------------------------

# Heap indexes: strings, GUIDs, blobs.
S, G, B = "s", "g", "b"


def _t(table: int) -> str:
    return f"t{table}"


# Coded index: (tag bits, tables a tag selects). ECMA-335 II.24.2.6.
_TYPE_DEF_OR_REF = (2, (2, 1, 27))
_HAS_CONSTANT = (2, (4, 8, 23))
_HAS_ATTRIBUTE = (
    5,
    (6, 4, 1, 2, 8, 9, 10, 0, 14, 23, 20, 17, 26, 27, 32, 35, 38, 39, 40, 42, 44, 43),
)
_HAS_MARSHAL = (1, (4, 8))
_HAS_SECURITY = (2, (2, 6, 32))
_MEMBER_PARENT = (3, (2, 1, 26, 6, 27))
_HAS_SEMANTICS = (1, (20, 23))
_METHOD = (1, (6, 10))
_FORWARDED = (1, (4, 6))
_IMPLEMENTATION = (2, (38, 35, 39))
_ATTRIBUTE_TYPE = (3, (6, 10))
_RESOLUTION_SCOPE = (2, (0, 26, 35, 1))
_GENERIC_OWNER = (1, (2, 6))

TYPE_REF, TYPE_DEF, FIELD, METHOD, PARAM, INTERFACE_IMPL = 1, 2, 4, 6, 8, 9
MEMBER_REF, ATTRIBUTE, TYPE_SPEC, NESTED = 10, 12, 27, 41

# Columns of each table in order: an int is a fixed width in bytes. II.22.
_TABLES: dict[int, tuple] = {
    0: (2, S, G, G, G),
    1: (_RESOLUTION_SCOPE, S, S),
    2: (4, S, S, _TYPE_DEF_OR_REF, _t(4), _t(6)),
    3: (_t(4),),
    4: (2, S, B),
    5: (_t(6),),
    6: (4, 2, 2, S, B, _t(8)),
    7: (_t(8),),
    8: (2, 2, S),
    9: (_t(2), _TYPE_DEF_OR_REF),
    10: (_MEMBER_PARENT, S, B),
    11: (2, _HAS_CONSTANT, B),
    12: (_HAS_ATTRIBUTE, _ATTRIBUTE_TYPE, B),
    13: (_HAS_MARSHAL, B),
    14: (2, _HAS_SECURITY, B),
    15: (2, 4, _t(2)),
    16: (4, _t(4)),
    17: (B,),
    18: (_t(2), _t(20)),
    19: (_t(20),),
    20: (2, S, _TYPE_DEF_OR_REF),
    21: (_t(2), _t(23)),
    22: (_t(23),),
    23: (2, S, B),
    24: (2, _t(6), _HAS_SEMANTICS),
    25: (_t(2), _METHOD, _METHOD),
    26: (S,),
    27: (B,),
    28: (2, _FORWARDED, S, _t(26)),
    29: (4, _t(4)),
    30: (4, 4),
    31: (4,),
    32: (4, 2, 2, 2, 2, 4, B, S, S),
    33: (4,),
    34: (4, 4, 4),
    35: (2, 2, 2, 2, 4, B, S, S, B),
    36: (4, _t(35)),
    37: (4, 4, 4, _t(35)),
    38: (4, S, B),
    39: (4, 4, S, S, _IMPLEMENTATION),
    40: (4, 4, S, _IMPLEMENTATION),
    41: (_t(2), _t(2)),
    42: (2, 2, _GENERIC_OWNER, S),
    43: (_METHOD, B),
    44: (_t(42), _TYPE_DEF_OR_REF),
}
_HEAP_BIT = {S: 1, G: 2, B: 4}


class NotManagedError(ValueError):
    """The file holds no .NET metadata."""


def _metadata_offset(data: bytes) -> int:
    """File offset of the metadata root of a PE image. II.25."""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    sections, optional_size = struct.unpack_from("<H12xH", data, pe + 6)
    optional = pe + 24
    wide = struct.unpack_from("<H", data, optional)[0] == 0x20B
    directories = optional + (112 if wide else 96)
    table = [
        struct.unpack_from("<IIII", data, optional + optional_size + 40 * i + 8)
        for i in range(sections)
    ]

    def offset(rva: int) -> int:
        for virtual_size, address, raw_size, raw in table:
            if address <= rva < address + max(virtual_size, raw_size):
                return rva - address + raw
        raise NotManagedError

    header = struct.unpack_from("<I", data, directories + 8 * 14)[0]
    if not header:
        raise NotManagedError
    return offset(struct.unpack_from("<I", data, offset(header) + 8)[0])


class Metadata:
    """The tables of one assembly; row numbers are 1-based, as in the format."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        streams = self._streams(_metadata_offset(data))
        self._strings, self._blobs = streams["#Strings"], streams["#Blob"]
        self._read_tables(streams["#~"])

    def _streams(self, root: int) -> dict[str, int]:
        at = root + 16 + struct.unpack_from("<I", self.data, root + 12)[0]
        count = struct.unpack_from("<H", self.data, at + 2)[0]
        at += 4
        streams = {}
        for _ in range(count):
            end = self.data.index(b"\0", at + 8)
            name = self.data[at + 8 : end].decode()
            streams[name] = root + struct.unpack_from("<I", self.data, at)[0]
            at += 8 + (end - at - 8) // 4 * 4 + 4
        return streams

    def _read_tables(self, at: int) -> None:
        heaps, valid = struct.unpack_from("<6xBxQ", self.data, at)
        at += 24
        present = [i for i in range(64) if valid >> i & 1]
        counts = dict(
            zip(present, struct.unpack_from(f"<{len(present)}I", self.data, at), strict=True)
        )
        at += 4 * len(present)

        def width(column: int | str | tuple) -> int:
            if isinstance(column, int):
                return column
            if isinstance(column, tuple):
                bits, tables = column
                return 4 if max(counts.get(t, 0) for t in tables) >= 1 << (16 - bits) else 2
            if column in _HEAP_BIT:
                return 4 if heaps & _HEAP_BIT[column] else 2
            return 4 if counts.get(int(column[1:]), 0) > 0xFFFF else 2

        self._tables: dict[int, list[tuple[int, ...]]] = {}
        for table in present:
            codes = "".join({1: "B", 2: "H", 4: "I"}[width(c)] for c in _TABLES[table])
            row = struct.Struct("<" + codes)
            size = row.size * counts[table]
            self._tables[table] = list(row.iter_unpack(self.data[at : at + size]))
            at += size

    def rows(self, table: int) -> list[tuple[int, ...]]:
        return self._tables.get(table, [])

    def string(self, index: int) -> str:
        start = self._strings + index
        return self.data[start : self.data.index(b"\0", start)].decode()

    def number(self, at: int) -> tuple[int, int]:
        """``(value, next offset)`` of a compressed unsigned integer. II.23.2."""
        first = self.data[at]
        if first < 0x80:
            return first, at + 1
        if first < 0xC0:
            return (first & 0x3F) << 8 | self.data[at + 1], at + 2
        return struct.unpack_from(">I", self.data, at)[0] & 0x1FFFFFFF, at + 4

    def blob(self, index: int) -> int:
        """Offset of a blob's content."""
        return self.number(self._blobs + index)[1]


# ---------------------------------------------------------------------------
# Public types
# ---------------------------------------------------------------------------

#: ``(fewest, most)`` arguments a method's overloads take.
Arity = tuple[int, int]
#: The most a ``params`` method takes.
OPEN = 999
#: Argument counts from here on are spelled as open-ended. No listed method
#: without ``params`` takes as many.
MOST = 40
#: What the compiler marks a ``params`` parameter with: an array, a collection.
_PARAMS_MARKS = frozenset(
    {
        ("System", "ParamArrayAttribute"),
        ("System.Runtime.CompilerServices", "ParamCollectionAttribute"),
    }
)


@dataclass
class ClrType:
    namespace: str
    #: ``Outer.Inner``, with each segment's generic arity as the CLR spells it (``List`1``).
    name: str
    #: The base class, or an interface's base interfaces.
    bases: list[str]
    #: Public and protected members by name, with each overload's arity; none
    #: for a member that is no method.
    static: dict[str, set[Arity]] = field(default_factory=dict)
    #: Instance methods only.
    instance: dict[str, set[Arity]] = field(default_factory=dict)


def _visible(access: int) -> bool:
    """Public, protected or protected internal."""
    return access & 7 in (4, 5, 6)


class Assembly:
    """The public surface of one assembly."""

    def __init__(self, data: bytes) -> None:
        self.md = Metadata(data)
        self.types = self.md.rows(TYPE_DEF)
        self.outer = dict(self.md.rows(NESTED))
        self.interfaces: dict[int, list[int]] = {}
        for owner, interface in self.md.rows(INTERFACE_IMPL):
            self.interfaces.setdefault(owner, []).append(interface)
        self.param_arrays = self._param_arrays()

    def _defined(self, row: int) -> tuple[str, str]:
        _, name, namespace, *_ = self.types[row - 1]
        if row in self.outer:
            space, outer = self._defined(self.outer[row])
            return space, f"{outer}.{self.md.string(name)}"
        return self.md.string(namespace), self.md.string(name)

    def _referenced(self, row: int) -> tuple[str, str]:
        scope, name, namespace = self.md.rows(TYPE_REF)[row - 1]
        if scope & 3 == 3:
            space, outer = self._referenced(scope >> 2)
            return space, f"{outer}.{self.md.string(name)}"
        return self.md.string(namespace), self.md.string(name)

    def _named(self, coded: int) -> str:
        """The full name a TypeDefOrRef index spells, "" for none."""
        tag, row = coded & 3, coded >> 2
        if not row:
            return ""
        if tag == 2:
            at = self.md.blob(self.md.rows(TYPE_SPEC)[row - 1][0])
            if self.md.data[at] != 0x15:  # not a generic instantiation
                return ""
            coded = self.md.number(at + 2)[0]
            tag, row = coded & 3, coded >> 2
        return ".".join(filter(None, self._defined(row) if tag == 0 else self._referenced(row)))

    def _param_arrays(self) -> set[int]:
        """Rows of the parameters marked ``params``."""
        constructors = {
            row << 3 | 3
            for row, (parent, name, _) in enumerate(self.md.rows(MEMBER_REF), 1)
            if parent & 7 == 1
            and self._referenced(parent >> 3) in _PARAMS_MARKS
            and self.md.string(name) == ".ctor"
        }
        for row in range(1, len(self.types) + 1):
            if self._defined(row) in _PARAMS_MARKS:
                constructors.update(method << 3 | 2 for method in self._owned(row, 5, METHOD))
        return {
            parent >> 5
            for parent, constructor, _ in self.md.rows(ATTRIBUTE)
            if parent & 31 == 4 and constructor in constructors
        }

    def _owned(self, row: int, column: int, table: int) -> range:
        """Rows of *table* that type *row* owns, from its first to the next type's first."""
        end = self.types[row][column] if row < len(self.types) else len(self.md.rows(table)) + 1
        return range(self.types[row - 1][column], end)

    def _is_public(self, row: int) -> bool:
        access = self.types[row - 1][0] & 7
        if row in self.outer:
            return access in (2, 4, 7) and self._is_public(self.outer[row])
        return access == 1

    def _arity(self, method: int) -> Arity:
        methods, params = self.md.rows(METHOD), self.md.rows(PARAM)
        at = self.md.blob(methods[method - 1][4])
        if self.md.data[at] & 0x10:  # a generic method lists its type parameter count first
            at = self.md.number(at + 1)[1] - 1
        count = self.md.number(at + 1)[0]
        end = methods[method][5] if method < len(methods) else len(params) + 1
        rows = range(methods[method - 1][5], end)
        optional = sum(1 for row in rows if params[row - 1][0] & 0x10)
        if any(row in self.param_arrays for row in rows):
            return min(count - optional, count - 1), OPEN
        return count - optional, count

    def _add_methods(self, found: ClrType, row: int) -> None:
        for method in self._owned(row, 5, METHOD):
            _, _, flags, name_index, _, _ = self.md.rows(METHOD)[method - 1]
            name, static = self.md.string(name_index), bool(flags & 0x10)
            if not _visible(flags) or name.startswith((".", "op_")):
                continue
            if flags & 0x800 and name.startswith(("get_", "set_", "add_", "remove_")):
                if static:
                    found.static.setdefault(name.split("_", 1)[1], set())
                continue
            side = found.static if static else found.instance
            side.setdefault(name, set()).add(self._arity(method))

    def public_types(self) -> Iterator[ClrType]:
        for row, (flags, _, _, extends, *_) in enumerate(self.types, 1):
            if not self._is_public(row):
                continue
            bases = self.interfaces.get(row, []) if flags & 0x20 else [extends]
            found = ClrType(*self._defined(row), [b for b in map(self._named, bases) if b])
            for member in self._owned(row, 4, FIELD):
                access, name, _ = self.md.rows(FIELD)[member - 1]
                if _visible(access) and access & 0x10:
                    found.static.setdefault(self.md.string(name), set())
            self._add_methods(found, row)
            yield found


# ---------------------------------------------------------------------------
# The catalog
# ---------------------------------------------------------------------------


def fetch(source: Source, cache: Path) -> bytes:
    name = f"{source.package}.{source.version}.nupkg".lower()
    path = cache / name
    if not path.exists():
        url = f"{NUGET}/{source.package.lower()}/{source.version}/{name}"
        with urllib.request.urlopen(url, timeout=300) as response:
            path.write_bytes(response.read())
    return path.read_bytes()


def licence_of(source: Source, package: zipfile.ZipFile) -> str:
    """``MIT``, read from the package itself; any other licence stops the build."""
    nuspec = next(n for n in package.namelist() if n.endswith(".nuspec"))
    spec = package.read(nuspec).decode("utf-8-sig")
    if '<license type="expression">MIT</license>' in spec:
        return "MIT"
    bundled = next(
        (n for n in package.namelist() if re.fullmatch(r"LICENSE(\.TXT)?", n, re.I)), None
    )
    if bundled and re.match(r"\s*(The )?MIT License", package.read(bundled).decode("utf-8-sig")):
        return "MIT"
    if source.licence_url and "https://github.com/Microsoft/dotnet/blob/master/LICENSE" in spec:
        return f"MIT ({source.licence_url})"
    raise SystemExit(f"{source.package} {source.version}: not an MIT licence")


def assemblies(source: Source, package: zipfile.ZipFile) -> Iterator[ClrType]:
    for name in sorted(package.namelist()):
        if name.startswith(source.folder) and name.endswith(".dll"):
            try:
                yield from Assembly(package.read(name)).public_types()
            except NotManagedError:
                continue


@dataclass
class Merged:
    """One type over every frame that holds it: each member with the frames it
    is in, and the frames each argument count is taken in."""

    frames: int = 0
    bases: list[str] = field(default_factory=list)
    static: dict[str, dict[int | None, int]] = field(default_factory=dict)
    instance: dict[str, dict[int | None, int]] = field(default_factory=dict)

    def add(self, found: ClrType, bit: int) -> None:
        self.frames |= bit
        self.bases = found.bases
        for held, members in ((self.static, found.static), (self.instance, found.instance)):
            for name, arities in members.items():
                counts = {n for low, high in arities for n in range(low, min(high, MOST) + 1)}
                entry = held.setdefault(name, {})
                for count in counts or {None}:
                    entry[count] = entry.get(count, 0) | bit

    def spell(self, members: dict[str, dict[int | None, int]]) -> str:
        """``Join:1+ Sleep:1 Current Yield:0@6``: each member with a range of
        argument counts it takes, and the frames it is taken in (hex) where
        those are not all of the type's. A member may be listed several times."""
        return " ".join(
            f"{name}{counts}" + ("" if frames == self.frames else f"@{frames:x}")
            for name, taken in sorted(members.items())
            for counts, frames in _runs(taken)
        )


def _runs(taken: dict[int | None, int]) -> Iterator[tuple[str, int]]:
    """Each run of counts taken in the same frames, as ``(":1-3", frames)``."""
    if None in taken:
        yield "", taken[None]
    counts = sorted(c for c in taken if c is not None)
    start = 0
    for i, count in enumerate(counts):
        following = counts[i + 1] if i + 1 < len(counts) else None
        if following == count + 1 and taken[following] == taken[count]:
            continue
        low = counts[start]
        end = "+" if count == MOST else f"-{count}" if count != low else ""
        yield f":{low}{end}", taken[count]
        start = i + 1


#: Bases every type of its kind has.
_IMPLIED_BASES = frozenset({"System.Object", "System.ValueType", "System.MulticastDelegate"})


def build(cache: Path) -> dict:
    frames = list(dict.fromkeys(s.frame for s in SOURCES))
    merged: dict[str, dict[str, Merged]] = {}
    sources = []
    for source in SOURCES:
        data = fetch(source, cache)
        with zipfile.ZipFile(BytesIO(data)) as package:
            sources.append(
                {
                    "frame": source.frame,
                    "package": source.package,
                    "version": source.version,
                    "licence": licence_of(source, package),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
            bit = 1 << frames.index(source.frame)
            for found in assemblies(source, package):
                # ``*.Internal`` is public by accident: its owners say not to use it.
                if found.namespace and not found.namespace.endswith(".Internal"):
                    types = merged.setdefault(found.namespace, {})
                    types.setdefault(found.name, Merged()).add(found, bit)
    return {
        "about": "Public .NET type and member names. Written by scripts/gen_dotnet_type_catalog.py.",
        "snapshot": date.today().isoformat(),
        "frames": frames,
        "sources": sources,
        # {namespace: {type: [frames it is in, bases, static members, instance methods]}}
        "namespaces": {
            namespace: {
                name: [
                    t.frames,
                    " ".join(b for b in t.bases if b not in _IMPLIED_BASES),
                    t.spell(t.static),
                    t.spell(t.instance),
                ]
                for name, t in sorted(types.items())
            }
            for namespace, types in sorted(merged.items())
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--cache", type=Path, required=True, help="folder for the downloaded packages"
    )
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    catalog = build(args.cache)
    text = json.dumps(catalog, separators=(",", ":"), ensure_ascii=False)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_bytes(gzip.compress(text.encode(), 9, mtime=0))
    count = sum(map(len, catalog["namespaces"].values()))
    print(
        f"{OUTPUT.name}: {count} types, {len(catalog['namespaces'])} namespaces, {OUTPUT.stat().st_size} bytes"
    )


if __name__ == "__main__":
    main()
