"""The class a Bukkit, Spigot or Paper plugin starts in.

A server plugin has no ``main`` method. The server reads ``main:`` from the
module's ``plugin.yml`` (Bukkit, Spigot, Paper) or ``paper-plugin.yml`` (Paper)
and constructs that ``JavaPlugin`` subclass, so the class it names is where the
plugin begins. Dead-code analysis already keeps it live; this lists it as the
plugin's entry point.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from .android_manifest import _JVM_MAIN_SOURCE_RE

PLUGIN_DESCRIPTORS = ("plugin.yml", "paper-plugin.yml")

# A top-level ``main:`` key only: a ``main:`` indented under ``commands:`` or any
# other section is not the plugin class.
_MAIN_KEY_RE = re.compile(r"""^main[ \t]*:[ \t]*(['"]?)([\w.$]+)\1[ \t]*(?:#.*)?$""", re.MULTILINE)


def plugin_main_names(text: str) -> list[str]:
    """The class names a plugin descriptor's top-level ``main:`` gives."""
    return [m.group(2) for m in _MAIN_KEY_RE.finditer(text)]


def plugin_application_mains(repo_root: Path, paths: list[str]) -> set[str]:
    """Source files of the plugin classes production JVM modules declare.

    A module is the folder above ``src/main/java`` or ``src/main/kotlin``; its
    descriptors are ``<module>/src/main/resources/plugin.yml`` and
    ``paper-plugin.yml``. A descriptor that is not production code by
    :func:`~repowise.core.code_origin.path_origin` never counts. A name resolves
    to the source at its package path in the same module, else to the module's
    only source of that class name; a name that resolves to no file or to more
    than one is skipped.
    """
    modules: dict[str, dict[str, str]] = {}
    for path in paths:
        if m := _JVM_MAIN_SOURCE_RE.match(path):
            modules.setdefault(m.group(1) or "", {})[m.group(2)] = path
    return {
        found
        for module, sources in modules.items()
        for found in _module_plugin_mains(repo_root, module, sources)
    }


def _module_plugin_mains(repo_root: Path, module: str, sources: dict[str, str]) -> Iterator[str]:
    from repowise.core.code_origin import path_origin

    for descriptor in PLUGIN_DESCRIPTORS:
        rel = f"{module}/src/main/resources/{descriptor}".lstrip("/")
        if path_origin(rel) != "production":
            continue
        try:
            text = (repo_root / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for name in plugin_main_names(text):
            class_path = name.split("$", 1)[0].replace(".", "/")
            found = sources.get(class_path)
            if found is None:
                stem = class_path.rpartition("/")[2]
                same_name = [
                    p for rel_path, p in sources.items() if rel_path.rpartition("/")[2] == stem
                ]
                found = same_name[0] if len(same_name) == 1 else None
            if found is not None:
                yield found
