"""What the C, Objective-C and Kotlin files of a repo show to its Swift files.

That a name exists somewhere proves nothing. Swift sees what a header declares that a
target, a module map, a framework's own header or a bridging header hands to it, and what
a Kotlin framework holds that it imports.
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path, PurePosixPath
from posixpath import normpath
from typing import NamedTuple

from ..models import ParsedFile, Symbol
from ..resolvers.jvm_gradle import framework_names
from ..resolvers.xcode_project import XcodeTarget
from ..symbol_identity import file_of_symbol
from ..type_engine.languages.swift.foreign import C_LANGUAGES, FOREIGN
from ..type_engine.languages.swift.names import shared_folders
from ..type_names import strip_call_arguments
from .swift_modules import Module, Packages, Projects, folders_above

_HEADERS = (".h", ".hh", ".hpp")
#: The folders inside a module that hold its headers or its settings.
_INNER = frozenset({"include", "headers", "public", "modules", "support", "supporting files", "sources", "source"})
_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
_MAP_PART = re.compile(
    r"(?P<open>\{)|(?P<close>\})|\b(?P<extern>extern\s+)?module\s+\"?(?P<name>[\w.]+)\"?"
    r"|(?P<kind>(?:\w+\s+)*)header\s+\"(?P<header>[^\"]+)\"|umbrella\s+\"(?P<folder>[^\"]+)\""
    r"|\blink\s+(?P<framework>framework\s+)?\"(?P<link>[^\"]+)\""
)
_BRIDGING = re.compile(r"bridging[-_ ]?header\.h$", re.IGNORECASE)
#: The source sets of a Kotlin module that no Apple framework is made of.
_NOT_FOR_APPLE = re.compile(r"/src/(?:(?:main|test|android|jvm|js|wasm)\w*|\w*Test)/")


class Shown(NamedTuple):
    """What one header or one Kotlin framework declares. Everybody who sees it, through
    whatever module, sees the same types."""

    #: Its path in the index.
    id: str
    #: Each declaration, with where it is written out if that is elsewhere.
    symbols: tuple[tuple[Symbol, tuple[Symbol, ...]], ...]
    #: What each class derives from.
    bases: Mapping[str, tuple[str, ...]] = {}


class ModuleMap(NamedTuple):
    name: str
    path: str
    links: tuple[str, ...]
    headers: tuple[str, ...]


class _Mapped(NamedTuple):
    headers: list[str]
    links: list[str]


def module_maps(root: str | None, files: Mapping[str, ParsedFile]) -> list[ModuleMap]:
    headers = {
        path: parsed
        for path, parsed in files.items()
        if path.endswith(_HEADERS) and parsed.file_info.language in C_LANGUAGES
    }
    return list(_Headers(root, headers, lambda _: True).mapped())


def shown_to_swift(
    root: str | None,
    files: Mapping[str, ParsedFile],
    packages: Packages,
    projects: Projects,
    ships: Callable[[str], bool],
) -> tuple[list[Module], list[Shown]]:
    """The modules that the *files* that are not Swift make for those that are, and what
    these show. *ships*: whether a file is no test, example or tool."""
    own = {p: f for p, f in files.items() if f.file_info.language in C_LANGUAGES}
    headers = _Headers(root, own, lambda path: ships(path) and not projects.only_tests(path))
    kotlin = {p: f for p, f in files.items() if f.file_info.language == "kotlin"}
    frameworks = list(_kotlin(root, kotlin))
    modules = [*headers.modules(packages, projects), *(module for module, _ in frameworks)]
    return modules, [*headers.shown(modules), *(shown for _, shown in frameworks)]


class _Headers:
    """The headers of the repo by what hands them to Swift."""

    def __init__(
        self, root: str | None, files: Mapping[str, ParsedFile], ships: Callable[[str], bool]
    ) -> None:
        self._ships = ships
        self._root = Path(str(root)) if root else None
        self._files = files
        self._headers = sorted(path for path in files if path.endswith(_HEADERS))
        self._by_name: dict[str, list[str]] = {}
        for path in self._headers:
            self._by_name.setdefault(PurePosixPath(path).name, []).append(path)
        self._folders = {folder for path in self._headers for folder in folders_above(path)}
        self._made: dict[tuple[str, str], Module] = {}
        #: What is written out behind the headers, by the type around it and its name.
        self._written: defaultdict[tuple[str, str], list[Symbol]] = defaultdict(list)
        for path in sorted(files) if self._headers else ():
            for symbol in files[path].symbols if not path.endswith(_HEADERS) else ():
                # A category itself is no type.
                if not (symbol.is_declaration or symbol.visibility == "private" or "(" in symbol.name):
                    self._written[_name(symbol)].append(symbol)

    def modules(self, packages: Packages, projects: Projects) -> list[Module]:
        if not self._headers:
            return []
        for path in self._maps():
            self._of_map(path, packages)
        for package, targets in packages.targets.items():
            for name, folder in targets.items():
                inside = [h for h in self._headers if _is_in(h, folder)]
                public = [h for h in inside if _is_in(h, f"{folder}/include")]
                self._add(name, folder, package, public or inside)
        for path in self._headers:
            self._of_framework(path)
        self._bridging(projects)
        return list(self._made.values())

    def shown(self, modules: Iterable[Module]) -> list[Shown]:
        """What the headers behind *modules* declare."""
        ids = {id_ for module in modules for id_ in module.shows}
        return [
            Shown(_unit(path), self._declared(path), _bases(self._files[path]))
            for path in self._headers
            if _unit(path) in ids
        ]

    def mapped(self) -> Iterator[ModuleMap]:
        for path in self._maps():
            for name, module in self._read_map(path).items():
                if name:
                    headers = tuple(self._included(module.headers))
                    yield ModuleMap(name, path, tuple(module.links), headers)

    def _add(
        self,
        name: str,
        folder: str,
        package: str,
        headers: Iterable[str],
        seen_in: tuple[str, ...] = (),
        target: XcodeTarget | None = None,
    ) -> None:
        # A module that a map describes is not made again from its folder.
        mapped = [key for key in self._made if name and key[0] == name and _is_in(key[1], folder)]
        for key in mapped:
            if seen_in:
                self._made[key] = self._made[key]._replace(seen_in=seen_in)
        if mapped:
            return
        shows = frozenset(_unit(h) for h in self._included(headers) if self._files[h].symbols)
        if shows:
            id_ = f"{FOREIGN}/{name}/{folder}"
            self._made[name, folder] = Module(name, id_, package, seen_in, shows, target)

    # -- What hands a header to Swift --------------------------------------

    def _maps(self) -> list[str]:
        """The module maps in the folders around the headers."""
        maps: list[str] = []
        for folder in sorted(self._folders) if self._root is not None else ():
            try:
                names = sorted(os.listdir(Path(str(self._root)) / folder))
            except OSError:
                continue
            before = f"{folder}/" if folder else ""
            maps += [before + n for n in names if n.endswith(".modulemap")]
        return maps

    def _text(self, path: str) -> str:
        try:
            return (Path(str(self._root)) / path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""

    def _of_map(self, path: str, packages: Packages) -> None:
        folder = path.rpartition("/")[0]
        for name, module in self._read_map(path).items():
            package = packages.of(path)
            self._add(name, path, package if package is not None else folder, module.headers)

    def _read_map(self, path: str) -> dict[str, _Mapped]:
        found: dict[str, _Mapped] = {}
        for name, part in _map_parts(_COMMENT.sub(" ", self._text(path))):
            module = found.setdefault(name, _Mapped([], []))
            module.headers.extend(self._mapped_headers(part, path))
            if part["link"] and not part["framework"]:
                module.links.append(part["link"])
        return found

    def _mapped_headers(self, part: re.Match[str], path: str) -> list[str]:
        if part["folder"]:
            inside = normpath(f"{path.rpartition('/')[0]}/{part['folder']}").removeprefix("./")
            return [h for h in self._headers if _is_in(h, inside)]
        if not part["header"] or {"private", "exclude"} & set(part["kind"].split()):
            return []
        header = self._found(part["header"], path)
        return [header] if header is not None else []

    def _of_framework(self, path: str) -> None:
        """``Kit/Kit.h`` is what the framework ``Kit`` shows, and so is a ``Kit.h`` in any
        folder that lists other headers as ``<Kit/Tool.h>``. The framework's own Swift files
        see it too where it lists them."""
        pure = PurePosixPath(path)
        folder = _outer(path)
        lists = any(i.module_path.startswith(f"<{pure.stem}/") for i in self._files[path].imports)
        if _last(folder) != pure.stem and not lists:
            return
        self._add(pure.stem, folder, folder.rpartition("/")[0], [path], (folder,) if lists else ())

    def _bridging(self, projects: Projects) -> None:
        """The bridging headers, each for the target that names it, else for the files in
        the folders of the setting and of the header."""
        said: set[str] = set()
        for target in projects.targets:
            for header in target.bridging_headers:
                if header in self._files and (target.files or target.folders):
                    said.add(header)
                    self._add("", f"{header}:{target.name}", "", [header], target=target)
        for written, around in projects.written_headers():
            for header in self._headers:
                if header not in said and written.fullmatch(header):
                    said.add(header)
                    self._add("", header, "", [header], (around, _outer(header)))
        for path in self._headers:
            if path not in said and _BRIDGING.search(path):
                self._add("", path, "", [path], (_outer(path),))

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
            # ``<Kit/Tool.h>`` is a header anywhere in the folder of the framework, which has
            # its name or holds its ``Kit.h``.
            kit = name.partition("/")[0]
            held = [h for h in alike if f"/{kit}/" in f"/{h}"]
            if not held:
                kits = {_outer(h) for h in self._by_name.get(f"{kit}.h", ())}
                held = [h for h in alike if any(_is_in(h, folder) for folder in kits)]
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

    def _declared(self, header: str) -> tuple[tuple[Symbol, tuple[Symbol, ...]], ...]:
        """What *header* declares, with where it is written out: of several places the
        nearest to the header, as an unrelated one may use the name too. One in a test stands
        in for the real one, which may be in a library."""
        found: list[tuple[Symbol, tuple[Symbol, ...]]] = []
        for symbol in self._files[header].symbols:
            bodies = [(file_of_symbol(s.id), s) for s in self._written[_name(symbol)]]
            if bodies and self._ships(header):
                bodies = [(path, s) for path, s in bodies if self._ships(path)]
            near = [(shared_folders(header, path), s) for path, s in bodies]
            most = max((shared for shared, _ in near), default=0)
            found.append((symbol, tuple(s for shared, s in near if shared == most)))
        return tuple(found)


def _map_parts(text: str) -> Iterator[tuple[str, re.Match[str]]]:
    depth, name = 0, ""
    for part in _MAP_PART.finditer(text):
        if part["open"] or part["close"]:
            depth += 1 if part["open"] else -1
        elif not part["name"]:
            yield name, part
        elif depth == 0 and not part["extern"]:
            name = part["name"]
            yield name, part


def _kotlin(root: str | None, files: Mapping[str, ParsedFile]) -> Iterator[tuple[Module, Shown]]:
    """The Kotlin modules a Swift file may import as a framework."""
    held: dict[str, list[Symbol]] = {}
    for path in sorted(files):
        folder, inside, _ = f"/{path}".partition("/src/")
        if inside and not _NOT_FOR_APPLE.search(f"/{path}"):
            held.setdefault(folder.strip("/"), []).extend(files[path].symbols)
    for folder, symbols in held.items():
        for name in framework_names(Path(str(root)) / folder) if root else ():
            id_ = f"{FOREIGN}/{name}/{folder}"
            module = Module(name, id_, folder.rpartition("/")[0], shows=frozenset({id_}))
            yield module, Shown(id_, tuple((s, ()) for s in symbols))


def _unit(header: str) -> str:
    return f"{FOREIGN}/{header}"


def _bases(parsed: ParsedFile) -> dict[str, tuple[str, ...]]:
    found: dict[str, tuple[str, ...]] = {}
    for one in parsed.heritage:
        if one.kind == "extends":
            found[one.child_name] = (*found.get(one.child_name, ()), one.parent_name)
    return found


def _outer(path: str) -> str:
    """The folder of the module that *path* stands in."""
    return next((f for f in folders_above(path) if _last(f).lower() not in _INNER), "")


def _name(symbol: Symbol) -> tuple[str, str]:
    """The type around *symbol*, a category's being that of the class, and its name, which a
    class and its instances may both have in Objective-C."""
    static = "+" if symbol.kind == "method" and symbol.signature.lstrip().startswith("+") else ""
    return strip_call_arguments(symbol.parent_name or ""), static + strip_call_arguments(symbol.name)


def _is_in(path: str, folder: str) -> bool:
    return not folder or path == folder or path.startswith(f"{folder}/")


def _last(folder: str) -> str:
    return folder.rpartition("/")[2]
