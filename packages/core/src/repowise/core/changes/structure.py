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
files are parsed per side, :data:`MAX_MANIFESTS` manifests per change (past it the dependencies read unknown).
Nothing here writes; :mod:`.collect` keeps the result on the checklist.
"""

from __future__ import annotations

import ast
import functools
import re
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Code files parsed per side for the API comparison; past it the lane reads unknown.
MAX_PARSED_FILES = 200

#: Dependency manifests read per change; past it the dependencies read unknown.
MAX_MANIFESTS = 20

#: Rows kept per fact; the value still counts all of them.
MAX_ROWS = 50

#: Files an npm ``package.json`` covers.
JS_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")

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
    #: Production paths no outside consumer can import (:func:`closed_paths`).
    closed: frozenset[str] = frozenset()
    #: Head-side text of each parsed production file, for what the parser
    #: keeps no symbol of (an attribute a class assigns).
    head_text: Mapping[str, str] = field(default_factory=dict)
    #: C# ``partial`` classes, namespace included, that lost a part and still have another.
    partial: frozenset[str] = frozenset()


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
    #: Ids of public symbols the change added to a file that was already there
    #: (:func:`api_added`): a later removal in the same window breaks nobody.
    api_added: list[str] = field(default_factory=list)
    #: ``{symbol_id: {"commit", "gained", "since"}}`` for measured API rows
    #: (:func:`api_history`): when the main line last gained the symbol.
    api_history: dict[str, dict[str, Any]] = field(default_factory=dict)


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
    """``{(ecosystem, name, manifest): record}`` the indexing parsers read from *blobs*.

    A dependency on one of the repository's own packages counts: it is a
    declared dependency, which a reader installs, even though it is no
    external system. Indexing drops those, but over *blobs* alone it could only
    drop the ones whose package manifest the change also touched, so the same
    dependency would count or not by which files sat in the change. Only a
    manifest naming itself (``pkg[extra]`` among its own extras) is dropped.
    The parsers already skip the forms that are the repo's own code by
    construction (npm ``workspace:``, Cargo and Gemfile ``path``, the Gemfile
    ``gemspec`` line). Ceiling: a manifest whose own name is not read here
    (a gemspec, ``composer.json``, Maven, Gradle) naming itself would count.
    """
    from repowise.core.ingestion.external_systems import extract_external_systems
    from repowise.core.ingestion.workspace_members import manifest_package_name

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
        records = extract_external_systems(root, paths, keep_first_party=True)
        itself = {rel: manifest_package_name(root / rel) for rel in blobs}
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
        if not _names_itself(r.ecosystem, r.package or r.name, itself.get(r.declared_in))
    }


def _names_itself(ecosystem: str, name: str, own: str | None) -> bool:
    """Whether *name* is the package its manifest declares (*own*): compared as
    PyPI compares names for Python, exactly elsewhere (npm's ``foo.bar`` is
    not ``foo-bar``)."""
    from repowise.core.ingestion.external_systems import _dist_key

    if not own:
        return False
    if ecosystem == "pypi":
        return _dist_key(name) == _dist_key(own)
    return name == own


def dependency_rows(
    source: Any, base_sha: str | None, head_sha: str | None, entries: Sequence[Any]
) -> list[dict[str, Any]]:
    """``{kind: dependency, change, name, ecosystem, manifest, dev}`` per dependency
    the touched manifests declare at head and not at base, or the reverse.

    More than :data:`MAX_MANIFESTS` touched manifests raise: reading only the
    first of them would say no dependency changed in the rest.
    """
    entries = list(entries)
    if len(entries) > MAX_MANIFESTS:
        raise ValueError(f"{len(entries)} manifests, over the {MAX_MANIFESTS} read per change")
    status = {id(e): getattr(e, "status", None) for e in entries}
    base_paths = (
        [e.base_path for e in entries if e.base_path and status[id(e)] != "added"]
        if base_sha
        else []
    )
    head_paths = [e.head_path for e in entries if e.head_path and status[id(e)] != "deleted"]
    base_raw = source.read(base_sha, base_paths) if base_paths else {}
    head_raw = _head_bytes(source, head_sha, head_paths)
    # A manifest the change names but whose blob did not come back is unread,
    # not emptied: every dependency it declares would read as dropped (or added).
    missing = (set(base_paths) - set(base_raw)) | (set(head_paths) - set(head_raw))
    if missing:
        raise ValueError(
            f"{len(missing)} manifest(s) could not be read: {', '.join(sorted(missing)[:3])}"
        )
    _well_formed(base_raw)
    _well_formed(head_raw)
    base, head = _declared(base_raw), _declared(head_raw)
    rows = [{"kind": "dependency", "change": "added", **head[k]} for k in head.keys() - base.keys()]
    rows += [
        {"kind": "dependency", "change": "removed", **base[k]} for k in base.keys() - head.keys()
    ]
    return sorted(rows, key=lambda r: (r["change"], r["ecosystem"], r["name"]))


def _well_formed(blobs: Mapping[str, bytes]) -> None:
    """Raise when a JSON or TOML manifest does not parse: its parser reads it
    as declaring nothing, which would turn every dependency into a removal.

    Ceiling: other formats (XML, Gradle, requirements) are read as their
    parsers read them; a check per format is the upgrade path.
    """
    from repowise.core.config_text import load_json, load_toml

    for path, raw in blobs.items():
        try:
            # Decoded as the extractors decode it, so a BOM they cannot read
            # reads unknown here too.
            if path.endswith(".json"):
                load_json(raw.decode("utf-8"), path)
            elif path.endswith(".toml"):
                load_toml(raw.decode("utf-8"), path)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError(f"{path} does not parse") from exc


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
    An import of an outside package (an ``external:`` node) is no link between
    the repository's components: the catalog would place it under whichever
    component holds the root.
    """
    from repowise.core.analysis.external_systems import EXTERNAL_NODE_PREFIX
    from repowise.core.persistence.crud import get_import_edges_touching

    if not added:
        return []
    importers = set(added) | set(changed)
    found = await get_import_edges_touching(session, repo_id, added)
    edges = {
        (src, dst)
        for src, dst in found
        if src in importers and not dst.startswith(EXTERNAL_NODE_PREFIX)
    }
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


def parse_files(sources: Mapping[str, bytes]) -> list[Any]:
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
    """Ids of symbols declared public that a caller can reach: every class around
    one is public too, and no function body holds it."""
    out: set[str] = set()
    for pf in parsed:
        path = pf.file_info.path
        symbols = list(getattr(pf, "symbols", None) or [])
        # A C# namespace has no visibility of its own (the parser says internal).
        hidden = _hidden_names(
            [s for s in symbols if s.kind != "module" or not path.endswith(".cs")]
        )
        # An old-style JavaScript class is a function whose members are public.
        script = path.endswith(JS_SUFFIXES)
        bodies = {_local(s.id) for s in symbols if s.kind in _CALLABLES and not script}
        # Kotlin's ``fun Job()`` beside ``interface Job`` shares its id.
        bodies -= {_local(s.id) for s in symbols if s.kind in _CONTAINERS}
        out.update(
            s.id
            for s in _declared_members(path, symbols)
            if s.visibility == "public"
            and _bare(s.parent_name or "") not in hidden
            and bodies.isdisjoint(_enclosing(s.id))
        )
    return frozenset(out)


