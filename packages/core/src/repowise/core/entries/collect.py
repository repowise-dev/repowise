"""One list of where a repository's code is started from, joined from facts read elsewhere.

Each kind has one source: programs from the manifests and the files ingestion
says start one, routes from the route table's rows, commands, tools and public
API from :mod:`.declared`, jobs and consumers from the declarations
:mod:`repowise.core.analysis.execution_roles` reads, pages from the files a
framework's router loads. Nothing here is guessed from the call graph, so a
repository none of them speaks for has an empty list.

Not covered: engine callbacks (nothing reads them yet), and jobs and consumers
outside Python and TypeScript/JavaScript.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, NamedTuple

from repowise.core.analysis.execution_graph import is_excluded_execution_path
from repowise.core.analysis.execution_roles import seed_roles
from repowise.core.build_units.services import NO_SERVICES, RepoServices, services_of_build
from repowise.core.code_origin import UNMAINTAINED_ORIGINS
from repowise.core.entry_candidacy import GLUE_STEMS, has_python_main_guard
from repowise.core.git_refs import project_name
from repowise.core.ingestion.framework_facts import ANGULAR
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.models import TS_JS_LANGUAGES
from repowise.core.ingestion.symbol_identity import file_of_symbol, make_symbol_id

from .declared import declared_entries, text_commands
from .model import CONSUMER, JOB, KINDS, PROGRAM, ROUTE, Entry, EntryList
from .pages import ui_pages
from .programs import manifest_programs, program_name, python_scripts
from .rules import is_test_line, is_test_symbol
from .schedules import scheduled_jobs
from .source import LineReader, file_paths, line_reader

if TYPE_CHECKING:
    from repowise.core.workspace.repo_routes import Route

# File names that say "the program" and nothing about which one.
_UNNAMED = frozenset({"main", "__main__", "program", "app", "index", "server"})
# A component is mounted by the program, whatever its file is called (``run.vue``).
_COMPONENTS = frozenset({"vue", "svelte", "astro"})
# Where one file can be a program and a module of another. Elsewhere the language says.
_MODULE_LANGUAGES = frozenset(
    {"python", "php", "typescript", "javascript", "vue", "svelte", "astro", "dart"}
)
_JS_EXPORT = re.compile(r"\s*export\b|.*\bexports\b")
# ``app.listen(80)`` at the top level and not in a one-line function, or the
# guard Node scripts run behind.
_JS_RUNS = re.compile(
    r"(?!(?:async\s+)?function\b|.*\bexports?\b.*(?:=>|\bfunction\b).*\.listen\()"
    r"[^\s/*].*\.listen\(|(?!\s*[/*]).*\brequire\.main\s*===?\s*module\b"
)
_PHP_LOADS = re.compile(r"(?!\s*(?://|\*|#)).*\b(?:require|include)(?:_once)?\b")
# ``Startup.cs`` is loaded by the ``Program.cs`` beside it.
_LIBRARY_STEMS = GLUE_STEMS | {"__init__", "Startup"}
_COMMAND_PARSERS = ("external:argparse", "external:commander")
_ROLE_KINDS = {"scheduled_job": JOB, "event_consumer": CONSUMER}


def collect_entries(
    graph: Any,
    *,
    files: Iterable[Any],
    routes: Iterable[Route],
    read: LineReader,
    repo_root: Path | str | None,
    services: RepoServices = NO_SERVICES,
    origins: Mapping[str, str] = MappingProxyType({}),
    programs: list[Entry] | None = None,
) -> EntryList:
    """Every known entry of the repository. *files* are its ``FileInfo``, *origins*
    their ``code_origin``: what is generated or vendored has no entry of ours.
    *programs* are its programs when they are known already."""

    def ours(path: str) -> bool:
        return origins.get(path) not in UNMAINTAINED_ORIGINS

    if programs is None:
        programs = _our_programs(graph, files, read, repo_root, services, origins)
    started = {e.node for e in programs}
    named = {e.file for e in programs if e.source != e.file}
    program = program_name(repo_root, graph)
    routes = tuple(routes)
    found = [
        *programs,
        *_routes(graph, routes),
        *(
            e
            for e in declared_entries(graph, read, program, python_scripts(repo_root), named)
            if e.node not in started
        ),
        *text_commands(_command_files(graph), read, program, named),
        *_seeded(graph),
        *scheduled_jobs(graph, routes, read, repo_root=repo_root, services=services),
        *(e for e in ui_pages(graph, services) if not _excluded(graph, e.node)),
    ]
    unique: dict[tuple[Any, ...], Entry] = {}
    for entry in found:
        # A route or scheduled job is where its server or hosting file declares it,
        # also when its function is generated. Seeded jobs carry a bare path.
        declared_in = _declared_in(entry)
        if ours(file_of_symbol(declared_in)) and not is_test_symbol(graph, entry.node):
            placed = _placed(graph, entry, services)
            # With no known function two declarations share the file, not the line.
            key = (entry.kind, entry.name, entry.node, placed.line, placed.program)
            unique.setdefault(key, placed)
    entries = sorted(unique.values(), key=_order)
    return EntryList(tuple(entries), dict(Counter(e.kind for e in entries)))


def _declared_in(entry: Entry) -> str:
    """The file that declares *entry*, when its source names one."""
    if entry.kind == ROUTE:
        return entry.source.rpartition(":")[0]
    if entry.kind == JOB:
        return entry.source.rpartition(":")[0] or entry.source
    return entry.node


def _order(entry: Entry) -> tuple[Any, ...]:
    return (
        KINDS.index(entry.kind),
        entry.program or "",
        entry.name,
        entry.file,
        entry.line or 0,
        entry.node,
    )


def _placed(graph: Any, entry: Entry, services: RepoServices) -> Entry:
    """*entry* with its file, line and service."""
    attrs = graph.nodes.get(entry.node, {}) if entry.node in graph else {}
    if attrs.get("node_type") == "symbol":
        file, line = attrs.get("file_path") or file_of_symbol(entry.node), attrs.get("start_line")
    elif entry.kind == JOB and entry.file:
        file, line = entry.file, entry.line
    else:
        file, _, at = entry.source.rpartition(":")
        file, line = (file, int(at)) if at.isdigit() else (entry.source or entry.node, None)
        if entry.kind == PROGRAM:
            file, line = entry.node, None
    # A route is its server's, also when another service's code holds the handler.
    program = entry.program if entry.kind == ROUTE else services.service_of(file)
    return replace(entry, file=file, line=line or None, program=program)


def _excluded(graph: Any, path: str) -> bool:
    return is_excluded_execution_path(path, is_test=graph.nodes.get(path, {}).get("is_test"))


# -- programs ------------------------------------------------------------------


def _our_programs(
    graph: Any,
    files: Iterable[Any],
    read: LineReader,
    repo_root: Path | str | None,
    services: RepoServices,
    origins: Mapping[str, str],
) -> list[Entry]:
    # Left out before the names are given: the program they tell apart may be ours.
    own = [
        f for f in files if not f.is_entry_point or origins.get(f.path) not in UNMAINTAINED_ORIGINS
    ]
    return list(_programs(graph, own, read, repo_root, services))


def _programs(
    graph: Any,
    files: list[Any],
    read: LineReader,
    repo_root: Path | str | None,
    services: RepoServices,
) -> Iterator[Entry]:
    """The commands the manifests install, then the other files that start a program."""
    paths = {f.path for f in files}
    installed: set[str] = set()
    if repo_root:
        for p in manifest_programs(repo_root, _manifest_folders(services), paths):
            node = make_symbol_id(p.path, p.function) if p.function else ""
            if node not in graph:  # imported there from another file, or not named
                node = p.path if p.function else _main_of(graph, p.path)
            installed.add(p.path)
            yield Entry(node, PROGRAM, p.name, p.manifest, file=p.path)
    started = _one_each(
        graph,
        {f.path: f.language for f in files if _starts_a_program(graph, f, read)},
        installed,
        services,
        read,
    )
    for path, name in _names(graph, started, services, repo_root):
        yield Entry(_main_of(graph, path), PROGRAM, name, path, file=path)


def _names(
    graph: Any, started: Collection[str], services: RepoServices, repo_root: Path | str | None
) -> Iterator[tuple[str, str]]:
    """Each program of *started* and what tells it from the others."""
    # A script beside other code says nothing about its service; a ``main`` does.
    mains = {p for p in started if PurePosixPath(p).stem.lower() in _UNNAMED}
    speaking = {
        p for p in started if p in mains or graph.nodes[p].get("language") not in _MODULE_LANGUAGES
    }
    beside = Counter(services.service_of(path) for path in speaking)
    same_name = Counter((services.service_of(p), PurePosixPath(p).name) for p in started)
    for path in started:
        service = services.service_of(path)
        if same_name[service, (own := PurePosixPath(path).name)] > 1:
            own = path.removeprefix(f"{service}/") if service else path
        at_root = path in mains and str(PurePosixPath(path).parent) == (service or ".")
        whole = at_root or (path in speaking and beside[service] == 1)
        yield path, _program_name(path, whole, services, repo_root) or own


def _manifest_folders(services: RepoServices) -> list[str]:
    folders = {
        str(PurePosixPath(m).parent) if "/" in m else "" for m in services.manifests.values() if m
    }
    return sorted(
        {"", *folders, *(p for p in services.paths if not REGISTRY.is_package_manifest(p))}
    )


def _starts_a_program(graph: Any, info: Any, read: LineReader) -> bool:
    """A code file ingestion flagged as a start, and not a library's front or a
    file a web framework loads (its server is the program, not the file). What the
    Angular build is pointed at is the browser application's own ``main``."""
    node = graph.nodes.get(info.path, {}) if info.path in graph else {}
    if not (info.is_entry_point and node.get("is_entry_point")) or _excluded(graph, info.path):
        return False
    spec = REGISTRY.get(info.language)
    if spec is None or not spec.is_code or spec.is_infra or info.language in _COMPONENTS:
        return False
    if PurePosixPath(info.path).stem in _LIBRARY_STEMS and not (
        info.is_application_main or _is_run_index(info, read)
    ):
        return False
    return info.language not in _MODULE_LANGUAGES or not any(
        source.startswith("framework:") and source != ANGULAR.anchor
        for source in graph.predecessors(info.path)
    )


