"""What a change did to the shape of the code, read from git and the index.

Four facts, each from the source that already knows it:

* files the change added, removed or renamed: the review's own manifest;
* dependencies it declared or dropped: the touched dependency manifests, read
  at both sides by the parsers indexing uses (:mod:`repowise.core.ingestion.external_systems`);
* links between components it made: import edges in the indexed graph that
  touch a file the change added, where the two ends sit in different
  components (:mod:`.collect` keeps those whose ends are production code). A file the change only edited is not read: which of its imports
  are new would take the resolver at the change's base, which the index does
  not keep. Ceiling: the update's edge diff could add edited files for the
  newest change;
* public API it removed or changed incompatibly: the contract lane
  (:mod:`repowise.core.analysis.change_contracts`) over the change's
  production files, parsed at both sides. Test, example, tooling and other
  non-production files never count, by their ``code_origin``.

Everything is bounded by the change's own files: :data:`MAX_PARSED_FILES` code
files are parsed per side, :data:`MAX_MANIFESTS` manifests are read per side.
Nothing here writes; :mod:`.collect` keeps the result on the checklist.
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Code files parsed per side for the API comparison; past it the lane reads unknown.
MAX_PARSED_FILES = 200

#: Dependency manifests read per side.
MAX_MANIFESTS = 20

#: Rows kept per fact; the value still counts all of them.
MAX_ROWS = 50

#: Statuses the files fact lists; a plain edit is the files table's business.
_SHAPE_STATUSES = ("added", "deleted", "renamed")

@dataclass(frozen=True, slots=True)
class ApiInputs:
    """Both sides' production parses and the graph the contract lane compares over."""

    graph: dict
    base_parsed: list[Any]
    head_parsed: list[Any]
    #: Ids of symbols the base side declares public (and whose parent is public).
    public: frozenset[str] = frozenset()
    #: The change's production paths (head side, base side for a deleted file).
    production: tuple[str, ...] = ()
    #: Production files parsed on one side only, so compared on neither.
    unparsed: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StructureFacts:
    """The gathered facts; each is ``None`` when it could not be read, with why."""

    files: list[dict[str, Any]] = field(default_factory=list)
    dependencies: list[dict[str, Any]] | None = None
    dependencies_reason: str | None = None
    manifests: list[str] = field(default_factory=list)
    links: list[dict[str, Any]] | None = None
    links_reason: str | None = None
    api: list[dict[str, Any]] | None = None
    api_reason: str | None = None


# -- files --------------------------------------------------------------------


def file_rows(manifest: Iterable[Any]) -> list[dict[str, Any]]:
    """``{kind: file, status, path[, from]}`` for each added, removed or renamed file."""
    rows = []
    for e in manifest:
        if e.status not in _SHAPE_STATUSES:
            continue
        row = {"kind": "file", "status": "removed" if e.status == "deleted" else e.status}
        row["path"] = e.path
        if e.status == "renamed" and e.base_path:
            row["from"] = e.base_path
        rows.append(row)
    return rows


# -- dependencies ---------------------------------------------------------------


def touched_manifests(manifest: Iterable[Any]) -> list[Any]:
    """The manifest entries naming a dependency manifest, on either side."""
    from repowise.core.ingestion.external_systems import is_manifest_path

    return [e for e in manifest if is_manifest_path(e.head_path or e.base_path or e.path)]


def _declared(blobs: Mapping[str, bytes]) -> dict[tuple[str, str, str], dict[str, Any]]:
    """``{(ecosystem, name, manifest): record}`` the indexing parsers read from *blobs*."""
    from repowise.core.ingestion.external_systems import extract_external_systems

    if not blobs:
        return {}
    with tempfile.TemporaryDirectory(prefix="repowise-deps-") as tmp:
        root = Path(tmp)
        paths = []
        for rel, raw in blobs.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            paths.append(target)
        records = extract_external_systems(root, paths)
    # Keyed by manifest too: in a monorepo each package's manifest is its own
    # declaration, and a dependency one package gains is new there.
    return {
        (r.ecosystem, r.package or r.name, r.declared_in): {
            "name": r.package or r.name,
            "ecosystem": r.ecosystem,
            "manifest": r.declared_in,
            "dev": r.is_dev_dep,
        }
        for r in records
    }


def dependency_rows(
    source: Any, base_sha: str | None, head_sha: str | None, entries: Sequence[Any]
) -> list[dict[str, Any]]:
    """``{kind: dependency, change, name, ecosystem, manifest, dev}`` per dependency
    the touched manifests declare at head and not at base, or the reverse."""
    entries = list(entries)[:MAX_MANIFESTS]
    base_paths = [e.base_path for e in entries if e.base_path]
    head_paths = [e.head_path for e in entries if e.head_path]
    base = _declared(source.read(base_sha, base_paths) if base_sha and base_paths else {})
    head = _declared(_head_bytes(source, head_sha, head_paths))
    rows = [{"kind": "dependency", "change": "added", **head[k]} for k in head.keys() - base.keys()]
    rows += [
        {"kind": "dependency", "change": "removed", **base[k]} for k in base.keys() - head.keys()
    ]
    return sorted(rows, key=lambda r: (r["change"], r["ecosystem"], r["name"]))