def _declared_members(path: str, symbols: Sequence[Any]) -> Sequence[Any]:
    """*symbols* without what no caller can name: a member of what a Java or C#
    file never declares (an anonymous class's), and what a Python module says of
    itself or keeps for its own use."""
    if path.endswith((".java", ".cs")):
        declared = {_bare(s.name) for s in symbols} | {""}
        return [s for s in symbols if _bare(s.parent_name or "") in declared]
    if path.endswith(".py"):
        return [s for s in symbols if not (_MODULE_DUNDER.match(_local(s.id)) or _module_tool(s))]
    return symbols


#: ``__author__``, a module's ``__getattr__``: what a module says of itself, no API.
_MODULE_DUNDER = re.compile(r"__\w+__$")
#: ``logger = logging.getLogger(__name__)``, ``T = TypeVar("T")``.
_MODULE_TOOL = re.compile(r"^\w+[^=]*=\s*(?:\w+\.)*(?:getLogger|get_logger|TypeVar|ParamSpec)\(")


def _module_tool(sym: Any) -> bool:
    return sym.kind in ("variable", "constant") and bool(_MODULE_TOOL.match(sym.signature or ""))


def _hidden_names(symbols: Sequence[Any]) -> set[str]:
    """Names in one file that hide the members under them: every symbol of the
    name is not public, or is declared inside a hidden one. A constructor and a
    function do not count, as they share a class's name without being it."""
    holders = [s for s in symbols if s.kind not in _CALLABLES]
    hidden: set[str] = set()
    while True:
        shown = {
            s.name
            for s in holders
            if s.visibility == "public" and _bare(s.parent_name or "") not in hidden
        }
        found = {s.name for s in holders} - shown
        if found == hidden:
            return hidden
        hidden = found


def _enclosing(symbol_id: str) -> Iterable[str]:
    """The local ids around a symbol: ``A`` and ``A::f`` for ``A::f::Inner``."""
    parts = _local(symbol_id).split("::")
    return ("::".join(parts[:i]) for i in range(1, len(parts)))


async def _callers_graph(session: Any, repo_id: str, paths: Sequence[str]) -> dict:
    """The indexed ``calls`` edges into symbols of *paths*, as a node-link dict."""
    from repowise.core.persistence.crud import get_call_edges_into_files

    found = await get_call_edges_into_files(session, repo_id, paths)
    return {
        "links": [
            {
                "source": link.source,
                "target": link.target,
                "edge_type": link.edge_type,
                "resolution_origin": link.origin,
            }
            for link in found
        ]
    }


def _parsed_sides(
    source: Any, pair: Any, production: Sequence[str]
) -> tuple[list, list, list[str], dict[str, str]]:
    """``(base, head, unparsed, head text)`` for *production*; blocking (git
    reads and parsing)."""
    wanted = set(production)
    mine = [c for c in pair.changes if c.path in wanted]
    heads = [c.head_path for c in mine if c.head_path]
    bases = [c.base_path for c in mine if c.base_path]
    head_raw = _head_bytes(source, None if pair.working_tree else pair.head_sha, heads)
    base_raw = source.read(pair.base_sha, bases) if pair.base_sha and bases else {}
    # The contract lane pairs symbols by id, which carries the path: a renamed
    # file's base side is read under its new name, so its symbols pair.
    rename = pair.rename_map()
    base_raw = {rename.get(p, p): raw for p, raw in base_raw.items()}
    base, head = parse_files(base_raw), parse_files(head_raw)
    # A file read on one side only, because the other side failed to parse,
    # was rejected or its blob could not be read, would read every symbol as
    # removed (or none as changed): such a file is compared on neither side.
    # Which sides must exist comes from the change itself, not from what the
    # reads returned: a deleted file has no head side, an added one no base.
    # A side that parsed with errors where the other did not (a syntax error
    # left mid-edit) measures no removal either.
    want_head = {c.path for c in mine if c.head_path and not c.is_deleted}
    want_base = {c.path for c in mine if c.base_path and not c.is_new} if pair.base_sha else set()
    base_ok = {pf.file_info.path: bool(pf.parse_errors) for pf in base}
    head_ok = {pf.file_info.path: bool(pf.parse_errors) for pf in head}
    lost = (want_head - head_ok.keys()) | (want_base - base_ok.keys())
    lost |= {p for p in want_head & want_base if head_ok.get(p, False) != base_ok.get(p, False)}
    text = {p: raw.decode("utf-8", "replace") for p, raw in head_raw.items() if p in head_ok}
    return (
        [pf for pf in base if pf.file_info.path not in lost],
        [pf for pf in head if pf.file_info.path not in lost],
        sorted(lost),
        text,
    )


def closed_paths(source: Any, base_sha: str | None, paths: Sequence[str]) -> frozenset[str]:
    """The *paths* no consumer outside the repository could import before the
    change, read at its base (a break is to what consumers had).

    * JavaScript or TypeScript under a ``package.json`` that says
      ``"private": true`` (an app, or a workspace package never published),
      unless it is the repository's root one and lists the ``files`` and the
      entry (``main``/``exports``) of a package: a release script publishes it.
      Below the root the same keys are as often an app's deploy list;
    * Go under an ``internal/`` directory (the toolchain refuses the import
      from outside its parent).

    A nearest manifest that does not parse leaves its files open. A private
    Python module and a published npm package are read name by name instead
    (:func:`_unpublished`).
    """
    manifests, package_of = _npm_packages(
        source, base_sha, [p for p in paths if p.endswith(JS_SUFFIXES)]
    )
    private = {d for d, data in manifests.items() if _never_published(d, data)}
    out = set()
    for p in paths:
        segments = p.split("/")
        if (p.endswith(".go") and "internal" in segments[:-1]) or package_of.get(p) in private:
            out.add(p)
    return frozenset(out)