def _is_run_index(info: Any, read: LineReader) -> bool:
    """Whether an ``index`` file is run and not only loaded. PHP's front controller
    loads the application; a script gives its importers nothing, or serves."""
    if info.language == "php":
        return any(map(_PHP_LOADS.match, read(info.path)))
    if info.language not in TS_JS_LANGUAGES:
        return False
    lines = read(info.path)
    if not any(map(str.strip, lines)):  # empty, or no longer there
        return False
    return any(map(_JS_RUNS.match, lines)) or not any(map(_JS_EXPORT.match, lines))


def _one_each(
    graph: Any,
    started: Mapping[str, str],
    installed: Collection[str],
    services: RepoServices,
    read: LineReader,
) -> list[str]:
    """The files of *started* (``path -> language``) that are programs of their own.

    Not a command a manifest installs, listed already, not the ``python -m`` way
    into another, not a module of another that has a program's file name, and not
    a second start of one .NET project.
    """
    starts = {*started, *installed}
    fronts = {
        path
        for path in started
        if PurePosixPath(path).stem == "__main__"
        and any(target in starts and target != path for target in graph.successors(path))
    }
    starts -= fronts
    seconds = _seconds_of_a_dotnet_project(started, services)
    circles = _import_circles(graph, started)
    return sorted(
        path
        for path, language in started.items()
        if path not in installed
        and path not in fronts
        and not _is_module(graph, path, language, starts, circles.get(path, _ALONE), read)
        and path not in seconds
    )


