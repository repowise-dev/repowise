"""End-of-life facts for runtimes and frameworks, from a dated offline snapshot.

``_data/eol.json`` holds one row per release cycle for ``java``, ``dotnet``,
``dotnet-framework``, ``python``, ``node``, ``spring-boot`` and
``spring-framework``. Each row was written from the vendor's own lifecycle
page, named in its ``source``. Nothing here touches the network.

A row's dates are ISO dates, or a year and month where the vendor names only
a month. ``eol`` is the end of free security fixes (for ``java``, the
Eclipse Temurin OpenJDK builds), ``None`` when the vendor sets no date (.NET
Framework 4.7 and later follow the Windows release they ship with).
``support`` is the end of active support where the vendor separates it (Node
LTS maintenance, Oracle Premier Support) and ``extended`` the end of paid
extended support (Oracle Extended Support, Spring commercial support).
``lts`` marks a cycle the vendor supports for longer than its neighbours
(Java, .NET and Node LTS releases, Spring's extended-support generations).

:func:`lookup` places a version as a build declares it in its cycle: ``1.8``
is Java 8, ``net48`` and ``v4.8`` are .NET Framework 4.8, ``net8.0`` and
``netcoreapp3.1`` are .NET 8.0 and 3.1. A range (``>=3.8``, ``^18``,
``16 || 18``) or a target list (``net6.0;net8.0``) resolves to the lowest
cycle it admits, and the match says so.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import Path

from repowise.core.inventory.versions import release_parts

EOL_PATH = Path(__file__).parent / "_data" / "eol.json"

#: The shape of ``eol.json`` this module reads.
SCHEMA = 1


@dataclass(frozen=True)
class EolCycle:
    """One release cycle of a product, as its vendor's lifecycle page gives it."""

    product: str
    cycle: str
    release: str | None
    eol: str | None
    lts: bool
    support: str | None
    extended: str | None
    source: tuple[str, ...]


@dataclass(frozen=True)
class EolMatch:
    """The cycle a declared version falls in.

    *lowest_admitted* is True when *declared* is a range: *cycle* is then the
    lowest cycle the range admits, not the one a build necessarily uses.
    """

    declared: str
    cycle: EolCycle
    lowest_admitted: bool