def _npm_packages(
    source: Any, sha: str | None, paths: Sequence[str]
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """``({directory: its package.json}, {path: the nearest such directory})``
    at *sha*; a manifest that does not parse is an empty one, and one that names
    no package (a folder's ``{"type": "module"}``) starts none."""
    import json
    import posixpath

    def around(path: str) -> list[str]:
        parts = path.split("/")[:-1]
        return ["/".join(parts[:i]) for i in range(len(parts), -1, -1)]

    folders = {posixpath.join(d, "package.json"): d for p in paths for d in around(p)}
    manifests: dict[str, dict[str, Any]] = {}
    for rel, raw in (source.read(sha, sorted(folders)) if folders and sha else {}).items():
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            data = None
        if isinstance(data, dict) and not (data.get("name") or data.get("private")):
            continue
        manifests[folders[rel]] = data if isinstance(data, dict) else {}
    nearest = {p: next((d for d in around(p) if d in manifests), None) for p in paths}
    return manifests, {p: d for p, d in nearest.items() if d is not None}


def _never_published(folder: str, manifest: Mapping[str, Any]) -> bool:
    """Whether a ``package.json`` says private and means it: a root one that
    lists its files and entry is published by a script."""
    lists_a_package = manifest.get("files") and (manifest.get("main") or manifest.get("exports"))
    return manifest.get("private") is True and not (folder == "" and lists_a_package)


def _unpublished(
    source: Any, pair: Any, base: Sequence[Any], head: Sequence[Any], public: frozenset[str]
) -> frozenset[str]:
    """The *public* symbols a consumer cannot import, or still can
    (:mod:`.published_names`): in a private Python module no public one imports
    from, in a JavaScript or TypeScript file whose package never exports them,
    or gone from there while the package still exports the name. Read only for
    files where one was removed or edited in its signature, as only those become
    rows. Blocking.

    Ceiling: a name now exported from another file is not compared with the old
    one, so a break in how it is called is missed.
    """
    from repowise.core.changes import published_python as python

    moved = _with_a_row(base, head, public)
    # A renamed file is parsed under its new name, and stood at its old one.
    renamed = _base_names(pair)
    was = {p: renamed.get(p, p) for p in moved}
    private = sorted(old for old in was.values() if python.is_private_python(old))
    scripts = {p: old for p, old in was.items() if p.endswith(JS_SUFFIXES)}
    if not (private or scripts) or not getattr(source, "repo_path", None):
        return frozenset()
    shown = python.read_python_published(source, pair.base_sha, private) if private else {}
    still: set[tuple[str, str]] = set()
    if scripts:
        there = {s.id for pf in head for s in pf.symbols or ()}
        # A member removed from a class that stayed is a removal, wherever it is exported.
        gone = {
            old: {top for s in moved[path] if f"{path}::{(top := _top(s))}" not in there}
            for path, old in scripts.items()
        }
        exported, still = _npm_offers(source, pair, gone)
        shown |= exported

    def hidden(old: str, top: str) -> bool:
        names = shown[old]
        return (names is not None and top not in names) or (old, top) in still

    return frozenset(
        s.id
        for path, symbols in moved.items()
        if was[path] in shown
        for s in symbols
        if hidden(was[path], _top(s))
    )


def _with_a_row(
    base: Sequence[Any], head: Sequence[Any], public: frozenset[str]
) -> dict[str, list[Any]]:
    """``{path: its public symbols}`` of each file where *head* lacks one, or
    declares it with another signature."""
    kept = {(s.id, s.signature) for pf in head for s in pf.symbols or ()}
    out: dict[str, list[Any]] = {}
    for pf in base:
        mine = [s for s in pf.symbols or () if s.id in public]
        if any((s.id, s.signature) not in kept for s in mine):
            out[pf.file_info.path] = mine
    return out


def _npm_offers(
    source: Any, pair: Any, gone: Mapping[str, set[str]]
) -> tuple[dict[str, frozenset[str] | None], set[tuple[str, str]]]:
    """For the script files in *gone* (``{path at the base: the names it lost}``):
    the names their packages export at the base, and the lost ones, as ``(path,
    name)``, the packages export still. Blocking."""
    from repowise.core.changes import published_npm as npm

    manifests, package_of = _npm_packages(source, pair.base_sha, list(gone))
    shown = npm.read_npm_published(source, pair.base_sha, package_of, manifests)
    lost: dict[str, dict[str, set[str]]] = defaultdict(dict)
    for path, names in gone.items():
        if names and path in shown:
            lost[package_of[path]][path] = names
    still: set[tuple[str, str]] = set()
    if lost and pair.head_sha:
        now, _ = _npm_packages(source, pair.head_sha, [f"{d}/package.json" for d in lost])
        shas = (pair.base_sha, pair.head_sha)
        for folder, names_of in lost.items():
            both = (manifests[folder], now.get(folder, {}))
            still |= npm.npm_still_offered(source, shas, names_of, folder, both)
    return shown, still


def _top(sym: Any) -> str:
    """The name at the top of its file that holds *sym*."""
    return _local(sym.id).split("::", 1)[0]


def _base_names(pair: Any) -> dict[str, str]:
    """``{a renamed file's new path: its old one}``."""
    return {new: old for old, new in pair.rename_map().items()}


def _partial_left(
    source: Any, head_sha: str | None, base: Sequence[Any], head: Sequence[Any]
) -> frozenset[str]:
    """The C# ``partial`` classes *base* declares and *head* does not that some
    file of the head commit still does, namespace included (any namespace
    when too many files declare one). Blocking (git reads and parsing, only for such a class)."""
    from repowise.core.analysis.git_cli import run_git

    def parts(parsed: Sequence[Any]) -> dict[str, str]:
        return {
            _in_holder(s, holders): s.name
            for pf in parsed
            if pf.file_info.path.endswith(".cs")
            for holders in [_cs_holders(pf)]
            for s in pf.symbols or ()
            if s.kind in _CONTAINERS and "partial" in s.modifiers
        }

    left, still = parts(base), parts(head)
    lost = {name for held, name in left.items() if held not in still}
    if not lost or not head_sha or not getattr(source, "repo_path", None):
        return frozenset()
    # A long list does not fit a command line: any name then, up to the file ceiling.
    names = "|".join(sorted(lost)) if len(lost) <= 200 else "[A-Za-z_][A-Za-z0-9_]*"
    kind = "(class|struct|interface|record( +(class|struct))?)"
    declares = rf"partial +{kind} +({names})([^A-Za-z0-9_]|$)"
    grep = ["-C", source.repo_path, "grep"]
    proc = run_git([*grep, "-lzE", declares, head_sha, "--", "*.cs"])
    files = [name.split(":", 1)[1] for name in proc.stdout.split("\0") if ":" in name]
    if len(files) > MAX_PARSED_FILES:
        # Too many to parse: every class of a name that is still written counts as there.
        proc = run_git([*grep, "-hoE", declares, head_sha, "--", "*.cs"])
        written = set(re.findall(r"\w+", proc.stdout))
        return frozenset(held for held, name in left.items() if name in written)
    return frozenset(left.keys() & parts(parse_files(source.read(head_sha, sorted(files)))).keys())


async def api_inputs(
    session: Any,
    repo_id: str,
    source: Any,
    pair: Any,
    production: Sequence[str],
    *,
    max_files: int = MAX_PARSED_FILES,
) -> ApiInputs | str:
    """Both sides of the change's *production* files, parsed, with their callers;
    or why the comparison is not made."""
    import asyncio

    from repowise.core.analysis.change_health.analyzer import language_for

    # Only files a parser reads count toward the ceiling.
    production = [p for p in production if language_for(p) is not None]
    if len(production) > max_files:
        return f"{len(production)} production code files changed, over the {max_files}-file ceiling"
    base_parsed, head_parsed, unparsed, head_text = await asyncio.to_thread(
        _parsed_sides, source, pair, production
    )
    was = _base_names(pair)
    at_base = {p: was.get(p, p) for p in production}
    shut = await asyncio.to_thread(
        closed_paths, source, pair.base_sha or None, sorted(set(at_base.values()))
    )
    closed = frozenset(p for p, old in at_base.items() if old in shut)
    public = await asyncio.to_thread(public_ids, base_parsed)
    open_files = [pf for pf in base_parsed if pf.file_info.path not in closed]
    public -= await asyncio.to_thread(_unpublished, source, pair, open_files, head_parsed, public)
    partial = await asyncio.to_thread(_partial_left, source, pair.head_sha, open_files, head_parsed)
    graph = await _callers_graph(session, repo_id, list(production))
    return ApiInputs(
        graph,
        base_parsed,
        head_parsed,
        public,
        tuple(production),
        tuple(unparsed),
        closed,
        head_text,
        partial,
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
        removal_only_kinds=_VALUE_KINDS,
    )


#: ``certainty`` of an API row: the old way to reach the symbol is measured
#: gone or broken, or the row is a possibility nothing here could confirm.
MEASURED = "measured"
UNCERTAIN = "uncertain"

#: Symbol kinds that hold members, so a member row folds into theirs.
_CONTAINERS = frozenset({"class", "interface", "trait", "struct", "enum", "impl"})

#: Kinds that hold a body: what is declared inside one is local to it.
_CALLABLES = frozenset({"function", "method", "constructor"})

#: Kinds only a removal counts for: an edited value or alias calls for no caller's change.
_VALUE_KINDS = frozenset({"constant", "variable", "type_alias"})


def certainty_of(row: Mapping[str, Any]) -> str:
    """A row's ``certainty``; a row kept before it was written derives it: a
    removal or a breaking signature reads measured, anything else uncertain."""
    if row.get("certainty") in (MEASURED, UNCERTAIN):
        return row["certainty"]
    if row.get("change") == "removed" or row.get("effect") == "breaking":
        return MEASURED
    return UNCERTAIN


@dataclass(frozen=True, slots=True)
class _Head:
    """What the head side still offers, read once per change."""

    files: dict[str, Any]
    ids: frozenset[str]
    #: ``{(class name, member name): symbol}`` declared at head, in any of the change's files.
    members: dict[tuple[str, str], Any]
    #: ``{(file, class name): base names}`` as the head side declares them.
    bases: dict[tuple[str, str], list[str]]
    #: ``{class name: base names}`` across the head side, for the next hops.
    bases_by_name: dict[str, list[str]]
    #: ``{local id: files}`` of symbols the head side declares and the base side did not.
    new: dict[str, set[str]]
    by_id: dict[str, Any]
    #: ``{name: (file, symbol)}`` of everything the head side declares.
    named: dict[str, list[tuple[str, Any]]]
    #: What holds each C# symbol of either side, by the symbol's ``id()``.
    holders: dict[int, str]


def _head_view(inputs: ApiInputs) -> _Head:
    base_ids = {s.id for pf in inputs.base_parsed for s in pf.symbols or ()}
    files, by_id, members, new = {}, {}, {}, defaultdict(set)
    bases: dict[tuple[str, str], list[str]] = defaultdict(list)
    by_name: dict[str, list[str]] = defaultdict(list)
    for pf in inputs.head_parsed:
        path = pf.file_info.path
        files[path] = pf
        for s in pf.symbols or ():
            by_id[s.id] = s
            if s.parent_name:
                members.setdefault((s.parent_name, s.name), s)
            if s.id not in base_ids:
                new[_local(s.id)].add(path)
        for h in getattr(pf, "heritage", None) or ():
            base = _bare(h.parent_name)
            bases[(path, h.child_name)].append(base)
            by_name[h.child_name].append(base)
    named: dict[str, list[tuple[str, Any]]] = defaultdict(list)
    for path, pf in files.items():
        for s in pf.symbols or ():
            named[s.name].append((path, s))
    holders: dict[int, str] = {}
    for pf in (*inputs.base_parsed, *inputs.head_parsed):
        if pf.file_info.path.endswith(".cs"):
            holders |= _cs_holders(pf)
    return _Head(files, frozenset(by_id), members, bases, by_name, new, by_id, named, holders)


def _cs_holders(pf: Any) -> dict[int, str]:
    """``{id(symbol): the namespace and classes around it}`` of a C# file, whose
    ``namespace X;`` holds the whole file without being any symbol's parent."""
    symbols = pf.symbols or ()
    whole = next((s.name for s in symbols if s.kind == "module"), "")
    classes: dict[str, list[Any]] = defaultdict(list)
    for s in symbols:
        if s.kind in _CONTAINERS:
            classes[s.name].append(s)
    out: dict[int, str] = {}

    def held(sym: Any, depth: int = 0) -> str:
        if sym.parent_name is None or depth > 8:
            return whole
        around = [
            c
            for c in classes.get(sym.parent_name, ())
            if c is not sym and c.start_line <= sym.start_line <= c.end_line
        ]
        # The innermost; with none, the parent is a namespace's block.
        near = max(around, key=lambda c: c.start_line, default=None)
        return f"{held(near, depth + 1)}.{near.name}" if near else sym.parent_name

    for s in symbols:
        out[id(s)] = held(s)
    return out


def _in_holder(sym: Any, holders: Mapping[int, str]) -> str:
    return f"{holders.get(id(sym), '')}.{sym.name}"


def _bare(name: str) -> str:
    """A class as declared, without module, generics (C#'s ``View`2`` included)
    or call: ``ForgeApi``."""
    for cut in ("[", "<", "(", "`"):
        name = name.split(cut, 1)[0]
    return name.strip().rsplit(".", 1)[-1].rsplit("::", 1)[-1]


def _inherited(head: _Head, path: str, cls: str, name: str) -> Any:
    """The member *name* a base of *cls* (in *path*, at head) declares, a few
    hops up; ``None`` when none does.

    Ceilings: only bases the change's own head files declare are read; a base
    the change did not touch is not looked up in the index (it may since have
    moved), so a method removed in favour of an untouched base's still reads
    removed. Looking the base up at the change's head commit is the upgrade
    path. Bases pair by bare class name, so two same-named classes in the
    change's files can stand in for each other; resolving the base through
    the file's imports is the upgrade path.
    """
    seen, todo = set(), list(head.bases.get((path, cls), ()))
    while todo and len(seen) < 32:
        base = todo.pop()
        if base in seen:
            continue
        seen.add(base)
        if (found := head.members.get((base, name))) is not None:
            return found
        todo.extend(head.bases_by_name.get(base, ()))
    return None


def _inherited_effect(c: Any, base: Any, found: Any) -> tuple[str, str | None] | None:
    """``None`` when the inherited *found* serves every call the removed *base*
    member took; else ``(uncertain, why)``."""
    from repowise.core.analysis.change_contracts import _language
    from repowise.core.analysis.signature_effect import (
        EFFECT_COMPATIBLE,
        EFFECT_NONE,
        classify_signature_change,
    )

    owner = getattr(found, "parent_name", None) or "a base class"
    if getattr(found, "visibility", "public") != "public":
        return UNCERTAIN, f"now inherited from {owner}, where it is not public"
    old, new = getattr(base, "signature", "") or "", getattr(found, "signature", "") or ""
    effect = classify_signature_change(old, new, _language(c.file), c.kind)
    if effect.effect in (EFFECT_NONE, EFFECT_COMPATIBLE):
        return None
    return UNCERTAIN, f"now inherited from {owner}" + (
        f"; {effect.reason}" if effect.reason else ""
    )


def _is_property(sym: Any) -> bool:
    return any(
        str(d).lstrip("@").split("(", 1)[0].rsplit(".", 1)[-1] in ("property", "cached_property")
        for d in getattr(sym, "decorators", None) or ()
    )


def _assigned(head: _Head, path: str, cls: str, name: str, inputs: ApiInputs) -> bool:
    """Whether Python class *cls* still offers *name* as an attribute at head
    (``name: T`` or ``name = ...`` at the class body's own indent, or
    ``self.name = ...``): a property that became an attribute reads the same
    to a caller (a plain method did not: its callers call it). A keyword
    argument or a local in a method body, indented deeper, is no attribute."""
    import re

    text = inputs.head_text.get(path)
    if not text or not path.endswith(".py"):
        return False
    symbols = getattr(head.files.get(path), "symbols", None) or ()
    holder = next((s for s in symbols if s.name == cls and s.kind in _CONTAINERS), None)
    if holder is None:
        return False
    lines = text.splitlines()[holder.start_line : holder.end_line]
    first = next((ln for ln in lines if ln.strip()), "")
    indent = re.escape(first[: len(first) - len(first.lstrip())])
    word, bind = re.escape(name), r"\s*(?::|=(?!=))"
    pattern = rf"(?m)^{indent}{word}{bind}|\bself\.{word}{bind}"
    return re.search(pattern, "\n".join(lines)) is not None


def _still_bound(pf: Any, name: str) -> bool:
    """Whether head file *pf* still binds *name* at module level: an import
    (``from x import y as name``), an export alias or a module-level name."""
    if pf is None:
        return False
    if name in (getattr(pf, "exports", None) or ()) or name in (
        getattr(pf, "export_aliases", None) or {}
    ):
        return True
    # A Python module-level import is an attribute of the module, so importing
    # the name from it still works; elsewhere only a re-export publishes it.
    # A type-only import binds nothing at run time.
    python = pf.file_info.path.endswith(".py")
    return any(
        b.local_name == name
        for imp in getattr(pf, "imports", None) or ()
        if not getattr(imp, "type_only", False)
        and (
            (python and not getattr(imp, "deferred", False))
            or getattr(imp, "is_reexport", False)
            or str(getattr(imp, "raw_statement", "")).lstrip().startswith("export")
        )
        for b in getattr(imp, "bindings", None) or ()
    )


def _still_assigned(path: str, text: str, name: str) -> bool:
    """Whether the Python or JavaScript *text* gives a value to the module's *name* where
    the parser keeps no symbol: ``export const f = g``, ``export { f }``,
    ``module.exports = { f }``, or ``f = other`` inside a module-level ``if`` or ``try``.
    ``export default { f }`` publishes no ``f``."""
    from repowise.core.analysis.change_contracts import _language

    if name not in text:
        return False
    lang = _language(path)
    if lang == "python":
        return name in _branch_names(text)
    if lang not in ("javascript", "typescript"):
        return False
    word = re.escape(name)
    declared = rf"(?:const|let|var)\s+(?:{word}\b|[{{\[][^=]*?\b{word}\s*[,}}\]=])"
    text = _JS_NOISE.sub(lambda m: '""' if m.group(1) else " ", text)
    # Line by line: one pattern over the text would start again at each line.
    lines = text.splitlines()
    published = re.compile(rf"\s*(?:export\s+{declared}|(?:module\.)?exports\.{word}\s*=)")
    if any(map(published.match, lines)):
        return True
    lists = re.findall(r"(?m)^[ \t]*export\s*\{([^{}]*)\}", text)
    objects = _exported_objects(text)
    # ``{ f: g }`` and ``{ f() {} }`` hold the value themselves, ``{ f }`` needs an ``f``.
    if any(re.search(rf"(?:^|,)\s*(?:async\s+)?['\"]?{word}['\"]?\s*[:(]", o) for o in objects):
        return True
    named = any(re.search(rf"\b{word}\s*(?:,|$)", names) for names in lists) or any(
        re.search(rf"(?:^|,)\s*{word}\s*(?:,|$)", o) for o in objects
    )
    imported = rf"(?m)^[ \t]*import\s+(?!type\b)[^;'\"]*?\b{word}\s*(?:[,}}]|from\b)"
    return named and (
        any(map(re.compile(rf"\s*{declared}").match, lines)) or bool(re.search(imported, text))
    )


#: A JavaScript text that is no plain name (group 1), or a comment.
_JS_NOISE = re.compile(
    r"""("(?![\w$]*")(?:\\.|[^"\\\n])*"|'(?![\w$]*')(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\\n])*`)"""
    r"""|(?<![\\:])//[^\n]*|(?<!\\)/\*(?s:.*?)\*/"""
)

#: ``module.exports = {``, ``exports = module.exports = {``, ``Object.assign(exports, {``.
_EXPORTED_OBJECT = re.compile(
    r"(?m)^[ \t]*(?:(?:module\.)?exports\s*=\s*)+\{"
    r"|^[ \t]*Object\.assign\(\s*(?:module\.)?exports\s*,\s*\{"
)


def _exported_objects(text: str) -> list[str]:
    """What each object that a CommonJS *text* exports holds at its own level.

    Ceiling: an object named first (``const api = { f }; module.exports = api``) and a
    statement after another on one line are not read, so a function kept only there
    reads as removed. A template over several lines is read as code."""
    found, at = [], 0
    while match := _EXPORTED_OBJECT.search(text, at):
        depth, body = 1, []
        for at in range(match.end(), len(text)):
            char = text[at]
            if char in "{[(":
                if depth == 1:
                    body.append(char)
                depth += 1
            elif char in ")]}":
                depth -= 1
                if depth == 0:
                    break
            elif depth == 1:
                body.append(char)
        found.append("".join(body))
        at += 1
    return found


#: Python blocks whose body runs at the level they stand on.
_BRANCHES = (ast.If, ast.Try, ast.With, ast.For, ast.While, ast.ExceptHandler)

_AS_SCRIPT = ("__name__ == '__main__'", "'__main__' == __name__")


@functools.lru_cache(maxsize=4)
def _branch_names(text: str) -> frozenset[str]:
    """The names a Python module assigns at its own level, its ``if``, ``try``, ``with``
    and loop bodies included. What only runs as a script does not count."""
    from repowise.core.pyparse import parse_python

    try:
        todo: list[ast.AST] = list(parse_python(text).body)
    except (SyntaxError, ValueError, RecursionError):
        return frozenset()
    names: set[str] = set()
    while todo:
        node = todo.pop()
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if node.value is not None:
                names |= {
                    n.id
                    for target in targets
                    for n in ast.walk(target)
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
                }
        elif isinstance(node, ast.If) and ast.unparse(node.test) in _AS_SCRIPT:
            todo += node.orelse
        elif isinstance(node, _BRANCHES):
            todo += ast.iter_child_nodes(node)
    return frozenset(names)


def _re_exported(head: _Head, name: str, old: str, skip: str) -> bool:
    """Whether a package face (a barrel: ``__init__.py``, ``index.ts`` ...) of the change,
    in the moved symbol's own package or one above it, binds *name*: a move
    behind it keeps the package's public path (``from pkg.old import x``
    still breaks; the package's own path is the one its users import)."""

    from repowise.core.ingestion.barrels import BARREL_FILENAMES

    def folder(path: str) -> str:
        return path.rsplit("/", 1)[0] if "/" in path else ""

    home = folder(old)
    return any(
        path.rsplit("/", 1)[-1] in BARREL_FILENAMES
        and (folder(path) == "" or home == folder(path) or home.startswith(folder(path) + "/"))
        and _still_bound(pf, name)
        for path, pf in head.files.items()
        if path != skip
    )


def _framework_registered(sym: Any) -> bool:
    """A decorator wires *sym* into a framework (a route, a CLI command): its
    callers are the framework, whose contract is not the Python signature."""
    from repowise.core.analysis.dead_code.decorator_rules import _is_framework_registered

    return bool(getattr(sym, "decorators", None)) and _is_framework_registered(list(sym.decorators))


def _removal(
    c: Any, head: _Head, inputs: ApiInputs, gone: set[tuple[str, str]], base: Any
) -> tuple[str, str | None] | None:
    """``(certainty, reason)`` for a public symbol the contract lane reads
    removed, or ``None`` when the old way to reach it still works."""
    if c.symbol_id in head.ids:
        # Still declared there, as another kind. A value may be called too (``partial(f)``),
        # or be filled later, so a function that became one is not read as gone.
        return None
    if _still_offered(c, base, head, inputs):
        return None
    parent = getattr(base, "parent_name", None)
    if parent:
        if (c.file, parent) in gone:  # the class row says it for its members
            return None
        if (found := _inherited(head, c.file, parent, c.name)) is not None:
            return _inherited_effect(c, base, found)
        if _is_property(base) and _assigned(head, c.file, parent, c.name, inputs):
            return None
    elif not any(
        path == c.file and s.parent_name is None for path, s in head.named.get(c.name, ())
    ) and (
        _still_bound(head.files.get(c.file), c.name)
        or _still_assigned(c.file, inputs.head_text.get(c.file) or "", c.name)
    ):
        return None  # an alias, a value or re-export kept the name, not an overload that takes other calls
    if c.file in inputs.closed:
        # Nothing outside the repository can import it. Ceiling: an importer
        # inside the repository the change left alone breaks the repository's
        # own build, which its CI catches; the index (newer than the change)
        # keeps no edge into a removed symbol to count such importers.
        return None
    landed = sorted(
        p
        for p in head.new.get(_local(c.symbol_id), ())
        if p != c.file and _same_contract(c, base, head.by_id.get(f"{p}::{_local(c.symbol_id)}"))
    )
    if landed:
        if _re_exported(head, c.name, c.file, landed[0]):
            return None
        # The code lives on; only an import of the old path breaks.
        return UNCERTAIN, f"moved to {landed[0]}"
    return MEASURED, None


def _still_offered(c: Any, base: Any, head: _Head, inputs: ApiInputs) -> bool:
    """Whether a caller still finds the removed *base* where it looked, under
    another symbol id:

    * an overload was added beside it, or its parameter types are now written
      another way: the class still has the name with a signature every old call fits;
    * it sits in another file of its C# namespace or Go package, whose callers
      never name the file (for a C# ``partial`` class that is one part gone, read
      from the whole tree; the members it lost have rows of their own);
    * a C# or Java constructor that took nothing, now written by the compiler.

    Ceiling: only files the change holds are read for the rest, so a function
    whose other overload sits in a file the change left alone reads removed.
    """
    if base is None:
        return False

    def held_by(sym: Any) -> str | None:
        return head.holders.get(id(sym), sym.parent_name)

    same = [
        s
        for path, s in head.named.get(c.name, ())
        if (path == c.file or _one_unit(path, c.file, inputs.head_text))
        and held_by(s) == held_by(base)
    ]
    if base.kind in _CONTAINERS:
        return _in_holder(base, head.holders) in inputs.partial or any(
            s.kind == base.kind and s.visibility == "public" for s in same
        )
    if any(s.visibility == "public" and _same_contract(c, base, s) for s in same):
        return True
    return not same and _compiler_writes(c, base, head, inputs)


def _compiler_writes(c: Any, base: Any, head: _Head, inputs: ApiInputs) -> bool:
    """Whether *base* is a C# or Java constructor that took nothing, of a class
    still there without one that takes values in its header. Not of a C#
    ``partial`` one, whose other parts may hold a constructor."""
    if (
        not c.file.endswith((".cs", ".java"))
        or c.name != _bare(base.parent_name or "")
        or re.search(r"\(\s*\)", base.signature or "") is None
    ):
        return False
    held = [(path, s) for path, s in head.named.get(base.parent_name, ()) if s.kind in _CONTAINERS]
    return bool(held) and not any(
        _takes_values(inputs.head_text.get(path, ""), c.name) or "partial" in s.modifiers
        for path, s in held
    )


def _takes_values(text: str, cls: str) -> bool:
    """Whether *text* declares *cls* with a primary constructor (``class A(int n)``),
    beside which the compiler writes no empty one."""
    return (
        re.search(
            rf"\b(?:class|struct|record)\s+{re.escape(cls)}\s*(?:<[^>]*>)?\s*\(\s*[\w\[]", text
        )
        is not None
    )


#: A Go file built for one system or processor only, by its name.
_GO_ONE_SYSTEM = re.compile(
    r"_(?:aix|android|darwin|dragonfly|freebsd|illumos|ios|js|linux|netbsd|openbsd|plan9|solaris"
    r"|unix|wasip1|windows|386|amd64|arm|arm64|loong64|mips\w*|ppc64\w*|riscv64|s390x|wasm)\.go$"
)


_GO_BUILD = re.compile(r"^//(?:go:build|[ \t]*\+build)[ \t]", re.MULTILINE)


def _one_unit(path: str, other: str, head_text: Mapping[str, str]) -> bool:
    """Whether two files declare into one namespace, so callers name neither:
    any two C# files, two Go files of one folder that build for every system
    (``f_linux.go`` stands in for ``f_windows.go`` nowhere, nor does a file
    under ``//go:build``)."""
    if path.endswith(".cs") and other.endswith(".cs"):
        return True
    both_go = path.endswith(".go") and other.endswith(".go")
    return (
        both_go
        and path.rpartition("/")[0] == other.rpartition("/")[0]
        and not any(
            _GO_ONE_SYSTEM.search(p) or _GO_BUILD.search(head_text.get(p, ""))
            for p in (path, other)
        )
    )


def _same_contract(c: Any, base: Any, new: Any) -> bool:
    """Whether *new*, a symbol of the same qualified name another file gained,
    is the removed one moved: same kind, and every old call still fits. An
    unrelated function that happens to share the name is no move."""
    from repowise.core.analysis.change_contracts import _language
    from repowise.core.analysis.signature_effect import (
        EFFECT_COMPATIBLE,
        EFFECT_NONE,
        classify_signature_change,
    )

    if new is None or base is None or new.kind != getattr(base, "kind", c.kind):
        return False
    old_sig, new_sig = getattr(base, "signature", "") or "", new.signature or ""
    effect = classify_signature_change(old_sig, new_sig, _language(c.file), c.kind)
    return effect.effect in (EFFECT_NONE, EFFECT_COMPATIBLE)


def _signature(c: Any, head: _Head, inputs: ApiInputs, bases: Sequence[Any]) -> str | None:
    """The certainty of a signature change not known to be safe, or ``None``
    when it cannot break anybody outside."""
    from repowise.core.analysis.signature_effect import (
        EFFECT_BREAKING,
        EFFECT_COMPATIBLE,
        EFFECT_NONE,
    )

    if c.signature_effect in (EFFECT_NONE, EFFECT_COMPATIBLE):
        return None
    # Overloads of one arity share an id, and the lane compared one pair of them.
    after = [s for s in head.files[c.file].symbols or () if s.id == c.symbol_id]
    shared = len(bases) > 1 or len(after) > 1
    if shared and all(_still_offered(c, base, head, inputs) for base in bases):
        return None
    if c.file in inputs.closed:
        # No outside consumer; one inside the repository the change left alone is still worth a look.
        return UNCERTAIN if c.outside_production_callers_total else None
    if _framework_registered(head.by_id.get(c.symbol_id)):
        return UNCERTAIN
    return MEASURED if c.signature_effect == EFFECT_BREAKING else UNCERTAIN


def api_rows(impact: Any, inputs: ApiInputs) -> list[dict[str, Any]]:
    """``{kind: api, change, path, symbol, qualified, symbol_id, effect, reason,
    callers, certainty}`` for each public symbol the change removed, or whose
    signature changed in a way not known to be safe. Ceiling: a function that
    became a value (``f = 3``) is no row, as most such values are still called.

    Left out: a member a head-side base class still declares with a
    signature every old call fits, a property that became an attribute, a name an alias or re-export keeps, a member of a
    class whose own row is listed, a move a package face re-exports, and
    anything in a path no outside consumer can import (:func:`closed_paths`).
    ``uncertain``: a move (only the old import path breaks), an ``unknown``
    signature effect, a framework-registered handler's signature (the route or
    command is the contract) and a closed path's change with callers left
    outside it. ``callers`` counts production callers outside the change in
    the index; a removed symbol has none left there to count, so it reads ``None``.
    ``guessed_callers``, when any, says how many of them only match by name."""
    from repowise.core.analysis.change_contracts import CHANGE_REMOVED, CHANGE_SIGNATURE

    head = _head_view(inputs)
    declared: dict[str, list[Any]] = defaultdict(list)
    for pf in inputs.base_parsed:
        for s in pf.symbols or ():
            declared[s.id].append(s)
    base_by_id = {sid: found[-1] for sid, found in declared.items()}
    # Classes whose own removal row stands: their members fold into it.
    gone = {
        (c.file, c.name)
        for c in impact.changes
        if c.change == CHANGE_REMOVED
        and c.kind in _CONTAINERS
        and c.symbol_id in inputs.public
        and _removal(c, head, inputs, set(), base_by_id.get(c.symbol_id)) is not None
    }
    rows = []
    for c in impact.changes:
        if c.symbol_id not in inputs.public:
            continue
        removed = c.change == CHANGE_REMOVED
        reason = c.signature_reason
        if removed:
            got = _removal(c, head, inputs, gone, base_by_id.get(c.symbol_id))
            if got is None:
                continue
            certainty, reason = got
        elif c.change == CHANGE_SIGNATURE:
            certainty = _signature(c, head, inputs, declared[c.symbol_id])
            if certainty is None:
                continue
        else:
            continue
        rows.append(
            {
                "kind": "api",
                "change": c.change,
                "path": c.file,
                "symbol": c.name,
                "qualified": _local(c.symbol_id).replace("::", "."),
                "symbol_id": c.symbol_id,
                "effect": None if removed else c.signature_effect,
                "reason": reason,
                "callers": None if removed else c.outside_production_callers_total,
                "certainty": certainty,
                **(
                    {"guessed_callers": c.outside_production_guessed_total}
                    if not removed and c.outside_production_guessed_total
                    else {}
                ),
            }
        )
    return rows


def api_added(inputs: ApiInputs) -> list[str]:
    """Ids of the public symbols the change brought into being: declared at
    head, in a file it created or one already there, and nowhere on its base
    side. Left out, so a later break of them still shows:

    * a name the change's base side declared in any of its files (a move:
      the code already existed, only its home changed);
    * a top-level name its file already bound by an import;
    * a member of a class that existed before and declared bases on either
      side (it may have been inherited already: an override is no new API),
      or whose name the file bound by import before (a class brought in).
    """
    head_public = public_ids(inputs.head_parsed)
    base_ids = {s.id for pf in inputs.base_parsed for s in pf.symbols or ()}
    base_locals = {_local(i) for i in base_ids}
    base_files = {pf.file_info.path: pf for pf in inputs.base_parsed}
    out = []
    for pf in inputs.head_parsed:
        before = base_files.get(pf.file_info.path)
        held = _held_before(pf, before, base_ids)
        out += [
            sym.id
            for sym in pf.symbols or ()
            if sym.id in head_public
            and sym.id not in base_ids
            and _local(sym.id) not in base_locals
            and (sym.parent_name or "") not in held
            and not (sym.parent_name is None and _still_bound(before, sym.name))
        ]
    return sorted(out)


def _held_before(pf: Any, before: Any, base_ids: set[str]) -> set[str]:
    """Classes of *pf* whose members may have been reachable before the change:
    one that existed and declared bases on either side (a member may have
    been inherited), or whose name *before* bound by import."""
    inherits = {
        h.child_name for side in (pf, before) for h in getattr(side, "heritage", None) or ()
    }
    imported = {
        b.local_name
        for imp in getattr(before, "imports", None) or ()
        for b in getattr(imp, "bindings", None) or ()
    }
    existing = {s.name for s in pf.symbols or () if s.kind in _CONTAINERS and s.id in base_ids}
    return (inherits & existing) | imported


def _local(symbol_id: str) -> str:
    """A symbol id without its file: ``Class::method``."""
    return symbol_id.split("::", 1)[-1]


# -- when the main line gained a symbol ---------------------------------------------

#: Measured rows per change whose history is read; the rest read not known.
MAX_HISTORY_ROWS = 20

#: Versions of a file parsed per row on each side of the last gain; past it
#: the gain reads not known, or its absence before is known only that far.
MAX_HISTORY_VERSIONS = 20

#: A name ``git log -G`` can match as written (no regex metacharacters).
_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


def api_history(
    root: str, pair: Any, landed: float, rows: Sequence[Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    """``{symbol_id: {"commit", "gained", "since"}}`` for the change's measured
    *rows*: the main-line commit that last gained the symbol at its path, up
    to the change's base, when (epoch seconds), and since when the file was
    checked to lack it before that (``0``: since the file began). A window
    whose own changes include that commit, and which starts after
    ``since``, began without the symbol: its removal or change breaks
    nobody who was there at the start, whichever of the window's changes
    were read. Blocking (git reads and parsing).

    Read only for a change on HEAD's first-parent line whose head commit time
    is the *landed* time it stores: one split out of a merge has a base on
    another branch, whose history is not the main line's.

    A row reads not known (left out, so it keeps its certainty) when the
    versions where a line naming it changed (``git log -G``) are more than
    :data:`MAX_HISTORY_VERSIONS` and all declare it, one does not parse
    cleanly, the newest does not declare it, or git fails.

    ``since`` is the gain's own time (absent from no time at all: the reader
    may have had it) when the symbol may have been reachable just before the
    gain: a file the gain changed named it before (a move, an import, a
    whole-file rename), or the file's version before the gain does not
    cleanly lack it (:func:`_lacks`). Older versions are checked the same
    way, and the first that fails ends ``since`` there.

    Ceilings: a symbol whose id changed without a line naming it (its class
    renamed) reads not known; presence is by declaration, so a name made
    public inside the window (a TypeScript ``export`` added) reads as
    existing. Only the first :data:`MAX_HISTORY_ROWS` measured rows are read;
    grouping a file's rows over one walk of its versions is the upgrade.
    """
    if not pair.base_sha or pair.working_tree:
        return {}
    head = _git_lines(root, ["log", "-1", "--format=%ct", pair.head_sha])
    shallow = _git_lines(root, ["rev-parse", "--is-shallow-repository"])
    if not head or int(head[0]) != int(landed) or shallow is None:
        return {}
    # And on HEAD's first-parent line: a change split out of a merge takes the
    # merge's time, which its own commit can share to the second.
    line = _git_lines(root, ["rev-list", "--first-parent", f"--since={int(landed) - 1}", "HEAD"])
    if line is None or pair.head_sha not in line:
        return {}
    # A shallow clone's oldest commit has no parent but is no first commit.
    walk = _Walk(root, pair.base_sha, shallow != ["false"])
    back = {new: old for old, new in pair.rename_map().items()}
    out: dict[str, dict[str, Any]] = {}
    measured = [r for r in rows if r.get("certainty") == MEASURED and r.get("symbol_id")]
    for row in measured[:MAX_HISTORY_ROWS]:
        try:
            found = walk.gain(back.get(row["path"], row["path"]), row)
        except Exception:  # one unreadable history costs its own row only
            found = None
        if found:
            out[row["symbol_id"]] = found
    return out


def _git(root: str, args: list[str]) -> Any:
    from repowise.core.analysis.git_cli import run_git

    return run_git(["-C", root, "--literal-pathspecs", *args])


def _git_lines(root: str, args: list[str]) -> list[str] | None:
    """A git call's output lines, or ``None`` when it failed."""
    proc = _git(root, args)
    return None if proc.returncode != 0 else [ln for ln in proc.stdout.splitlines() if ln]


#: ``git log`` over the main line as it saw each commit (merges against their
#: first parent; spelled out, so a git without the option fails: not known).
_MAIN_LINE = ("log", "--first-parent", "--diff-merges=first-parent", "--no-patch")


@dataclass(slots=True)
class _Walk:
    """One change's history reads, sharing each parsed version across rows."""

    root: str
    base_sha: str
    shallow: bool
    #: ``{(sha, path): parsed file}``; ``None`` absent there, ``False`` unparseable.
    seen: dict[tuple[str, str], Any] = field(default_factory=dict)

    def gain(self, path: str, row: Mapping[str, Any]) -> dict[str, Any] | None:
        """When the main line last gained *row*'s symbol at *path*, and since
        when it was checked to lack it before; ``None`` when not known."""
        name, local = row["symbol"], _local(row["symbol_id"])
        gained = self._last_gain(path, name, local) if _PLAIN_NAME.fullmatch(name) else None
        if gained is None:
            return None
        sha, at = gained
        parents = _git_lines(self.root, ["rev-list", "--parents", "-n", "1", sha])
        if parents is None:
            return None
        parent = (parents[0].split()[1:2] or [None])[0]
        if parent is None:
            # The first commit: nothing came before it, unless the clone is
            # shallow and this is only where its history was cut.
            return None if self.shallow else {"commit": sha, "gained": at, "since": 0}
        since = self._lacked_since(path, parent, name, local)
        if since is None or not self._made_there(parent, sha, name):
            # Read, but the symbol may have been reachable before the gain:
            # known to be absent from no time at all, which says "the reader
            # may have had it" (and overrules a birth read any other way).
            since = at
        return {"commit": sha, "gained": at, "since": since}

    def _last_gain(self, path: str, name: str, local: str) -> tuple[str, int] | None:
        """The newest version of the run that declares the symbol up to the
        base, read over every version where a line naming it was added or
        removed: a declaration cannot come or go without one, so between
        them its presence holds. ``None`` when that cannot be read cleanly."""
        named = self._versions(path, self.base_sha, f"-G{name.replace('$', '[$]')}")
        if not named:
            return None
        self._fetch(path, [sha for sha, _ in named])
        gained = None
        for sha, at in named:  # newest first
            here = _declares(self._parsed(sha, path), local)
            if here is None:
                return None  # a version that did not parse cleanly says nothing
            if not here:
                # The base declares it: a newest version without it missed a step.
                return gained
            gained = (sha, at)
        # Declared in every version read: the gain is older, unless that was all.
        return gained if len(named) <= MAX_HISTORY_VERSIONS else None

    def _versions(self, path: str, tip: str, *pick: str) -> list[tuple[str, int]] | None:
        args = [*_MAIN_LINE, "--format=%H %ct", f"-n{MAX_HISTORY_VERSIONS + 1}", *pick, tip]
        lines = _git_lines(self.root, [*args, "--", path])
        return None if lines is None else [(s, int(t)) for s, t in (ln.split() for ln in lines)]

    def _fetch(self, path: str, shas: Sequence[str]) -> None:
        """Read and parse *path* at each of *shas* not read yet, in one git call."""
        from repowise.core.analysis.change_health.sources import read_blobs

        wanted = [(sha, path) for sha in shas if (sha, path) not in self.seen]
        blobs = read_blobs(self.root, wanted) if wanted else {}
        if blobs is None:
            raise OSError("git could not read the file's versions")
        for key in wanted:
            raw = blobs.get(key)
            parsed = parse_files({path: raw}) if raw is not None else []
            self.seen[key] = None if raw is None else (parsed[0] if parsed else False)

    def _parsed(self, sha: str, path: str) -> Any:
        self._fetch(path, [sha])
        return self.seen[(sha, path)]

    def _made_there(self, parent: str, sha: str, name: str) -> bool:
        """Whether commit *sha* made the symbol rather than brought it in: none
        of the files it changed named it at *parent* (a move from another
        file, a name bound by import, a rename of the whole file). The name is
        read as text, so a mention anywhere counts as having been there."""
        diff = _git(self.root, ["diff", "--name-only", "-z", "--no-renames", parent, sha])
        files = [f for f in diff.stdout.split("\0") if f] if diff.returncode == 0 else None
        if files is None or len(files) > MAX_PARSED_FILES:
            return False
        grep = ["grep", "-q", "-w", "-F", "-e", name, parent, "--", *files]
        return _git(self.root, grep).returncode == 1  # 0: named before; else git failed

    def _lacked_since(self, path: str, parent: str, name: str, local: str) -> int | None:
        """Since when the file was checked to lack the symbol, up to *parent*
        (the gain's): ``0`` back to its first version, else the time of the
        oldest version checked (it held from then on); ``None`` when the
        version at *parent* fails. In a shallow clone the oldest version is
        only where history was cut, so it never reads as the first."""
        before = self._versions(path, parent)
        if before is None or (not before and self.shallow):
            return None
        cls = local.split("::", 1)[0] if "::" in local else None
        self._fetch(path, [sha for sha, _ in before[:MAX_HISTORY_VERSIONS]])
        since: int | None = 0 if not before else None
        for i, (sha, at) in enumerate(before[:MAX_HISTORY_VERSIONS]):  # newest first
            if not _lacks(self._parsed(sha, path), name, local, cls):
                break  # checked this far only
            first = i == len(before) - 1 and not self.shallow
            since = 0 if first else at
        return since


def _declares(pf: Any, local: str) -> bool | None:
    """Whether a version of the file (``None``: not there) declares the
    symbol; ``None`` when it did not parse cleanly."""
    if pf is None:
        return False
    if pf is False or pf.parse_errors:
        return None
    return local in {_local(s.id) for s in pf.symbols or ()}


def _lacks(pf: Any, name: str, local: str, cls: str | None) -> bool:
    """Whether a version of the file (``None``: not there) cleanly lacks the
    symbol and any other way to reach it: no wildcard import, no import,
    export or export alias of the name, and for a member, no bases on its
    class and no import of the class."""
    if _declares(pf, local) is not False:
        return False
    return pf is None or not _reachable(pf, name, cls)


def _reachable(pf: Any, name: str, cls: str | None) -> bool:
    """Whether a version that does not declare the symbol could still reach
    it: a wildcard import, an import of the name (or its class), an export or
    export alias of a top-level name, or bases on a member's class."""
    bound = {b.local_name for imp in pf.imports or () for b in imp.bindings or ()}
    if "*" in bound or (cls or name) in bound:
        return True
    if cls is None:
        return _still_bound(pf, name)
    return any(h.child_name == cls for h in pf.heritage or ())


__all__ = [
    "MAX_MANIFESTS",
    "MAX_PARSED_FILES",
    "MAX_ROWS",
    "ApiInputs",
    "StructureFacts",
    "api_added",
    "api_history",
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