def _head_bytes(source: Any, head_sha: str | None, paths: list[str]) -> dict[str, bytes]:
    if not paths:
        return {}
    return source.read(head_sha, paths) if head_sha else source.read_working_tree(paths)


# -- links between components -----------------------------------------------------


async def link_rows(
    session: Any, repo_id: str, repo_root: Path, added: Sequence[str], changed: Sequence[str]
) -> list[dict[str, Any]]:
    """``{kind: link, from, to, from_component, to_component}`` per import edge
    touching a file the change added, across two components.

    An edge into an added file counts only when its importer is in the change
    too: an importer the change did not touch was wired up by a later change.
    """
    from repowise.core.persistence.crud import get_import_edges_touching

    if not added:
        return []
    importers = set(added) | set(changed)
    found = await get_import_edges_touching(session, repo_id, added)
    edges = {(src, dst) for src, dst in found if src in importers}
    if not edges:
        return []
    owner = await _component_of(session, repo_id, repo_root, {p for e in edges for p in e})
    rows = [
        {"kind": "link", "from": src, "to": dst, "from_component": a, "to_component": b}
        for src, dst in sorted(edges)
        if (a := owner.get(src)) and (b := owner.get(dst)) and a != b
    ]
    return rows


async def _component_of(
    session: Any, repo_id: str, repo_root: Path, paths: set[str]
) -> dict[str, str]:
    """``{path: component name}`` under the repository's catalog; unassigned paths are absent."""
    return (await components_of(session, repo_id, repo_root, paths))[0]


async def components_of(
    session: Any, repo_id: str, repo_root: Path | str, paths: Iterable[str]
) -> tuple[dict[str, str], list[Any]]:
    """``({path: component name}, the catalog's components)``. *paths* are
    resolved themselves, so a path the index no longer holds still lands."""
    from repowise.core.components import resolve_components
    from repowise.core.components.store import load_repo_components

    known = (await load_repo_components(session, repo_id, repo_root)).resolved.components
    mine = resolve_components(
        [c for c in known if c.declared], [c for c in known if not c.declared], paths
    )
    return {path: name for name, files in mine.files.items() for path in files}, known


# -- public API -------------------------------------------------------------------


def _parse(sources: Mapping[str, bytes]) -> list[Any]:
    """The files the change-health pass would parse, parsed the same way."""
    from repowise.core.analysis.change_health.analyzer import (
        RevisionHealthAnalyzer,
        _file_info,
        _parse_one,
        language_for,
    )

    parsed = []
    for path, raw in sorted(sources.items()):
        if RevisionHealthAnalyzer._reject(path, raw) is not None:
            continue
        try:
            parsed.append(_parse_one(_file_info(path, language_for(path) or "", raw), raw, None))
        except Exception:  # one unparseable file costs its own symbols only
            continue
    return parsed


def public_ids(parsed: Iterable[Any]) -> frozenset[str]:
    """Ids of symbols declared public whose enclosing class (if any) is public too."""
    out: set[str] = set()
    for pf in parsed:
        symbols = list(getattr(pf, "symbols", None) or [])
        hidden = {s.name for s in symbols if s.visibility != "public"}
        out.update(
            s.id
            for s in symbols
            if s.visibility == "public" and (s.parent_name or "") not in hidden
        )
    return frozenset(out)


async def _callers_graph(session: Any, repo_id: str, paths: Sequence[str]) -> dict:
    """The indexed ``calls`` edges into symbols of *paths*, as a node-link dict."""
    from repowise.core.persistence.crud import get_call_edges_into_files

    found = await get_call_edges_into_files(session, repo_id, paths)
    return {"links": [{"source": s, "target": t, "edge_type": "calls"} for s, t in found]}


