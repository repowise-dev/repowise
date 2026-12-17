""".NET types a framework finds by scanning an assembly.

``modelBuilder.ApplyConfigurationsFromAssembly(...)`` makes EF Core
instantiate every ``IEntityTypeConfiguration<T>`` in the assembly;
``AddFastEndpoints()`` does the same for every ``Endpoint<,>`` and
``Validator<T>``, ``AddMediator()`` for every handler, MassTransit's
``AddConsumers(...)`` for every consumer and an NServiceBus endpoint for every
message handler. No source names the
discovered class, so the import graph sees nothing and dead code called every
one of them unused.

A type is wired here only on evidence: it derives from or implements a base
the framework discovers (read from the parser's heritage, so the name is the
declared base and not a naming convention), and a file of the type's project,
or of a project that references it, makes that framework's registration call
in code (a call in a comment or a string does not count). The edge runs from
the registering file to the type's file and names only the discovered types, so
a dead sibling type in the same file is still reported. MVC controllers are
wired by :mod:`.aspnet`.

A type a tool discovers with no call in code (EF's
``IDesignTimeDbContextFactory``, found by ``dotnet ef``) makes its file a
reachability root instead, when every top-level type in the file is one.

Ceiling: with no .NET project index (no ``.csproj`` in the repository) the
call is matched anywhere in the repository.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..resolvers.dotnet.index import get_or_build_index
from ..type_names import bare_type_name
from .base import _add_edge_if_new, read_text

if TYPE_CHECKING:
    import networkx as nx

    from ..resolvers import ResolverContext
    from .base import DetectionContext


@dataclass(frozen=True)
class _Discovery:
    """One framework: the bases it discovers and the calls that start it.

    No calls means a tool, not code, does the discovering (``dotnet ef``), so a
    file whose every top-level type derives from one of the bases is a root
    rather than an edge target.

    Bases are matched by short name: the parser's heritage drops a namespace
    qualifier, and a ``global using`` in another file can bring the namespace
    in, so neither can be checked per type. The registration call, or the
    tool's own base name, is what keeps a short name from matching at random.
    """

    bases: frozenset[str]
    calls: tuple[str, ...]


#: Base names are as the heritage records them: generic arity dropped.
_DISCOVERIES: tuple[_Discovery, ...] = (
    # EF Core design-time services, instantiated by ``dotnet ef``.
    _Discovery(
        frozenset({"IDesignTimeDbContextFactory", "IDesignTimeServices"}),
        (),
    ),
    # EF Core model configuration.
    _Discovery(frozenset({"IEntityTypeConfiguration"}), ("ApplyConfigurationsFromAssembly",)),
    # FastEndpoints: endpoints, validators, mappers, summaries, groups, processors.
    _Discovery(
        frozenset(
            {
                "Endpoint",
                "EndpointWithoutRequest",
                "Ep",
                "Validator",
                "Mapper",
                "RequestMapper",
                "ResponseMapper",
                "Summary",
                "Group",
                "SubGroup",
                "IGlobalPreProcessor",
                "IGlobalPostProcessor",
                "IPreProcessor",
                "IPostProcessor",
            }
        ),
        ("AddFastEndpoints",),
    ),
    # MediatR.
    _Discovery(
        frozenset(
            {
                "IRequestHandler",
                "INotificationHandler",
                "IStreamRequestHandler",
                "IPipelineBehavior",
                "IRequestPreProcessor",
                "IRequestPostProcessor",
                "IRequestExceptionHandler",
                "IRequestExceptionAction",
            }
        ),
        (
            "AddMediatR",
            "RegisterServicesFromAssembly",
            "RegisterServicesFromAssemblies",
            "RegisterServicesFromAssemblyContaining",
        ),
    ),
    # Mediator (source generated).
    _Discovery(
        frozenset(
            {
                "IRequestHandler",
                "ICommandHandler",
                "IQueryHandler",
                "INotificationHandler",
                "IStreamRequestHandler",
                "IStreamCommandHandler",
                "IStreamQueryHandler",
                "IPipelineBehavior",
                "IStreamPipelineBehavior",
            }
        ),
        ("AddMediator",),
    ),
    # FluentValidation assembly registration.
    _Discovery(
        frozenset({"AbstractValidator"}),
        (
            "AddValidatorsFromAssembly",
            "AddValidatorsFromAssemblies",
            "AddValidatorsFromAssemblyContaining",
            "AddFluentValidation",
        ),
    ),
    # MinimalApi.Endpoint.
    _Discovery(frozenset({"IEndpoint"}), ("AddEndpoints",)),
    # AutoMapper profiles.
    _Discovery(frozenset({"Profile"}), ("AddAutoMapper", "AddMaps")),
    # FluentMigrator: ``ConfigureRunner(rb => rb.ScanIn(assembly).For.Migrations())``.
    _Discovery(
        frozenset(
            {
                "IMigration",
                "MigrationBase",
                "Migration",
                "ForwardOnlyMigration",
                "AutoReversingMigration",
            }
        ),
        ("ScanIn",),
    ),
    # MassTransit consumers and their definitions. A ``...FromNamespaceContaining``
    # call scans one namespace; it is read as the whole project (ceiling: a
    # consumer outside that namespace is wired too, which can only hide a finding).
    _Discovery(
        frozenset({"IConsumer", "IJobConsumer", "ConsumerDefinition"}),
        ("AddConsumers", "AddConsumersFromNamespaceContaining"),
    ),
    # MassTransit routing-slip activities.
    _Discovery(
        frozenset(
            {"IActivity", "IExecuteActivity", "ActivityDefinition", "ExecuteActivityDefinition"}
        ),
        ("AddActivities", "AddActivitiesFromNamespaceContaining"),
    ),
    # MassTransit sagas and state machines.
    _Discovery(
        frozenset({"MassTransitStateMachine", "SagaDefinition", "ISaga"}),
        (
            "AddSagaStateMachines",
            "AddSagaStateMachinesFromNamespaceContaining",
            "AddSagas",
            "AddSagasFromNamespaceContaining",
        ),
    ),
    # NServiceBus: an endpoint scans every assembly it loads for these, so
    # building the endpoint (or hosting it) is the registration.
    _Discovery(
        frozenset(
            {
                "IHandleMessages",
                "IAmStartedByMessages",
                "IHandleTimeouts",
                "Saga",
                "IHandleSagaNotFound",
                "INeedInitialization",
                "Feature",
            }
        ),
        ("EndpointConfiguration", "UseNServiceBus"),
    ),
    # ABP: every module (``[DependsOn(...)] class XModule : AbpModule``) has its
    # assembly's classes registered by convention, by these markers and bases
    # (a custom repository by its ``IRepository``).
    _Discovery(
        frozenset(
            {
                "ITransientDependency",
                "IScopedDependency",
                "ISingletonDependency",
                "IRepository",
                "ApplicationService",
                "CrudAppService",
                "ReadOnlyAppService",
                "DomainService",
                "EfCoreRepository",
                "MongoDbRepository",
                "AbpController",
                "SettingDefinitionProvider",
                "PermissionDefinitionProvider",
                "FeatureDefinitionProvider",
                "IDistributedEventHandler",
                "ILocalEventHandler",
                "IDataSeedContributor",
                "AsyncBackgroundJob",
                "BackgroundJob",
                "AsyncPeriodicBackgroundWorkerBase",
                "PeriodicBackgroundWorkerBase",
                "DefaultBrandingProvider",
            }
        ),
        ("DependsOn", "DependsOnAttribute"),
    ),
)

#: A registration call. ``void AddMaps(`` and ``IServiceCollection AddMaps(``
#: declare a method: only a keyword stands before a call.
_CALL_RE = re.compile(
    r"\b(" + "|".join(sorted({c for d in _DISCOVERIES for c in d.calls})) + r")\s*[<(]"
)
#: What a declaration puts before the name: a type (``void``, ``List<T>``,
#: ``Foo[]``, ``Foo?``). A keyword that leads an expression does not count.
_DECLARING_TAIL = re.compile(r"[\w>\]?]\s*$")
_EXPRESSION_KEYWORD = re.compile(r"(?:\b(?:new|return|await)|=>)\s*$")

#: A comment or a string literal, blanked so a call written in one is not read
#: as the registration. Read from the text rather than the parsed call sites,
#: which miss a call on a member chain in top-level statements
#: (``builder.Services.AddMediator();`` in ``Program.cs``).
_COMMENT_OR_STRING = re.compile(
    # A C# 11 raw string (three or more quotes) first, so its quotes are not
    # read as an empty string followed by code.
    r'(?<!")("{3,})(?!").*?\1'
    r"""|//[^\n]*|/\*(?:.*?\*/|.*)|@"(?:[^"]|"")*"|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'""",
    re.DOTALL,
)


