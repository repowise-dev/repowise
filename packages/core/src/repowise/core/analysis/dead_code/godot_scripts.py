"""What Godot runs or loads without a line of the project naming it."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from ...ingestion.languages.godot_project import project_folder_of

_MAIN_LOOP = frozenset({"_initialize", "_finalize", "_idle", "_iteration"})
#: What the engine calls on the object it makes of a script that is run, not attached,
#: by the engine class the script extends. ``_idle`` and ``_iteration`` are Godot 3's.
_RUN_BY_ENGINE: Mapping[str, frozenset[str]] = {
    "MainLoop": _MAIN_LOOP,
    "SceneTree": _MAIN_LOOP,
    "EditorScript": frozenset({"_run"}),
}

# ``load(path)``, ``load(DIR + name)``, ``ResourceLoader.load("res://%s.gd" % name)``: a
# path that is not one whole literal. Not ``config.load(path)``, another object's method.
_COMPUTED_LOAD_RE = re.compile(
    rb"""(?:(?<![\w.])(?<!func )|\bResourceLoader\s*\.\s*)load(?:_threaded_request)?"""
    rb"""\(\s*(?!["'][^"'\n]*["']\s*[,)])[^\s)]"""
)


def run_by_engine(name: str, parsed: Any) -> bool:
    """Whether the engine calls the function *name* of the script *parsed*."""
    return any(
        name in _RUN_BY_ENGINE.get(relation.parent_name, ())
        for relation in getattr(parsed, "heritage", None) or ()
    )


def computed_loads(
    paths: Iterable[str], source_map: Mapping[str, bytes]
) -> tuple[set[str], set[str]]:
    """The scripts that load a path they compute, and the folders of all scripts of their
    projects, as :class:`~pathlib.Path` writes them.

    Such a load reaches any script of its project, and which ones is not guessed. It may
    as well load an icon: the text does not say, and a doubt only lowers a finding.
    """
    paths = list(paths)
    scripts = [path for path in paths if path.endswith(".gd")]
    loaders = {path for path in scripts if _COMPUTED_LOAD_RE.search(source_map.get(path, b""))}
    folder_of = project_folder_of(paths)
    loading = {folder_of(path) for path in loaders}
    return loaders, {str(Path(path).parent) for path in scripts if folder_of(path) in loading}
