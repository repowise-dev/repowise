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
from repowise.core.fs_walk import PRUNED_DIRS, walk_repo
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
) -> Iterator[Entry]:
    """Jobs ``vercel.json`` and Wrangler files declare, one per cron target."""
    rows = tuple(routes)
    for path in _config_paths(graph, repo_root):
        name = PurePosixPath(path).name
        if is_excluded_execution_path(path, is_test=graph.nodes.get(path, {}).get("is_test")):
            continue
        if name == _VERCEL:
            yield from _vercel_jobs(path, graph, rows, read)
        else:
            yield from _wrangler_jobs(path, graph, read, toml=name == _WRANGLER_TOML)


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
    config: str, graph: Any, routes: tuple[Route, ...], read: LineReader
) -> Iterator[Entry]:
    lines = read(config)
    data = load_json_config("\n".join(lines))
    crons = data.get("crons") if isinstance(data, dict) else None
    if not isinstance(crons, list):
        return
    folder = posixpath.dirname(config)
    local = [r for r in routes if _inside(r.file_path, folder)]
    at = 0
    for item in crons:
        if not isinstance(item, dict):
            continue
        target, schedule = item.get("path"), item.get("schedule")
        if (
            not isinstance(target, str)
            or not target
            or not isinstance(schedule, str)
            or not schedule
        ):
            continue
        matches = [r for r in local if r.path == target and r.method.upper() in _GET_METHODS]
        if len(matches) != 1:
            continue
        route = matches[0]
        node = route.handler_symbol_id if route.handler_symbol_id in graph else route.file_path
        if node not in graph:
            continue
        found = _next_line(lines, json.dumps(target, ensure_ascii=False), at)
        if not found:
            found = _next_line(lines, target, 0)
        if found:
            at = found
        source = f"{config}:{found}" if found else config
        yield Entry(
            node,
            JOB,
            schedule,
            source,
            file=route.file_path,
            line=route.line,
        )


def _wrangler_jobs(config: str, graph: Any, read: LineReader, *, toml: bool) -> Iterator[Entry]:
    lines = read(config)
    text = "\n".join(lines)
    data = parse_toml_or_none(text) if toml else load_json_config(text)
    if not isinstance(data, dict):
        return
    main = data.get("main")
    triggers = data.get("triggers")
    crons = triggers.get("crons") if isinstance(triggers, dict) else None
    if not isinstance(main, str) or not main.strip() or not isinstance(crons, list):
        return
    target = _main_path(posixpath.dirname(config), main)
    if target is None:
        return
    node = make_symbol_id(target, "scheduled")
    if node not in graph or graph.nodes.get(node, {}).get("node_type") != "symbol":
        return
    # The line holding the crons list; a cron string is declared after it.
    start = next((i for i, line in enumerate(lines) if "crons" in line), 0)
    at = start
    for cron in crons:
        if not isinstance(cron, str) or not cron.strip():
            continue
        found = _next_line(lines, cron, at)
        if not found:
            found = _next_line(lines, cron, 0)
        if found:
            at = found
        source = f"{config}:{found}" if found else config
        yield Entry(node, JOB, cron, source)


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


def _next_line(lines: list[str], value: str, start: int) -> int:
    """1-based line of the first *value* at or after line index *start*, else 0."""
    for i in range(max(start, 0), len(lines)):
        if value in lines[i]:
            return i + 1
    return 0
