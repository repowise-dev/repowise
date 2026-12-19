"""Version ordering per ecosystem, and OSV affected-range evaluation.

Five orderings are known:

* ``pypi``: PEP 440, through ``packaging`` (``1.0rc1 < 1.0 < 1.0.post1``);
* ``npm`` and ``cargo``: SemVer 2.0 (``1.0.0-rc.1 < 1.0.0``; build metadata ignored);
* ``go``: module versions, SemVer with a ``v`` prefix. A pseudo-version
  (``v0.0.0-20230101000000-abcdef123456``) is a SemVer prerelease and orders as one;
  ``+incompatible`` is build metadata.
* ``maven``: Maven's version order specification (``ComparableVersion``).
  Tokens split on ``.``, ``-`` and digit/letter transitions, trailing zeros
  and release qualifiers trimmed, and the qualifiers ordered
  ``alpha < beta < milestone < rc = cr < snapshot < "" = ga = final = release < sp``,
  any other qualifier after these, alphabetically (``2.0.0.M1 < 2.0.0.RC1 <
  2.0.0.RELEASE = 2.0.0 < Hoxton.SR1``).
* ``nuget``: NuGet's SemVer 2.0 with up to four numeric parts. Leading zeros
  and a trailing ``.0`` do not count (``1.0 = 1.0.0.0``), and prerelease
  labels compare case-insensitively.

Every other ecosystem, or a version that does not parse, gives ``None``: the
caller then makes no claim either way. A wrong "not affected" hides a real
advisory, so every unknown stays unknown.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from functools import total_ordering
from pathlib import PurePosixPath
from typing import Any

_SEMVER = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)

#: Ecosystems whose versions order as SemVer (an optional "v" prefix is accepted).
_SEMVER_ECOSYSTEMS = frozenset({"npm", "cargo", "go"})


def _prerelease_key(pre: str | None, *, fold_case: bool = False) -> tuple:
    """SemVer precedence for a prerelease label: a release orders after every prerelease."""
    if pre is None:
        return (1,)
    if fold_case:
        pre = pre.lower()
    return (0, tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split(".")))


def _semver_key(version: str) -> tuple | None:
    m = _SEMVER.match(version.strip())
    if m is None:
        return None
    major, minor, patch, pre = m.groups()
    return (int(major), int(minor), int(patch), _prerelease_key(pre))


_NUGET = re.compile(
    r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def _nuget_key(version: str) -> tuple | None:
    m = _NUGET.match(version.strip())
    if m is None:
        return None
    *parts, pre = m.groups()
    return (*(int(p or 0) for p in parts), _prerelease_key(pre, fold_case=True))


_MAVEN = re.compile(r"^[0-9A-Za-z._-]*[0-9A-Za-z][0-9A-Za-z._-]*$")
#: Maven's meta-versions name no version: they resolve to whatever is newest.
_MAVEN_META = frozenset({"latest", "release"})
_MAVEN_QUALIFIERS = {"alpha": 0, "beta": 1, "milestone": 2, "rc": 3, "snapshot": 4, "": 5, "sp": 6}
_MAVEN_ALIASES = {"cr": "rc", "ga": "", "final": "", "release": ""}
#: ``a1``, ``b1`` and ``m1`` abbreviate alpha, beta and milestone, only when a number follows.
_MAVEN_SHORT = {"a": "alpha", "b": "beta", "m": "milestone"}
_MAVEN_UNKNOWN = len(_MAVEN_QUALIFIERS)
# Token keys: (0, rank, name) a qualifier, (1, n, "") a number after "-" or a
# letter, (2, n, "") a number after ".". This is the specification's order
# ".qualifier" = "-qualifier" < "-number" < ".number".
_MAVEN_DOT_NULL = (2, 0, "")
_MAVEN_DASH_NULL = (0, _MAVEN_QUALIFIERS[""], "")
_MAVEN_NULLS = frozenset({_MAVEN_DOT_NULL, (1, 0, ""), _MAVEN_DASH_NULL})


def _maven_split(version: str) -> list[tuple[str, str, bool]]:
    """``(separator, text, followed by a digit)`` per token; a digit/letter switch separates as "-"."""
    raw: list[list] = [[".", "", False]]
    for ch in version:
        last = raw[-1]
        if ch in ".-":
            raw.append([ch, "", False])
        elif last[1] and ch.isdigit() != last[1][-1].isdigit():
            last[2] = ch.isdigit()
            raw.append(["-", ch, False])
        else:
            last[1] += ch
    return [(sep, text, digit_next) for sep, text, digit_next in raw]


def _maven_token(sep: str, text: str, digit_next: bool) -> tuple:
    if text == "" or text.isdigit():
        return (2 if sep == "." else 1, int(text or 0), "")
    if digit_next:
        text = _MAVEN_SHORT.get(text, text)
    text = _MAVEN_ALIASES.get(text, text)
    rank = _MAVEN_QUALIFIERS.get(text, _MAVEN_UNKNOWN)
    return (0, rank, text if rank == _MAVEN_UNKNOWN else "")


def _maven_tokens(version: str) -> tuple[tuple, ...]:
    """The normalised tokens: every group (from one "-" token to the next) loses its trailing nulls.

    A "." qualifier opens a group, as a "-" one does, only when it ends the
    version or a number follows it directly (``.RELEASE``, ``.M1``, ``.SR1``).
    Between dots (``1.0.foo.1``) it stays in its group, so the zero before it
    still counts.
    """
    raw = _maven_split(version.lower())
    groups: list[list[tuple]] = [[]]
    for i, (sep, text, digit_next) in enumerate(raw):
        token = _maven_token(sep, text, digit_next)
        opens = sep == "-" or (token[0] == 0 and (digit_next or i == len(raw) - 1))
        if opens and groups[-1]:
            groups.append([])
        groups[-1].append(token)
    return tuple(t for group in groups for t in _without_trailing_nulls(group))


def _without_trailing_nulls(group: list[tuple]) -> list[tuple]:
    while group and group[-1] in _MAVEN_NULLS:
        group.pop()
    return group


@total_ordering
class _MavenVersion:
    """A Maven version: the shorter one is padded with the null matching the other's token."""

    __slots__ = ("tokens",)

    def __init__(self, tokens: tuple[tuple, ...]) -> None:
        self.tokens = tokens

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _MavenVersion) and self.tokens == other.tokens

    def __hash__(self) -> int:
        return hash(self.tokens)

    def __lt__(self, other: _MavenVersion) -> bool:
        a, b = self.tokens, other.tokens
        for i in range(max(len(a), len(b))):
            x = a[i] if i < len(a) else _maven_pad(b[i])
            y = b[i] if i < len(b) else _maven_pad(a[i])
            if x != y:
                return x < y
        return False


