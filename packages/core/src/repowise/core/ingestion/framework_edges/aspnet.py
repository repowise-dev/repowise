"""ASP.NET / .NET framework edges.

Split out of ``framework_edges.py`` (PR 3.5) — behaviour-preserving move.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..framework_routes import aspnet_routes
from ..resolvers import ResolverContext
from .base import (
    DetectionContext,
    FrameworkHandler,
    _add_edge_if_new,
    read_text,
)

if TYPE_CHECKING:
    import networkx as nx


# A class becomes a controller when it is annotated [ApiController] OR its
# class name ends in "Controller" (the MVC discovery convention). The first
# is preferred — it produces zero false positives.
_ASPNET_CONTROLLER_ATTR_RE = re.compile(r"\[\s*ApiController\b")
_ASPNET_USE_MIDDLEWARE_RE = re.compile(r"\.\s*UseMiddleware\s*<\s*(\w+)")
_DBCONTEXT_DECL_RE = re.compile(r"class\s+\w+\s*:\s*[\w.<>,\s]*\bDbContext\b")
_DBSET_RE = re.compile(r"\bDbSet\s*<\s*([A-Z]\w*)\s*>")


def _has_aspnet_imports(parsed_files: dict[str, Any]) -> bool:
    """True if any parsed file imports Microsoft.AspNetCore.* — cheap signal."""
    for parsed in parsed_files.values():
        if parsed.file_info.language != "csharp":
            continue
        for imp in parsed.imports:
            if imp.module_path.startswith("Microsoft.AspNetCore"):
                return True
    return False


class _ProjectScope:
    """Resolves C# files to owning .csproj projects and transitive ProjectReferences."""

    def __init__(self, index: Any, parsed_files: dict[str, Any]) -> None:
        self._index = index
        self._parsed_files = parsed_files
        self._reachable_cache: dict[Path, set[Path]] = {}

    def project_of(self, rel_path: str) -> Path | None:
        if self._index is None:
            return None
        parsed = self._parsed_files.get(rel_path)
        if parsed is None or not parsed.file_info.abs_path:
            return None
        try:
            resolved = Path(parsed.file_info.abs_path).resolve()
        except OSError:
            resolved = Path(parsed.file_info.abs_path)
        return self._index.file_to_project.get(resolved)

    def __call__(self, entry_path: str) -> set[Path] | None:
        proj = self.project_of(entry_path)
        if proj is None:
            return None
        cached = self._reachable_cache.get(proj)
        if cached is not None:
            return cached
        seen: set[Path] = {proj}
        stack = [proj]
        while stack:
            cur = stack.pop()
            for dep in self._index.referenced_projects(cur):
                if dep not in seen:
                    seen.add(dep)
                    stack.append(dep)
        self._reachable_cache[proj] = seen
        return seen


def _project_scope(ctx: ResolverContext | None, parsed_files: dict[str, Any]) -> _ProjectScope:
    if ctx is None:
        return _ProjectScope(None, parsed_files)
    from ..resolvers.dotnet import get_or_build_index

    index = get_or_build_index(ctx)
    return _ProjectScope(index, parsed_files)


