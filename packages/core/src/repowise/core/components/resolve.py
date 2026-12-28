"""Derived default components, and which component each file belongs to.

With no catalog file, components are derived from what the index already
knows, first source that yields any:

1. build units (``build-unit``): the projects and modules build files declare
   (a ``.csproj``, a Gradle or Maven module, a ``package.json`` workspace
   package, a Go module, a Python package), plus each folder that keeps its
   members in type folders (``app/cbl``, ``app/cpy``, ``app/jcl``: a mainframe
   application, which no build file declares) and each service with a
   Dockerfile and no package (``build_units/services.py``). They are used when the units
   below the repo root hold at least half of the repo's code files (a root
   unit alone, such as a tooling ``package.json``, divides nothing). Files
   outside every unit go to one component, ``outside-build-units``, so they
   are counted rather than dropped,
2. module pages of the structural wiki (``module``),
3. top-level directories, the module-health bucket (``directory``).

A repo those sources cannot divide gets one component named after the repo
(``repo``): no derived component that names a place claims a file (a flat
repo, or only layout and test directories such as ``src`` and ``test``), most
files sit at the repo root, or more code sits at the root than under every
place (a root-level service beside ``docs/`` or ``deploy/``).

Declared components merge over derived ones:

* A declared component claims every file its ``repowise.dev/paths`` globs
  match. Where two declared components match a file, the first declared wins
  (``repowise components check`` reports the overlap as an error).
* A declared component with the same name as a derived one replaces it. With
  no paths of its own it inherits the derived component's directory, so a
  catalog can add an owner or criticality to a derived component without
  restating its paths.
* Every file no declared component claims goes to the deepest derived
  directory containing it. A derived component left with no files is dropped.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import cache
from types import MappingProxyType

import pathspec
from pathspec.patterns.gitwildmatch import GitWildMatchPatternError

from repowise.core.analysis.health.aggregation import module_label
from repowise.core.build_units.names import (
    CODEBASE_SEGMENTS,
    ROUTE_SEGMENT,
    assign_names,
    folder_names,
    folder_slug,
    hashed_name,
    package_slug,
    root_name,
)
from repowise.core.components.catalog import Component
from repowise.core.empty_matchers import Renaming
from repowise.core.ingestion.languages.registry import REGISTRY


@dataclass
class ResolvedComponents:
    #: Declared components first, in catalog order, then derived ones by name.
    components: list[Component] = field(default_factory=list)
    files: dict[str, list[str]] = field(default_factory=dict)
    unassigned: list[str] = field(default_factory=list)

    def get(self, name: str) -> Component | None:
        """The component called *name*, or the one an earlier release called that."""
        wanted = name.lower()
        named = next((c for c in self.components if c.name.lower() == wanted), None)
        return named or formerly(self.components, name)


def formerly(components: Iterable[Component], name: str) -> Component | None:
    """The one component *name* used to stand for. None when several had it."""
    had = [c for c in components if name.lower() in {f.lower() for f in c.former}]
    return had[0] if len(had) == 1 else None


def compile_globs(globs: Iterable[str]) -> tuple[pathspec.PathSpec, list[str]]:
    """One spec for *globs*, and the globs that do not compile (they match nothing)."""
    good: list[str] = []
    bad: list[str] = []
    for glob in globs:
        try:
            pathspec.PathSpec.from_lines("gitwildmatch", [glob])
        except (GitWildMatchPatternError, ValueError):
            bad.append(glob)
        else:
            good.append(glob)
    return pathspec.PathSpec.from_lines("gitwildmatch", good), bad


#: The build-unit component holding every file no build unit holds.
OUTSIDE_UNITS = "outside-build-units"


def derive_from_build_units(
    units: Iterable[tuple[str, str]],
    file_paths: Iterable[str],
    repo_name: str,
    services: Mapping[str, str] = MappingProxyType({}),
    checkout: str = "",
) -> list[Component]:
    """Components for ``(name, root)`` build units, or none when they hold under half the code.

    A unit whose root is in *services* has the name given there, and the others
    are named by the same rule (:mod:`repowise.core.build_units.names`). A service
    no unit declares (a folder with a Dockerfile and code) is a component too, and
    does not count toward the half. *checkout* is the repo's own folder, which named
    the repo up to 0.65.

    A unit at the repo root (``""``) takes every file no deeper unit holds and
    is named after the repo. Folders that keep their
    members in type folders (:func:`type_folder_roots`) and lie outside every
    unit count as units too. With no unit at the root, the files outside every
    unit go to :data:`OUTSIDE_UNITS`.

    Files go to the deepest unit root holding them. A file a build lists from
    outside its unit's root (a linked ``Compile Include``) goes by its folder
    instead: the stored ``file_owners`` would place it exactly, at the cost of
    a second ownership rule here for a rare layout.
    """
    files = [p for p in file_paths if not p.startswith(".")]
    named = _unit_roots(units, files, repo_name)
    if not _holds_most_code(named, files):
        return []
    former = _former_names(named, checkout or repo_name)
    for path in services:
        if not REGISTRY.is_package_manifest(path):
            named.setdefault(path, "")
    comps = [
        Component(
            name=name,
            title=named[root] if package_slug(named[root]) else None,
            paths=(),
            source="build-unit",
            root=root or REPO_ROOT,
            former=former.get(root, ()),
        )
        for root, name in _unit_names(named, repo_name, services).items()
    ]
    if "" not in named:  # dropped by resolve_components when it holds no file
        comps.append(
            Component(
                name=OUTSIDE_UNITS,
                title="Outside any build unit",
                source="build-unit",
                root=REPO_ROOT,
            )
        )
    return comps


def _former_names(named: dict[str, str], checkout: str) -> dict[str, tuple[str, ...]]:
    """What 0.65 called the component at each root of *named*: by its folder in a
    workspace, by its package's whole name in a repo alone."""
    folders = _assign_names([root for root in named if root])
    wholes = {root: package_slug(package) for root, package in named.items()}
    if "" in wholes:
        wholes[""] = wholes[""] or folder_slug(checkout) or "repo"
    first: dict[str, str] = {}
    for root in sorted(named, key=lambda r: (r.count("/") if r else -1, r)):
        first.setdefault(wholes[root].lower(), root)
    return {
        root: tuple(
            name
            for name in dict.fromkeys(
                (folders.get(root, ""), whole if first[whole.lower()] == root else "")
            )
            if name
        )
        for root, whole in wholes.items()
    }


