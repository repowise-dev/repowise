"""Scheduled jobs hosting files declare for code the graph holds.

``vercel.json`` crons name a route of the project they sit in and a schedule.
Wrangler files name their worker's ``main`` and the ``crons`` its ``scheduled``
handler runs on. A declaration joins only when its target is unambiguous:
exactly one GET route with that path in the same project, or one ``scheduled``
symbol in the file ``main`` names. Nothing is guessed.
"""

from __future__ import annotations

import json
import posixpath
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from repowise.core.analysis.execution_graph import is_excluded_execution_path
from repowise.core.build_units.services import NO_SERVICES, RepoServices
from repowise.core.fs_walk import PRUNED_DIRS, walk_repo
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.symbol_identity import make_symbol_id
from repowise.core.ingestion.workspace_members import parse_toml_or_none
from repowise.core.workspace.service_names.json_config import load_json_config

from .model import JOB, Entry
from .source import LineReader, file_paths

if TYPE_CHECKING:
    from repowise.core.workspace.repo_routes import Route

_VERCEL = "vercel.json"
_WRANGLER_TOML = "wrangler.toml"
_WRANGLER_JSON = "wrangler.jsonc"
_WRANGLER = frozenset({_WRANGLER_TOML, _WRANGLER_JSON})
_GET_METHODS = frozenset({"GET", "*"})


def scheduled_jobs(
    graph: Any,
    routes: Iterable[Route],
    read: LineReader,
    repo_root: Path | str | None = None,
    services: RepoServices = NO_SERVICES,
) -> Iterator[Entry]:
    """Jobs ``vercel.json`` and Wrangler files declare, one per cron target."""
    rows = tuple(routes)
    configs = _config_paths(graph, repo_root)
    # Every project boundary, also of hosting files left out of the list, owns its routes.
    boundaries = _project_folders(configs, services)
    paths = [
        path
        for path in configs
        if not is_excluded_execution_path(path, is_test=graph.nodes.get(path, {}).get("is_test"))
    ]
    for path in paths:
        name = PurePosixPath(path).name
        if name == _VERCEL:
            yield from _vercel_jobs(path, graph, rows, read, boundaries)
        else:
            yield from _wrangler_jobs(path, graph, read, toml=name == _WRANGLER_TOML)


def _project_folders(configs: list[str], services: RepoServices) -> frozenset[str]:
    """Folders that root a project: each ``vercel.json`` folder and each service."""
    folders = {
        posixpath.dirname(path) for path in configs if PurePosixPath(path).name == _VERCEL
    }
    for path in services.paths:
        folders.add(posixpath.dirname(path) if REGISTRY.is_package_manifest(path) else path)
    return frozenset(folders)


def _config_paths(graph: Any, repo_root: Path | str | None) -> list[str]:
    """The hosting files in the index, plus ``wrangler.jsonc`` from disk.

    ``.jsonc`` has no ingestion language, so the graph never holds it.
    """
    paths = {
        path for path in file_paths(graph) if PurePosixPath(path).name in {_VERCEL, *_WRANGLER}
    }
    if repo_root:
        root = Path(repo_root)
        for dirpath, _dirs, filenames in walk_repo(root, prune_dirs=PRUNED_DIRS):
            if _WRANGLER_JSON in filenames:
                paths.add((Path(dirpath) / _WRANGLER_JSON).relative_to(root).as_posix())
    return sorted(paths)


def _vercel_jobs(
    config: str,
    graph: Any,
    routes: tuple[Route, ...],
    read: LineReader,
    owners: frozenset[str],
) -> Iterator[Entry]:
    lines = read(config)
    crons = _json_crons(load_json_config("\n".join(lines)))
    folder = posixpath.dirname(config)
    # A route belongs to the deepest project whose ``vercel.json`` contains it.
    local = [r for r in routes if _vercel_owner(r.file_path, owners) == folder]
    at = 0
    for item in crons:
        pair = _cron_pair(item, "path", "schedule")
        if pair is None:
            continue
        target, schedule = pair
        route = _unique_get_route(local, target)
        if route is None:
            continue
        node = _route_node(graph, route)
        if node is None:
            continue
        found, at = _locate(lines, json.dumps(target, ensure_ascii=False), target, at)
        source = f"{config}:{found}" if found else config
        yield Entry(node, JOB, schedule, source, file=route.file_path, line=route.line)


