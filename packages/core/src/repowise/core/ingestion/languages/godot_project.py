"""What the Godot projects of a repo say: which script is a name, an autoload, a scene.

A script is a class whether or not it has a ``class_name``. The name, and an autoload's,
is known in its own project alone: one repo can hold many, and several declare a
``Player``. Two scripts of one project with the same name leave it unknown.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import NamedTuple

from ..models import ParsedFile, Symbol
from ..symbol_identity import module_symbol_id
from ..type_names import dotted_type_segments

#: The local name of the import a scene's root node runs or is made from
#: (:mod:`..lightweight_imports.godot`).
SCENE_ROOT = "."
#: The modifier of the symbol that ``class_name X`` declares.
CLASS_NAME = "class_name"
_MANIFEST = "project.godot"
_SCENE_SUFFIXES = (".tscn", ".escn")
#: A scene that inherits from another, that inherits ..., is followed this far.
_MAX_SCENES = 20


def script_class(parsed: ParsedFile) -> Symbol | None:
    """The symbol of the script's ``class_name``."""
    return next((s for s in parsed.symbols if CLASS_NAME in s.modifiers), None)


def script_symbol_id(parsed: ParsedFile) -> str:
    """The symbol that stands for the class a script is: its ``class_name``, or the file."""
    symbol = script_class(parsed)
    return symbol.id if symbol is not None else module_symbol_id(parsed.file_info.path)


def project_folder_of(paths: Iterable[str]) -> Callable[[str], str]:
    """Gives the project folder around a path, the repo's where no ``project.godot`` is."""
    folders = sorted(
        (path[: -len(_MANIFEST)] for path in paths if _is_manifest(path)),
        key=lambda folder: (-len(folder), folder),
    )
    return lambda path: next((folder for folder in folders if path.startswith(folder)), "")


class _Named(NamedTuple):
    #: By project folder and name, None where several scripts have it.
    scripts: dict[tuple[str, str], str | None]
    names: frozenset[str]


class GodotProjects:
    """The projects of the parsed files, whose imports are resolved."""

    def __init__(self, parsed_files: Mapping[str, ParsedFile]) -> None:
        self._files = parsed_files
        self._folder = project_folder_of(parsed_files)
        self._classes = self._collect_classes()
        self._autoloads = self._collect_autoloads()
        self._resources: dict[str, dict[str, str]] = {}

    def _collect_classes(self) -> _Named:
        found: dict[tuple[str, str], str | None] = {}
        for path, parsed in self._files.items():
            symbol = script_class(parsed) if parsed.file_info.language == "gdscript" else None
            if symbol is not None:
                key = (self._folder(path), symbol.name)
                found[key] = None if key in found else path
        return _Named(found, frozenset(name for _, name in found))

    def _collect_autoloads(self) -> dict[tuple[str, str], str | None]:
        return {
            (path[: -len(_MANIFEST)], binding.local_name): held.resolved_file
            for path, parsed in self._files.items()
            if _is_manifest(path)
            for held in parsed.imports
            for binding in held.bindings
        }

    # -- Names -------------------------------------------------------------

    def class_named(self, path: str, name: str) -> tuple[bool, str | None]:
        """Whether a script declares ``class_name`` *name*, and the one *path* sees."""
        if name not in self._classes.names:
            return False, None
        return True, self._classes.scripts.get((self._folder(path), name))

    def autoload(self, path: str, name: str) -> tuple[bool, str | None]:
        """Whether *name* is an autoload of the project, and the script its object runs."""
        key = (self._folder(path), name)
        if key not in self._autoloads:
            return False, None
        return True, self._runs(self._autoloads[key])

    # -- Resources ---------------------------------------------------------

    def _runs(self, target: str | None) -> str | None:
        """The script that *target* is, or that the root node of the scene *target* runs."""
        for _ in range(_MAX_SCENES):
            if target is None or target not in self._files:
                return None
            if self._files[target].file_info.language == "gdscript":
                return target
            target = next(
                (
                    held.resolved_file
                    for held in self._files[target].imports
                    if any(b.local_name == SCENE_ROOT for b in held.bindings)
                ),
                None,
            )
        return None

    def resource(self, path: str, written: str) -> tuple[str, str | None]:
        """What ``preload(written)`` in *path* gives: "script" or "scene", and the script
        it is or its root runs. "" for neither."""
        held = self._resources.get(path)
        if held is None:
            held = self._resources[path] = {
                one.module_path: one.resolved_file
                for one in self._files[path].imports
                if one.resolved_file is not None
            }
        target = held.get(written)
        if written.endswith(_SCENE_SUFFIXES) or (target or "").endswith(_SCENE_SUFFIXES):
            return "scene", self._runs(target)
        script = self._runs(target) if target is not None and target.endswith(".gd") else None
        return ("script", script) if script is not None else ("", None)

    # -- Bases -------------------------------------------------------------

    def parent_symbol(self, path: str, written: str, child: Symbol | None) -> str | None:
        """The symbol of the class ``extends`` *written* names in *path*. *child* is the
        inner class it is written on."""
        if written.startswith(("'", '"')):
            kind, script = self.resource(path, written.strip("\"'"))
            return script_symbol_id(self._files[script]) if kind == "script" and script else None
        first, *rest = dotted_type_segments(written)
        own = self._inner(path, first) if child is not None else None
        if own is not None and own.id != getattr(child, "id", None):
            return own.id if not rest else None
        _, script = self.class_named(path, first)
        if script is None or len(rest) > 1:
            return None
        if not rest:
            return script_symbol_id(self._files[script])
        inner = self._inner(script, rest[0])
        return inner.id if inner is not None else None

    def _inner(self, path: str, name: str) -> Symbol | None:
        """The class *name* that the script itself holds."""
        for symbol in self._files[path].symbols:
            if symbol.name == name and symbol.kind == "class" and symbol.parent_name is None:
                return symbol if CLASS_NAME not in symbol.modifiers else None
        return None


def _is_manifest(path: str) -> bool:
    return path == _MANIFEST or path.endswith("/" + _MANIFEST)