def code_text(text: str) -> str:
    """C# *text* with each comment and string literal blanked, line numbers kept."""
    return _COMMENT_OR_STRING.sub(lambda m: " " + "\n" * m.group().count("\n"), text)


#: A call whose name other libraries use too, and the word its file must also
#: hold: an ABP module is ``[DependsOn(...)] class XModule : AbpModule``.
_CALL_NEEDS = {"DependsOn": "AbpModule", "DependsOnAttribute": "AbpModule"}


def _calls_made(text: str | None) -> set[str]:
    """Registration calls written in *text*'s code, comments and strings excluded."""
    if not text or not _CALL_RE.search(text):
        return set()
    code = code_text(text)
    calls = {match.group(1) for match in _CALL_RE.finditer(code) if _is_call(code, match.start())}
    return {
        call
        for call in calls
        if call not in _CALL_NEEDS or re.search(rf"\b{_CALL_NEEDS[call]}\b", code)
    }


def _is_call(code: str, start: int) -> bool:
    """Whether the name at *start* is called, not declared (``void AddMaps(``)."""
    before = code[max(0, start - 64) : start]
    return not _DECLARING_TAIL.search(before) or _EXPRESSION_KEYWORD.search(before) is not None


def registered_bases(text: str) -> frozenset[str]:
    """The base types whose subclasses the registration calls in *text* load.

    For a caller that walks heritage further than the direct base wired here:
    dead code, where a validator may derive the repository's own base class and
    a host loads plugin assemblies its project does not reference.
    """
    calls = _calls_made(text)
    return frozenset(b for d in _DISCOVERIES if calls.intersection(d.calls) for b in d.bases)