def _maven_pad(token: tuple) -> tuple:
    return _MAVEN_DOT_NULL if token[0] == 2 else _MAVEN_DASH_NULL


def _maven_key(version: str) -> _MavenVersion | None:
    version = version.strip()
    if not _MAVEN.match(version) or version.lower() in _MAVEN_META:
        return None
    return _MavenVersion(_maven_tokens(version))


def _pep440_key(version: str) -> Any:
    from packaging.version import InvalidVersion, Version

    try:
        return Version(version.strip())
    except InvalidVersion:
        return None


def version_key(ecosystem: str | None, version: str | None) -> Any:
    """A sortable key for *version* in *ecosystem*, or ``None`` when it has no known order."""
    if not version or not isinstance(version, str):
        return None
    if ecosystem == "pypi":
        return _pep440_key(version)
    if ecosystem in _SEMVER_ECOSYSTEMS:
        return _semver_key(version)
    if ecosystem == "maven":
        return _maven_key(version)
    if ecosystem == "nuget":
        return _nuget_key(version)
    return None


def compare_versions(ecosystem: str | None, a: str, b: str) -> int | None:
    """-1, 0 or 1 as *a* orders before, with or after *b*; ``None`` when either has no order."""
    ka, kb = version_key(ecosystem, a), version_key(ecosystem, b)
    if ka is None or kb is None:
        return None
    return (ka > kb) - (ka < kb)


_RELEASE = re.compile(r"^\s*[vV]?(\d+(?:\.\d+)*)")


def release_parts(version: str | None) -> tuple[int, ...] | None:
    """The leading numeric release parts of *version* in any ecosystem: ``v4.7.2`` gives
    ``(4, 7, 2)``, ``3.2.0-M1`` gives ``(3, 2, 0)``, ``18.x`` gives ``(18,)``. ``None`` when it
    does not start with a number."""
    m = _RELEASE.match(version) if isinstance(version, str) else None
    return tuple(int(p) for p in m.group(1).split(".")) if m else None


def is_newer_version(latest: str, current: str) -> bool:
    """Return ``True`` if *latest* is a strictly newer release than *current*.

    Unparsable versions yield ``False`` (no update decision) rather than raising.
    """
    lat = release_parts(latest)
    cur = release_parts(current)
    if lat is None or cur is None:
        return False
    length = max(len(lat), len(cur))
    lat = lat + (0,) * (length - len(lat))
    cur = cur + (0,) * (length - len(cur))
    return lat > cur


# A bare version is exact in Poetry and Pipenv tables (PEP 508 always has an operator).
_PYPI_EXACT = re.compile(r"^\s*(?:===?)?\s*([^,;*\s<>=!~^]+)\s*$")
_NPM_EXACT = re.compile(r"^\s*=?\s*v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?)\s*$")
_CARGO_EXACT = re.compile(r"^\s*=\s*(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?)\s*$")
# ``[1.2.3]``: the one-version range Maven and NuGet both write as a hard pin.
_BRACKET_EXACT = re.compile(r"^\s*\[\s*([^\s,\[\]()]+)\s*\]\s*$")
_BARE = re.compile(r"^\s*([^\s,\[\]()*]+)\s*$")
#: The manifest whose bare Maven version is the one the build uses.
_POM = "pom.xml"