def _unit_roots(
    units: Iterable[tuple[str, str]], files: list[str], repo_name: str
) -> dict[str, str]:
    """Each unit root (``""`` for the repo root) to its unit's name, type-folder units added."""
    named: dict[str, str] = {}
    for name, root in units:
        named.setdefault((root or "").replace("\\", "/").strip("/"), name)
    declared = list(named)
    for root in type_folder_roots(files):
        if not any(_contains(unit_root, root) for unit_root in declared):
            named.setdefault(root, root.rpartition("/")[2] or repo_name)
    return named


def _holds_most_code(named: dict[str, str], files: list[str]) -> bool:
    """Whether the units below the repo root in *named* hold at least half of the
    code files in *files*.

    A unit at the root holds every file by folder, so it proves nothing: a
    root ``package.json`` for tooling beside a Python codebase would otherwise
    make the whole repo one component.
    """
    nested = [r for r in named if r]
    code = _code_suffixes()
    code_files = [p for p in files if p.lower().endswith(code)]
    held = sum(1 for p in code_files if _held(nested, p))
    return bool(nested) and held * 2 >= len(code_files)


def _held(roots: Iterable[str], path: str) -> bool:
    return any(_contains(r, path) for r in roots)


def _contains(root: str, path: str) -> bool:
    """Whether *path* is *root* or lies under it; ``""`` contains every path."""
    return not root or path == root or path.startswith(f"{root}/")