def _seconds_of_a_dotnet_project(started: Mapping[str, str], services: RepoServices) -> set[str]:
    """A project builds one program: the platform folders of a MAUI app start the
    same one. The start kept is the one nearest the project file, a ``Program`` first."""
    by_project: dict[str, list[str]] = {}
    for path, language in started.items():
        if language in ("csharp", "razor") and (service := services.service_of(path)):
            by_project.setdefault(service, []).append(path)

    def order(path: str) -> tuple[int, bool, str]:
        return path.count("/"), not PurePosixPath(path).stem.endswith("Program"), path

    return {p for paths in by_project.values() for p in sorted(paths, key=order)[1:]}


class _Circle(NamedTuple):
    """Files that import each other in a circle."""

    files: Collection[str] = ()
    #: Whether code outside the circle imports one of them.
    is_loaded: bool = False


_ALONE = _Circle()


def _is_module(
    graph: Any,
    path: str,
    language: str,
    starts: Collection[str],
    circle: _Circle,
    read: LineReader,
) -> bool:
    """Whether *path* is imported as a part of something else, whatever its name says.

    A program's own modules may import it back, so only what is outside its
    *circle* counts. A module of a circle something else loads is a part of that,
    unless a web page loads it or it runs a server itself.
    """
    if language not in _MODULE_LANGUAGES:
        return False
    importers = _importers(graph, path, circle.files)
    if language == "python":
        # A worker may import the server's ``main.py``: only another program's own module goes.
        return any(p in starts for p in importers) and not (
            has_python_main_guard("\n".join(read(path)))
        )
    if any(True for _ in importers):
        return True
    return circle.is_loaded and not (
        _a_page_loads(graph, path) or any(map(_JS_RUNS.match, read(path)))
    )


