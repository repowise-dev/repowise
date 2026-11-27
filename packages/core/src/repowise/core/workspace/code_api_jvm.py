"""The JVM part of :mod:`.code_api`: the code-API contracts of Maven and Gradle modules.

A module that deploys provides its public Java and Kotlin types, named by their Java names."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from repowise.core.analysis.published_packages import BuildFacts, jvm_published, project_of
from repowise.core.build_units.collect import collect_build_units
from repowise.core.ingestion.heritage_resolver import (
    heritage_ancestors,
    inherited_declaration,
    superclass_chain,
)
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.resolvers import ResolverContext
from repowise.core.ingestion.resolvers.jvm_gradle import get_or_build_jvm_gradle_index
from repowise.core.ingestion.resolvers.jvm_workspace import (
    get_or_build_jvm_index,
    kotlin_file_class,
)
from repowise.core.ingestion.symbol_identity import (
    CALLABLE_KINDS,
    base_symbol_id,
    file_of_symbol,
    outer_scope,
    scope_names,
)
from repowise.core.symbol_spans import enclosing_chains
from repowise.core.test_paths import is_test_path
from repowise.core.workspace.code_surface import CodeSurface, PublishedPackage, count
from repowise.core.workspace.manifests import find_poms
from repowise.core.workspace.maven_dependencies import module_dependencies

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

    from repowise.core.build_units.model import BuildUnit, BuildUnitIndex
    from repowise.core.ingestion.resolvers.jvm_workspace import JvmWorkspaceIndex
    from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex, WorkspaceIndex

    #: A module, the exports an import consumes there, its target path, and whether it is an export.
    _Reached = tuple[PublishedPackage, list[str], str, bool]
    _Joined = TypeVar("_Joined", _Reached, tuple[PublishedPackage, str])

_TYPE_KINDS = frozenset({"class", "interface", "struct", "enum"})

_COMPANION = "Companion"


def build_file_names() -> tuple[str, ...]:
    spec = REGISTRY.get("java")
    return tuple(spec.manifest_files) if spec is not None else ()


def _unit_names(ctx: ResolverContext, units: BuildUnitIndex) -> dict[str, str]:
    """``{unit id: published name}``. A Gradle build that declares no root name gives none."""
    names: dict[str, str] = {}
    gradle = [unit for unit in units.units.values() if unit.ecosystem == "gradle"]
    root_name = get_or_build_jvm_gradle_index(ctx).root_project_name if gradle else None
    for unit in units.units.values():
        if unit.ecosystem == "maven":
            names[unit.id] = unit.id.removeprefix("maven:")
        elif unit.ecosystem == "gradle" and root_name:
            path = unit.id.removeprefix("gradle:")
            names[unit.id] = root_name if path == ":" else f"{root_name}{path}"
    return names


def _declared_units(
    ctx: ResolverContext, units: BuildUnitIndex
) -> dict[str, tuple[str, BuildUnit]]:
    """``{module root: (the name its build declares, its build unit)}``."""
    names = _unit_names(ctx, units)
    named: dict[str, tuple[str, BuildUnit]] = {}
    for unit in units.units.values():
        if unit.id in names and unit.root not in named:
            named[unit.root] = (names[unit.id], unit)
    return named


def _owned_files(
    units: BuildUnitIndex, jvm: JvmWorkspaceIndex, modules: Mapping[str, str | None]
) -> dict[str, set[str]]:
    """``{module root: the files it publishes}``: no test file, and where its ``module-info.java``
    exports packages, only theirs."""
    owned: dict[str, set[str]] = {}
    for path, package in jvm.file_to_package.items():
        if is_test_path(path):
            continue
        for unit in units.units_owning(path):
            exported = jvm.jpms_exports.get(unit.root)
            if exported is not None and package not in exported:
                continue
            if project_of(path, modules) == unit.root:
                owned.setdefault(unit.root, set()).add(path)
    return owned


def find_packages(alias: str, repo_path: Path, counts: dict[str, int]) -> list[PublishedPackage]:
    """The Maven and Gradle modules that deploy, owned and named by the readers the index uses.

    ``jvm_published`` (the dead-code reader) says which module dirs deploy.
    The build units say which files each module owns, its build file and its
    name, and the JVM workspace index gives the Java package of each of those
    files, which is what an import names. Test files are no part of the
    surface, nor is a file under a directory with a build file of its own that
    the build of the module does not list, nor, where a ``module-info.java``
    exports packages, a file of a package it does not export. A Gradle name
    (``shop:client``) is not a Maven coordinate, but both tools publish to a
    Maven repository and an importer names a Java package either way, so both
    are ecosystem ``maven``.

    Counted: ``code_unpublished_manifest``, a module that does not deploy;
    ``code_unnamed_module``, one that deploys but whose build declares no
    name, or that no build lists; ``code_module_without_sources``, one that
    deploys but owns no Java or Kotlin file that is none of the above.
    """
    facts = BuildFacts(repo_path)
    modules = jvm_published(facts)
    publishing = sorted(root for root, name in modules.items() if name is not None)
    for _ in range(len(modules) - len(publishing)):
        count(counts, "code_unpublished_manifest")
    if not publishing:
        return []
    ctx = ResolverContext(path_set=set(facts.paths), stem_map={}, graph=None, repo_path=repo_path)
    units = collect_build_units(ctx)
    jvm = get_or_build_jvm_index(ctx)
    named = _declared_units(ctx, units)
    owned = _owned_files(units, jvm, modules)
    out: list[PublishedPackage] = []
    for root in publishing:
        if root not in named:
            count(counts, "code_unnamed_module")
            continue
        files = owned.get(root)
        if not files:
            count(counts, "code_module_without_sources")
            continue
        name, unit = named[root]
        file_packages = {f: jvm.file_to_package[f] for f in sorted(files)}
        out.append(
            PublishedPackage(
                name=name,
                ecosystem="maven",
                repo=alias,
                manifest=unit.manifest,
                root=root,
                entry_files=frozenset(files),
                import_names=frozenset(file_packages.values()),
                file_packages=file_packages,
            )
        )
    return out


def _nests(outer: IndexedSymbol, inner: IndexedSymbol) -> bool:
    """Whether *inner* is declared inside *outer*, which must be a type."""
    return outer.kind in _TYPE_KINDS and outer.name in scope_names(inner.symbol_id)


def exports(
    package: PublishedPackage, index: RepoIndex, symbols: list[IndexedSymbol]
) -> list[tuple[IndexedSymbol, str]]:
    """Each of *symbols* that *package* publishes, with its Java name.

    A name is as ``com.acme.lib.Order.Builder.build``. A symbol is published only where every
    type around it is public. A member of an anonymous or a local class is not.
    """
    by_file: dict[str, list[IndexedSymbol]] = {}
    for symbol in symbols:
        by_file.setdefault(symbol.file_path, []).append(symbol)
    out: list[tuple[IndexedSymbol, str]] = []
    for path, published in by_file.items():
        held = [s for s in index.symbols_for_file(path) if s.kind != "module"]
        chains = dict(zip((s.symbol_id for s in held), enclosing_chains(held, _nests), strict=True))
        for symbol in published:
            outer = chains.get(symbol.symbol_id, [])
            if scope_names(symbol.symbol_id) == [t.name for t in outer[-1:]] and all(
                t.kind in _TYPE_KINDS and t.visibility == "public" for t in outer
            ):
                names = [package.file_packages[path], *(t.name for t in outer), symbol.name]
                out.append((symbol, ".".join(names)))
    return out


def inherited(
    index: RepoIndex, exported: Mapping[str, tuple[PublishedPackage, str]]
) -> dict[str, dict[str, tuple[PublishedPackage, str]]]:
    """By module, each inherited member's path to the module and path of its declaring export.

    Known limits: only supertypes the repo declares are walked, and a declaring type that is not
    exported gives none: a missed consumer, never a wrong one.
    """
    walk = _Heritage(index)
    out: dict[str, dict[str, tuple[PublishedPackage, str]]] = {}
    for type_id, (package, path) in exported.items():
        for name, declaring in walk.inherited(type_id).items():
            owner = exported.get(declaring)
            if owner is not None:
                joined = (owner[0], f"{owner[1]}.{name}")
                out.setdefault(package.name, {})[f"{path}.{name}"] = joined
    return out


class _Heritage:
    """The supertypes and the declared methods of the types of one repo."""

    def __init__(self, index: RepoIndex) -> None:
        self._index = index
        self._kinds: dict[str, str] = {}
        self._methods: dict[str, set[str]] = {}
        self._read: set[str] = set()
        self._ancestors: dict[str, frozenset[str]] = {}

    def _file(self, symbol_id: str) -> None:
        path = file_of_symbol(symbol_id)
        if path in self._read:
            return
        self._read.add(path)
        for symbol in self._index.symbols_for_file(path):
            self._kinds[symbol.symbol_id] = symbol.kind
            if symbol.kind in CALLABLE_KINDS:
                owner = outer_scope(base_symbol_id(symbol.symbol_id))
                self._methods.setdefault(owner, set()).add(symbol.name)

    def kind(self, type_id: str) -> str | None:
        self._file(type_id)
        return self._kinds.get(type_id)

    def methods(self, type_id: str) -> set[str]:
        """The names of the methods *type_id* declares itself."""
        self._file(type_id)
        return self._methods.get(type_id, set())

    def ancestors(self, type_id: str) -> frozenset[str]:
        """Every supertype of *type_id*, at any distance."""
        found = self._ancestors.get(type_id)
        if found is None:
            reached = heritage_ancestors(type_id, self._index.supertypes, max_expand_depth=None)
            reached.discard(type_id)
            found = self._ancestors[type_id] = frozenset(reached)
        return found

    def _declaring(self, name: str, type_id: str) -> str | None:
        """*type_id* where it declares a method *name* itself, else None."""
        return type_id if name in self.methods(type_id) else None

    def inherited(self, type_id: str) -> dict[str, str]:
        """``{method name: declaring supertype}`` of each inherited method
        (:func:`.inherited_declaration`)."""
        if not self._index.supertypes(type_id):
            return {}
        chain = list(
            superclass_chain(type_id, self._index.supertypes, lambda p: self.kind(p) == "class")
        )
        ancestors = self.ancestors(type_id)
        names = set().union(*map(self.methods, ancestors)) - self.methods(type_id)
        out: dict[str, str] = {}
        for name in sorted(names):
            declaring = partial(self._declaring, name)
            found = inherited_declaration(chain, ancestors, declaring)
            if found is not None:
                out[name] = found
        return out


def file_class(package: PublishedPackage, symbol: IndexedSymbol) -> str | None:
    """The Java class of a Kotlin file's top-level functions, or None.

    ``Utils.kt`` gives ``com.acme.lib.UtilsKt``. A ``@file:JvmName`` is not read.
    """
    path = symbol.file_path
    if symbol.kind != "function" or not path.endswith(".kt") or scope_names(symbol.symbol_id):
        return None
    return f"{package.file_packages[path]}.{kotlin_file_class(path)}"


def _reached(
    parts: list[str], first: int, exported: set[str], file_classes: Mapping[str, set[str]]
) -> tuple[list[str], str, bool] | None:
    """The exports import *parts* consume in a module, its target path, and whether that is an
    export. None where the module declares nothing of the first name."""
    head = ".".join(parts[:first])
    if head in exported:
        target = ".".join(parts)
        passed = [p for i in range(first, len(parts) + 1) if (p := ".".join(parts[:i])) in exported]
        below = sorted(e for e in exported if e.startswith(f"{target}."))
        return passed + below, target, target in exported
    if head in file_classes:
        if len(parts) == first:
            return sorted(file_classes[head]), head, True
        function = ".".join([*parts[: first - 1], *parts[first:]])
        named = len(parts) == first + 1 and function in file_classes[head]
        return ([function] if named else []), function, named
    return None


class ModuleNeeds:
    """The workspace modules that the Maven module of a file depends on."""

    def __init__(
        self, repo_paths: Mapping[str, Path], repos: Collection[str], indexes: WorkspaceIndex
    ) -> None:
        self._repo_paths = dict(repo_paths)
        self._repos = repos
        self._indexes = indexes
        self._needs: dict[str, dict[str, frozenset[str]]] | None = None

    def of(self, repo: str, path: str) -> frozenset[str]:
        """The names of the workspace modules that the module of *path* in *repo* depends on
        (:func:`.maven_dependencies.module_dependencies`).

        Every Maven module of *repo* where no module owns *path*.
        """
        if self._needs is None:
            poms = {alias: find_poms(root) for alias, root in self._repo_paths.items()}
            self._needs = module_dependencies(self._repo_paths, poms, self._repos)
        by_manifest = self._needs.get(repo, {})
        if not by_manifest:
            return frozenset()
        index = self._indexes.get(repo)
        units = index.build_units().units_owning(path) if index is not None else ()
        owners = [unit.manifest for unit in units if unit.manifest in by_manifest]
        return frozenset().union(*(by_manifest[m] for m in owners or by_manifest))


def consumed(
    java_package: str,
    rest: str,
    packages: list[PublishedPackage],
    surface: CodeSurface,
    repo: str,
    stats: dict[str, int],
    depended: Callable[[], Collection[str]],
) -> list[tuple[PublishedPackage, list[str]]]:
    """The exports a Java or Kotlin import in *repo* consumes, in each module that declares them.

    Where several modules declare them, only those in *depended*, or all where it names none.

    Known limits, a missed consumer, never a wrong one: a package wildcard consumes nothing and
    is counted in ``code_wildcard_imports``. An import whose target is no export (a field, a
    constant, an enum constant, a Kotlin property) is counted in ``code_unresolved_imports``.
    An import of a module of *repo* itself is counted in neither.
    """
    packages = [package for package in packages if package.repo != repo]
    if packages and rest == "*":
        count(stats, "code_wildcard_imports")
    if not packages or rest in ("", "*"):
        return []
    reached = _depended_only(_reached_in(java_package, rest, packages, surface), depended)
    if not any(named for *_, named in reached):
        count(stats, "code_unresolved_imports")
    return [(package, names) for package, names, *_ in reached]


def call_target(module: str, symbol_path: str) -> str:
    """The full Java name a call reaches, from the import *module* and the *symbol_path*."""
    names = module.removesuffix(".*").split(".")
    path = symbol_path.split(".") if symbol_path else []
    width = next((w for w in range(min(len(names), len(path)), 0, -1) if names[-w:] == path[:w]), 0)
    return ".".join([*names, *path[width:]])


def called(
    java_package: str,
    rest: str,
    packages: list[PublishedPackage],
    surface: CodeSurface,
    repo: str,
    depended: Callable[[], Collection[str]],
) -> list[tuple[PublishedPackage, str]]:
    """The export a Java or Kotlin call in *repo* reaches, in each module that declares it.

    An inherited method is the export of the supertype that declares it (:func:`inherited`).
    A member no module exports gives none: a missed consumer, never a wrong one.
    """
    others = [package for package in packages if package.repo != repo]
    out: list[tuple[PublishedPackage, str]] = []
    for package, _, target, named in _reached_in(java_package, rest, others, surface):
        if named:
            out.append((package, target))
        elif (declared := surface.inherited.get(package.name, {}).get(target)) is not None:
            out.append(declared)
    return _depended_only(out, depended)


def _reached_in(
    java_package: str, rest: str, packages: list[PublishedPackage], surface: CodeSurface
) -> list[_Reached]:
    """Each of *packages* that declares the first name of the import, with what it consumes."""
    parts = f"{java_package}.{rest}".removesuffix(".*").split(".")
    first = java_package.count(".") + 2
    out: list[_Reached] = []
    for package in packages:
        exported = surface.members[package.name]
        file_classes = surface.file_classes.get(package.name, {})
        found = _reached(_without_companion(parts, first, exported), first, exported, file_classes)
        if found is not None:
            out.append((package, *found))
    return out


def _depended_only(
    reached: list[_Joined], depended: Callable[[], Collection[str]]
) -> list[_Joined]:
    """Of *reached*, the modules in *depended*; all of them where it names none."""
    if len(reached) < 2:
        return reached
    names = depended()
    return [r for r in reached if r[0].name in names] or reached


def _without_companion(parts: list[str], first: int, exported: set[str]) -> list[str]:
    """*parts* without a companion object, as ``A.make`` for ``A.Factory.make``."""
    for i in range(first, len(parts)):
        owner = ".".join(parts[:i])
        if owner not in exported or f"{owner}.{parts[i]}" in exported:
            continue
        member = i + 1 < len(parts) and f"{owner}.{parts[i + 1]}" in exported
        if parts[i] == _COMPANION or member:
            return [*parts[:i], *parts[i + 1 :]]
    return parts
