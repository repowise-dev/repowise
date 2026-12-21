"""Package lists and advisories from a file the user supplies: the ``advisory-source`` seam.

The local default, ``file``, reads one JSON document and returns the packages it
names. Four shapes are recognised:

* Syft JSON (``artifacts[]``: name, version, purl);
* SPDX 2.x JSON (``packages[]``: name, versionInfo, a purl external ref);
* CycloneDX JSON (``components[]``: name, version, purl; and ``vulnerabilities[]``,
  each placed on the components its ``affects[]`` refs name);
* OSV JSON: one record, a list of records, ``{"vulns": [...]}``, or OSV-Scanner
  output (``results[].packages[]``). Each record's ``affected[].package`` is a
  package, carrying the record's id and aliases.

A document with no vulnerability section (Syft, SPDX, a plain CycloneDX SBOM) lists
packages and judges none of them: :attr:`StoredAdvisories.judges` is False for it,
so no reader takes its silence for a clean result.

Each advisory keeps what the record says about the package: severity, the
affected package paths and symbols, the affected ranges and the fixed versions
(read by :mod:`repowise.core.inventory.osv`). OSV-Scanner output is already
version-resolved. A raw OSV record names no installed version, so the join
evaluates its ranges against the version the repository pins exactly
(:mod:`repowise.core.inventory.versions`), and leaves it unevaluated when the
manifest declares a range. Nothing here fetches a feed. A plugin registers another source
(a hosted advisory feed) under ``SeamRegistry("advisory-source")``, selected
with ``REPOWISE_SEAM_ADVISORY_SOURCE``; it receives the repository's declared
packages so it can look them up.
"""

from __future__ import annotations

import hashlib
import json
import re
import textwrap
from collections import deque
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote

from repowise.core.inventory.osv import (
    AffectedImport,
    affected_imports,
    affected_ranges,
    affected_versions,
    cve_aliases,
    cvss_base_score,
    fixed_versions,
    group_by_cve,
    label_for_score,
    pick_fixed,
    severity_from_osv,
)
from repowise.core.inventory.versions import affected_by, exact_version
from repowise.core.registry.plugins import SeamRegistry

#: Larger inputs are refused rather than parsed into memory.
MAX_FILE_BYTES = 200_000_000

#: A CycloneDX document with a filled ``vulnerabilities[]`` section.
CYCLONEDX_VEX = "cyclonedx-vex"
#: Formats that list packages and say nothing about vulnerabilities.
_PACKAGE_LISTS = frozenset({"syft", "spdx", "cyclonedx"})

#: OSV ecosystem names and purl types to the manifest ecosystems the index uses.
_ECOSYSTEMS = {
    "pypi": "pypi",
    "npm": "npm",
    "crates.io": "cargo",
    "cargo": "cargo",
    "go": "go",
    "golang": "go",
    "nuget": "nuget",
    "maven": "maven",
    "packagist": "composer",
    "composer": "composer",
}


@dataclass(frozen=True)
class Advisory:
    """One advisory as it applies to one package.

    *severity* is ``critical``, ``high``, ``medium`` or ``low`` (None when the
    record gives none); *score* the CVSS base score when one is known.
    *affected* holds the package paths and symbols the record names (empty: no
    symbol-level claim can be made). *ranges* and *versions* are the record's
    affected ranges and versions for this package, *fixed* every fixed version
    its ranges list.
    """

    id: str
    aliases: tuple[str, ...] = ()
    summary: str | None = None
    severity: str | None = None
    score: float | None = None
    affected: tuple[AffectedImport, ...] = ()
    fixed: tuple[str, ...] = ()
    ranges: tuple[tuple[tuple[str, str], ...], ...] = ()
    versions: tuple[str, ...] = ()

    @property
    def affected_symbols(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(s for imp in self.affected for s in imp.symbols))

    @property
    def affected_paths(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(imp.path for imp in self.affected if imp.path))

    def affects(self, ecosystem: str | None, version: str | None) -> bool | None:
        """Whether *version* is in this advisory's affected ranges; ``None`` when undecidable."""
        return affected_by(ecosystem, version, self.ranges, self.versions)


@dataclass(frozen=True)
class PackageMention:
    """One package a supplied document names, as the document names it.

    *direct* is True for a direct dependency, False for a transitive one, None
    when the document does not say (only a CycloneDX dependency graph does).
    """

    name: str
    ecosystem: str | None = None
    version: str | None = None
    advisories: tuple[Advisory, ...] = ()
    direct: bool | None = None


