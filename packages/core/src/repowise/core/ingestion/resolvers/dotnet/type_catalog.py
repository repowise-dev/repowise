"""Which public type each .NET namespace holds, for binding a name a ``using`` brings in.

``_data/types.json.gz`` lists the public types and members of the .NET
Framework, .NET Standard, .NET, ASP.NET Core, Windows desktop, EF Core and EF 6
reference assemblies, written by ``scripts/gen_dotnet_type_catalog.py``. Its
header names each source package with its version, licence and hash. It is read
once, when a C# file first needs it.

A type name carries its generic arity as the CLR spells it (``List`1``) and a
nested type its outer one (``Environment.SpecialFolder``).
"""

from __future__ import annotations

import gzip
import json
import re
from collections.abc import Iterable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, NamedTuple

from .msbuild import runtime_id

CATALOG_PATH = Path(__file__).parent / "_data" / "types.json.gz"

_CORE_TFM = re.compile(r"net(?:coreapp)?(\d+)\.\d")

#: ``certain``: in every framework the project may target. ``possible``: in some.
Held = Literal["certain", "possible"]


class _Taken(NamedTuple):
    """Argument counts a member takes, in the framework versions of a mask."""

    frames: int
    arguments: range


def _arguments(spelled: str) -> range:
    """``2``, ``1-3`` or ``0+`` (a ``params`` method) as counts, none for no method."""
    if not spelled:
        return range(0)
    if spelled.endswith("+"):
        return range(int(spelled[:-1]), 1 << 30)
    low, _, high = spelled.partition("-")
    return range(int(low), int(high or low) + 1)


def with_enclosing(namespaces: Iterable[str]) -> frozenset[str]:
    """*namespaces* and every namespace around them (``System.Web`` adds ``System``)."""
    return frozenset(
        ns.rsplit(".", depth)[0] for ns in namespaces for depth in range(ns.count(".") + 1)
    )