def _unit_names(
    named: dict[str, str], repo_name: str, services: Mapping[str, str]
) -> dict[str, str]:
    """A unique component name per unit root: the name of the service there, when it is one."""
    out = {root: services[root] for root in named if root in services}
    if "" in named:
        whole = package_slug(repo_name) or "repo"
        out[""] = root_name(whole, services.values())
    rest = {root: name for root, name in named.items() if root not in out}
    return out | assign_names(rest, taken=[OUTSIDE_UNITS, *out.values()])


def type_folder_roots(file_paths: Iterable[str]) -> list[str]:
    """Folders below the repo root that keep their members in two or more type
    folders, at least one of code.

    A type folder is named after the extension most of its files carry
    (``cbl`` of ``.cbl`` programs, ``jcl`` of ``.jcl`` jobs). A mainframe
    application is laid out this way (``app/cbl``, ``app/cpy``, ``app/jcl``)
    with no build file to declare it, so its folder is its unit.
    """
    exts: dict[str, dict[str, int]] = {}
    for path in file_paths:
        folder, _, name = path.rpartition("/")
        if folder:
            ext = name.rpartition(".")[2].lower() if "." in name else ""
            counts = exts.setdefault(folder, {})
            counts[ext] = counts.get(ext, 0) + 1
    code = _code_suffixes()
    shelves: dict[str, list[bool]] = {}
    for folder, counts in exts.items():
        parent, _, leaf = folder.rpartition("/")
        leaf = leaf.lower()
        if leaf and counts.get(leaf, 0) * 2 > sum(counts.values()):
            shelves.setdefault(parent, []).append(f".{leaf}" in code)
    # A repo root of type folders is left to the other derivations: it may hold
    # far more than one application.
    return sorted(p for p, kinds in shelves.items() if p and len(kinds) >= 2 and any(kinds))


def derive_from_modules(modules: Iterable[tuple[str, str | None]]) -> list[Component]:
    """Components for ``(target_path, title)`` pairs of module pages."""
    return _derived(modules, "module")


def derive_from_directories(file_paths: Iterable[str]) -> list[Component]:
    """One component per top-level directory; root-level files and dot-directories
    (tool config such as ``.github``) stay unassigned."""
    dirs = {module_label(p) for p in file_paths if "/" in p and not p.startswith(".")}
    return _derived(((d, None) for d in sorted(dirs)), "directory")


def repo_wide_when_flat(
    derived: list[Component], file_paths: Iterable[str], repo_name: str, checkout: str = ""
) -> list[Component]:
    """*derived*, or one component for the whole repo when *derived* does not
    divide it (see the module docstring). Dot-directories and root dot-files
    stay unassigned, as they do under directory derivation. Up to 0.65 that one
    was called after *checkout*, the repo's own folder."""
    files = [p for p in file_paths if not p.startswith(".")]
    if not files:
        return derived
    at_root = sum(1 for p in files if "/" not in p)
    places = [c for c in derived if _names_place(c.root)]
    placed = [p for p in files if any(_under(p, c.root) for c in places)]
    code = _code_suffixes()
    root_code = sum(1 for p in files if "/" not in p and p.lower().endswith(code))
    placed_code = sum(1 for p in placed if p.lower().endswith(code))
    if placed and at_root * 2 <= len(files) and root_code <= placed_code:
        return derived
    name = package_slug(repo_name) or "repo"
    was = folder_slug(checkout or repo_name) or "repo"
    return [
        Component(
            name=name,
            paths=("**", "!/.*"),
            source="repo",
            root=REPO_ROOT,
            former=(was,) if was != name else (),
        )
    ]


@cache
def _code_suffixes() -> tuple[str, ...]:
    return tuple(sorted(s.lower() for s in REGISTRY.all_code_extensions()))


def _names_place(root: str | None) -> bool:
    """Whether *root*'s last place segment says more than layout or tests."""
    parts = [p for p in (root or "").split("/") if p and not ROUTE_SEGMENT.match(p)]
    return bool(parts) and parts[-1].lower() not in CODEBASE_SEGMENTS | _TEST_SEGMENTS