@dataclass(frozen=True)
class SourceDocument:
    format: str  # "syft" | "spdx" | "cyclonedx" | "cyclonedx-vex" | "osv", or a plugin's own
    mentions: tuple[PackageMention, ...]
    #: SHA-256 of the file read, when the source read one.
    sha256: str | None = None
    #: Vulnerabilities the document itself marks as not affecting a component.
    cleared: int = 0


class AdvisorySource(Protocol):
    def read(self, location: str, *, packages: Sequence[tuple[str, str]] = ()) -> SourceDocument:
        """The packages (and advisories) at *location*. *packages* are the
        repository's declared ``(ecosystem, name)`` pairs, for a source that looks
        them up; a file source ignores them."""
        ...


def _ecosystem(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw:
        return None
    return _ECOSYSTEMS.get(raw.split(":", 1)[0].casefold())


def from_purl(purl: str) -> tuple[str | None, str | None, str | None]:
    """``(ecosystem, name, version)`` from a package URL; Nones where it has none."""
    if not isinstance(purl, str) or not purl.startswith("pkg:"):
        return None, None, None
    body = purl[4:].split("#", 1)[0].split("?", 1)[0]
    kind, _, rest = body.partition("/")
    # The version follows the last "@" after the last "/": a raw npm scope
    # (``@scope/pkg@1.0``) keeps its own "@".
    at = rest.rfind("@", rest.rfind("/") + 1)
    path, version = (rest[:at], rest[at + 1 :]) if at > 0 else (rest, "")
    parts = [unquote(p) for p in path.split("/") if p]
    if not parts:
        return None, None, None
    eco = _ecosystem(kind)
    if eco == "maven" and len(parts) >= 2:
        name = f"{parts[-2]}:{parts[-1]}"
    elif eco == "composer" or eco == "npm" or eco == "go":
        name = "/".join(parts)
    else:
        name = parts[-1]
    return eco, name, unquote(version) or None


#: A build placeholder a scanner copied out of a manifest as if it were a
#: version: ``${spring.version}``, ``$(SerilogVersion)``, ``@project.version@``.
_PLACEHOLDER = re.compile(r"\$[{(]|@[^@/\s]+@")


def _mention(name: Any, version: Any, purl: Any, eco: Any = None) -> PackageMention | None:
    p_eco, p_name, p_version = from_purl(purl) if isinstance(purl, str) else (None, None, None)
    name = p_name or name
    if not isinstance(name, str) or not name.strip():
        return None
    stated = (v for v in (version, p_version) if isinstance(v, str) and v)
    version = next((v for v in stated if not _PLACEHOLDER.search(v)), None)
    return PackageMention(name.strip(), p_eco or _ecosystem(eco), version)


def _syft(doc: dict) -> list[PackageMention]:
    return [
        m
        for a in doc.get("artifacts") or []
        if isinstance(a, dict) and (m := _mention(a.get("name"), a.get("version"), a.get("purl")))
    ]


def _spdx(doc: dict) -> list[PackageMention]:
    out = []
    for pkg in doc.get("packages") or []:
        if not isinstance(pkg, dict):
            continue
        purl = next(
            (
                ref.get("referenceLocator")
                for ref in pkg.get("externalRefs") or []
                if isinstance(ref, dict) and ref.get("referenceType") == "purl"
            ),
            None,
        )
        if (m := _mention(pkg.get("name"), pkg.get("versionInfo"), purl)) is not None:
            out.append(m)
    return out


def cyclonedx_transitive(doc: dict) -> dict[str, bool]:
    """``bom-ref`` to True (transitive) or False (direct) from a CycloneDX dependency graph.

    The root is ``metadata.component``: direct means it depends on the ref;
    anything else depended on is transitive. A ref outside the graph is absent
    (unknown, never guessed), and a document whose graph lacks the root gives ``{}``.
    """
    deps = [
        d
        for d in doc.get("dependencies") or []
        if isinstance(d, dict) and isinstance(d.get("ref"), str)
    ]
    by_ref = {d["ref"]: [c for c in d.get("dependsOn") or [] if isinstance(c, str)] for d in deps}
    depended_on = {child for children in by_ref.values() for child in children}
    meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
    component = meta.get("component") if isinstance(meta.get("component"), dict) else {}
    root = component.get("bom-ref")
    if root not in by_ref:
        # Without the application in the graph, a top-level ref may be a direct
        # dependency itself, and its children would read as direct.
        return {}
    direct = set(by_ref[root])
    return {ref: ref not in direct for ref in direct | depended_on}


def _rows(value: Any) -> list[dict]:
    """The objects in a JSON list; empty for anything else."""
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _cyclonedx(doc: dict) -> list[tuple[str | None, PackageMention]]:
    """Each component with its ``bom-ref``."""
    transitive = cyclonedx_transitive(doc)
    out: list[tuple[str | None, PackageMention]] = []
    stack = deque(doc.get("components") or [])
    while stack:
        comp = stack.popleft()
        if not isinstance(comp, dict):
            continue
        stack.extend(comp.get("components") or [])
        if (m := _mention(comp.get("name"), comp.get("version"), comp.get("purl"))) is not None:
            ref = comp.get("bom-ref")
            if isinstance(ref, str) and ref in transitive:
                m = PackageMention(m.name, m.ecosystem, m.version, direct=not transitive[ref])
            out.append((ref if isinstance(ref, str) else None, m))
    return out


#: ``analysis.state`` values that say the component is not, or no longer, affected.
_CDX_CLEARED = frozenset({"not_affected", "false_positive", "resolved", "resolved_with_pedigree"})
#: ``ratings[].method`` to its OSV name, in order of preference.
_CDX_CVSS = {"CVSSv4": "CVSS_V4", "CVSSv31": "CVSS_V3", "CVSSv3": "CVSS_V3", "CVSSv2": "CVSS_V2"}
_SEVERITIES = ("critical", "high", "medium", "low")


def _cdx_score(rating: dict) -> float | None:
    """A CVSS rating's score, else its vector's; ``None`` for another method (OWASP, SSVC)."""
    method, score, vector = (
        _CDX_CVSS.get(str(rating.get("method"))),
        rating.get("score"),
        rating.get("vector"),
    )
    if method is None:
        return None
    if isinstance(score, (int, float)) and not isinstance(score, bool) and 0.0 < score <= 10.0:
        return float(score)
    return cvss_base_score(method, vector) if isinstance(vector, str) else None


def _cdx_severity(vuln: dict) -> tuple[float | None, str | None]:
    """``(score, severity)``: the newest CVSS version's highest score, else the worst label given."""
    ratings = _rows(vuln.get("ratings"))
    for method in dict.fromkeys(_CDX_CVSS.values()):
        scored = [
            (score, r)
            for r in ratings
            if _CDX_CVSS.get(str(r.get("method"))) == method and (score := _cdx_score(r))
        ]
        if scored:
            score, rating = max(scored, key=lambda s: s[0])
            label = rating.get("severity")
            if label not in _SEVERITIES:
                label = label_for_score(score)
                # CVSS v2 has no critical band.
                label = "high" if method == "CVSS_V2" and label == "critical" else label
            return score, label
    labels = {r.get("severity") for r in ratings if isinstance(r.get("severity"), str)}
    return None, next((s for s in _SEVERITIES if s in labels), None)


def _cdx_advisory(vuln: dict, index: int) -> Advisory:
    """No ranges and no fixed version: CycloneDX gives a fix only as prose, so none is claimed."""
    score, severity = _cdx_severity(vuln)
    ids = [vuln.get("id"), vuln.get("bom-ref")]
    name = next((i for i in ids if isinstance(i, str) and i), f"unidentified-{index}")
    aliases = [r.get("id") for r in _rows(vuln.get("references"))]
    description = vuln.get("description")
    return Advisory(
        name,
        tuple(dict.fromkeys(a for a in aliases if isinstance(a, str) and a and a != name)),
        textwrap.shorten(description, 200, placeholder="...")
        if isinstance(description, str)
        else None,
        severity=severity,
        score=score,
    )


def _cdx_target(ref: str, doc: dict, known: Collection[str]) -> str:
    """The ``bom-ref`` or purl *ref* names.

    A BOM-Link (``urn:cdx:serial/version#ref``) to a plain ref reaches *doc*'s
    component only when the serial and version are its own. One to a purl names
    the package itself, so it holds whichever document it points at: a separate
    VEX file links to its SBOM this way.
    """
    if ref in known or not ref.startswith("urn:cdx:"):
        return ref
    bom, _, fragment = ref.partition("#")
    fragment = unquote(fragment)
    serial = str(doc.get("serialNumber")).removeprefix("urn:uuid:")
    own = bom == f"urn:cdx:{serial}/{doc.get('version', 1)}"
    return fragment if (own and fragment in known) or fragment.startswith("pkg:") else ref


def _cdx_refs(doc: dict) -> dict[str, dict]:
    """Every component by ``bom-ref``, the application (``metadata.component``) included."""
    meta = doc.get("metadata")
    stack = [
        *_rows(doc.get("components")),
        *_rows([meta.get("component")] if isinstance(meta, dict) else None),
    ]
    out: dict[str, dict] = {}
    while stack:
        comp = stack.pop()
        stack.extend(_rows(comp.get("components")))
        if isinstance(comp.get("bom-ref"), str):
            out[comp["bom-ref"]] = comp
    return out


def _cdx_affects(vuln: dict) -> list[dict]:
    """The ``affects[]`` entries naming a component, or one placeholder when none does."""
    entries = [
        t for t in _rows(vuln.get("affects")) if isinstance(t.get("ref"), str) and t["ref"].strip()
    ]
    return entries or [{"ref": "(no component named)"}]


def _cdx_clears(vuln: dict, entry: dict, version: Any) -> bool:
    """Whether the document says the component is not affected: the vulnerability's
    ``analysis.state``, or an ``unaffected`` status for the component's own version."""
    analysis = vuln.get("analysis")
    if isinstance(analysis, dict) and str(analysis.get("state")) in _CDX_CLEARED:
        return True
    return isinstance(version, str) and any(
        v.get("version") == version and v.get("status") == "unaffected"
        for v in _rows(entry.get("versions"))
    )


def _cyclonedx_vex(doc: dict) -> SourceDocument:
    """Components with the advisories ``vulnerabilities[]`` places on them.

    A vulnerability naming no component of the document is kept under the purl
    or ref it gives, so it is listed rather than dropped.
    """
    components = _cdx_refs(doc)
    by_purl = {c["purl"]: ref for ref, c in components.items() if isinstance(c.get("purl"), str)}
    placed: dict[str, list[Advisory]] = {}
    cleared = 0
    for index, vuln in enumerate(_rows(doc["vulnerabilities"]), 1):
        advisory = _cdx_advisory(vuln, index)
        for entry in _cdx_affects(vuln):
            ref = _cdx_target(entry["ref"], doc, components.keys())
            ref = by_purl.get(ref, ref)
            if _cdx_clears(vuln, entry, components.get(ref, {}).get("version")):
                cleared += 1
            else:
                placed.setdefault(ref, []).append(advisory)
    mentions = [
        replace(m, advisories=tuple(placed.pop(ref, ()))) if ref else m
        for ref, m in _cyclonedx(doc)
    ]
    for ref, advisories in placed.items():
        comp = components.get(ref, {})
        m = _mention(comp.get("name") or ref, comp.get("version"), comp.get("purl") or ref)
        if m is not None:
            mentions.append(replace(m, advisories=tuple(advisories)))
    return SourceDocument(CYCLONEDX_VEX, tuple(mentions), cleared=cleared)


def _canonical(ecosystem: str | None, name: str) -> str:
    # PEP 503 for PyPI (``Foo_Bar`` is ``foo-bar``); case-insensitive elsewhere.
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == "pypi" else name.casefold()


def _entries_for(rec: dict, ecosystem: str | None, name: str) -> list[dict]:
    """The record's ``affected[]`` entries naming the package ``(ecosystem, name)``."""
    want = _canonical(ecosystem, name)
    out = []
    for aff in rec.get("affected") or []:
        pkg = aff.get("package") if isinstance(aff, dict) else None
        if not isinstance(pkg, dict):
            continue
        m = _mention(pkg.get("name"), None, pkg.get("purl"), pkg.get("ecosystem"))
        if m is None or _canonical(m.ecosystem or ecosystem, m.name) != want:
            continue
        if ecosystem and m.ecosystem and m.ecosystem != ecosystem:
            continue
        out.append(aff)
    return out


def _advisory(
    rec: dict,
    entries: Sequence[dict] = (),
    max_severity: Any = None,
    records: dict[str, list[dict]] | None = None,
) -> Advisory | None:
    """*rec* as it applies to the package its *entries* describe.

    *records* are the document's records by id: the ones *rec* names as aliases
    lend their severity when *rec* has none. *max_severity* is OSV-Scanner's
    group score, used when no vector or label parses.
    """
    if not isinstance(rec.get("id"), str) or not rec["id"]:
        return None
    score, label = severity_from_osv(rec, _alias_records(rec, records or {}))
    if score is None and label == "unknown" and isinstance(max_severity, (str, int, float)):
        try:
            score = float(max_severity)
        except ValueError:
            score = None
        if score is not None and 0.0 < score <= 10.0:
            label = label_for_score(score)
        else:
            score = None
    ranges = tuple(r for e in entries for r in affected_ranges(e))
    return Advisory(
        rec["id"],
        tuple(a for a in rec.get("aliases") or [] if isinstance(a, str)),
        rec["summary"] if isinstance(rec.get("summary"), str) else None,
        severity=None if label == "unknown" else label,
        score=score,
        affected=tuple(dict.fromkeys(i for e in entries for i in affected_imports(e))),
        fixed=fixed_versions(ranges),
        ranges=ranges,
        versions=tuple(dict.fromkeys(v for e in entries for v in affected_versions(e))),
    )


def _alias_records(rec: dict, records: dict[str, list[dict]]) -> list[dict]:
    """The records in *records* that *rec* names as aliases."""
    aliases = rec.get("aliases")
    return [
        r
        for a in (aliases if isinstance(aliases, list) else [])
        if isinstance(a, str)
        for r in records.get(a, ())
        if r is not rec
    ]


def _by_id(records: Sequence[dict]) -> dict[str, list[dict]]:
    """*records* by id; a repeated id keeps every copy, so none is chosen by order."""
    out: dict[str, list[dict]] = {}
    for r in records:
        if isinstance(r.get("id"), str) and r["id"]:
            out.setdefault(r["id"], []).append(r)
    return out


def _osv_record(rec: dict, records: dict[str, list[dict]] | None = None) -> list[PackageMention]:
    if not isinstance(rec.get("id"), str) or not rec["id"]:
        return []
    # One mention per package, however many affected[] entries name it.
    packages: dict[tuple[str | None, str], PackageMention] = {}
    for aff in rec.get("affected") or []:
        pkg = aff.get("package") if isinstance(aff, dict) else None
        if not isinstance(pkg, dict):
            continue
        m = _mention(pkg.get("name"), None, pkg.get("purl"), pkg.get("ecosystem"))
        if m is not None:
            packages.setdefault((m.ecosystem, _canonical(m.ecosystem, m.name)), m)
    out = []
    for m in packages.values():
        advisory = _advisory(rec, _entries_for(rec, m.ecosystem, m.name), records=records)
        if advisory is not None:
            out.append(PackageMention(m.name, m.ecosystem, None, (advisory,)))
    return out


def _osv_records(records: Sequence[Any]) -> tuple[PackageMention, ...]:
    """Mentions from a list of OSV records, each able to borrow its aliases' severity."""
    rows = [r for r in records if isinstance(r, dict)]
    by_id = _by_id(rows)
    return tuple(m for r in rows for m in _osv_record(r, by_id))


def _osv_scanner(doc: dict) -> list[PackageMention]:
    by_id = _by_id(
        [
            v
            for result in _rows(doc.get("results"))
            for entry in _rows(result.get("packages"))
            for v in _rows(entry.get("vulnerabilities"))
        ]
    )
    out = []
    for result in doc.get("results") or []:
        for entry in (result.get("packages") or []) if isinstance(result, dict) else []:
            if not isinstance(entry, dict) or not isinstance(entry.get("package"), dict):
                continue
            pkg = entry["package"]
            m = _mention(pkg.get("name"), pkg.get("version"), pkg.get("purl"), pkg.get("ecosystem"))
            if m is None:
                continue
            group_score = {
                i: g.get("max_severity")
                for g in entry.get("groups") or []
                if isinstance(g, dict)
                for i in g.get("ids") or []
                if isinstance(i, str)
            }
            advisories = []
            for v in entry.get("vulnerabilities") or []:
                if not isinstance(v, dict):
                    continue
                a = _advisory(
                    v,
                    _entries_for(v, m.ecosystem, m.name),
                    group_score.get(v.get("id")),
                    records=by_id,
                )
                if a is not None:
                    advisories.append(a)
            out.append(PackageMention(m.name, m.ecosystem, m.version, tuple(advisories)))
    return out


def parse_document(data: Any) -> SourceDocument:
    """Recognise and read one decoded document; ``ValueError`` when it is none of the four."""
    if isinstance(data, list):
        return SourceDocument("osv", _osv_records(data))
    if not isinstance(data, dict):
        raise ValueError("not a Syft, SPDX, CycloneDX or OSV JSON document")
    if "artifacts" in data and ("descriptor" in data or "source" in data):
        return SourceDocument("syft", tuple(_syft(data)))
    if str(data.get("spdxVersion", "")).startswith("SPDX-"):
        return SourceDocument("spdx", tuple(_spdx(data)))
    if data.get("bomFormat") == "CycloneDX":
        # Scanners write an empty list for a plain SBOM too, so only a filled one judges.
        if _rows(data.get("vulnerabilities")):
            return _cyclonedx_vex(data)
        return SourceDocument("cyclonedx", tuple(m for _ref, m in _cyclonedx(data)))
    if isinstance(data.get("results"), list):
        return SourceDocument("osv", tuple(_osv_scanner(data)))
    if isinstance(data.get("vulns"), list):
        return SourceDocument("osv", _osv_records(data["vulns"]))
    if isinstance(data.get("id"), str) and isinstance(data.get("affected"), list):
        return SourceDocument("osv", tuple(_osv_record(data)))
    raise ValueError("not a Syft, SPDX, CycloneDX or OSV JSON document")


class FileAdvisorySource:
    """Reads one local JSON file; never touches the network."""

    def read(self, location: str, *, packages: Sequence[tuple[str, str]] = ()) -> SourceDocument:
        path = Path(location)
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                raise ValueError(f"{location}: larger than {MAX_FILE_BYTES} bytes; not read")
            raw = path.read_bytes()
            data = json.loads(raw.decode("utf-8"))
        except OSError as exc:
            raise ValueError(f"{location}: cannot be read ({exc.strerror or exc})") from exc
        except RecursionError as exc:
            raise ValueError(f"{location}: JSON nested too deeply to read") from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"{location}: not valid UTF-8 JSON") from exc
        try:
            document = parse_document(data)
        except RecursionError as exc:
            raise ValueError(f"{location}: document nested too deeply to read") from exc
        return replace(document, sha256=hashlib.sha256(raw).hexdigest())


