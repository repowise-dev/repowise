"""Code-API contracts — a library's public surface as a cross-repo contract.

The four transports already extracted all cross a wire. A package boundary does
not, which is the gap the reported .NET case falls through: a repo that ships a
library *provides* its public symbols, and a repo that imports the package
*consumes* them. Delete one, or add a required parameter to it, and every
importing repo breaks.

Both halves read the index rather than the text. A provider knows its symbol at
emission, so it carries a ``symbol_id`` and
:func:`..signature_schema.attach_signature_schemas` turns the parameter list
into its schema — which is what makes the field rules fire on a method. A
consumer comes from the ``imports`` edges to an ``external:`` target, which
already name the symbols they bring in.

**Published, not merely public.** The surface is what the *manifest* exposes,
never every public symbol under the package: the two differ by an order of
magnitude, and the larger number is also wrong, since a symbol no entry point
re-exports cannot be imported by package name. Where an ecosystem has no entry
file the whole project directory is the surface, allowed only when the manifest
carries an explicit publish opt-in to bound it — .NET and Maven have one, Go
does not.

**A Java name is read from the index and the path.** Its package is the
directory below ``src/main/java``, which a Kotlin file need not follow, so only
Java files provide names. An import states no module, so a class that two modules
hold gets no consumer, and ``code_ambiguous_export`` counts each of its names,
not the class. ``docs/reference/WORKSPACE_CONTRACTS.md`` lists the limits.

**A Java call is a consumer too**, at its line, in the method that holds it, or
the class for code outside a method (``external_call_sites``), where no supertype
may declare a method of its name: an inherited method, an override, a name of
``Object`` or ``Enum``, a type with a supertype outside its repo or an on-demand
import of a package outside it, or a type of a repo whose calls are not stored
gives none. A supertype that no stored row records, such as a generated
superclass, is not seen, nor one whose header line goes on after its brace.

**Package identity is the manifest's declared name, and only that.** It is the
one of this repo's several package notions that can be joined to an
``external:<pkg>`` node id, since that id is whatever the importing source
wrote. Nothing here reads or changes the others.

Reuse, not extension: ``_removed_endpoint`` already covers a deleted public
symbol and the three field rules cover its parameters, so this module writes no
breaking-change rule.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from repowise.core.analysis.published_packages import BuildFacts, jvm_published
from repowise.core.fsutils import repo_relative
from repowise.core.ids import SYMBOL_SEP
from repowise.core.ingestion.call_receiver_typing.java import _OBJECT_METHODS
from repowise.core.ingestion.external_systems.maven_model import load_maven_reactor
from repowise.core.ingestion.symbol_identity import file_of_symbol, local_symbol_id, outer_scope
from repowise.core.pyparse import parse_python
from repowise.core.workspace.maven_dependencies import _declared_reactor_projects
from repowise.core.workspace.origins import (
    EXTRACTION_LAYER_KEY,
    LAYER_INDEX,
    ContractOrigin,
    origin_confidence,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection
    from pathlib import Path

    from repowise.core.ingestion.external_calls import ExternalCallSite
    from repowise.core.workspace.repo_index import (
        ExternalImport,
        IndexedSymbol,
        RepoIndex,
        WorkspaceIndex,
    )

_log = logging.getLogger("repowise.workspace.code_api")

#: ``Contract.contract_type`` for everything this module produces.
CODE_CONTRACT_TYPE = "code"

#: Both sides are index-resolved, not regex-matched — the manifest and the
#: import edge each name their half outright.
_ORIGIN = ContractOrigin.PACKAGE_EXPORT

#: Manifest basenames handled here, mapped to the ecosystem they declare.
_MANIFESTS: dict[str, str] = {
    "package.json": "npm",
    "pyproject.toml": "pypi",
    "Cargo.toml": "cargo",
}

#: Not implemented, but counted, so the coverage figure names what it misses.
_UNSUPPORTED_MANIFESTS: dict[str, str] = {"go.mod": "go"}

#: Where a Maven module keeps the sources of its jar.
_JAVA_ROOT = "src/main/java"

#: Ecosystem tokens a resolver prefixes onto an external node id — a C#
#: `using` that matches a PackageReference resolves to `external:nuget:<ns>`.
_EXTERNAL_PREFIXES = ("nuget:", "pub:", "gem:")

#: The bound ``external_systems._discover`` uses, so both see one manifest set.
_MANIFEST_DEPTH = 3

#: The language an entry-file-less ecosystem's surface is written in.
_ECOSYSTEM_LANGUAGE = {"nuget": "csharp"}

#: Kinds a consumer can import by name.
_EXPORTABLE_KINDS = frozenset({"function", "method", "class", "interface", "struct", "enum"})
_JAVA_TYPE_KINDS = frozenset({"class", "interface", "enum"})
#: The methods of ``java.lang.Enum`` (its Javadoc) and the implicit ``values`` (JLS 8.9.3),
#: which every enum may hold an overload of.
_ENUM_METHODS = _OBJECT_METHODS | {
    "compareTo",
    "describeConstable",
    "getDeclaringClass",
    "name",
    "ordinal",
    "valueOf",
    "values",
}


@dataclass(frozen=True)
class PublishedPackage:
    """One package a repo ships, as its own manifest declares it."""

    name: str  # the manifest's declared name — what an importer writes
    ecosystem: str
    repo: str  # workspace alias
    manifest: str  # repo-relative POSIX path
    root: str  # repo-relative POSIX dir, "" at the repo root
    #: ``None`` where the ecosystem has no entry file and *root* is the surface.
    entry_files: frozenset[str] | None = None
    #: ``__all__`` names defined elsewhere in the package.
    reexported: frozenset[str] = frozenset()
    #: What an importing source actually writes. Not the same as ``name``:
    #: a PyPI distribution ships a differently-named module, and Cargo
    #: rewrites `-` to `_`.
    import_names: frozenset[str] = frozenset()


# ---------------------------------------------------------------------------
# Manifest reading — one small function per ecosystem
# ---------------------------------------------------------------------------


def _npm(data: dict[str, Any], root: str) -> tuple[str, frozenset[str]] | None:
    """``name`` plus every file ``exports`` / ``main`` / ``module`` / ``types`` names.

    ``private`` is deliberately not read. It blocks the public registry, not
    workspace consumption — this workspace's own ``@repowise-dev/types`` is
    ``private: true`` and imported across repos — and an app with no entry point
    is already excluded by having no surface.
    """
    name = data.get("name")
    if not isinstance(name, str) or not name:
        return None
    targets: set[str] = set()

    def add(value: Any) -> None:
        if isinstance(value, str):
            # `exports` values are spelt `./x`; `main`/`module`/`types` are
            # routinely bare. A URL or an `#imports` alias names no file.
            if value.startswith(("/", "#")) or "://" in value:
                return
            rel = value[2:] if value.startswith("./") else value
            if rel:
                targets.add(f"{root}/{rel}" if root else rel)
        elif isinstance(value, dict):  # conditional exports: {"import": "./x.js"}
            for nested in value.values():
                add(nested)
        elif isinstance(value, list):  # fallback arrays: [{"import": "./a"}, "./b"]
            for nested in value:
                add(nested)

    add(data.get("exports"))
    for key in ("main", "module", "types"):
        add(data.get(key))
    return (name, frozenset(targets)) if targets else None


def _pypi(text: str, root: str) -> tuple[str, frozenset[str], frozenset[str]] | None:
    """``[project].name`` (or Poetry's), and the distribution's top-level package."""
    import tomllib

    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError):
        return None
    project = data.get("project")
    name = project.get("name") if isinstance(project, dict) else None
    if not isinstance(name, str):
        name = toml_table(data, "tool", "poetry").get("name")
    if not isinstance(name, str) or not name:
        return None
    prefix = f"{root}/" if root else ""
    dirs = pypi_package_dirs(data)
    if not dirs:
        # PEP 503 allows `-`/`.` in a distribution name where the module needs
        # an identifier, and the two often differ beyond that. A guess, used
        # only when the build backend declares nothing.
        module = name.replace("-", "_").replace(".", "_")
        dirs = [f"src/{module}", module]
    return name, frozenset(f"{prefix}{d}/__init__.py" for d in dirs), frozenset()


def toml_table(data: Any, *keys: str) -> dict[str, Any]:
    """Walk a chain of TOML tables, yielding {} the moment one is not a table."""
    for key in keys:
        if not isinstance(data, dict):
            return {}
        data = data.get(key, {})
    return data if isinstance(data, dict) else {}


def pypi_package_dirs(data: dict[str, Any]) -> list[str]:
    """Package directories the build backend declares, newest layouts first.

    Every read is shape-checked: a hand-edited ``pyproject.toml`` must not be
    able to crash extraction for the whole workspace, and setuptools' auto-
    discovery spelling (``packages = {find = {...}}``) is a table, not a list.
    """

    def strings(value: Any) -> list[str]:
        return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []

    dirs: list[str] = strings(toml_table(data, "tool", "hatch", "build", "targets", "wheel").get("packages"))
    dirs += [
        p.replace(".", "/") for p in strings(toml_table(data, "tool", "setuptools").get("packages"))
    ]
    for entry in toml_table(data, "tool", "poetry").get("packages") or []:
        include = entry.get("include") if isinstance(entry, dict) else None
        if isinstance(include, str):
            source = entry.get("from")
            dirs.append(f"{source}/{include}" if isinstance(source, str) else include)
    dirs += _flit_module_dirs(data)
    dirs += _uv_build_module_dirs(data)
    return [d.strip("/") for d in dirs if isinstance(d, str) and d.strip("/")]


def _module_paths(module: Any, roots: tuple[str, ...]) -> list[str]:
    """A dotted module name as package paths, one per *root* it may sit under.

    ``acme.providers.ftp`` is the import path of a namespace package; the
    directory a build backend ships for it is the dots spelled as separators,
    ``acme/providers/ftp``, under whichever root that backend uses.
    """
    if not isinstance(module, str):
        return []
    path = module.strip().replace(".", "/").strip("/")
    if not path:
        return []
    return [f"{root.strip('/')}/{path}" if root.strip("/") else path for root in roots]


def _flit_module_dirs(data: dict[str, Any]) -> list[str]:
    """``[tool.flit.module] name``, under ``src/`` or beside the manifest.

    flit names the import package in the TOML, which is the only reliable
    source when the distribution name does not spell it - a namespace package
    such as ``acme-providers-ftp`` shipping ``acme.providers.ftp`` has no
    top-level directory a guess from the name could find.
    """
    return _module_paths(toml_table(data, "tool", "flit", "module").get("name"), ("src", ""))


def _uv_build_module_dirs(data: dict[str, Any]) -> list[str]:
    """uv_build's ``module-name``, under its ``module-root``."""
    backend = toml_table(data, "tool", "uv", "build-backend")
    root = backend.get("module-root")
    roots = (root, "") if isinstance(root, str) else ("src", "")
    return _module_paths(backend.get("module-name"), roots)


def dunder_all(path: Path) -> frozenset[str] | None:
    """The string literals a module's ``__all__`` lists; None when it has none.

    Only plain string literals count; a computed ``__all__`` is refused
    whole rather than half-read, per the same rule the signature mapper follows.
    """
    import ast

    try:
        tree = parse_python(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return None
    names: set[str] | None = None
    for node in tree.body:
        if not isinstance(node, ast.Assign) or not any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            continue
        if not isinstance(node.value, ast.List | ast.Tuple):
            continue
        names = (names or set()) | {
            el.value
            for el in node.value.elts
            if isinstance(el, ast.Constant) and isinstance(el.value, str)
        }
    return None if names is None else frozenset(names)


def _dunder_all(repo_path: Path, entry_files: frozenset[str]) -> frozenset[str]:
    """Names an entry ``__init__.py`` re-exports via ``__all__``.

    Python's entry file usually *declares* nothing (it is a wall of
    ``from .x import Y``), so without this a distribution's surface reads as
    empty.
    """
    return frozenset(name for rel in entry_files for name in dunder_all(repo_path / rel) or ())


def _cargo(text: str, root: str, crate_dir: Path) -> tuple[str, frozenset[str]] | None:
    """``[package].name`` and the crate root, which is the whole public surface.

    A crate with no ``[lib]`` table and no ``src/lib.rs`` is bin-only: a
    program, not a library, so it publishes nothing.
    """
    import tomllib

    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError):
        return None
    package = data.get("package")
    name = package.get("name") if isinstance(package, dict) else None
    if not isinstance(name, str) or not name:
        return None
    lib = data.get("lib")
    if not isinstance(lib, dict) and not (crate_dir / "src" / "lib.rs").is_file():
        return None
    path = lib.get("path") if isinstance(lib, dict) else None
    entry = path if isinstance(path, str) else "src/lib.rs"
    return name, frozenset({f"{root}/{entry}" if root else entry})


def _maven_packages(alias: str, repo_path: Path, counts: dict[str, int]) -> list[PublishedPackage]:
    facts = BuildFacts(repo_path)
    modules = {d: a for d, a in jvm_published(facts).items() if "pom.xml" in facts.tree[d]}
    reactor = load_maven_reactor(repo_path, [repo_path / d / "pom.xml" for d in modules])
    declared = _declared_reactor_projects(reactor.projects, reactor.declared_manifests)
    projects = {p.manifest.rpartition("/")[0]: p for p in declared}
    module_infos = [d for d, files in facts.tree.items() if "module-info.java" in files]
    packages: list[PublishedPackage] = []
    for root, artifact in sorted(modules.items()):
        prefix = f"{root}/" if root else ""
        project = projects.get(root)
        if artifact is None or project is None or project.has_unresolved_coordinate:
            counts["code_unpublished_manifest"] = counts.get("code_unpublished_manifest", 0) + 1
        elif any(d.startswith(f"{prefix}src/main/") for d in module_infos):
            counts["code_unsupported_ecosystem"] = counts.get("code_unsupported_ecosystem", 0) + 1
        else:
            packages.append(
                PublishedPackage(
                    name=project.coordinate,
                    ecosystem="maven",
                    repo=alias,
                    manifest=project.manifest,
                    root=f"{prefix}{_JAVA_ROOT}",
                )
            )
    return packages


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def find_published_packages(
    alias: str, repo_path: Path
) -> tuple[list[PublishedPackage], dict[str, int]]:
    """Every package *repo_path* declares it publishes, plus skip counters."""
    from repowise.core.fs_walk import PRUNED_DIRS, walk_repo
    from repowise.core.ingestion.resolvers.dotnet.msbuild import find_csproj_files, parse_csproj

    packages: list[PublishedPackage] = []
    counts: dict[str, int] = {}
    prune = PRUNED_DIRS | {"target", "dist", "build"}

    for dirpath, dirnames, filenames in walk_repo(repo_path, prune_dirs=prune):
        if len(dirpath.relative_to(repo_path).parts) >= _MANIFEST_DEPTH:
            dirnames[:] = []
        rel_dir = repo_relative(dirpath, repo_path)
        if rel_dir is None:
            continue
        root = "" if rel_dir == "." else rel_dir
        for fname in filenames:
            if fname in _UNSUPPORTED_MANIFESTS:
                counts["code_unsupported_ecosystem"] = (
                    counts.get("code_unsupported_ecosystem", 0) + 1
                )
                continue
            ecosystem = _MANIFESTS.get(fname)
            if ecosystem is None:
                continue
            manifest = dirpath / fname
            rel_manifest = repo_relative(manifest, repo_path)
            if rel_manifest is None:
                continue
            try:
                text = manifest.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            parsed = _read_manifest(ecosystem, text, root, dirpath)
            if parsed is None:
                counts["code_unpublished_manifest"] = (
                    counts.get("code_unpublished_manifest", 0) + 1
                )
                continue
            name, entries, reexported = parsed
            if ecosystem == "pypi":
                reexported = _dunder_all(repo_path, entries)
            packages.append(
                PublishedPackage(
                    name=name,
                    ecosystem=ecosystem,
                    repo=alias,
                    manifest=rel_manifest,
                    root=root,
                    entry_files=entries,
                    reexported=reexported,
                    import_names=_import_names(ecosystem, name, entries),
                )
            )

    for csproj in find_csproj_files(repo_path):
        project = parse_csproj(csproj)
        rel_manifest = repo_relative(csproj, repo_path) if project is not None else None
        if project is None or rel_manifest is None:
            continue
        root = rel_manifest.rsplit("/", 1)[0] if "/" in rel_manifest else ""
        package_id = project.published_id
        if package_id is None:
            counts["code_unpublished_manifest"] = counts.get("code_unpublished_manifest", 0) + 1
            continue
        packages.append(
            PublishedPackage(
                name=package_id,
                ecosystem="nuget",
                repo=alias,
                manifest=rel_manifest,
                root=root,
                entry_files=None,  # no entry file; the assembly's public types are the surface
                import_names=frozenset({package_id}),
            )
        )
    packages.extend(_maven_packages(alias, repo_path, counts))
    return packages, counts


def _read_manifest(
    ecosystem: str, text: str, root: str, manifest_dir: Path
) -> tuple[str, frozenset[str], frozenset[str]] | None:
    if ecosystem == "npm":
        try:
            data = json.loads(text)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        npm = _npm(data, root)
        return (npm[0], npm[1], frozenset()) if npm else None
    if ecosystem == "pypi":
        return _pypi(text, root)
    cargo = _cargo(text, root, manifest_dir)
    return (cargo[0], cargo[1], frozenset()) if cargo else None


# ---------------------------------------------------------------------------
# Surface resolution
# ---------------------------------------------------------------------------


def _exported_name(symbol: IndexedSymbol) -> str:
    """The path an importer names this symbol by — ``Owner.member`` for a member.

    A bare ``name`` collides across classes, and a member is reachable through
    the type that owns it, which is what lets a consumer importing ``OrderService``
    be linked to a change in ``OrderService.PlaceOrder``.
    """
    qualified = symbol.qualified_name or symbol.name
    # qualified_name is module-scoped ("pkg.mod.Owner.member"); the exported
    # path is the tail, since a package importer never writes the file's path.
    tail = qualified.rsplit(".", 2)[-2:] if symbol.kind == "method" else [symbol.name]
    return ".".join(part for part in tail if part) or symbol.name


def _exports(
    package: PublishedPackage, index: RepoIndex, exclude: Callable[[str], bool]
) -> list[tuple[IndexedSymbol, str]]:
    if package.ecosystem == "maven":
        return _java_exports(package, index, exclude)
    return [(s, _exported_name(s)) for s in _surface_symbols(package, index, exclude)]


def _java_exports(
    package: PublishedPackage, index: RepoIndex, exclude: Callable[[str], bool]
) -> list[tuple[IndexedSymbol, str]]:
    prefix = f"{package.root}/"
    exports: dict[str, IndexedSymbol] = {}
    for path in index.files():
        if not path.startswith(prefix) or not path.endswith(".java") or exclude(path):
            continue
        java_package = path[len(prefix) :].rpartition("/")[0].replace("/", ".")
        symbols = index.symbols_for_file(path)
        types = _types_by_name(symbols)
        for symbol in symbols:
            if symbol.visibility != "public" or symbol.kind not in _EXPORTABLE_KINDS:
                continue
            name = _java_name(symbol, types)
            if java_package and name is not None:  # nothing imports from the default package
                # Overloads share one contract.
                exports.setdefault(f"{java_package}.{name}", symbol)
    return [(symbol, name) for name, symbol in exports.items()]


def _types_by_name(symbols: list[IndexedSymbol]) -> dict[str, IndexedSymbol | None]:
    # None for a name that another package cannot use, or that two types share.
    types: dict[str, IndexedSymbol | None] = {}
    for s in symbols:
        if s.kind in _JAVA_TYPE_KINDS:
            types[s.name] = s if s.visibility == "public" and s.name not in types else None
    return types


def _java_name(symbol: IndexedSymbol, types: dict[str, IndexedSymbol | None]) -> str | None:
    outer = outer_scope(local_symbol_id(symbol.symbol_id))
    if not outer:
        return symbol.name
    # An id names the nearest type alone (``A.java::Builder::build``), so the
    # rest comes from the id of that type (``A.java::Order::Builder``).
    owner = types.get(outer.rpartition(SYMBOL_SEP)[2])
    if owner is None:
        return None
    # More than one is the place of an anonymous class, whose members have no
    # name, except for the builder Lombok makes in a nested type.
    if SYMBOL_SEP in outer and symbol.name != f"{owner.name}Builder":
        return None
    owner_name = _java_name(owner, types)
    return None if owner_name is None else f"{owner_name}.{symbol.name}"


def _below_java_root(path: str) -> str:
    return path.partition(f"{_JAVA_ROOT}/")[2]


def _java_import_names(
    surface: CodeSurface, packages: dict[str, PublishedPackage], workspace_index: WorkspaceIndex
) -> dict[str, tuple[PublishedPackage, set[str]]]:
    # Each Java name an import can reach, with its package and every name of its file.
    classes: dict[str, list[Any]] = {}  # path below the source root -> list[Contract]
    copies: dict[str, Counter[str]] = {}
    for alias, rows in surface.by_repo.items():
        index = workspace_index.get(alias)
        java = [c for c in rows if c.meta["ecosystem"] == "maven"]
        if java and index is not None:
            copies[alias] = Counter(_below_java_root(path) for path in index.files())
        for c in java:
            classes.setdefault(_below_java_root(c.file_path), []).append(c)

    names: dict[str, tuple[PublishedPackage, set[str]]] = {}
    for path, contracts in classes.items():
        if len({c.repo for c in contracts}) == 1 and copies[contracts[0].repo][path] == 1:
            exports = {c.symbol_name for c in contracts}
            names.update(dict.fromkeys(exports, (packages[contracts[0].meta["package"]], exports)))
            continue
        # An import states no module, so a class that two hold settles none,
        # also where only one of them publishes.
        for c in contracts:
            stats = surface.stats.setdefault(c.repo, {})
            stats["code_ambiguous_export"] = stats.get("code_ambiguous_export", 0) + 1
    return names


def _surface_symbols(
    package: PublishedPackage, index: RepoIndex, exclude: Callable[[str], bool]
) -> list[IndexedSymbol]:
    """The public symbols *package* publishes, per its entry-file rule."""
    prefix = f"{package.root}/" if package.root else ""
    candidates = [
        s
        for s in index.public_symbols()
        if s.kind in _EXPORTABLE_KINDS
        and not exclude(s.file_path)
        and s.file_path.startswith(prefix)
    ]
    if package.entry_files is None:
        # A .csproj at the repo root gives prefix "", so without this every
        # file in the repo — every language — would be an assembly symbol.
        return [s for s in candidates if s.language == _ECOSYSTEM_LANGUAGE[package.ecosystem]]

    # An `__all__` entry names a symbol its entry file does not declare, so it
    # resolves by name across the package — and only when that name is unique.
    # Two `Widget`s would otherwise bind the contract to whichever the index
    # happened to return first.
    by_name: dict[str, list[IndexedSymbol]] = {}
    for symbol in candidates:
        by_name.setdefault(symbol.name, []).append(symbol)
    return [
        s
        for s in candidates
        if s.file_path in package.entry_files
        or (s.name in package.reexported and len(by_name[s.name]) == 1)
    ]


# ---------------------------------------------------------------------------
# Contract emission
# ---------------------------------------------------------------------------


def contract_id_for(package_name: str, exported: str) -> str:
    return f"{CODE_CONTRACT_TYPE}::{package_name}::{exported}"


@dataclass
class CodeSurface:
    """Every workspace repo's published packages and the contracts they imply."""

    by_repo: dict[str, list[Any]] = field(default_factory=dict)  # alias -> list[Contract]
    stats: dict[str, dict[str, int]] = field(default_factory=dict)  # alias -> counters
    #: package name -> the exported paths its provider contracts cover. What lets
    #: an import of a type expand to the members that type owns.
    members: dict[str, set[str]] = field(default_factory=dict)

    def for_repo(self, alias: str) -> list[Any]:
        return self.by_repo.get(alias, [])


def find_workspace_packages(
    repo_paths: dict[str, Path],
) -> tuple[list[PublishedPackage], dict[str, dict[str, int]]]:
    """Every package the workspace repos publish, plus per-repo skip counters.

    Read from manifests alone, so it needs no repo's index open.
    """
    published: list[PublishedPackage] = []
    stats: dict[str, dict[str, int]] = {}
    for alias, repo_path in repo_paths.items():
        packages, counts = find_published_packages(alias, repo_path)
        published.extend(packages)
        if counts:
            stats.setdefault(alias, {}).update(counts)
    return published, stats


def build_code_surface(
    repo_paths: dict[str, Path],
    workspace_index: WorkspaceIndex | None,
    exclude: Callable[[str], bool],
    *,
    packages: tuple[list[PublishedPackage], dict[str, dict[str, int]]] | None = None,
    consumers: Collection[str] | None = None,
) -> CodeSurface:
    """Build every ``code`` contract in the workspace, providers before consumers.

    Workspace-wide by necessity, not by preference: a consumer contract only
    exists when the package it imports is published by *some* repo, so neither
    half can be decided inside a single repo's extraction.

    *packages* is :func:`find_workspace_packages` already run. *consumers*
    limits the consumer rows to those repos (every repo by default): a caller
    reusing a repo's stored rows needs none built for it.
    """
    from repowise.core.workspace.contracts import Contract

    surface = CodeSurface()
    if workspace_index is None:
        return surface

    published, manifest_stats = packages or find_workspace_packages(repo_paths)
    for alias, counts in manifest_stats.items():
        surface.stats.setdefault(alias, {}).update(counts)

    # -- providers ---------------------------------------------------------
    by_name: dict[str, PublishedPackage] = {}
    by_import: dict[str, PublishedPackage] = {}
    java_types: dict[str, IndexedSymbol] = {}  # the Java name of a type -> the type
    for package in published:
        index = workspace_index.get(package.repo)
        if index is None:
            continue
        # Two repos publishing one name is a workspace misconfiguration, not a
        # contract; keeping the first makes the artifact deterministic.
        if package.name in by_name:
            surface.stats.setdefault(package.repo, {})["code_duplicate_package"] = (
                surface.stats.setdefault(package.repo, {}).get("code_duplicate_package", 0) + 1
            )
            continue
        by_name[package.name] = package
        for import_name in package.import_names:
            by_import.setdefault(import_name, package)
        rows = surface.by_repo.setdefault(package.repo, [])
        exported_here = surface.members.setdefault(package.name, set())
        seen: set[str] = set()
        for symbol, exported in _exports(package, index, exclude):
            if exported in seen:
                # Two entry files exporting one name: which row survives
                # would otherwise be decided by index row order.
                stats = surface.stats.setdefault(package.repo, {})
                stats["code_ambiguous_export"] = stats.get("code_ambiguous_export", 0) + 1
                continue
            seen.add(exported)
            exported_here.add(exported)
            if package.ecosystem == "maven" and symbol.kind in _JAVA_TYPE_KINDS:
                java_types[exported] = symbol
            rows.append(
                Contract(
                    repo=package.repo,
                    contract_id=contract_id_for(package.name, exported),
                    contract_type=CODE_CONTRACT_TYPE,
                    role="provider",
                    file_path=symbol.file_path,
                    symbol_name=exported,
                    confidence=origin_confidence(_ORIGIN),
                    origin=_ORIGIN,
                    line=symbol.start_line,
                    # Known at emission, so bind_symbol_ids is a no-op here and
                    # attach_signature_schemas reaches the parameter list.
                    symbol_id=symbol.symbol_id,
                    meta={
                        "package": package.name,
                        "ecosystem": package.ecosystem,
                        EXTRACTION_LAYER_KEY: LAYER_INDEX,
                    },
                )
            )
        stats = surface.stats.setdefault(package.repo, {})
        stats["code_published_packages"] = stats.get("code_published_packages", 0) + 1
        stats["code_provider_symbols"] = stats.get("code_provider_symbols", 0) + len(seen)

    java_names = _java_import_names(surface, by_name, workspace_index)

    # -- consumers ---------------------------------------------------------
    for alias in repo_paths if consumers is None else [a for a in repo_paths if a in consumers]:
        index = workspace_index.get(alias)
        if index is None:
            continue
        rows = surface.by_repo.setdefault(alias, [])
        stats = surface.stats.setdefault(alias, {})
        seen_pairs: set[tuple[str, str, str]] = set()
        calls = index.java_calls()
        unknown: set[str] = set()  # files whose calls into a Java package are not stored
        for edge in index.external_import_edges():
            package, names, exports = _reached(edge, by_import, surface.members, java_names)
            if package is None:
                continue
            if package.repo == alias or exclude(edge.source_file):
                continue
            if package.ecosystem == "maven" and (
                calls is None or not edge.source_file.endswith(".java")
            ):
                unknown.add(edge.source_file)
            for name in names:
                for exported in _consumed_exports(name, exports):
                    key = (package.name, exported, edge.source_file)
                    if key in seen_pairs:
                        continue
                    seen_pairs.add(key)
                    rows.append(
                        Contract(
                            repo=alias,
                            contract_id=contract_id_for(package.name, exported),
                            contract_type=CODE_CONTRACT_TYPE,
                            role="consumer",
                            file_path=edge.source_file,
                            symbol_name=f"{package.name}:{exported}",
                            confidence=origin_confidence(_ORIGIN),
                            origin=_ORIGIN,
                            meta={
                        "package": package.name,
                        "ecosystem": package.ecosystem,
                        EXTRACTION_LAYER_KEY: LAYER_INDEX,
                    },
                        )
                    )
        stats["code_consumer_imports"] = len(seen_pairs)
        if unknown:
            stats["code_calls_unknown"] = len(unknown)
        called: set[tuple[str, str, int]] = set()
        for call in calls or ():
            found = _called(call, java_names, java_types, workspace_index)
            if found is None or exclude(call.file_path):
                continue
            package, exported = found
            if not exported:
                stats["code_unresolved_calls"] = stats.get("code_unresolved_calls", 0) + 1
                continue
            if (exported, call.caller_symbol_id, call.line) in called:
                continue
            called.add((exported, call.caller_symbol_id, call.line))
            rows.append(
                Contract(
                    repo=alias,
                    contract_id=contract_id_for(package.name, exported),
                    contract_type=CODE_CONTRACT_TYPE,
                    role="consumer",
                    file_path=call.file_path,
                    symbol_name=f"{package.name}:{exported}",
                    confidence=origin_confidence(_ORIGIN),
                    origin=_ORIGIN,
                    line=call.line,
                    # The method or class that holds the call, so a link names it.
                    symbol_id=call.caller_symbol_id,
                    meta={
                        "package": package.name,
                        "ecosystem": package.ecosystem,
                        EXTRACTION_LAYER_KEY: LAYER_INDEX,
                    },
                )
            )
        if called:
            stats["code_consumer_calls"] = len(called)

    _log.debug(
        "Code-API surface: %d package(s), %d contract(s)",
        len(by_name),
        sum(len(rows) for rows in surface.by_repo.values()),
    )
    return surface


def _called(
    call: ExternalCallSite,
    java_names: dict[str, tuple[PublishedPackage, set[str]]],
    java_types: dict[str, IndexedSymbol],
    workspace_index: WorkspaceIndex,
) -> tuple[PublishedPackage, str] | None:
    found = java_names.get(call.module)
    if found is None:
        return None
    package, exports = found
    if call.kind == "new":
        # A class with no constructor has the default one, which no index holds.
        constructor = f"{call.module}.{call.module.rpartition('.')[2]}"
        return package, constructor if constructor in exports else call.module
    exported = f"{call.module}.{call.symbol_path}"
    owner = java_types.get(call.module)
    index = workspace_index.get(package.repo)
    if exported not in exports or owner is None or index is None or index.java_calls() is None:
        return package, ""
    # A supertype may declare an overload of the name that the call selects.
    inherited = _ENUM_METHODS if owner.kind == "enum" else _OBJECT_METHODS
    if call.symbol_path in inherited or _supertype_may_declare(index, owner, call.symbol_path):
        return package, ""
    return package, exported


def _supertype_may_declare(index: RepoIndex, owner: IndexedSymbol, method: str) -> bool:
    ancestors = index.ancestors(owner.symbol_id)
    return any(index.has_outside_supertype(a) for a in ancestors) or any(
        _declares(index, a, method) for a in ancestors - {owner.symbol_id}
    )


def _declares(index: RepoIndex, type_id: str, method: str) -> bool:
    # A method's id names the nearest type alone (``A.java::Builder::build``),
    # so two nested types of one name in a file both count as declaring it.
    name = type_id.rpartition(SYMBOL_SEP)[2]
    return any(
        s.kind == "method"
        and s.name == method
        and outer_scope(local_symbol_id(s.symbol_id)).rpartition(SYMBOL_SEP)[2] == name
        for s in index.symbols_for_file(file_of_symbol(type_id))
    )


def _import_names(ecosystem: str, name: str, entry_files: frozenset[str] | None) -> frozenset[str]:
    """What an importing source writes for this package.

    Only npm's publish id and import specifier are the same string. A PyPI
    distribution ships a module named by its build backend (``repowise-core``
    ships ``repowise``), and Cargo rewrites ``-`` to ``_``.
    """
    names = {name}
    if ecosystem == "cargo":
        names.add(name.replace("-", "_"))
    elif ecosystem == "pypi" and entry_files:
        names.update(f.rsplit("/", 2)[-2] for f in entry_files if "/" in f)
    return frozenset(n for n in names if n)


def _import_name_in(external_name: str, import_names: Collection[str]) -> str | None:
    """The longest import name that an ``external:`` target starts with.

    The target carries whatever the importing source reached: a subpath
    (``@scope/ui/lib/format``), a child namespace (``nuget:Contoso.Orders.Models``)
    or a submodule (``mylib.sub``). It is cut at a separator only — a bare prefix
    would match ``@scope/ui`` for an unrelated ``@scope/ui-icons``.
    """
    for prefix in _EXTERNAL_PREFIXES:
        if external_name.startswith(prefix):
            external_name = external_name[len(prefix) :]
            break
    end = len(external_name)
    while end > 0:
        if external_name[:end] in import_names:
            return external_name[:end]
        end = max(external_name.rfind("/", 0, end), external_name.rfind(".", 0, end))
    return None


def _package_for(
    external_name: str, by_import: dict[str, PublishedPackage]
) -> PublishedPackage | None:
    name = _import_name_in(external_name, by_import)
    return by_import[name] if name is not None else None


def _reached(
    edge: ExternalImport,
    by_import: dict[str, PublishedPackage],
    members: dict[str, set[str]],
    java_names: dict[str, tuple[PublishedPackage, set[str]]],
) -> tuple[PublishedPackage | None, tuple[str, ...], set[str]]:
    # The package, the names the import states in it, and the exports to look them up in.
    found = _package_for(edge.external_name, by_import)
    if found is not None:
        return found, edge.imported_names, members[found.name]
    name = _import_name_in(edge.external_name, java_names)
    if name is None:
        return None, (), set()
    package, exports = java_names[name]
    # A longer target names no export: a constant, which consumes its type alone.
    whole = name == edge.external_name.removesuffix(".*")
    return package, (name,), exports if whole else {name}


def _consumed_exports(imported: str, exported: set[str]) -> list[str]:
    """The provider exports an import of *imported* consumes.

    The name itself, plus every member it owns. Importing a type consumes its
    methods: a required parameter added to one breaks the importer whether or
    not this call site passes it, which is the same directness the module-level
    non-goal on call-site argument matching states.
    """
    out = [imported] if imported in exported else []
    out.extend(sorted(name for name in exported if name.startswith(f"{imported}.")))
    return out