def _parsed_sides(
    source: Any, pair: Any, production: Sequence[str]
) -> tuple[list, list, list[str]]:
    """``(base, head, unparsed)`` for *production*; blocking (git reads and parsing)."""
    wanted = set(production)
    heads = [c.head_path for c in pair.changes if c.head_path in wanted]
    bases = [c.base_path for c in pair.changes if c.base_path and c.path in wanted]
    head_raw = _head_bytes(source, None if pair.working_tree else pair.head_sha, heads)
    base_raw = source.read(pair.base_sha, bases) if pair.base_sha and bases else {}
    # The contract lane pairs symbols by id, which carries the path: a renamed
    # file's base side is read under its new name, so its symbols pair.
    rename = pair.rename_map()
    base_raw = {rename.get(p, p): raw for p, raw in base_raw.items()}
    base, head = _parse(base_raw), _parse(head_raw)
    # A file read on one side only, because the other side failed to parse or
    # was rejected, would read every symbol as removed (or none as changed):
    # such a file is compared on neither side. A deleted file has no head side.
    base_ok, head_ok = {pf.file_info.path for pf in base}, {pf.file_info.path for pf in head}
    both = set(head_raw) & set(base_raw)
    lost = (both - head_ok) | (both - base_ok)
    return (
        [pf for pf in base if pf.file_info.path not in lost],
        [pf for pf in head if pf.file_info.path not in lost],
        sorted(lost),
    )


async def api_inputs(
    session: Any, repo_id: str, source: Any, pair: Any, production: Sequence[str]
) -> ApiInputs | str:
    """Both sides of the change's *production* files, parsed, with their callers;
    or why the comparison is not made."""
    import asyncio

    from repowise.core.analysis.change_health.analyzer import language_for

    # Only files a parser reads count toward the ceiling.
    production = [p for p in production if language_for(p) is not None]
    if len(production) > MAX_PARSED_FILES:
        return f"{len(production)} production code files changed, over the {MAX_PARSED_FILES}-file ceiling"
    base_parsed, head_parsed, unparsed = await asyncio.to_thread(
        _parsed_sides, source, pair, production
    )
    graph = await _callers_graph(session, repo_id, list(production))
    return ApiInputs(
        graph,
        base_parsed,
        head_parsed,
        public_ids(base_parsed),
        tuple(production),
        tuple(unparsed),
    )


def api_impact(inputs: ApiInputs) -> Any:
    """The contract lane over the production paths, a deleted file's included."""
    from repowise.core.analysis.change_contracts import analyze_contract_impact

    return analyze_contract_impact(
        graph=inputs.graph,
        base_parsed=inputs.base_parsed,
        head_parsed=inputs.head_parsed,
        changed_set=set(inputs.production),
        added_ranges_by_file={},
    )


def api_rows(impact: Any, inputs: ApiInputs) -> list[dict[str, Any]]:
    """``{kind: api, change, path, symbol, symbol_id, effect, reason, callers}`` for
    each public symbol the change removed, or whose signature changed in a way
    not known to be safe. A symbol that reappears under the same qualified name
    (``Class::method``) in another of the change's files, public there too,
    moved, and is left out. ``callers`` counts production callers outside the
    change in the index; a removed symbol has none left there to count, so it
    reads ``None``."""
    from repowise.core.analysis.change_contracts import CHANGE_REMOVED

    head_public = public_ids(inputs.head_parsed)
    # Public symbols at head, by file, to tell a move from a removal.
    landed = {
        (_local(s.id), s.kind, pf.file_info.path)
        for pf in inputs.head_parsed
        for s in pf.symbols or ()
        if s.id in head_public
    }
    rows = []
    for c in impact.changes:
        if c.symbol_id not in inputs.public or not _may_break(c, landed):
            continue
        removed = c.change == CHANGE_REMOVED
        rows.append(
            {
                "kind": "api",
                "change": c.change,
                "path": c.file,
                "symbol": c.name,
                "symbol_id": c.symbol_id,
                "effect": None if removed else c.signature_effect,
                "reason": c.signature_reason,
                "callers": None if removed else c.outside_production_callers_total,
            }
        )
    return rows


def _may_break(c: Any, landed: set[tuple[str, str, str]]) -> bool:
    """A removal that is not a move, or a signature change not known to be safe."""
    from repowise.core.analysis.change_contracts import CHANGE_REMOVED, CHANGE_SIGNATURE
    from repowise.core.analysis.signature_effect import EFFECT_COMPATIBLE, EFFECT_NONE

    if c.change == CHANGE_REMOVED:
        local = _local(c.symbol_id)
        return not any(n == local and k == c.kind and p != c.file for n, k, p in landed)
    return c.change == CHANGE_SIGNATURE and c.signature_effect not in (
        EFFECT_NONE,
        EFFECT_COMPATIBLE,
    )


def _local(symbol_id: str) -> str:
    """A symbol id without its file: ``Class::method``."""
    return symbol_id.split("::", 1)[-1]


__all__ = [
    "MAX_MANIFESTS",
    "MAX_PARSED_FILES",
    "MAX_ROWS",
    "ApiInputs",
    "StructureFacts",
    "api_impact",
    "api_inputs",
    "api_rows",
    "components_of",
    "dependency_rows",
    "file_rows",
    "link_rows",
    "public_ids",
    "touched_manifests",
]
