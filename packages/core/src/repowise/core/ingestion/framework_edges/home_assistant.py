"""Home Assistant integration modules loaded by convention, with no import naming them.

An integration is a package with a ``manifest.json`` that has a ``domain`` key.
Home Assistant imports ``<integration>/<platform>.py`` for each platform the
integration's ``PLATFORMS`` list names (``Platform.SENSOR`` or ``"sensor"``), and
imports ``config_flow.py`` when the manifest sets ``config_flow`` to true.

A module found that way is marked a reachability root; no edge is added.

Ceilings: ``PLATFORMS`` is read from the integration's ``__init__.py`` or
``const.py`` only when it is a literal list, tuple or set. A list built at runtime
is not guessed, so its platforms stay to the usual checks.
"""

from __future__ import annotations

import ast
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from repowise.core.config_text import load_json

from ...pyparse import parse_python
from ..source_text import source_bytes
from .base import DetectionContext, FrameworkHandler

if TYPE_CHECKING:
    import networkx as nx

    from ..resolvers import ResolverContext

_MANIFEST = "manifest.json"
_PLATFORMS = "PLATFORMS"
_PLATFORM_SOURCES = ("__init__.py", "const.py")
_CONFIG_FLOW = "config_flow"
_PARSE_ERRORS = (SyntaxError, ValueError, RecursionError)


def _platform_name(node: ast.expr) -> str | None:
    """``"sensor"`` for ``Platform.SENSOR`` or ``"sensor"``; None for anything else."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "Platform"
    ):
        return node.attr.lower()
    return None


def platform_names(tree: ast.Module) -> list[str] | None:
    """The platforms a module-level literal ``PLATFORMS`` names, or None when it has none."""
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            targets, value = stmt.targets, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            targets, value = [stmt.target], stmt.value
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == _PLATFORMS for t in targets):
            continue
        if not isinstance(value, ast.List | ast.Tuple | ast.Set):
            return None
        return [name for elt in value.elts if (name := _platform_name(elt)) is not None]
    return None


def _manifest(init_abs_path: str) -> dict[str, Any] | None:
    try:
        path = Path(init_abs_path).parent / _MANIFEST
        data = load_json(path.read_text(encoding="utf-8"), path)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("domain"), str):
        return None
    return data


def _platforms(
    package: PurePosixPath, parsed_files: dict[str, Any], source_map: dict[str, bytes]
) -> list[str]:
    for name in _PLATFORM_SOURCES:
        parsed = parsed_files.get(str(package / name))
        if parsed is None:
            continue
        blob = source_bytes(str(package / name), parsed.file_info.abs_path, source_map)
        if _PLATFORMS.encode() not in blob:
            continue
        try:
            names = platform_names(parse_python(blob))
        except _PARSE_ERRORS:
            continue
        if names is not None:
            return names
    return []


def integration_roots(
    parsed_files: dict[str, Any], path_set: set[str], source_map: dict[str, bytes]
) -> set[str]:
    """The platform modules and config flows production integrations load."""
    from repowise.core.code_origin import path_origin

    roots: set[str] = set()
    for path, parsed in parsed_files.items():
        if path not in path_set or PurePosixPath(path).name != "__init__.py":
            continue
        package = PurePosixPath(path).parent
        if path_origin(str(package / _MANIFEST)) != "production":
            continue
        manifest = _manifest(parsed.file_info.abs_path)
        if manifest is None:
            continue
        modules = _platforms(package, parsed_files, source_map)
        if manifest.get(_CONFIG_FLOW) is True:
            modules.append(_CONFIG_FLOW)
        for module in modules:
            for candidate in (package / f"{module}.py", package / module / "__init__.py"):
                if str(candidate) in path_set:
                    roots.add(str(candidate))
    return roots


class _HomeAssistantRootsHandler:
    """Marks the platform modules and config flow an integration loads; adds no edges."""

    def detect(self, dctx: DetectionContext) -> bool:
        return any(
            p.file_info.language == "python" and PurePosixPath(path).name == "__init__.py"
            for path, p in dctx.parsed_files.items()
        )

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        for path in integration_roots(parsed_files, path_set, ctx.source_map or {}):
            node = graph.nodes.get(path)
            if node is not None:
                node["is_reachability_root"] = True
        return 0


HANDLERS: list[FrameworkHandler] = [_HomeAssistantRootsHandler()]