@dataclass(frozen=True)
class PackageAdvisories:
    """One package a document names, its versions there, and its advisories (one per CVE)."""

    ecosystem: str | None
    name: str
    versions: tuple[str, ...] = ()
    advisories: tuple[Advisory, ...] = ()
    #: As :attr:`PackageMention.direct`; direct anywhere in the document is direct.
    direct: bool | None = None


@dataclass(frozen=True)
class StoredAdvisories:
    """The last advisory document imported for a repository (``package_advisories``).

    *sha256* is the hash of the file it was read from, so a reader can tell
    whether that file has changed since.
    """

    format: str
    sha256: str | None
    source: str | None
    imported_at: datetime
    packages: tuple[PackageAdvisories, ...]

    @property
    def judges(self) -> bool:
        """Whether the document says anything about vulnerabilities, or only lists packages."""
        return self.format not in _PACKAGE_LISTS

    def get(self, ecosystem: str | None, name: str) -> PackageAdvisories | None:
        """The package's entry, matching the name as the document's ecosystem spells it.

        ``None`` for every package when the document :attr:`judges` none. Of
        several entries (one naming no ecosystem), one with advisories wins.
        """
        if not self.judges:
            return None
        want = _canonical(ecosystem, name)
        found = [
            p
            for p in self.packages
            if _canonical(p.ecosystem or ecosystem, p.name) == want
            and (ecosystem is None or p.ecosystem in (None, ecosystem))
        ]
        return max(found, key=lambda p: bool(p.advisories), default=None)


