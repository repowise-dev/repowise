"""Derived default components, and which component each file belongs to.

With no catalog file, components are derived from what the index already
knows, first source that yields any:

1. workspace system-graph services for this repo (``service``),
2. build units (``build-unit``): the projects and modules build files declare
   (a ``.csproj``, a Gradle or Maven module, a ``package.json`` workspace
   package, a Go module, a Python package), plus each folder that keeps its
   members in type folders (``app/cbl``, ``app/cpy``, ``app/jcl``: a mainframe
   application, which no build file declares). They are used when the units
   below the repo root hold at least half of the repo's code files (a root
   unit alone, such as a tooling ``package.json``, divides nothing). Files
   outside every unit go to one component, ``outside-build-units``, so they
   are counted rather than dropped,
3. module pages of the structural wiki (``module``),
4. top-level directories, the module-health bucket (``directory``).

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

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import cache

import pathspec
from pathspec.patterns.gitwildmatch import GitWildMatchPatternError

from repowise.core.analysis.health.aggregation import module_label
from repowise.core.components.catalog import Component


@dataclass
class ResolvedComponents:
    #: Declared components first, in catalog order, then derived ones by name.
    components: list[Component] = field(default_factory=list)
    files: dict[str, list[str]] = field(default_factory=dict)
    unassigned: list[str] = field(default_factory=list)

    def get(self, name: str) -> Component | None:
        wanted = name.lower()
        return next((c for c in self.components if c.name.lower() == wanted), None)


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


def derive_from_services(services: Iterable[tuple[str, str]]) -> list[Component]:
    """Components for ``(name, service_path)`` pairs from the system graph."""
    return _derived(((path, name) for name, path in services), "service")


#: The build-unit component holding every file no build unit holds.
OUTSIDE_UNITS = "outside-build-units"


def derive_from_build_units(
    units: Iterable[tuple[str, str]], file_paths: Iterable[str], repo_name: str
) -> list[Component]:
    """Components for ``(name, root)`` build units, or none when they hold under half the code.

    A unit at the repo root (``""``) takes every file no deeper unit holds and
    is named after the repo when its own name is empty. Folders that keep their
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
    comps = [
        Component(
            name=name,
            title=named[root] if _unit_slug(named[root]) else None,
            paths=(),
            source="build-unit",
            root=root or REPO_ROOT,
        )
        for root, name in _unit_names(named, repo_name).items()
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


def _unit_names(named: dict[str, str], repo_name: str) -> dict[str, str]:
    """A unique component name per unit root, from the unit's own name.

    Names keep ``.`` and ``_`` (``Nop.Web``), as Backstage allows. A name a
    shallower root already took, or :data:`OUTSIDE_UNITS`, falls back to the
    root's derived names (:func:`_names`).
    """
    taken = {OUTSIDE_UNITS}
    out: dict[str, str] = {}
    for root in sorted(named, key=lambda r: (r.count("/") if r else -1, r)):
        own = _unit_slug(named[root]) or (_slug(repo_name) if not root else "") or "repo"
        name = _free_name([own, *(_names(root) if root else [])], taken)
        taken.add(name.lower())
        out[root] = name
    return out


def _free_name(cands: list[str], taken: set[str]) -> str:
    """The first of *cands* not in *taken* (lower-cased), else the first numbered."""
    name = next((c for c in cands if c and c.lower() not in taken), "")
    n = 1
    while not name or name.lower() in taken:
        name, n = f"{cands[0][:56]}-{n}", n + 1
    return name


def _unit_slug(text: str) -> str:
    """*text* as a Backstage name, keeping ``.`` and ``_`` between words."""
    name = re.sub(r"[-_.]{2,}", "-", re.sub(r"[^a-zA-Z0-9_.]+", "-", text))
    return name.strip("-_.")[:63].strip("-_.")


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
    derived: list[Component], file_paths: Iterable[str], repo_name: str
) -> list[Component]:
    """*derived*, or one component for the whole repo when *derived* does not
    divide it (see the module docstring). Dot-directories and root dot-files
    stay unassigned, as they do under directory derivation."""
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
    return [
        Component(
            name=_slug(repo_name) or "repo",
            paths=("**", "!/.*"),
            source="repo",
            root=REPO_ROOT,
        )
    ]


