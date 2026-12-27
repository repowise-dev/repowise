"""The modules of a repo's Swift files, and which of them each file imports.

A module is told by the folder its files stand in, never by its name: two packages of one
repo may both have a ``Core``, and a name means the one of the package it is written in.
What another language declares is a module too (:mod:`.swift_abroad`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from functools import cache
from pathlib import Path
from posixpath import normpath
from typing import NamedTuple

from ..models import Import, ParsedFile
from ..resolvers.swift_spm import parse_package_manifest, parse_package_swift
from ..resolvers.xcode_project import BRIDGING_HEADER, XcodeTarget, read_targets
from ..type_engine.languages.swift.names import (
    ABROAD,
    BRIDGED,
    FAR,
    IMPORTED,
    NEAR,
    shared_folders,
)

_MANIFEST = "Package.swift"
_BRIDGING_SETTING = re.compile(
    rf"""\b{BRIDGING_HEADER}(?:\[[^\]\n]*\])*"?[ \t]*=[ \t]*(?:"([^"\n]*)"|([^";\n]+))"""
)
_PROJECT_DIR = re.compile(r"^\$[({](?:SRCROOT|PROJECT_DIR)[)}]/+")
#: How directly a file sees what its own module declares.
_OWN = 1
#: The words that let another module see a declaration.
_OPEN = frozenset({"public", "open", "package", "exported"})


class Module(NamedTuple):
    name: str
    #: What tells it from every other one: the folder of a Swift module.
    id: str
    #: The folder of the package or project it belongs to.
    package: str
    #: The folders whose files see it without an import.
    seen_in: tuple[str, ...] = ()
    #: The paths in the index of what a module of another language shows.
    shows: frozenset[str] = frozenset()
    #: The target whose files see it without an import.
    target: XcodeTarget | None = None

    def is_around(self, path: str) -> bool:
        """Whether the file *path* sees it without an import."""
        if self.target is not None:
            return self.target.compiles(path)
        return bool(self.seen_in) and any(f in self.seen_in for f in folders_above(path))

    def is_of(self, names: frozenset[str]) -> bool:
        """Whether its target is built as one of the modules *names*."""
        return self.target is not None and any(
            re.sub(r"\W", "_", name) in names for name in self.target.modules
        )


def folders_above(path: str) -> Iterator[str]:
    """The folders *path* stands in, the nearest first, ``""`` for the repo's last."""
    while path:
        path = path.rpartition("/")[0]
        yield path


def _joined(folder: str, inside: str) -> str:
    made = normpath(f"{folder}/{inside}" if folder else inside)
    return "" if made == "." else made


class Packages:
    """The package manifests of the repo: the targets of each and the packages it takes in."""

    def __init__(self, root: str | None, files: Iterable[str]) -> None:
        self.targets: dict[str, dict[str, str]] = {}
        self._takes: dict[str, tuple[str, ...]] = {}
        for path in sorted(files) if root else ():
            package, _, name = path.rpartition("/")
            if name != _MANIFEST:
                continue
            manifest = Path(str(root)) / path
            found = parse_package_swift(manifest).items()
            self.targets[package] = {target: _joined(package, inside) for target, inside in found}
            read = parse_package_manifest(manifest)
            deps = read.path_deps if read is not None else ()
            self._takes[package] = tuple(_joined(package, dep) for dep in deps)

    def of(self, path: str) -> str | None:
        """The package *path* belongs to, None for a file outside of all."""
        return next((folder for folder in folders_above(path) if folder in self.targets), None)

    def taken_in(self, package: str | None) -> frozenset[str]:
        """The packages of the repo that *package* depends on, however far."""
        found: set[str] = set()
        pending = [package] if package is not None else []
        while pending:
            for other in self._takes.get(pending.pop(), ()):
                if other not in found:
                    found.add(other)
                    pending.append(other)
        return frozenset(found)


class Projects:
    """The Xcode projects of the repo."""

    def __init__(self, root: str | None, files: Iterable[str]) -> None:
        self._root = Path(str(root)) if root else None
        self._projects: list[str] = []
        folders = {f for path in files for f in folders_above(path)}
        for folder in sorted(folders.union(self._folders_in(""))):
            self._projects += self._named(folder, ".xcodeproj")
        self.targets = [t for project in self._projects for t in read_targets(project, self._text)]
        self._of: dict[str, frozenset[int]] = {}

    def _named(self, folder: str, ending: str) -> list[str]:
        """The paths in *folder* that end in *ending*."""
        try:
            names = sorted(os.listdir(self._root / folder)) if self._root is not None else []
        except OSError:
            return []
        return [f"{folder}/{n}" if folder else n for n in names if n.endswith(ending)]

    def _text(self, path: str) -> str:
        try:
            return (Path(str(self._root)) / path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""

    def rank(self, importer: str, candidate: str, imports: frozenset[str]) -> int | None:
        """How directly *importer* sees *candidate*, as far as the targets tell."""
        own, other = self._targets_of(importer), self._targets_of(candidate)
        if not own or not other:
            return NEAR
        if not own.isdisjoint(other):
            return _OWN
        if self._built_as(other).isdisjoint(imports):
            return None if self.only_tests(candidate) else FAR
        return IMPORTED

    def is_apart(self, importer: str, candidate: str, tested: frozenset[str]) -> bool:
        """Whether the two files are known to be of different targets only, and *importer*
        does not test one of *candidate*: *tested* are the modules it does."""
        own, other = self._targets_of(importer), self._targets_of(candidate)
        if not own or not other or not own.isdisjoint(other):
            return False
        return self._built_as(other).isdisjoint(tested)

    def _built_as(self, targets: Iterable[int]) -> frozenset[str]:
        """The names that files import *targets* by."""
        return frozenset(re.sub(r"\W", "_", n) for i in targets for n in self.targets[i].modules)

    def only_tests(self, path: str) -> bool:
        """Whether the targets that compile *path* are all bundles of tests."""
        held = self._targets_of(path)
        return bool(held) and all(self.targets[i].tests for i in held)

    def _targets_of(self, path: str) -> frozenset[int]:
        if path not in self._of:
            self._of[path] = frozenset(i for i, t in enumerate(self.targets) if t.compiles(path))
        return self._of[path]

    def written_headers(self) -> Iterator[tuple[re.Pattern[str], str]]:
        """The bridging headers any setting writes, for a project whose targets cannot be
        read, with the folder of the project. A variable stands for any one folder."""
        for project in self._projects or [""]:
            around = project.rpartition("/")[0]
            texts = [self._text(f"{project}/project.pbxproj")] if project else []
            for folder in (around, *self._folders_in(around)):
                texts += [self._text(path) for path in self._named(folder, ".xcconfig")]
            for quoted, bare in (pair for text in texts for pair in _BRIDGING_SETTING.findall(text)):
                path = quoted or bare.partition("//")[0].strip()
                written = _joined(around, _PROJECT_DIR.sub("", path))
                parts = re.split(r"\$[({][\w:]+[)}]", written)
                yield re.compile("[^/]+".join(map(re.escape, parts))), around

    def _folders_in(self, folder: str) -> list[str]:
        try:
            with os.scandir(Path(str(self._root)) / folder) as held:
                names = sorted(e.name for e in held if e.is_dir() and not e.name.startswith("."))
        except OSError:
            return []
        return [f"{folder}/{n}" if folder else n for n in names]


def _module_names(imports: Iterable[Import]) -> frozenset[str]:
    return frozenset(re.split(r"\W", i.module_path)[0] for i in imports)


class Modules:
    """Which module each Swift file is in, and which it imports."""

    def __init__(
        self,
        packages: Packages,
        projects: Projects,
        files: Mapping[str, ParsedFile],
        abroad: Sequence[Module],
        in_reach: Callable[[str, str, bool], bool],
    ) -> None:
        self._packages = packages
        self._projects = projects
        self._in_reach = in_reach
        self._names = {path: _module_names(parsed.imports) for path, parsed in files.items()}
        self._tested = {path: _marked(parsed, "@testable") for path, parsed in files.items()}
        listed = {target for held in packages.targets.values() for target in held}
        self.names = frozenset(listed).union(*self._names.values())
        own = [*self._listed(), *self._by_folder(files)]
        self._by_id = {module.id: module for module in (*own, *abroad)}
        self._by_name: dict[str, list[Module]] = {}
        for module in (*own, *abroad):
            self._by_name.setdefault(module.name, []).append(module)
        at = {module.id: module for module in own}
        self._module = {
            path: next((at[folder] for folder in folders_above(path) if folder in at), None)
            for path in files
        }
        self._exported: dict[str, set[str]] = {}
        for path, parsed in files.items():
            home = self._module[path]
            passed_on = _marked(parsed, "@_exported")
            if home is not None and passed_on:
                self._exported.setdefault(home.id, set()).update(self._meant(path, passed_on))
        self._showing: dict[str, list[Module]] = {}
        for module in abroad:
            for id_ in module.shows:
                self._showing.setdefault(id_, []).append(module)
        self._reached: dict[str, frozenset[str]] = {}

    def _listed(self) -> Iterator[Module]:
        for package, targets in self._packages.targets.items():
            for name, folder in targets.items():
                yield Module(name, folder, package)

    def _by_folder(self, files: Iterable[str]) -> Iterator[Module]:
        """The modules some file imports, for a manifest that works its targets out: in the
        folder of their name in ``Sources``."""
        targets = self._packages.targets
        listed = {(package, name) for package, held in targets.items() for name in held}
        found: dict[str, Module] = {}

        @cache
        def moved(name: str) -> frozenset[str]:
            """The packages that take *name* from another one: a folder is a leftover."""
            return frozenset(
                p for p in targets if any(name in targets.get(q, ()) for q in self._packages.taken_in(p))
            )

        for path in files:
            before, _, inside = f"/{path}".rpartition("/Sources/")
            name, _, rest = inside.partition("/")
            before = before.strip("/")
            if rest and name in self.names and (before, name) not in listed and before not in moved(name):
                folder = f"{before}/Sources/{name}".strip("/")
                found.setdefault(folder, Module(name, folder, before))
        yield from found.values()

    def _meant(self, path: str, names: Iterable[str]) -> Iterator[str]:
        """The modules the file *path* means by *names*: those of its own package before
        those of a package it takes in, and the nearest of any others."""
        for name in names:
            held = self._by_name.get(name, ())
            if len(held) > 1:
                package = self._packages.of(path)
                taken = self._packages.taken_in(package)
                near = [m for m in held if m.package == package]
                held = near or [m for m in held if m.package in taken] or held
            if len(held) > 1:
                shared = [shared_folders(path, m.package) for m in held]
                held = [m for m, count in zip(held, shared, strict=True) if count == max(shared)]
            yield from (m.id for m in held)

    def _imported(self, path: str) -> frozenset[str]:
        """The modules *path* imports, and those they pass on to it."""
        if path not in self._reached:
            home = self._module.get(path)
            pending = [*self._meant(path, self._names.get(path, ()))]
            pending += self._exported.get(home.id, ()) if home is not None else ()
            found: set[str] = set()
            while pending:
                one = pending.pop()
                if one not in found:
                    found.add(one)
                    pending += self._exported.get(one, ())
            self._reached[path] = frozenset(found)
        return self._reached[path]

    def is_of(self, path: str, name: str) -> bool:
        """Whether the file *path* is in a module *name*."""
        held = self._module.get(path)
        modules = [held] if held is not None else self._showing.get(path, ())
        return any(module.name == name for module in modules)

    def rank(self, importer: str, candidate: str) -> int | None:
        """How directly *importer* sees a declaration of *candidate*, a file or the id of a
        module of another language. None for not at all."""
        if candidate in self._showing or importer in self._showing:
            return self._rank_abroad(importer, self._showing.get(candidate, ()))
        own, other = self._module.get(importer), self._module.get(candidate)
        if other is None:
            if not self._in_reach(importer, candidate, False):
                return None
            return self._projects.rank(importer, candidate, self._names.get(importer, frozenset()))
        if own is not None and own.id == other.id:
            return _OWN
        if other.id in self._imported(importer):
            return IMPORTED
        if other.name in self._names.get(importer, ()) or (own is not None and own.name == other.name):
            # The name is taken by another module.
            return None
        taken = own is not None and other.package in self._packages.taken_in(own.package)
        return FAR if self._in_reach(importer, candidate, taken) else None

    def _rank_abroad(self, importer: str, modules: Sequence[Module]) -> int | None:
        """The rank of what *modules* show. Headers see those handed over with them."""
        if any(importer in module.shows or module.is_around(importer) for module in modules):
            return BRIDGED
        imported = self._imported(importer) if modules else frozenset()
        # Who imports an app gets what its bridging header shows too.
        names = self._names.get(importer, frozenset())
        return ABROAD if any(m.id in imported or m.is_of(names) for m in modules) else None

    def is_shown(self, importer: str, candidate: str, mods: Iterable[str]) -> bool:
        """Whether a declaration of *candidate* with the modifiers *mods* is for others than
        its own module, or *importer* tests that module."""
        other = self._module.get(candidate)
        tested = self._tested.get(importer, frozenset())
        if other is None:
            # ``package`` is for the targets of one package.
            open_ = any(word in _OPEN and word != "package" for word in mods)
            return open_ or not self._projects.is_apart(importer, candidate, tested)
        return (
            other.id not in self._imported(importer)
            or other.name in tested
            or not _OPEN.isdisjoint(mods)
        )


def _marked(parsed: ParsedFile, mark: str) -> frozenset[str]:
    """The modules *parsed* imports with the attribute *mark*."""
    return _module_names(i for i in parsed.imports if mark in i.raw_statement)