def _direct(seen: Sequence[bool | None]) -> bool | None:
    # Direct anywhere is direct; transitive only when every mention says so.
    if True in seen:
        return True
    return False if seen and all(d is False for d in seen) else None


def _advisory_cves(a: Advisory) -> list[str]:
    return cve_aliases({"id": a.id, "aliases": list(a.aliases)})


def _collapse(group: Sequence[Advisory]) -> Advisory:
    """One advisory for records describing the same CVE: the best described one
    (scored, then labelled, then GHSA), carrying every record's affected ranges,
    versions, symbols and fixes, so no record's range is dropped from the check."""
    best = max(group, key=lambda a: (a.score is not None, a.severity is not None, a.id.startswith("GHSA-")))
    if len(group) == 1:
        return best
    return replace(
        best,
        affected=tuple(dict.fromkeys(i for a in group for i in a.affected)),
        fixed=tuple(dict.fromkeys(f for a in group for f in a.fixed)),
        ranges=tuple(dict.fromkeys(r for a in group for r in a.ranges)),
        versions=tuple(dict.fromkeys(v for a in group for v in a.versions)),
    )


def merge_mentions(mentions: Sequence[PackageMention]) -> tuple[PackageAdvisories, ...]:
    """One entry per ``(ecosystem, name)``: its versions, and its advisories with
    records describing the same CVE collapsed to one (scored first, then GHSA)."""
    merged: dict[tuple[str | None, str], dict[str, Any]] = {}
    for m in mentions:
        row = merged.setdefault(
            (m.ecosystem, m.name), {"versions": [], "advisories": {}, "direct": []}
        )
        if m.version and m.version not in row["versions"]:
            row["versions"].append(m.version)
        for a in m.advisories:
            row["advisories"].setdefault(a.id, a)
        row["direct"].append(m.direct)
    return tuple(
        PackageAdvisories(
            eco,
            name,
            tuple(row["versions"]),
            tuple(
                _collapse(group)
                for group in group_by_cve(row["advisories"].values(), _advisory_cves)
            ),
            _direct(row["direct"]),
        )
        for (eco, name), row in merged.items()
    )


