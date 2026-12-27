"""What the C, Objective-C and Kotlin files of a repo show to its Swift files.

That a name exists somewhere proves nothing. Swift sees what a header declares that a
target, a module map, a framework's own header or a bridging header hands to it, and what
a Kotlin framework holds that it imports.
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path, PurePosixPath
from posixpath import normpath
from typing import NamedTuple

from ..models import ParsedFile, Symbol
from ..resolvers.jvm_gradle import framework_names
from ..symbol_identity import file_of_symbol
from ..type_engine.languages.swift.foreign import C_LANGUAGES, FOREIGN
from ..type_names import strip_call_arguments
from .swift_modules import Module, Packages, folders_above

_HEADERS = (".h", ".hh", ".hpp")
#: The folders inside a module that hold its headers or its settings.
_INNER = frozenset({"include", "headers", "public", "modules", "supporting files", "sources", "source"})
_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
_MAP_PART = re.compile(
    r"(?P<open>\{)|(?P<close>\})|\b(?P<extern>extern\s+)?module\s+\"?(?P<name>[\w.]+)\"?"
    r"|(?P<kind>(?:\w+\s+)*)header\s+\"(?P<header>[^\"]+)\"|umbrella\s+\"(?P<folder>[^\"]+)\""
)
_BRIDGING = re.compile(r"bridging[-_ ]?header\.h$", re.IGNORECASE)
_BRIDGING_SETTING = re.compile(
    r"""\bSWIFT_OBJC_BRIDGING_HEADER(?:\[[^\]\n]*\])*"?\s*=\s*(?:"([^"\n]*)"|([^";\s]+))\s*;"""
)
_PROJECT_DIR = re.compile(r"^\$[({](?:SRCROOT|PROJECT_DIR)[)}]/+")
#: The source sets of a Kotlin module that no Apple framework is made of.
_NOT_FOR_APPLE = re.compile(r"/src/(?:(?:main|test|android|jvm|js|wasm)\w*|\w*Test)/")


class Shown(NamedTuple):
    """A module of another language with what it declares."""

    module: Module
    symbols: tuple[Symbol, ...]


def shown_to_swift(
    root: str | None, files: Mapping[str, ParsedFile], packages: Packages
) -> list[Shown]:
    """What the *files* that are not Swift show to those that are."""
    headers = _Headers(root, {p: f for p, f in files.items() if f.file_info.language in C_LANGUAGES})
    kotlin = {p: f for p, f in files.items() if f.file_info.language == "kotlin"}
    return [*headers.modules(packages), *_kotlin(root, kotlin)]


class _Headers:
    """The headers of the repo by what hands them to Swift."""

    def __init__(self, root: str | None, files: Mapping[str, ParsedFile]) -> None:
        self._root = Path(str(root)) if root else None
        self._files = files
        self._headers = sorted(path for path in files if path.endswith(_HEADERS))
        self._by_name: dict[str, list[str]] = {}
        for path in self._headers:
            self._by_name.setdefault(PurePosixPath(path).name, []).append(path)
        self._folders = {folder for path in self._headers for folder in folders_above(path)}
        self._made: dict[tuple[str, str], Shown] = {}
        #: What is written out behind the headers, by the type around it and its name.
        self._written: defaultdict[tuple[str, str], list[Symbol]] = defaultdict(list)
        for path in sorted(files) if self._headers else ():
            for symbol in files[path].symbols if not path.endswith(_HEADERS) else ():
                # A category itself is no type.
                if not (symbol.is_declaration or symbol.visibility == "private" or "(" in symbol.name):
                    self._written[_name(symbol)].append(symbol)

    def modules(self, packages: Packages) -> list[Shown]:
        if not self._headers:
            return []
        maps, projects = self._settings()
        for path in maps:
            self._of_map(path, packages)
        for package, targets in packages.targets.items():
            for name, folder in targets.items():
                inside = [h for h in self._headers if _is_in(h, folder)]
                public = [h for h in inside if _is_in(h, f"{folder}/include")]
                self._add(name, folder, package, public or inside)
        for path in self._headers:
            self._of_framework(path)
        for header, folder in self._bridging(projects):
            self._add("", header, folder, [header], (folder,))
        return list(self._made.values())

    def _add(
        self,
        name: str,
        folder: str,
        package: str,
        headers: Iterable[str],
        seen_in: tuple[str, ...] = (),
    ) -> None:
        # A module that a map describes is not made again from its folder.
        if any(n == name and _is_in(f, folder) for n, f in self._made if name):
            return
        symbols = self._declared(self._included(headers))
        if symbols:
            module = Module(name, f"{FOREIGN}/{name}/{folder}", package, seen_in)
            self._made[name, folder] = Shown(module, symbols)

    # -- What hands a header to Swift --------------------------------------

    def _settings(self) -> tuple[list[str], list[str]]:
        """The module maps and the Xcode projects in the folders around the headers."""
        maps: list[str] = []
        projects: list[str] = []
        for folder in sorted(self._folders) if self._root is not None else ():
            try:
                names = sorted(os.listdir(Path(str(self._root)) / folder))
            except OSError:
                continue
            before = f"{folder}/" if folder else ""
            maps += [before + n for n in names if n.endswith(".modulemap")]
            projects += [before + n for n in names if n.endswith(".xcodeproj")]
        return maps, projects

    def _text(self, path: str) -> str:
        try:
            return (Path(str(self._root)) / path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""

    def _of_map(self, path: str, packages: Packages) -> None:
        folder = path.rpartition("/")[0]
        found: dict[str, list[str]] = {}
        depth, name = 0, ""
        for part in _MAP_PART.finditer(_COMMENT.sub(" ", self._text(path))):
            if part["open"] or part["close"]:
                depth += 1 if part["open"] else -1
            elif part["name"]:
                if depth == 0 and not part["extern"]:
                    name = part["name"]
                    found.setdefault(name, [])
            elif part["folder"]:
                inside = normpath(f"{folder}/{part['folder']}").removeprefix("./")
                found.setdefault(name, []).extend(h for h in self._headers if _is_in(h, inside))
            elif not {"private", "exclude"} & set(part["kind"].split()):
                header = self._found(part["header"], path)
                found.setdefault(name, []).extend([header] if header is not None else ())
        for name, headers in found.items():
            package = packages.of(path)
            self._add(name, path, package if package is not None else folder, headers)

    def _of_framework(self, path: str) -> None:
        """``Kit/Kit.h`` is what the framework ``Kit`` shows. Its own Swift files see that
        too where it lists the framework's other headers."""
        pure = PurePosixPath(path)
        folder = next((f for f in folders_above(path) if _last(f).lower() not in _INNER), "")
        if _last(folder) != pure.stem:
            return
        lists = any(i.module_path.startswith(f"<{pure.stem}/") for i in self._files[path].imports)
        self._add(pure.stem, folder, folder.rpartition("/")[0], [path], (folder,) if lists else ())

    def _bridging(self, projects: Sequence[str]) -> Iterator[tuple[str, str]]:
        """The bridging headers, each with the folder of the Swift files it is for."""
        said: set[str] = set()
        for project in projects:
            around = project.rpartition("/")[0]
            for quoted, bare in _BRIDGING_SETTING.findall(self._text(f"{project}/project.pbxproj")):
                written = _PROJECT_DIR.sub("", quoted or bare)
                header = normpath(f"{around}/{written}" if around else written)
                if header in self._files and header not in said:
                    said.add(header)
                    yield header, around
        for path in self._headers:
            if path not in said and _BRIDGING.search(path):
                yield path, path.rpartition("/")[0]

    # -- What a header declares --------------------------------------------

    def _found(self, written: str, importer: str) -> str | None:
        """The header *importer* means by *written*: beside it, or the nearest whose path
        ends so. ``<name.h>`` alone is the system's."""
        name = written.strip("<>")
        if written.startswith("<") and "/" not in name:
            return None
        beside = normpath(f"{importer.rpartition('/')[0]}/{name}").lstrip("/")
        if beside in self._files:
            return beside
        alike = self._by_name.get(PurePosixPath(name).name, ())
        held = [h for h in alike if f"/{h}".endswith(f"/{name}")]
        if written.startswith("<") and not held:
            # ``<Kit/Tool.h>`` is a header anywhere in the folder of the framework.
            held = [h for h in alike if f"/{name.partition('/')[0]}/" in f"/{h}"]
        return max(held, key=lambda h: len(os.path.commonprefix([h, importer])), default=None)

    def _included(self, headers: Iterable[str]) -> list[str]:
        """*headers* and every one of the repo they include."""
        found = dict.fromkeys(headers)
        pending = list(found)
        while pending:
            path = pending.pop()
            for written in self._files[path].imports:
                header = self._found(written.module_path, path)
                if header is not None and header not in found and header.endswith(_HEADERS):
                    found[header] = None
                    pending.append(header)
        return list(found)

    def _declared(self, headers: Iterable[str]) -> tuple[Symbol, ...]:
        """What *headers* declare, with where it is written out: of several places the
        nearest to the header, as an unrelated one may use the name too."""
        said: dict[tuple[str, str], dict[str, list[Symbol]]] = {}
        for header in headers:
            for symbol in self._files[header].symbols:
                said.setdefault(_name(symbol), {}).setdefault(header, []).append(symbol)
        found: list[Symbol] = []
        for name, by_header in said.items():
            found += [s for held in by_header.values() for s in held]
            near = [(_shared(by_header, file_of_symbol(s.id)), s) for s in self._written[name]]
            most = max((shared for shared, _ in near), default=0)
            found += [s for shared, s in near if shared == most]
        return tuple(found)


def _kotlin(root: str | None, files: Mapping[str, ParsedFile]) -> Iterator[Shown]:
    """The Kotlin modules a Swift file may import as a framework."""
    held: dict[str, list[Symbol]] = {}
    for path in sorted(files):
        folder, inside, _ = f"/{path}".partition("/src/")
        if inside and not _NOT_FOR_APPLE.search(f"/{path}"):
            held.setdefault(folder.strip("/"), []).extend(files[path].symbols)
    for folder, symbols in held.items():
        for name in framework_names(Path(str(root)) / folder) if root else ():
            around = folder.rpartition("/")[0]
            yield Shown(Module(name, f"{FOREIGN}/{name}/{folder}", around), tuple(symbols))


def _shared(headers: Iterable[str], path: str) -> int:
    """How many folders *path* has in common with the one of *headers* it is nearest to."""
    folders = path.split("/")[:-1]
    return max(len(os.path.commonprefix([h.split("/")[:-1], folders])) for h in headers)


def _name(symbol: Symbol) -> tuple[str, str]:
    """The type around *symbol*, a category's being that of the class, and its name."""
    return strip_call_arguments(symbol.parent_name or ""), strip_call_arguments(symbol.name)


def _is_in(path: str, folder: str) -> bool:
    return not folder or path == folder or path.startswith(f"{folder}/")


def _last(folder: str) -> str:
    return folder.rpartition("/")[2]