def _derived(roots: Iterable[tuple[str, str | None]], source: str) -> list[Component]:
    cleaned: dict[str, str | None] = {}
    for root, title in roots:
        root = (root or "").replace("\\", "/").strip("/")
        if root and root != ".":
            cleaned.setdefault(root, title)
    names = _assign_names(list(cleaned))
    return [
        Component(
            name=names[root],
            title=cleaned[root],
            paths=(f"{root}/**",),
            source=source,
            root=root,
        )
        for root in sorted(cleaned, key=lambda r: (r.count("/"), r))
    ]


def _assign_names(roots: list[str]) -> dict[str, str]:
    """A unique name per root.

    The bare name goes to the shallowest root that wants it (ties by path), so
    a name a catalog may already use to annotate a derived component stays put.
    The roots that lose it move through their other candidates together: when
    two or more want the same name, all of them take their next one, so the
    qualified names depend only on the set of roots, never on input order. The
    last candidate (a hash of the root) is unique, so no root is dropped.
    """
    cands = {r: [*folder_names(r), hashed_name(r)] for r in roots}
    names: dict[str, str] = {}
    for r in sorted(roots, key=lambda r: (r.count("/"), r)):
        if cands[r][0].lower() not in {n.lower() for n in names.values()}:
            names[r] = cands[r][0]
    taken = {n.lower() for n in names.values()}
    level = {r: min(1, len(cands[r]) - 1) for r in roots if r not in names}
    while level:
        for r in level:
            while level[r] < len(cands[r]) - 1 and cands[r][level[r]].lower() in taken:
                level[r] += 1
        wanting: dict[str, list[str]] = {}
        for r in level:
            wanting.setdefault(cands[r][level[r]].lower(), []).append(r)
        moved = False
        for group in wanting.values():
            if len(group) < 2:
                continue
            for r in group:
                if level[r] < len(cands[r]) - 1:
                    level[r] += 1
                    moved = True
        if not moved:  # no clash left (two equal 6-hex hashes are not worth a loop)
            break
    names.update({r: cands[r][i] for r, i in level.items()})
    return names


#: Directories that hold a repo's tests rather than a part of it.
_TEST_SEGMENTS = frozenset({"test", "tests", "spec", "specs", "__tests__", "e2e"})
#: The ``root`` of a repo-wide component: every path outside a dot-directory.
REPO_ROOT = "."


def resolve_components(
    declared: list[Component],
    derived: list[Component],
    file_paths: Iterable[str],
    meant: Mapping[str, str] = MappingProxyType({}),
) -> ResolvedComponents:
    """Merge *declared* over *derived* and assign every file to at most one component.

    *meant* maps a name that has moved to the derived component it stood for before.
    """
    merged, remaining = _merge(declared, derived, meant)
    # A declared twin of a repo-wide derived component (a root build unit,
    # outside-build-units) annotates it without claiming first: it still takes
    # only what no deeper derived component holds.
    fallback = [c for c in merged if not c.paths and c.root == REPO_ROOT]
    matchers = [
        (c, compile_globs(c.paths)[0] if c.paths else None) for c in merged if c not in fallback
    ]
    files: dict[str, list[str]] = {c.name: [] for c in [*merged, *remaining]}
    unassigned: list[str] = []
    for path in sorted(set(file_paths)):
        owner = next(
            (c for c, spec in matchers if (spec and spec.match_file(path)) or _under(path, c.root)),
            None,
        ) or _deepest(path, [*fallback, *remaining])
        if owner is None:
            unassigned.append(path)
        else:
            files[owner.name].append(path)

    kept = merged + [c for c in remaining if files[c.name]]
    return ResolvedComponents(
        components=kept,
        files={c.name: files[c.name] for c in kept},
        unassigned=unassigned,
    )


