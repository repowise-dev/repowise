"""The modules of a repo's Swift files, and which of them each file imports.

A module is told by the folder its files stand in, never by its name: two packages of one
repo may both have a ``Core``, and a name means the one of the package it is written in.
What another language declares is a module too (:mod:`.swift_abroad`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from posixpath import normpath
from typing import NamedTuple

from ..models import Import, ParsedFile
from ..resolvers.swift_spm import parse_package_manifest, parse_package_swift
from ..type_engine.languages.swift.names import ABROAD, FAR

_MANIFEST = "Package.swift"
#: How directly a file sees one of its own module, of a module it imports, and of one
#: nothing is known of. What its build reaches otherwise is :data:`FAR`.
_OWN, _IMPORTED, _NEAR = 1, 2, 3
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


def folders_above(path: str) -> Iterator[str]:
    """The folders *path* stands in, the nearest first, ``""`` for the repo's last."""
    while path:
        path = path.rpartition("/")[0]
        yield path


def _joined(folder: str, inside: str) -> str:
    made = normpath(f"{folder}/{inside}" if folder else inside)
    return "" if made == "." else made


def _shared(one: str, other: str) -> int:
    """How many folders two paths start with together."""
    count = 0
    for a, b in zip(one.split("/"), other.split("/"), strict=False):
        if a != b:
            break
        count += 1
    return count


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


def _module_names(imports: Iterable[Import]) -> frozenset[str]:
    return frozenset(re.split(r"\W", i.module_path)[0] for i in imports)


class Modules:
    """Which module each Swift file is in, and which it imports."""

    def __init__(
        self,
        packages: Packages,
        files: Mapping[str, ParsedFile],
        abroad: Sequence[Module],
        in_reach: Callable[[str, str], bool],
    ) -> None:
        self._packages = packages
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
        self._around = [module for module in abroad if module.seen_in]
        self._reached: dict[str, frozenset[str]] = {}

    def _listed(self) -> Iterator[Module]:
        for package, targets in self._packages.targets.items():
            for name, folder in targets.items():
                yield Module(name, folder, package)

    def _by_folder(self, files: Iterable[str]) -> Iterator[Module]:
        """The modules some file imports, for a manifest that works its targets out: in the
        folder of their name in ``Sources``."""
        listed = {(package, name) for package, held in self._packages.targets.items() for name in held}
        found: dict[str, Module] = {}
        for path in files:
            before, _, inside = f"/{path}".rpartition("/Sources/")
            name, _, rest = inside.partition("/")
            before = before.strip("/")
            if rest and name in self.names and (before, name) not in listed:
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
                shared = [_shared(path, m.package) for m in held]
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

    def of(self, path: str) -> str | None:
        """The name of the module the file *path* is in, None where nothing says."""
        held = self._module.get(path) or self._by_id.get(path)
        return held.name if held is not None else None

    def rank(self, importer: str, candidate: str) -> int | None:
        """How directly *importer* sees a declaration of *candidate*, a file or the id of a
        module of another language. None for not at all."""
        if candidate in self._by_id:
            return self._rank_abroad(importer, self._by_id[candidate])
        own, other = self._module.get(importer), self._module.get(candidate)
        if other is None:
            return _NEAR if self._in_reach(importer, candidate) else None
        if own is not None and own.id == other.id:
            return _OWN
        if other.id in self._imported(importer):
            return _IMPORTED
        if other.name in self._names.get(importer, ()) or (own is not None and own.name == other.name):
            # The name is taken by another module.
            return None
        return FAR if self._in_reach(importer, candidate) else None

    def _rank_abroad(self, importer: str, module: Module) -> int | None:
        if module.id in self._imported(importer):
            return ABROAD + 1
        around = module in self._around and any(f in module.seen_in for f in folders_above(importer))
        return ABROAD if around else None

    def is_shown(self, importer: str, candidate: str, mods: Iterable[str]) -> bool:
        """Whether a declaration of *candidate* with the modifiers *mods* is for others than
        its own module, or *importer* tests that module."""
        other = self._module.get(candidate)
        return (
            other is None
            or other.id not in self._imported(importer)
            or other.name in self._tested.get(importer, ())
            or not _OPEN.isdisjoint(mods)
        )


def _marked(parsed: ParsedFile, mark: str) -> frozenset[str]:
    """The modules *parsed* imports with the attribute *mark*."""
    return _module_names(i for i in parsed.imports if mark in i.raw_statement)