def _importers(graph: Any, path: str, circle: Collection[str]) -> Iterator[str]:
    """The code files outside *circle* that import *path*."""
    for source, _, kind in graph.in_edges(path, data="edge_type"):
        if (
            kind == "imports"
            and source != path
            and source not in circle
            and graph.nodes[source].get("language") in _MODULE_LANGUAGES
            and not _excluded(graph, source)
        ):
            yield source


def _a_page_loads(graph: Any, path: str) -> bool:
    return any(
        kind == "imports"
        and graph.nodes[source].get("language") == "html"
        and not _excluded(graph, source)
        for source, _, kind in graph.in_edges(path, data="edge_type")
    )


def _import_circles(graph: Any, paths: Collection[str]) -> dict[str, _Circle]:
    """The import circle of each of *paths* that is in one."""
    import networkx as nx  # here: the server imports this module at start-up

    imports = nx.DiGraph(
        (source, target)
        for source, target, kind in graph.edges(data="edge_type")
        if kind == "imports" and not target.startswith("external:")
    )
    circles: dict[str, _Circle] = {}
    for files in nx.strongly_connected_components(imports):
        if len(files) > 1 and (inside := files.intersection(paths)):
            loaded = any(True for path in files for _ in _importers(graph, path, files))
            circles.update(dict.fromkeys(inside, _Circle(files, loaded)))
    return circles


def _main_of(graph: Any, path: str) -> str:
    """The file's ``main`` function, or the file when its top level is the program."""
    mains = [
        node
        for node in (graph.successors(path) if path in graph else ())
        if graph.nodes[node].get("node_type") == "symbol"
        and graph.nodes[node].get("kind") in ("function", "method")
        and (graph.nodes[node].get("name") or "").lower() == "main"
        and file_of_symbol(node) == path
    ]
    return min(mains, key=lambda n: (n.count("::"), n)) if mains else path


def _program_name(
    path: str, whole: bool, services: RepoServices, repo_root: Path | str | None
) -> str:
    """The binary a program's folder names, else its service or project when it
    is that one's program (*whole*); empty when only its file tells it apart."""
    p = PurePosixPath(path)
    parts = p.parts
    # Go builds one binary from the folder, whatever the file is called.
    if len(parts) >= 3 and parts[-3] in ("cmd", "bin") and (p.stem == "main" or p.suffix == ".go"):
        return parts[-2]
    if len(parts) >= 2 and parts[-2] == "bin" and p.suffix == ".rs":
        return p.stem
    if not whole:
        return ""
    if (service := services.service_of(path)) is not None:
        return services.name_of(service)
    return project_name(repo_root) if repo_root else ""


# -- routes, jobs, consumers ------------------------------------------------------


def _routes(graph: Any, routes: Iterable[Route]) -> Iterator[Entry]:
    # In one order whether the run's rows are read or the stored ones.
    for r in sorted(routes, key=lambda r: (r.file_path, r.line, r.method, r.path)):
        node = r.handler_symbol_id if r.handler_symbol_id in graph else r.file_path
        if _is_served(graph, r.file_path) and not is_test_line(graph, r.file_path, r.line):
            # ``*`` is every method, which a caller does not type.
            name = r.path if r.method == "*" else f"{r.method} {r.path}"
            yield Entry(node, ROUTE, name, f"{r.file_path}:{r.line}", program=r.service)