def _json_crons(data: Any) -> list[Any]:
    if not isinstance(data, dict):
        return []
    crons = data.get("crons")
    return crons if isinstance(crons, list) else []


def _cron_pair(item: Any, key: str, name: str) -> tuple[str, str] | None:
    if not isinstance(item, dict):
        return None
    target, schedule = item.get(key), item.get(name)
    if not isinstance(target, str) or not target or not isinstance(schedule, str) or not schedule:
        return None
    return target, schedule


def _vercel_owner(path: str, owners: frozenset[str]) -> str | None:
    """The folder of the deepest ``vercel.json`` whose project holds *path*."""
    containing = [folder for folder in owners if _inside(path, folder)]
    return max(containing, key=len, default=None)


def _unique_get_route(routes: list[Route], target: str) -> Route | None:
    matches = [r for r in routes if r.path == target and r.method.upper() in _GET_METHODS]
    return matches[0] if len(matches) == 1 else None


def _route_node(graph: Any, route: Route) -> str | None:
    node = route.handler_symbol_id if route.handler_symbol_id in graph else route.file_path
    return node if node in graph else None


def _wrangler_jobs(config: str, graph: Any, read: LineReader, *, toml: bool) -> Iterator[Entry]:
    lines = read(config)
    text = "\n".join(lines)
    data = parse_toml_or_none(text, config) if toml else load_json_config(text)
    settings = _wrangler_settings(data)
    if settings is None:
        return
    main, crons = settings
    target = _main_path(posixpath.dirname(config), main)
    if target is None:
        return
    node = _scheduled_node(graph, target)
    if node is None:
        return
    # The line holding the crons list; a cron string is declared after it.
    at = next((i for i, line in enumerate(lines) if "crons" in line), 0)
    for cron in crons:
        if not isinstance(cron, str) or not cron.strip():
            continue
        found, at = _locate(lines, cron, cron, at)
        source = f"{config}:{found}" if found else config
        yield Entry(node, JOB, cron, source)


def _wrangler_settings(data: Any) -> tuple[str, list[Any]] | None:
    if not isinstance(data, dict):
        return None
    main = data.get("main")
    triggers = data.get("triggers")
    crons = triggers.get("crons") if isinstance(triggers, dict) else None
    if not isinstance(main, str) or not main.strip() or not isinstance(crons, list):
        return None
    return main, crons


def _scheduled_node(graph: Any, target: str) -> str | None:
    node = make_symbol_id(target, "scheduled")
    if node in graph and graph.nodes.get(node, {}).get("node_type") == "symbol":
        return node
    return None


def _inside(path: str, folder: str) -> bool:
    """Whether *path* belongs to the project rooted at *folder*."""
    return not folder or path == folder or path.startswith(f"{folder}/")


def _main_path(folder: str, main: str) -> str | None:
    """The worker's main file, relative to the repository root."""
    main = main.strip().replace("\\", "/")
    if not main or main.startswith("/"):
        return None
    path = posixpath.normpath(posixpath.join(folder, main))
    if path == ".." or path.startswith("../") or path.startswith("/"):
        return None
    return path


def _locate(lines: list[str], quoted: str, raw: str, at: int) -> tuple[int, int]:
    """The line of the declaration at or after *at*, and where to search next."""
    found = _next_line(lines, quoted, at) or _next_line(lines, raw, 0)
    return found, (found - 1 if found else at)


def _next_line(lines: list[str], value: str, start: int) -> int:
    """1-based line of the first *value* at or after line index *start*, else 0."""
    for i in range(max(start, 0), len(lines)):
        if value in lines[i]:
            return i + 1
    return 0