class TypeCatalog:
    """Lookups over the catalog. A set of framework versions is a bit mask."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._frames: list[str] = data["frames"]
        self._types: dict[str, dict[str, list]] = data["namespaces"]
        self._held_in: dict[str, int] = {}
        self._members: dict[tuple[str, str, int], dict[str, list[_Taken]]] = {}
        #: Every namespace holding a type, and each one around it.
        self.namespaces: frozenset[str] = with_enclosing(self._types)

    def frames_of(self, target_frameworks: Iterable[str]) -> int:
        """The catalogued versions standing for *target_frameworks* (``net8.0``,
        ``net472``, ``v4.7.2``), 0 when none is known.

        A version between two catalogued ones (``net7.0``) stands for both, so
        only a type both hold is certain.
        """
        mask = 0
        for tfm in target_frameworks:
            for name in self._standing_for(tfm.strip().lower().split("-")[0]):
                mask |= 1 << self._frames.index(name)
        return mask

    def _standing_for(self, tfm: str) -> tuple[str, ...]:
        if runtime_id(tfm) == "dotnet-framework":
            return ("net48",)
        if tfm.startswith("netstandard"):
            return ("netstandard2.1",) if tfm == "netstandard2.1" else ("netstandard2.0",)
        match = _CORE_TFM.match(tfm)
        if match is None:
            return ()
        version = int(match.group(1))
        held = sorted(int(m.group(1)) for f in self._frames if (m := _CORE_TFM.match(f)))
        if version < held[0]:
            return ("netstandard2.1", f"net{held[0]}.0")
        below = max(v for v in held if v <= version)
        above = min((v for v in held if v >= version), default=below)
        return (f"net{below}.0", f"net{above}.0")

    def _relevant(self, namespace: str, frames: int) -> int:
        """The versions holding *namespace* that the project targets, else all that hold it."""
        held = self._held_in.get(namespace)
        if held is None:
            held = 0
            for entry in self._types[namespace].values():
                held |= entry[0]
            self._held_in[namespace] = held
        return held & frames or held

    def holds(self, namespace: str, name: str, frames: int = 0) -> Held | None:
        """Whether *namespace* has the public type *name* in the versions *frames*."""
        entry = self._types.get(namespace, {}).get(name)
        if entry is None:
            return None
        relevant = self._relevant(namespace, frames)
        return "certain" if entry[0] & relevant == relevant else "possible"

    def split(self, full_name: str) -> tuple[str, str] | None:
        """``(namespace, type)`` of a catalogued type's full name, or None."""
        at = len(full_name)
        while (at := full_name.rfind(".", 0, at)) > 0:
            if full_name[at + 1 :] in self._types.get(full_name[:at], ()):
                return full_name[:at], full_name[at + 1 :]
        return None

    def _chain(self, full_name: str) -> Iterator[tuple[str, str]]:
        """The type and its bases, nearest first. ``System.Object``, which every
        type derives from, is left out: its members say nothing about the type."""
        queue, seen = [full_name], {full_name}
        while queue:
            found = self.split(queue.pop(0))
            if found is None:
                continue
            yield found
            for base in self._types[found[0]][found[1]][1].split():
                if base not in seen:
                    seen.add(base)
                    queue.append(base)

    def _taken(self, namespace: str, name: str, column: int, member: str) -> list[_Taken]:
        """What the type itself lists for *member*, one entry per range of argument counts."""
        key = (namespace, name, column)
        found = self._members.get(key)
        if found is None:
            entry = self._types[namespace][name]
            found = self._members[key] = {}
            for word in entry[column].split():
                text, _, frames = word.partition("@")
                listed, _, counts = text.partition(":")
                mask = int(frames, 16) if frames else entry[0]
                found.setdefault(listed, []).append(_Taken(mask, _arguments(counts)))
        return found.get(member, [])

    def has_static(self, full_name: str, member: str, arguments: int | None = None) -> bool:
        """Whether *full_name* or a base has the static *member*: any kind of
        member, or with *arguments* a method some overload of which takes that many."""
        return any(
            arguments is None or arguments in taken.arguments
            for namespace, name in self._chain(full_name)
            for taken in self._taken(namespace, name, 2, member)
        )

    def has_method(self, full_name: str, member: str, arguments: int, frames: int = 0) -> bool:
        """Whether ``value.member(...)`` with *arguments* can call *full_name*'s
        own or inherited instance method in every version *frames* the type is in."""
        for namespace, name in self._chain(full_name):
            held = 0
            for taken in self._taken(namespace, name, 3, member):
                if arguments in taken.arguments:
                    held |= taken.frames
            if held:
                relevant = self._relevant(namespace, frames) & self._types[namespace][name][0]
                return held & relevant == relevant
        return False

    def may_have(
        self, full_name: str, member: str, arguments: int | None, *, static: bool = False
    ) -> bool | None:
        """Whether *full_name* or a base has a method *member* in any framework version,
        one some overload of which takes that many *arguments* if they are given. With
        *static* any static member counts too. None where one of the types is not here."""
        unread = self.split(full_name) is None
        for namespace, name in self._chain(full_name):
            for column in (2, 3) if static else (3,):
                for taken in self._taken(namespace, name, column, member):
                    if arguments is None or not taken.arguments or arguments in taken.arguments:
                        return True
            bases = self._types[namespace][name][1].split()
            unread = unread or any(self.split(base) is None for base in bases)
        return None if unread else False

    def nested_in(self, full_name: str, member: str) -> bool:
        """Whether *full_name* or a base declares the nested type *member*."""
        return any(
            f"{name}.{member}" in self._types[namespace]
            for namespace, name in self._chain(full_name)
        )


@lru_cache(maxsize=1)
def type_catalog() -> TypeCatalog:
    """The packaged catalog, read on first use."""
    return TypeCatalog(json.loads(gzip.decompress(CATALOG_PATH.read_bytes())))