def _npm_alias_spec(spec: str, package: str | None) -> str:
    """*spec* with an alias's ``npm:<package>@`` dropped; empty for an alias of another package."""
    if not spec.startswith("npm:"):
        return spec
    aliased, _, rest = spec[4:].rpartition("@")
    if not aliased or package is None or aliased.casefold() != package.casefold():
        return ""
    return rest


def _declaration_pins(ecosystem: str, manifest: str | None) -> bool:
    """Whether a version declared in *manifest* is the version the build resolves.

    NuGet resolves a direct ``PackageReference`` to the lowest version it
    admits, and a direct dependency wins over a transitive one. Maven picks
    the nearest declaration, so a ``pom.xml`` version is the one used. Gradle
    records its dependencies as ``maven`` too, but resolves to the highest
    version any path asks for, so a Gradle version, even ``[1.2.3]``, is not
    a pin.
    """
    if ecosystem == "nuget":
        return True
    return manifest is not None and PurePosixPath(manifest).name == _POM


def exact_version(
    ecosystem: str | None,
    spec: str | None,
    manifest: str | None = None,
    package: str | None = None,
) -> str | None:
    """The one version a declared *spec* pins, or ``None`` for a range or an unknown form.

    ``==2.31.0`` or a bare ``2.31.0`` (pypi), ``1.2.3`` or ``=1.2.3`` (npm), ``=1.2.3`` (cargo, where a
    bare ``1.2.3`` means ``^1.2.3``), and ``[1.2.3]`` or a bare ``1.2.3`` in a
    NuGet project or a ``pom.xml`` (*manifest*, the declaring file). A go.mod
    ``require`` and a Gradle version are minimums that the build may raise, so
    they pin nothing here. An npm alias (``npm:pg@1.2.3``) pins its registry
    package only: ``None`` unless that is *package*.
    """
    if not spec or not isinstance(spec, str):
        return None
    if ecosystem == "pypi":
        m = _PYPI_EXACT.match(spec)
    elif ecosystem == "npm":
        m = _NPM_EXACT.match(_npm_alias_spec(spec, package))
    elif ecosystem == "cargo":
        m = _CARGO_EXACT.match(spec)
    elif ecosystem in ("maven", "nuget"):
        m = (
            _BRACKET_EXACT.match(spec) or _BARE.match(spec)
            if _declaration_pins(ecosystem, manifest)
            else None
        )
    else:
        # go.mod names a minimum: the build may select a higher version.
        return None
    if m is None or version_key(ecosystem, m.group(1)) is None:
        return None
    return m.group(1)


#: One OSV range as ``((kind, version), ...)``, kind being introduced, fixed,
#: last_affected or limit.
Range = Sequence[tuple[str, str]]

_EVENT_ORDER = {"introduced": 0, "fixed": 1, "last_affected": 1, "limit": 1}


def _keyed_events(events: Range, ecosystem: str) -> list[tuple] | None:
    """``(sort key, tie order, kind, version key)`` per known event; None if a bound is unparseable."""
    keyed = []
    for kind, value in events:
        if kind not in _EVENT_ORDER:
            continue
        if kind == "introduced" and value == "0":
            keyed.append(((0,), 0, kind, None))
            continue
        k = version_key(ecosystem, value)
        if k is None:
            return None
        keyed.append(((1, k), _EVENT_ORDER[kind], kind, k))
    return keyed


def _in_range(key: Any, events: Range, ecosystem: str) -> bool | None:
    keyed = _keyed_events(events, ecosystem)
    # The schema requires an introduced event; without one, claim nothing.
    if keyed is None or not any(e[2] == "introduced" for e in keyed):
        return None
    affected = False
    # The OSV schema's evaluation: events in version order, each one switching
    # the state on (introduced) or off (fixed, limit, past last_affected).
    for _, _, kind, k in sorted(keyed, key=lambda e: (e[0], e[1])):
        if kind == "introduced":
            if k is None or key >= k:
                affected = True
        elif kind in ("fixed", "limit"):
            if key >= k:
                affected = False
        elif kind == "last_affected" and key > k:
            affected = False
    return affected


def affected_by(
    ecosystem: str | None,
    version: str | None,
    ranges: Iterable[Range] = (),
    versions: Iterable[str] = (),
) -> bool | None:
    """Whether *version* falls in an OSV affected entry (its ``ranges`` and ``versions``).

    ``True`` affected, ``False`` proven outside every range, ``None`` when it
    cannot be decided: no version, an ecosystem with no known order, an
    unparseable bound, or an entry with neither ranges nor versions.
    """
    ranges, versions = list(ranges), list(versions)
    if not version:
        return None
    key = version_key(ecosystem, version)
    listed = [v for v in versions if isinstance(v, str)]
    if version in listed or (
        key is not None and any(version_key(ecosystem, v) == key for v in listed)
    ):
        return True
    if key is None or ecosystem is None:
        return None
    if not ranges:
        # An exhaustive versions list that misses this version proves it clear.
        return False if listed else None
    results = [_in_range(key, events, ecosystem) for events in ranges]
    if any(r is True for r in results):
        return True
    if any(r is None for r in results):
        return None
    return False


__all__ = [
    "Range",
    "affected_by",
    "compare_versions",
    "exact_version",
    "release_parts",
    "version_key",
]