@cache
def _code_suffixes() -> tuple[str, ...]:
    from repowise.core.ingestion.languages.registry import REGISTRY

    return tuple(sorted(s.lower() for s in REGISTRY.all_code_extensions()))


def _names_place(root: str | None) -> bool:
    """Whether *root*'s last place segment says more than layout or tests."""
    parts = [p for p in (root or "").split("/") if p and not _ROUTE_SEGMENT.match(p)]
    return bool(parts) and parts[-1].lower() not in _CODEBASE_SEGMENTS | _TEST_SEGMENTS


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
    cands = {r: _names(r) for r in roots}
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


#: A framework route segment that names a parameter or a group, not a place:
#: ``[id]``, ``[...slug]``, ``[[...opt]]``, ``(group)``, ``{id}``, ``:id``, ``$id``.
#: Braces and prefixes take a bare identifier only, so a template directory
#: such as ``{{cookiecutter.name}}`` is not a route.
_ROUTE_SEGMENT = re.compile(r"^(\[.*\]|\(.*\)|\{[\w.-]+\}|[:$][\w-]+)$")
#: Layout directories too generic to tell two same-named components apart.
_LAYOUT_SEGMENTS = frozenset({"src", "lib", "app", "apps", "packages", "pkg", "internal", "source"})
#: Layout directories that hold one codebase (``packages`` or ``apps`` hold several).
_CODEBASE_SEGMENTS = frozenset({"src", "source", "lib", "app"})
#: Directories that hold a repo's tests rather than a part of it.
_TEST_SEGMENTS = frozenset({"test", "tests", "spec", "specs", "__tests__", "e2e"})
#: The ``root`` of a repo-wide component: every path outside a dot-directory.
REPO_ROOT = "."


def _names(root: str) -> list[str]:
    """Candidate names for *root*, best first.

    The last segment that is not a route parameter or group, then that name
    qualified by one ancestor, nearest first and skipping layout directories
    (``packages/web/src/app/workspace`` becomes ``workspace-web``), then the
    whole path, then the name with a hash of the root. A root made only of
    route segments is named from them. A layout leaf such as ``src`` keeps its
    name: its parent usually names the parent's own component.
    """
    parts = root.split("/")
    places = [p for p in parts if not _ROUTE_SEGMENT.match(p)] or parts
    leaf = _slug(places[-1])
    qualified = (
        [_slug(f"{leaf}-{p}") for p in reversed(places[:-1]) if p.lower() not in _LAYOUT_SEGMENTS]
        if leaf
        else []
    )
    digest = hashlib.sha1(root.encode("utf-8")).hexdigest()[:6]
    hashed = f"{(leaf or _slug(root))[:56].strip('-')}-{digest}".lstrip("-")
    out: list[str] = []
    for name in (leaf, *qualified, _slug(root), hashed):
        if name and name.lower() not in {n.lower() for n in out}:
            out.append(name)
    return out


def _slug(text: str) -> str:
    """A valid Backstage name made from a path."""
    return re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-")[:63].strip("-")


def resolve_components(
    declared: list[Component], derived: list[Component], file_paths: Iterable[str]
) -> ResolvedComponents:
    """Merge *declared* over *derived* and assign every file to at most one component."""
    merged, remaining = _merge(declared, derived)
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
    declared: list[Component], derived: list[Component]
) -> tuple[list[Component], list[Component]]:
    """``(declared, derived left)``: a declared component replaces its derived
    twin by name and, with no paths, takes the twin's root."""
    by_name = {c.name.lower(): c for c in derived}
    merged: list[Component] = []
    for comp in declared:
        twin = by_name.pop(comp.name.lower(), None)
        if twin is not None and not comp.paths:
            comp = replace(comp, root=twin.root)
        merged.append(comp)
    return merged, sorted(by_name.values(), key=lambda c: c.name.lower())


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