def _add_aspnet_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    path_set: set[str],
    ctx: ResolverContext | None = None,
) -> int:
    """Add edges representing ASP.NET wiring.

    Three independent signal sources are merged:

    1. Application entry point (``Program.cs``/``Startup.cs``) → every
       controller file. ``MapControllers()`` is the discovery anchor;
       individual controllers are not statically referenced from
       ``Program.cs`` but the framework wires them at runtime.

    2. Application entry point → handler files for any ``app.MapGet(...)``
       / ``MapPost(...)`` minimal API call. We can't resolve the handler
       expression statically, so we approximate by linking to every file
       whose class is named in the handler argument (heuristic only).

    3. ``DbContext`` subclasses → files declaring the entity types named
       in their ``DbSet<T>`` properties. This surfaces EF Core's implicit
       persistence model wiring that no static import edge captures.

    Returns the number of edges added.
    """
    count = 0
    cs_files = [
        (path, parsed)
        for path, parsed in parsed_files.items()
        if parsed.file_info.language == "csharp" and path in path_set
    ]
    if not cs_files:
        return 0

    # ---- 1. Discover controllers and entry points ----
    controllers: list[str] = []
    entry_points: list[str] = []
    dbcontext_files: list[tuple[str, str]] = []  # (path, source)
    type_decl_to_file: dict[str, str] = {}  # ClassName -> defining file path

    for path, parsed in cs_files:
        # Index every named class/struct/record this file declares so the
        # DbSet<T> step can resolve targets without re-parsing.
        for sym in parsed.symbols:
            if sym.kind in ("class", "struct", "record"):
                # Last-write wins is fine — duplicates are rare in well-formed code.
                type_decl_to_file[sym.name] = path

        text = read_text(parsed, encoding="utf-8-sig")
        if not text:
            continue
        if _ASPNET_CONTROLLER_ATTR_RE.search(text) or path.endswith("Controller.cs"):
            controllers.append(path)
        name = Path(path).name
        if name in ("Program.cs", "Startup.cs"):
            entry_points.append(path)
        if _DBCONTEXT_DECL_RE.search(text):
            dbcontext_files.append((path, text))

    # ---- 2. Entry point → controllers (MapControllers / UseEndpoints) ----
    project_scope = _project_scope(ctx, parsed_files)
    controller_projects = {ctrl: project_scope.project_of(ctrl) for ctrl in controllers}
    for entry in entry_points:
        allowed_projects = project_scope(entry)
        for ctrl in controllers:
            if ctrl == entry:
                continue
            if allowed_projects is not None:
                ctrl_proj = controller_projects[ctrl]
                if ctrl_proj is not None and ctrl_proj not in allowed_projects:
                    continue
            if _add_edge_if_new(graph, entry, ctrl):
                count += 1

    # ---- 3. Entry point → file containing handler class referenced in MapXxx ----
    for entry in entry_points:
        text = read_text(parsed_files[entry], encoding="utf-8-sig")
        if not text:
            continue
        for route in aspnet_routes(text):
            if not route.handler:
                continue  # an inline lambda names no type to link to
            # The leading segment of `OrderHandlers.GetOrder` is the declaring
            # type; the contract consumer reads the trailing one instead.
            target = type_decl_to_file.get(route.handler.split(".")[0])
            if target and target in path_set and _add_edge_if_new(graph, entry, target):
                count += 1

    # ---- 4. UseMiddleware<T>() ----
    middleware_re = _ASPNET_USE_MIDDLEWARE_RE
    for entry in entry_points:
        text = read_text(parsed_files[entry], encoding="utf-8-sig")
        if not text:
            continue
        for match in middleware_re.finditer(text):
            target = type_decl_to_file.get(match.group(1))
            if target and target in path_set and _add_edge_if_new(graph, entry, target):
                count += 1

    # ---- 5. DbContext → DbSet<T> entity files ----
    for db_path, db_text in dbcontext_files:
        for match in _DBSET_RE.finditer(db_text):
            entity = match.group(1)
            target = type_decl_to_file.get(entity)
            if target and target in path_set and _add_edge_if_new(graph, db_path, target):
                count += 1

    # NOTE: host-builder extension-method scanning (``app.MapCatalogApi()``)
    # moved to ``_add_csharp_extension_edges`` so it fires on desktop .NET
    # (WPF/WinUI) too, not just ASP.NET — see audit item #28.

    return count


def _has_csharp_files(parsed_files: dict[str, Any]) -> bool:
    return any(p.file_info.language == "csharp" for p in parsed_files.values())


def _add_csharp_extension_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    path_set: set[str],
) -> int:
    """Run the host-builder extension-method scan on any C# repo.

    Lifted out of ``_add_aspnet_edges`` so it also fires on desktop .NET
    (WPF / WinUI / WinForms) where ``Microsoft.AspNetCore.*`` is never
    imported but ``IServiceCollection`` / ``IModuleHost`` extension
    methods are still common. The host-type allowlist inside
    ``aspnet_extensions`` keeps false positives from generic ``Map(...)``
    LINQ calls at bay.
    """
    from ..aspnet_extensions import add_extension_method_edges, collect_csharp_texts

    cs_texts = collect_csharp_texts(parsed_files, path_set)
    return add_extension_method_edges(graph, cs_texts, path_set)


class _AspNetHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return dctx.uses("ASP.NET Core") or _has_aspnet_imports(dctx.parsed_files)

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_aspnet_edges(graph, parsed_files, path_set, ctx=ctx)


class _CSharpExtensionHandler:
    """Host-builder extension-method scan — runs on ANY C# repo (desktop .NET too)."""

    def detect(self, dctx: DetectionContext) -> bool:
        return _has_csharp_files(dctx.parsed_files)

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_csharp_extension_edges(graph, parsed_files, path_set)


HANDLERS: list[FrameworkHandler] = [_AspNetHandler(), _CSharpExtensionHandler()]