def _is_served(graph: Any, path: str) -> bool:
    """Whether the program itself registers the routes of *path*: an ``example/``
    folder the server loads is a part of the server, whatever it is called."""
    return not _excluded(graph, path) or any(
        kind == "imports" and not _excluded(graph, source)
        for source, _, kind in (graph.in_edges(path, data="edge_type") if path in graph else ())
    )


def _seeded(graph: Any) -> Iterator[Entry]:
    """Jobs and consumers a declaration or a registration states."""
    seeds = seed_roles(graph)
    for role, kind in _ROLE_KINDS.items():
        for node in sorted(seeds.by_role[role] & seeds.strong):
            attrs = graph.nodes[node]
            path = attrs.get("file_path") or file_of_symbol(node)
            if not _excluded(graph, path):
                yield Entry(node, kind, attrs.get("name") or node, path)


def _command_files(graph: Any) -> list[str]:
    """The files that import a parser :func:`text_commands` reads."""
    importing = {
        source
        for module in _COMMAND_PARSERS
        if module in graph
        for source in graph.predecessors(module)
    }
    return sorted(importing.intersection(file_paths(graph)))


# -- the run --------------------------------------------------------------------


def entries_of_build(
    graph_builder: Any, parsed_files: Collection[Any], routes: Iterable[Route]
) -> EntryList:
    """:func:`collect_entries` over a built index and *routes*, once per graph and routes."""

    def collect() -> tuple[Any, EntryList]:
        inputs = _inputs(graph_builder, parsed_files)
        programs = _programs_of_build(graph_builder, parsed_files)
        # The routes ride along so the id in the key stays unique while cached.
        return routes, collect_entries(routes=routes, programs=programs, **inputs)

    return _once(graph_builder, "list", (id(routes), len(parsed_files)), collect)[1]


def program_files(graph_builder: Any, parsed_files: Collection[Any]) -> list[str]:
    """The files of the programs of a built index. Asks for no routes, so it
    answers before they are read."""
    programs = _programs_of_build(graph_builder, parsed_files)
    return list(dict.fromkeys(file_of_symbol(entry.node) for entry in programs))


def _programs_of_build(graph_builder: Any, parsed_files: Collection[Any]) -> list[Entry]:
    def collect() -> list[Entry]:
        return _our_programs(**_inputs(graph_builder, parsed_files))

    return _once(graph_builder, "programs", (len(parsed_files),), collect)


def _once(graph_builder: Any, what: str, extra: tuple[int, ...], make: Callable[[], Any]) -> Any:
    """What *make* gives, kept on the builder while its graph stays as it is."""
    if not getattr(graph_builder, "_built", False):
        return make()
    graph = graph_builder.graph()
    key = (id(graph), len(graph), graph.number_of_edges(), *extra)
    cached = graph_builder._entry_cache.get(what)
    if cached is None or cached[0] != key:
        cached = graph_builder._entry_cache[what] = (key, make())
    return cached[1]


def _inputs(graph_builder: Any, parsed_files: Collection[Any]) -> dict[str, Any]:
    """What a built index gives :func:`collect_entries`, its routes aside."""
    from repowise.core.run_origins import origins_of_build

    # The builder's own win: framework rules mark entry points on them.
    parsed: Mapping[str, Any] = {
        **{p.file_info.path: p for p in parsed_files},
        **(getattr(graph_builder, "_parsed_files", None) or {}),
    }
    # A graph read back from the store has no decorators until they are stamped back.
    if (restore := getattr(graph_builder, "restore_parse_only_attrs", None)) is not None:
        restore(parsed.values())
    root = getattr(graph_builder, "_repo_path", None)
    return {
        "graph": graph_builder.graph(),
        "files": [p.file_info for p in parsed.values()],
        "read": line_reader(root, getattr(graph_builder, "_source_map", None)),
        "repo_root": root,
        "services": services_of_build(graph_builder),
        "origins": origins_of_build(graph_builder, parsed.values()),
    }


def entries_of_run(graph_builder: Any, parsed_files: Collection[Any]) -> EntryList | None:
    """The entries of the index run in hand, before they are stored.

    None when the run holds no routes: the list would be short of them.
    """
    held = getattr(graph_builder, "held_routes", None)
    if held is None:
        return None
    return entries_of_build(graph_builder, parsed_files, held.routes)