def _verdict(
    advisory: Advisory,
    ecosystem: str | None,
    name: str,
    source_versions: Sequence[str],
    declared: Sequence[dict],
) -> tuple[bool | None, str | None, str]:
    """``(affected, version, basis)`` for one advisory on one package.

    A document that names the package's version (OSV-Scanner) already matched
    the advisory to it, so it stands. Otherwise the advisory's ranges are
    evaluated against each version the manifests pin exactly; one declaration
    with a range spec leaves it undecided unless another pin is affected.
    """
    if source_versions:
        # Several versions: the document does not say which one the advisory hit.
        return True, source_versions[0] if len(source_versions) == 1 else None, "document"
    if not declared:
        return None, None, "no_version"
    verdicts: list[tuple[bool | None, str | None]] = []
    for d in declared:
        eco = ecosystem or str(d["package_key"]).split(":", 1)[0]
        pinned = exact_version(eco, d["version"], d.get("declared_in"), package=name)
        verdicts.append((advisory.affects(eco, pinned) if pinned else None, pinned))
    for state in (True, None):
        hit = next((v for v in verdicts if v[0] is state), None)
        if hit is not None:
            return state, hit[1], "declared_pin" if hit[1] else "declared_range"
    return False, verdicts[0][1], "declared_pin"