class _Projects:
    """Which project holds a file, and which projects can see a project."""

    def __init__(self, index: Any | None, repo_path: Path | None) -> None:
        self._index = index
        self._root = repo_path
        self._seen_by: dict[Any, frozenset[Any]] = {}

    def of(self, path: str) -> Any | None:
        if self._index is None or self._root is None:
            return None
        project = self._index.project_for_file(self._root / path)
        return None if project is None else project.path

    def can_register(self, registrar: Any | None, owner: Any | None) -> bool:
        """Whether a call in *registrar*'s project scans *owner*'s project.

        Its own project or one it references, directly or transitively. With no
        project for either side there is no scope to check.
        """
        if registrar is None or owner is None:
            return True
        return owner in self._closure(registrar)

    def _closure(self, project: Any) -> frozenset[Any]:
        cached = self._seen_by.get(project)
        if cached is None:
            cached = self._seen_by[project] = _reachable(project, self._index.referenced_projects)
        return cached


def _reachable(start: Any, step: Any) -> frozenset[Any]:
    """*start* and everything *step* leads to from it, transitively."""
    seen, stack = {start}, [start]
    while stack:
        fresh = set(step(stack.pop())) - seen
        seen |= fresh
        stack.extend(fresh)
    return frozenset(seen)


def _registrars(
    cs_files: list[tuple[str, Any]], projects: _Projects
) -> dict[str, list[tuple[str, Any]]]:
    """Discovered base -> ``(file, project)`` of every file registering its framework."""
    by_call: dict[str, list[tuple[str, Any]]] = {}
    for path, parsed in sorted(cs_files, key=lambda item: item[0]):
        for call in _calls_made(read_text(parsed, encoding="utf-8-sig")):
            by_call.setdefault(call, []).append((path, projects.of(path)))
    out: dict[str, list[tuple[str, Any]]] = {}
    for discovery in _DISCOVERIES:
        sites = [site for call in discovery.calls for site in by_call.get(call, ())]
        for base in discovery.bases if sites else ():
            out.setdefault(base, []).extend(sites)
    return out


def _wired_types(
    cs_files: list[tuple[str, Any]],
    projects: _Projects,
    registrars: dict[str, list[tuple[str, Any]]],
) -> dict[tuple[str, str], list[str]]:
    """``(registering file, type file)`` -> the discovered types the edge names."""
    wired: dict[tuple[str, str], list[str]] = {}
    for path, parsed in cs_files:
        owner = projects.of(path)
        for relation in getattr(parsed, "heritage", ()):
            sites = registrars.get(bare_type_name(relation.parent_name), ())
            source = next((f for f, p in sites if projects.can_register(p, owner)), path)
            names = wired.setdefault((source, path), [])
            if relation.child_name not in names:
                names.append(relation.child_name)
    return wired


def _add_discovery_edges(
    graph: nx.DiGraph, parsed_files: dict[str, Any], ctx: ResolverContext, path_set: set[str]
) -> int:
    cs_files = [
        (path, parsed)
        for path, parsed in parsed_files.items()
        if parsed.file_info.language == "csharp" and path in path_set
    ]
    _mark_tool_roots(graph, cs_files)
    projects = _Projects(get_or_build_index(ctx), ctx.repo_path)
    registrars = _registrars(cs_files, projects)
    if not registrars:
        return 0
    wired = _wired_types(cs_files, projects, registrars)
    # A type with no registrar in scope maps to its own file, which adds nothing.
    return sum(_add_edge_if_new(graph, src, dst, names) for (src, dst), names in wired.items())


_TYPE_KINDS = frozenset({"class", "struct", "record"})


_TOOL_BASES = frozenset(b for d in _DISCOVERIES if not d.calls for b in d.bases)


def _is_tool_root(parsed: Any) -> bool:
    """Whether every top-level type of *parsed* is one a tool discovers."""
    modules = {s.name for s in parsed.symbols if s.kind == "module"}
    types = {
        s.name
        for s in parsed.symbols
        if s.kind in _TYPE_KINDS and (not s.parent_name or s.parent_name in modules)
    }
    found = {
        r.child_name
        for r in getattr(parsed, "heritage", ())
        if bare_type_name(r.parent_name) in _TOOL_BASES
    }
    return bool(types) and types <= found


def _mark_tool_roots(graph: nx.DiGraph, cs_files: list[tuple[str, Any]]) -> None:
    for path, parsed in cs_files:
        if path in graph and _is_tool_root(parsed):
            graph.nodes[path]["is_reachability_root"] = True


class _AssemblyScanHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return any(p.file_info.language == "csharp" for p in dctx.parsed_files.values())

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_discovery_edges(graph, parsed_files, ctx, path_set)


HANDLERS = [_AssemblyScanHandler()]