@lru_cache(maxsize=1)
def _load() -> dict:
    data = json.loads(EOL_PATH.read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA:
        raise ValueError(f"{EOL_PATH.name}: schema {data.get('schema')!r}, expected {SCHEMA}")
    return data


def snapshot_date() -> str:
    """The date the snapshot was taken (``YYYY-MM-DD``)."""
    return _load()["snapshot"]


@cache
def cycles(product: str) -> tuple[EolCycle, ...]:
    """Every cycle of *product*, oldest first; empty for a product the snapshot does not cover."""
    rows = _load()["products"].get(product) or []
    out = [
        EolCycle(
            product=product,
            cycle=r["cycle"],
            release=r.get("release"),
            eol=r.get("eol"),
            lts=bool(r.get("lts")),
            support=r.get("support"),
            extended=r.get("extended"),
            source=tuple(r.get("source") or ()),
        )
        for r in rows
    ]
    return tuple(sorted(out, key=lambda c: release_parts(c.cycle) or ()))


_JAVA_ENUM = re.compile(r"VERSION_(\d+(?:_\d+)?)$")
_DOTNET_TFM = re.compile(r"^(?:netcoreapp|net)(\d+\.\d+)(?:-[\w.]+)?$", re.IGNORECASE)
_FRAMEWORK_TFM = re.compile(r"^net(\d)(\d)(\d)?$", re.IGNORECASE)
#: Characters that make a declaration a range rather than one version.
_RANGE_CHARS = re.compile(r"[<>=~^!|,;*\s]|\.[xX](?:\.|$)")
_OPERATOR_GAP = re.compile(r"(===|>=|<=|==|!=|~=|>|<|=|~|\^)\s+")
_CONSTRAINT = re.compile(r"^(===|>=|<=|==|!=|~=|>|<|=|~|\^)?(.+)$")
#: Constraints that cap a range from above or exclude a version: no lower bound.
_NOT_LOWER = frozenset({"<", "<=", "!="})
_HYPHEN_RANGE = re.compile(r"\s+-\s+")


def _normalise(product: str, text: str) -> str:
    """The version *text* names, in the product's cycle numbering."""
    text = text.strip()
    if product == "java":
        # Gradle's JavaVersion.VERSION_1_8 / VERSION_17.
        if m := _JAVA_ENUM.search(text):
            text = m.group(1).replace("_", ".")
        parts = release_parts(text)
        # 1.8 is Java 8: the "1." prefix ended with Java 9.
        if parts and parts[0] == 1 and len(parts) > 1:
            return ".".join(str(p) for p in parts[1:])
    elif product == "dotnet":
        if m := _DOTNET_TFM.match(text):
            return m.group(1)
    elif product == "dotnet-framework":
        # net48 is 4.8, net472 is 4.7.2.
        if m := _FRAMEWORK_TFM.match(text):
            return ".".join(g for g in m.groups() if g)
    return text


def _cycle_of(rows: tuple[EolCycle, ...], version: str) -> EolCycle | None:
    """The cycle whose numbers lead *version*'s, the most specific one when several do."""
    parts = release_parts(version)
    if not parts:
        return None
    found = [
        (len(cycle), row)
        for row in rows
        if (cycle := release_parts(row.cycle) or ())
        and (parts + (0,) * len(cycle))[: len(cycle)] == cycle
    ]
    return max(found, key=lambda f: f[0])[1] if found else None


def _lower_bounds(spec: str) -> list[list[str]] | None:
    """Per ``||`` alternative, the versions its constraints start from.

    ``None`` when an alternative has no lower bound (``<3``, ``*``), since the
    range then admits every cycle, or an exclusive one (``>18``), which npm
    reads as ``>=19.0.0`` and PEP 440 as above ``18.0``. Exclusions
    (``!=3.8.*``) are not applied to the start.
    """
    out: list[list[str]] = []
    # A multi-targeted project (TargetFrameworks "net6.0;net8.0") admits each target.
    for alt in spec.replace(";", "||").split("||"):
        # netstandard is a library contract, not a runtime: it bounds no cycle.
        if alt.strip().lower().startswith("netstandard"):
            continue
        lows = _starts(alt)
        if not lows:
            return None
        out.append(lows)
    return out or None


def _starts(alt: str) -> list[str] | None:
    """The versions one alternative's constraints start from; ``None`` on an exclusive start."""
    # An npm hyphen range "1.2 - 2.3" starts at its left end.
    alt = _HYPHEN_RANGE.split(alt, maxsplit=1)[0]
    lows = []
    for token in re.split(r"[,\s]+", _OPERATOR_GAP.sub(r"\1", alt).strip()):
        m = _CONSTRAINT.match(token)
        if m and m.group(1) == ">":
            return None
        if m and m.group(1) not in _NOT_LOWER:
            lows.append(m.group(2))
    return lows


def lookup(product: str, declared: str | None) -> EolMatch | None:
    """The cycle *declared* falls in for *product*, or ``None`` when it names no known cycle.

    *product* is a runtime or framework id (``java``, ``dotnet``,
    ``dotnet-framework``, ``python``, ``node``, ``spring-boot``,
    ``spring-framework``); *declared* is the version as the build declares
    it. ``netstandard`` targets and versions older than the snapshot's first
    cycle give ``None``.
    """
    rows = cycles(product)
    if not rows or not declared or not isinstance(declared, str):
        return None
    if not _RANGE_CHARS.search(declared):
        row = _cycle_of(rows, _normalise(product, declared))
        return EolMatch(declared, row, False) if row is not None else None
    row = _lowest_cycle(rows, product, declared)
    return EolMatch(declared, row, True) if row is not None else None


def _lowest_cycle(rows: tuple[EolCycle, ...], product: str, spec: str) -> EolCycle | None:
    """The lowest cycle the range *spec* admits, or ``None`` when a bound names no cycle."""
    bounds = _lower_bounds(spec)
    if bounds is None:
        return None
    order = {row.cycle: i for i, row in enumerate(rows)}
    lowest: list[EolCycle] = []
    for lows in bounds:
        found = [c for v in lows if (c := _cycle_of(rows, _normalise(product, v))) is not None]
        if len(found) < len(lows):
            return None
        # Within one alternative every constraint holds: the highest start binds.
        lowest.append(max(found, key=lambda c: order[c.cycle]))
    return min(lowest, key=lambda c: order[c.cycle])


__all__ = [
    "EolCycle",
    "EolMatch",
    "cycles",
    "lookup",
    "snapshot_date",
]