def _advisory_row(
    advisory: Advisory,
    ecosystem: str | None,
    name: str,
    affected: bool | None,
    version: str | None,
    basis: str,
) -> dict[str, Any]:
    row: dict[str, Any] = {"id": advisory.id, "aliases": list(advisory.aliases)}
    if advisory.summary:
        row["summary"] = advisory.summary
    if advisory.severity:
        row["severity"] = advisory.severity
    if advisory.score is not None:
        row["score"] = advisory.score
    if advisory.fixed:
        row["fixed"] = list(advisory.fixed)
        if version and (fix := pick_fixed(ecosystem, advisory.fixed, version, package=name)):
            # The smallest fix above the version in use.
            row["fix"] = fix
    if advisory.affected:
        row["affected_symbols"] = list(advisory.affected_symbols)
        if advisory.affected_paths:
            row["affected_paths"] = list(advisory.affected_paths)
    row.update(affected=affected, basis=basis)
    if version:
        row["version"] = version
    return row


async def join_usage(
    session: Any,
    repository_id: str,
    repo_root: Path | str,
    location: str,
    *,
    source: str | None = None,
    store: bool = False,
) -> dict[str, Any]:
    """Read *location* through the selected advisory source and join its packages
    to where this repository uses them, by name. With *store*, the document
    replaces the repository's stored one (:func:`load_advisories` reads it
    back). ``ValueError`` on an unreadable document."""
    from repowise.core.inventory.usage import load_usage_index, package_usages

    index = await load_usage_index(session, repository_id)
    declared = sorted({(d.ecosystem, d.package or d.name) for d in index.declarations})
    document = advisory_sources.get(source).read(location, packages=declared)
    packages = merge_mentions(document.mentions)
    # An empty document says nothing: it leaves the stored one in place.
    store = store and bool(packages)
    if store:
        from repowise.core.persistence.crud.package_advisories import replace_package_advisories

        await replace_package_advisories(
            session, repository_id, packages,
            format=document.format, sha256=document.sha256, source=location,
        )
    queries = [(p.name, p.ecosystem) for p in packages]
    docs = await package_usages(
        session, repository_id, repo_root, queries, index=index, registry=True
    )
    matched: list[dict[str, Any]] = []
    not_found: list[dict[str, Any]] = []
    for pkg, doc in zip(packages, docs, strict=True):
        row: dict[str, Any] = {"name": pkg.name, "ecosystem": pkg.ecosystem, "versions": list(pkg.versions)}
        if pkg.direct is not None:
            row["direct"] = pkg.direct
        advisories, clear = [], []
        for a in pkg.advisories:
            affected, version, basis = _verdict(
                a, pkg.ecosystem, pkg.name, pkg.versions, doc["declared"]
            )
            if affected is False:
                clear.append({"id": a.id, "version": version})
            else:
                advisories.append(
                    _advisory_row(a, pkg.ecosystem, pkg.name, affected, version, basis)
                )
        if advisories:
            row["advisories"] = advisories
        if clear:
            # Proven outside every affected range of the advisory.
            row["not_affected"] = clear
        if not doc["declared"] and not doc["sites"]:
            not_found.append(row)
            continue
        row.update(
            declared=bool(doc["declared"]),
            summary=doc["summary"],
            components=[c["name"] for c in doc["components"]],
            sites=[
                {
                    k: site[k]
                    for k in ("path", "line", "component", "mapping", "reachability")
                    if k in site
                }
                for site in doc["sites"]
            ],
        )
        matched.append(row)

    def order(row: dict[str, Any]) -> tuple:
        reach = row["summary"]["reachability"]
        return (not row.get("advisories"), -reach["reachable"], -row["summary"]["files"], row["name"])

    matched.sort(key=order)
    return {
        "format": document.format,
        "mentions": len(packages),
        "matched": matched,
        "not_found": len(not_found),
        # Only the ones carrying advisories: the rest are usually transitive.
        "not_found_with_advisories": [r for r in not_found if r.get("advisories")],
        "method": "joined by package name (and ecosystem when the file gives one); "
        "a document naming no version is checked against each exact version the "
        "manifests pin, and stays undecided (affected: null) for a range spec",
        # False: the document only lists packages, so no advisory here means nothing.
        "judges": document.format not in _PACKAGE_LISTS,
        "cleared": document.cleared,
        "stored": store,
        **({"sha256": document.sha256} if store else {}),
    }


async def load_advisories(
    session: Any,
    repository_id: str,
    *,
    packages: Sequence[tuple[str | None, str]] | None = None,
) -> StoredAdvisories | None:
    """The repository's last stored advisory document, or ``None`` when none was stored.

    *packages* (``(ecosystem, name)`` pairs) narrows it to those packages.
    """
    from repowise.core.persistence.crud.package_advisories import load_package_advisories

    return await load_package_advisories(session, repository_id, packages=packages)


advisory_sources: SeamRegistry[AdvisorySource] = SeamRegistry("advisory-source")
advisory_sources.register("file", FileAdvisorySource(), default=True)


__all__ = [
    "Advisory",
    "AdvisorySource",
    "AffectedImport",
    "FileAdvisorySource",
    "PackageAdvisories",
    "PackageMention",
    "SourceDocument",
    "StoredAdvisories",
    "advisory_sources",
    "cyclonedx_transitive",
    "from_purl",
    "join_usage",
    "load_advisories",
    "merge_mentions",
    "parse_document",
]
