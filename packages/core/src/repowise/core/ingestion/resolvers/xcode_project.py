"""The targets of an Xcode project: the files each compiles and its bridging headers.

``project.pbxproj`` is one table of objects that name each other by id. Settings come from
the project, the target and the ``.xcconfig`` files behind either. What cannot be followed
is left out: a target without files says nothing.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from posixpath import normpath
from typing import Any, NamedTuple

from ..languages.registry import REGISTRY
from .cpp import _HEADER_EXTS

_TOKEN_RE = re.compile(r'/\*.*?\*/|//[^\n]*|"((?:\\.|[^"\\])*)"|([{}()=;,])|([^\s"{}()=;,]+)', re.DOTALL)
_XCCONFIG_RE = re.compile(
    r'^[ \t]*(?:#include\??[ \t]*"([^"\n]+)"|(\w+)(?:\[[^\]\n]*\])*[ \t]*=[ \t]*([^\n]*))', re.MULTILINE
)
_VARIABLE_RE = re.compile(r"\$(?:\((\w+)(?::\w+)*\)|\{(\w+)(?::\w+)*\})")
BRIDGING_HEADER = "SWIFT_OBJC_BRIDGING_HEADER"
#: How deep groups, settings and files that include each other are followed.
_MAX_DEPTH = 32

COMPILED_SUFFIXES: tuple[str, ...] = tuple(
    sorted(REGISTRY.extensions_for(("swift", "objectivec", "c", "cpp")).difference(_HEADER_EXTS))
)

Read = Callable[[str], str]


def has_compiled_suffix(path: str) -> bool:
    return path.lower().endswith(COMPILED_SUFFIXES)


class XcodeTarget(NamedTuple):
    name: str
    #: The files it compiles, and the folders whose files it takes in as they are.
    files: frozenset[str]
    folders: tuple[str, ...]
    #: What a folder holds that the target does not take in.
    left_out: frozenset[str]
    bridging_headers: tuple[str, ...]
    #: What other targets may import it as.
    modules: tuple[str, ...] = ()
    #: Whether it is a bundle of tests.
    tests: bool = False
    id: str = ""
    native: bool = False
    sources: frozenset[str] = frozenset()
    depends_on: frozenset[str] = frozenset()

    def compiles(self, path: str) -> bool:
        return path in self.files or self._takes_in(path)

    def compiles_source(self, path: str) -> bool:
        return path in self.sources or (has_compiled_suffix(path) and self._takes_in(path))

    def _takes_in(self, path: str) -> bool:
        return path not in self.left_out and any(path.startswith(f"{f}/") for f in self.folders)


def joined(folder: str, inside: str) -> str:
    made = normpath(f"{folder}/{inside}" if folder else inside)
    return "" if made == "." else made


def parse_plist(text: str) -> Any:
    """The value an old-style property list writes, None where it is broken."""
    tokens = [m for m in _TOKEN_RE.finditer(text) if m.lastindex is not None]
    holder: list[Any] = []
    stack: list[Any] = [holder]
    keys: list[str | None] = [None]
    for m in tokens:
        mark = m[2]
        if mark in ("{", "("):
            made: Any = {} if mark == "{" else []
            if not _put(stack[-1], keys, made):
                return None
            stack.append(made)
            keys.append(None)
        elif mark in ("}", ")"):
            if len(stack) == 1:
                return None
            stack.pop()
            keys.pop()
        elif mark is None:
            word = m[1] if m[1] is not None else m[3]
            if isinstance(stack[-1], dict) and keys[-1] is None:
                keys[-1] = word
            elif not _put(stack[-1], keys, word):
                return None
    return holder[0] if holder and len(stack) == 1 else None


def _put(around: Any, keys: list[str | None], value: Any) -> bool:
    if isinstance(around, list):
        around.append(value)
        return True
    key, keys[-1] = keys[-1], None
    if key is None:
        return False
    around[key] = value
    return True


def read_xcconfig(
    path: str, read: Read, depth: int = 0, seen: dict[str, dict[str, str]] | None = None
) -> dict[str, str]:
    """The settings of the ``.xcconfig`` file *path* and of those it includes."""
    seen = {} if seen is None else seen
    if path in seen:
        return seen[path]
    found: dict[str, str] = {}
    if depth > _MAX_DEPTH:
        return found
    seen[path] = found
    for other, key, value in _XCCONFIG_RE.findall(read(path)):
        if other:
            found |= read_xcconfig(joined(path.rpartition("/")[0], other), read, depth + 1, seen)
        else:
            found[key] = value.partition("//")[0].strip().strip('"')
    return found


def read_targets(project: str, read: Read) -> list[XcodeTarget]:
    """The targets of the ``.xcodeproj`` folder *project*. *read* gives the text of a file."""
    table = parse_plist(read(f"{project}/project.pbxproj"))
    objects = table.get("objects") if isinstance(table, dict) else None
    if not isinstance(objects, dict):
        return []
    held = {key: value for key, value in objects.items() if isinstance(value, dict)}
    root_id = str(table.get("rootObject"))
    return list(_Project(project, held, root_id, read).targets()) if root_id in held else []


class _Project:
    def __init__(
        self, project: str, objects: Mapping[str, dict[str, Any]], root_id: str, read: Read
    ) -> None:
        folder, _, name = project.rpartition("/")
        self._objects = objects
        self._root_id = root_id
        self._root = root = objects[root_id]
        self._read = read
        self._folder = folder
        self._given = {
            "SRCROOT": ".",
            "PROJECT_DIR": ".",
            "SOURCE_ROOT": ".",
            "PROJECT_NAME": name.removesuffix(".xcodeproj"),
        }
        self._paths: dict[str, str] = {}
        base = joined(folder, str(root.get("projectDirPath") or "."))
        self._place(str(root.get("mainGroup")), base, 0)

    def _listed(self, held: Mapping[str, Any], key: str) -> Iterator[tuple[str, dict[str, Any]]]:
        ids = held.get(key)
        for one in ids if isinstance(ids, list) else ():
            if isinstance(one, str) and one in self._objects:
                yield one, self._objects[one]

    def _place(self, id_: str, around: str, depth: int) -> None:
        """Note the path of the group or file *id_* and of all it holds."""
        held = self._objects.get(id_)
        if held is None or depth > _MAX_DEPTH or id_ in self._paths:
            return
        tree = held.get("sourceTree", "<group>")
        if tree not in ("<group>", "SOURCE_ROOT"):
            return
        base = around if tree == "<group>" else self._folder
        self._paths[id_] = path = joined(base, str(held.get("path") or "."))
        for child, _ in self._listed(held, "children"):
            self._place(child, path, depth + 1)

    def targets(self) -> Iterator[XcodeTarget]:
        shared = self._settings(self._root)
        added = self._added()
        target_ids = {id_ for id_, _ in self._listed(self._root, "targets")}
        for id_, target in self._listed(self._root, "targets"):
            files: set[str] = set()
            sources: set[str] = set()
            for _, phase in self._listed(target, "buildPhases"):
                in_phase = self._phase_files(phase)
                files |= in_phase
                if phase.get("isa") == "PBXSourcesBuildPhase":
                    sources |= in_phase
            folders: list[str] = []
            left_out: set[str] = set()
            for group, held in self._listed(target, "fileSystemSynchronizedGroups"):
                if group in self._paths:
                    folders.append(self._paths[group])
                    left_out.update(self._exceptions(self._paths[group], held, id_))
            taken = {path for folder, path in added.get(id_, ()) if folder not in folders}
            files |= taken
            sources.update(filter(has_compiled_suffix, taken))
            name = str(target.get("name", ""))
            settings = list(self._built_with(target, shared, name))
            headers = dict.fromkeys(filter(None, map(self._bridging, settings)))
            called = dict.fromkeys(filter(None, map(_module_name, settings)))
            yield XcodeTarget(
                name,
                frozenset(files),
                tuple(folders),
                frozenset(left_out),
                tuple(headers),
                tuple(called) or (name,),
                "test" in str(target.get("productType", "")),
                id_,
                target.get("isa") == "PBXNativeTarget",
                frozenset(sources),
                frozenset(self._depends_on(target)) & target_ids,
            )

    def _phase_files(self, phase: Mapping[str, Any]) -> set[str]:
        return {
            path
            for _, entry in self._listed(phase, "files")
            if (path := self._paths.get(str(entry.get("fileRef")))) is not None
        }

    def _depends_on(self, target: Mapping[str, Any]) -> Iterator[str]:
        for _, dependency in self._listed(target, "dependencies"):
            if dependency.get("isa") != "PBXTargetDependency":
                continue
            named = {str(dependency["target"])} if "target" in dependency else set()
            proxy = self._objects.get(str(dependency.get("targetProxy")))
            if proxy is not None:
                if proxy.get("containerPortal") != self._root_id:
                    continue
                named.add(str(proxy.get("remoteGlobalIDString")))
            if len(named) == 1:
                yield from named

    def _added(self) -> dict[str, list[tuple[str, str]]]:
        """The files each target takes out of a folder of another one, with the folder: the
        exceptions of a target that does not own the folder are those it has."""
        found: dict[str, list[tuple[str, str]]] = {}
        for id_, group in self._objects.items():
            folder = self._paths.get(id_)
            for _, held in self._listed(group, "exceptions") if folder is not None else ():
                files = held.get("membershipExceptions") or ()
                pairs = [(folder, joined(folder, str(path))) for path in files]
                found.setdefault(str(held.get("target")), []).extend(pairs)
        return found

    def _exceptions(self, folder: str, group: Mapping[str, Any], target: str) -> Iterator[str]:
        for _, held in self._listed(group, "exceptions"):
            if held.get("target") == target:
                for path in held.get("membershipExceptions") or ():
                    yield joined(folder, str(path))

    # -- Settings ----------------------------------------------------------

    def _settings(self, held: Mapping[str, Any]) -> dict[str, dict[str, str]]:
        """The settings of a target or of the project by the name of the configuration."""
        made: dict[str, dict[str, str]] = {}
        listed = self._objects.get(str(held.get("buildConfigurationList")), {})
        for _, config in self._listed(listed, "buildConfigurations"):
            base = self._base(config)
            found = read_xcconfig(base, self._read) if base is not None else {}
            own = config.get("buildSettings")
            for key, value in own.items() if isinstance(own, dict) else ():
                if isinstance(value, str):
                    found[key.partition("[")[0]] = value
            made[str(config.get("name"))] = found
        return made

    def _base(self, config: Mapping[str, Any]) -> str | None:
        """The ``.xcconfig`` file behind *config*: a file of the project, or one in a folder
        that the project takes in as it is."""
        inside = config.get("baseConfigurationReferenceRelativePath")
        folder = self._paths.get(str(config.get("baseConfigurationReferenceAnchor")))
        if folder is not None and isinstance(inside, str):
            return joined(folder, inside)
        return self._paths.get(str(config.get("baseConfigurationReference")))

    def _built_with(
        self, target: Mapping[str, Any], shared: Mapping[str, dict[str, str]], name: str
    ) -> Iterator[dict[str, str]]:
        """The settings of *target* in each of its configurations."""
        for config, own in self._settings(target).items():
            named = {"TARGET_NAME": name, "TARGETNAME": name, "PRODUCT_NAME": name}
            yield {**named, **shared.get(config, {}), **own, **self._given}

    def _bridging(self, settings: Mapping[str, str]) -> str | None:
        header = _filled(settings.get(BRIDGING_HEADER, ""), settings)
        return joined(self._folder, header) if header else None


def _module_name(settings: Mapping[str, str]) -> str | None:
    return _filled(settings.get("PRODUCT_MODULE_NAME") or settings["PRODUCT_NAME"], settings)


def _filled(written: str, settings: Mapping[str, str]) -> str | None:
    """*written* with its variables put in, None where one is not known."""
    for _ in range(_MAX_DEPTH):
        if "$" not in written:
            return written
        used = [one or other for one, other in _VARIABLE_RE.findall(written)]
        if not used or any(name not in settings for name in used):
            return None
        written = _VARIABLE_RE.sub(lambda m: settings[m[1] or m[2]], written)
        if len(written) > 1000:
            return None
    return None
