"""The passes that build the graph: what each one draws, and when it runs.

A build runs the rows of :data:`PASSES` in order, and a patched build reads the
same rows to decide which seeded edges to clear first. A new pass is one new
row. One that shares an edge type with an earlier row and differs from it in
reach needs its own ``hint_source``, or a patch cannot tell their edges apart.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

from ..cohesion import TEMPLATE_PATH_HINT
from ..models import (
    CELERY_HINT,
    CONTAINMENT_EDGE_TYPES,
    DOCUMENTATION_EDGE_TYPES,
    REGISTRATION_HINT,
    TEMPORAL_EDGE_TYPES,
    is_dynamic_edge,
)

if TYPE_CHECKING:
    from .builder import GraphBuilder


class BuildMode(Enum):
    """What a build starts from."""

    FULL = "full"  # the parses alone
    PATCH = "patch"  # a seeded graph, after an edit no other file can see
    REFRESH = "refresh"  # a seeded graph, after an edit other files can see


class Reach(Enum):
    """Which files' edges a pass draws again in a build; their seeded ones are cleared."""

    NOTHING = "nothing"  # the pass does not run, its seeded edges stay
    SCOPE = "scope"  # the files being re-resolved
    EVERYTHING = "everything"


@dataclass
class BuildRun:
    """What the passes of one build share."""

    ctx: Any
    mode: BuildMode
    scope: frozenset[str] | None
    progress: Any | None = None
    # {file: the files its imports reach}, filled by the import pass.
    import_targets: dict[str, set[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class GraphPass:
    """One pass. ``run`` is ``None`` for one another step runs: the parse,
    the call pass, or the pipeline after the build."""

    name: str
    run: Callable[[GraphBuilder, BuildRun], None] | None = None
    edge_types: frozenset[str] = frozenset()
    hint: str | None = None  # the ``hint_source`` only this pass writes
    full: Reach = Reach.EVERYTHING
    patch: Reach = Reach.SCOPE
    refresh: Reach = Reach.SCOPE

    def reach(self, mode: BuildMode) -> Reach:
        if mode is BuildMode.FULL:
            return self.full
        return self.patch if mode is BuildMode.PATCH else self.refresh

    def runs(self, mode: BuildMode) -> bool:
        return self.reach(mode) is not Reach.NOTHING


_IMPORTS = frozenset({"imports"})

IMPORTS = GraphPass(
    "imports", lambda builder, run: builder._resolve_import_edges(run), edge_types=_IMPORTS
)

# Registering decorators, over every file. A body edit changes neither the
# registrars nor the decorators. The call pass runs it, on its own resolver.
REGISTRATIONS = GraphPass(
    "registrations",
    edge_types=frozenset({"references"}),
    hint=REGISTRATION_HINT,
    patch=Reach.NOTHING,
    refresh=Reach.EVERYTHING,
)

# Celery sends. Whether a name is a task can rest on a decorator two files away,
# so an edit others can see draws them all again. After the calls, which it yields to.
CELERY_JOBS = GraphPass(
    "celery_jobs",
    lambda builder, run: builder._add_job_edges(
        run.scope, CELERY_JOBS.reach(run.mode) is Reach.EVERYTHING
    ),
    edge_types=frozenset({"starts_job", "references"}),
    hint=CELERY_HINT,
    refresh=Reach.EVERYTHING,
)

FRAMEWORK = GraphPass(
    "framework",
    edge_types=frozenset({"framework", "framework_binds"}),
    refresh=Reach.EVERYTHING,
)

# Go has no ``implements`` keyword: a concrete type is connected to the
# interfaces its method set satisfies. Read off every file's methods, so a
# refreshing patch derives them all again.
GO_INTERFACES = GraphPass(
    "go_interfaces",
    lambda builder, run: builder._resolve_go_interface_satisfaction(progress=run.progress),
    edge_types=frozenset({"method_implements"}),
    patch=Reach.NOTHING,
    refresh=Reach.EVERYTHING,
)

# Reads only the graph, after heritage. A seeded edge cannot tell whether a
# call now holds its pair, so every build derives them all.
OVERRIDE_DISPATCH = GraphPass(
    "override_dispatch",
    lambda builder, run: builder._resolve_override_dispatch(progress=run.progress),
    edge_types=frozenset({"dispatches_to"}),
    patch=Reach.EVERYTHING,
    refresh=Reach.EVERYTHING,
)

TEMPLATE_PATHS = GraphPass(
    "template_paths",
    lambda builder, run: builder._resolve_template_paths(
        run.ctx, None if TEMPLATE_PATHS.reach(run.mode) is Reach.EVERYTHING else run.scope
    ),
    edge_types=_IMPORTS,
    hint=TEMPLATE_PATH_HINT,
    refresh=Reach.EVERYTHING,
)

# Drawn last, from git history, and only between files nothing else links: a
# refreshing patch sets them aside until the other passes are done.
CO_CHANGES = GraphPass("co_changes", edge_types=TEMPORAL_EDGE_TYPES, refresh=Reach.EVERYTHING)

# Dynamic hints match by prefix (:func:`is_dynamic_edge`), not by edge type.
DYNAMIC_HINTS = GraphPass("dynamic_hints", refresh=Reach.EVERYTHING)

PASSES: tuple[GraphPass, ...] = (
    # A file's parse draws its containment edges, so no build clears them here.
    GraphPass(
        "parse",
        edge_types=CONTAINMENT_EDGE_TYPES,
        full=Reach.NOTHING,
        patch=Reach.NOTHING,
        refresh=Reach.NOTHING,
    ),
    IMPORTS,
    # Type references no import carries, such as C# constructor parameters.
    # Before heritage and calls, which read the import targets it widens.
    GraphPass(
        "type_references",
        lambda builder, run: builder._resolve_type_ref_edges(
            run.ctx, run.import_targets, progress=run.progress, scope=run.scope
        ),
        edge_types=frozenset({"type_use"}),
    ),
    # C# ``var x = new T(...); x.Prop``: a read of T's file.
    GraphPass(
        "member_reads",
        lambda builder, run: builder._resolve_member_reads(progress=run.progress, scope=run.scope),
        edge_types=frozenset({"reads"}),
    ),
    # Specs carry no requires: ``spec/`` mirrors ``lib/`` by convention.
    GraphPass(
        "ruby_spec_mirrors",
        lambda builder, run: builder._resolve_ruby_spec_mirrors(
            progress=run.progress, scope=run.scope
        ),
        edge_types=_IMPORTS,
        hint="spec_mirror",
    ),
    # A file that includes ``foo.h`` must be able to reach ``foo.c``. Read off
    # the paths, over every file: adding a pair twice changes nothing.
    GraphPass(
        "cpp_header_pairs",
        lambda builder, run: builder._resolve_cpp_header_pairs(
            progress=run.progress, cpp_index=builder._workspace_cpp_index(run.ctx)
        ),
        edge_types=_IMPORTS,
        hint="header_source_pair",
    ),
    # Fragments of one partial type are one class. Over every file, as above.
    GraphPass(
        "dotnet_partials",
        lambda builder, run: builder._resolve_dotnet_partials(run.ctx, progress=run.progress),
        edge_types=_IMPORTS,
        hint="partial_class",
    ),
    # References to a sibling that need no import statement: the same package,
    # namespace or module.
    GraphPass(
        "jvm_same_package",
        lambda builder, run: builder._resolve_jvm_same_package(
            run.ctx, progress=run.progress, scope=run.scope
        ),
        edge_types=_IMPORTS,
    ),
    GraphPass(
        "dotnet_same_namespace",
        lambda builder, run: builder._resolve_dotnet_same_namespace(
            run.ctx, progress=run.progress, scope=run.scope
        ),
        edge_types=_IMPORTS,
    ),
    GraphPass(
        "php_same_namespace",
        lambda builder, run: builder._resolve_php_same_namespace(
            progress=run.progress, scope=run.scope
        ),
        edge_types=_IMPORTS,
    ),
    GraphPass(
        "swift_same_module",
        lambda builder, run: builder._resolve_swift_same_module(
            run.ctx, progress=run.progress, scope=run.scope
        ),
        edge_types=_IMPORTS,
    ),
    # A project file's compile order is a dependency order. No F# edit patches.
    GraphPass(
        "fsharp_compile_order",
        lambda builder, run: builder._resolve_fsharp_compile_order(run.ctx, progress=run.progress),
        edge_types=_IMPORTS,
        hint="compile_order",
        patch=Reach.NOTHING,
        refresh=Reach.NOTHING,
    ),
    GraphPass(
        "heritage",
        lambda builder, run: builder._resolve_heritage_edges(run),
        edge_types=frozenset({"extends", "implements"}),
    ),
    GO_INTERFACES,
    GraphPass(
        "calls",
        lambda builder, run: builder._resolve_call_edges(run),
        edge_types=frozenset({"calls", "references"}),
    ),
    REGISTRATIONS,
    CELERY_JOBS,
    # A Pascal property runs the methods its ``read``/``write`` clauses name.
    GraphPass(
        "pascal_accessors",
        lambda builder, run: builder._resolve_pascal_property_accessors(),
        edge_types=frozenset({"calls"}),
    ),
    # Objects and fields named by Apex and lookup fields. Its ``reads`` edges
    # carry no hint: no Apex edit patches, so none is ever in scope.
    GraphPass(
        "salesforce_schema",
        lambda builder, run: builder._resolve_salesforce_schema(),
        edge_types=frozenset({"references", "reads"}),
        hint="salesforce_schema",
        patch=Reach.NOTHING,
        refresh=Reach.NOTHING,
    ),
    OVERRIDE_DISPATCH,
    # What a computed ``import()`` may load. After every pass that reads a
    # file's import targets, as it names none; over every file, since a new
    # file can match an unchanged path.
    TEMPLATE_PATHS,
    # Over every document: an unchanged one gains its edge once the file it
    # names appears.
    GraphPass(
        "documents",
        lambda builder, run: builder._resolve_document_edges(),
        edge_types=DOCUMENTATION_EDGE_TYPES,
        patch=Reach.EVERYTHING,
        refresh=Reach.EVERYTHING,
    ),
    # Marks nodes and draws no edge.
    GraphPass(
        "public_api",
        lambda builder, run: builder._stamp_public_api(run),
        patch=Reach.NOTHING,
        refresh=Reach.EVERYTHING,
    ),
    FRAMEWORK,
    DYNAMIC_HINTS,
    CO_CHANGES,
)

_BY_HINT: dict[str, GraphPass] = {p.hint: p for p in PASSES if p.hint}
# The first row that writes a type without a hint owns its unhinted edges.
_BY_TYPE: dict[str, GraphPass] = {
    edge_type: p for p in reversed(PASSES) if not p.hint for edge_type in p.edge_types
}

# Import edges drawn once every file's import targets are known, so no file's
# targets hold them. The same-package passes share hints with import resolution
# and cannot be told apart here, so a file's own import targets come from its
# saved resolutions (``_seed_import_targets``).
LATE_IMPORT_HINTS: frozenset[str] = frozenset(
    p.hint for p in PASSES if p.hint and "imports" in p.edge_types
)


def pass_of(attrs: dict[str, Any]) -> GraphPass:
    """The pass that owns an edge. One no row claims is owned like an import,
    so a patch re-resolves it with its file instead of keeping it for good."""
    owner = _BY_HINT.get(attrs.get("hint_source") or "")
    if owner is not None:
        return owner
    edge_type = attrs.get("edge_type")
    owner = _BY_TYPE.get(edge_type or "")
    if owner is not None:
        return owner
    return DYNAMIC_HINTS if is_dynamic_edge(edge_type) else IMPORTS