def _merge(
    declared: list[Component], derived: list[Component], meant: Mapping[str, str]
) -> tuple[list[Component], list[Component]]:
    """``(declared, derived left)``: a declared component replaces its derived
    twin by name and, with no paths, takes the twin's root. An entry with no paths
    written under a derived component's earlier name still finds it, and the
    component that has that name now goes by its folder."""
    left = {c.name.lower(): c for c in derived}
    names = {c.name.lower() for c in declared}
    moved = {
        c.name.lower(): was
        for c in declared
        if (was := _written_for(c, derived, meant, names))
    }
    # Entries that share a derived component's name and stand for another.
    elsewhere = {n for c in declared if (n := c.name.lower()) in moved and (moved[n][2] or c.paths)}
    merged: list[Component] = []
    for comp in declared:
        twin = left.pop(comp.name.lower(), None)
        if was := moved.get(comp.name.lower()):
            comp, twin = _after_move(comp, twin, *was, left, names)
        merged.append(comp if comp.paths else _rooted(comp, twin, derived, left, names - elsewhere))
    return merged, sorted(left.values(), key=lambda c: c.name.lower())


def _after_move(
    comp: Component,
    twin: Component | None,
    was: Component,
    holder: Component,
    recorded: bool,
    left: dict[str, Component],
    names: Collection[str],
) -> tuple[Component, Component | None]:
    """*comp* and its twin, when *holder* only took the name and *was* had it before.

    *twin* is the holder, None when an entry before this one stands for it."""
    if not comp.paths:
        had, folder = ((was.name, was.root or ""),), folder_names(holder.root or "")[0]
        comp = replace(comp, renaming=Renaming(had, (folder,), "earlier" if recorded or twin is None else "current"))
    if twin is None or not (recorded or comp.paths):
        return comp, twin
    aside = _folder_name(twin, {*left, *names})
    left[aside.lower()] = replace(twin, name=aside)
    return comp, None if comp.paths else left.pop(was.name.lower(), None)


def _rooted(
    comp: Component,
    twin: Component | None,
    derived: list[Component],
    left: dict[str, Component],
    claimed: Collection[str],
) -> Component:
    """*comp* with the root of its *twin*, or of the one in *left* that used to have its name."""
    old = formerly(derived, comp.name) if twin is None else None
    if old and old.name.lower() not in claimed:
        twin = left.pop(next((k for k, c in left.items() if c.root == old.root), ""), None)
    return replace(comp, root=twin.root) if twin else comp


def _written_for(
    comp: Component, derived: list[Component], meant: Mapping[str, str], names: Collection[str]
) -> tuple[Component, Component, bool] | None:
    """The derived component that had the name of *comp*, the one that has it now, and
    whether the entry stands for the first: that is recorded, and no entry of *names* does."""
    name = comp.name.lower()
    others = [c for c in derived if c.name.lower() != name]
    holder = next((c for c in derived if c.name.lower() == name), None)
    if holder is None or holder.root == REPO_ROOT:
        return None  # nobody has it now, or the repo-wide one, which always had
    recorded = next((c for c in others if c.name.lower() == meant.get(name, "").lower()), None)
    was = recorded or formerly(others, name)
    if was is None:
        return None
    # An entry under the new name has its files, unless that name has moved as well.
    free = was.name.lower() not in names or was.name.lower() in meant
    return was, holder, recorded is not None and free


def _folder_name(comp: Component, taken: Collection[str]) -> str:
    names = (n for n in folder_names(comp.root or "") if n.lower() not in taken)
    return next(names, "") or hashed_name(comp.root or "")


def _under(path: str, root: str | None) -> bool:
    if root == REPO_ROOT:
        return not path.startswith(".")
    return bool(root) and path.startswith(f"{root}/")


def _deepest(path: str, derived: list[Component]) -> Component | None:
    best: Component | None = None
    for comp in derived:
        deeper = best is None or _depth(comp.root) > _depth(best.root)
        if deeper and _under(path, comp.root):
            best = comp
    return best


def _depth(root: str | None) -> int:
    """How deep *root* is, by length; the repo-wide root is shallower than any directory."""
    return -1 if root == REPO_ROOT else len(root or "")
