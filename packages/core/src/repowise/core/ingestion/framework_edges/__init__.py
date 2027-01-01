"""Framework-aware synthetic edge detection.

Detects convention-based relationships (Django, FastAPI, Flask, ASP.NET, Rails,
Laravel, Spring, Express/Nest, Angular, Gin/Echo/Chi, Axum/Actix/Rocket, TYPO3, Godot
``class_name`` globals, pytest ``conftest.py``, JS/TS test-runner setup files,
helpers a test names by path, Alembic migrations a command loads, the
extension a VS Code extension test runs, AWS Lambda handlers, and P/Invoke and
JNI declarations bound to C/C++ functions) and adds
``edge_type="framework"`` edges that no static import graph captures.

Previously a single ``framework_edges.py`` module; split (PR 3.5) into one
module per framework behind this façade. The public entry point —
``add_framework_edges`` — is unchanged; it now iterates an ordered list of
:class:`~.base.FrameworkHandler` objects, preserving the original detection
order (and therefore which framework "wins" a shared edge via
:func:`~.base._add_edge_if_new`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog

from . import (
    alembic_runner,
    android_manifest,
    angular,
    apex_rest,
    apple_plist,
    aspnet,
    aura,
    aws_lambda,
    camel,
    django,
    dotnet_discovery,
    dotnet_roots,
    express,
    fastapi,
    flask,
    flutter,
    go,
    godot,
    gtest,
    harmonyos,
    home_assistant,
    hono,
    jakarta,
    js_conventions,
    laravel,
    lwc,
    mainframe,
    micronaut,
    native_bridges,
    next_app,
    pascal_forms,
    pytest_edges,
    python_job_roots,
    quarkus,
    rails,
    react_router,
    remix,
    rust,
    salesforce_metadata,
    spring,
    symfony,
    test_path_strings,
    test_runner_setup,
    trpc,
    typo3,
    unity,
    visualforce,
    vscode_extension,
)
from .base import DetectionContext, FrameworkHandler, _add_edge_if_new, read_text

if TYPE_CHECKING:
    import networkx as nx

    from ..models import ParsedFile
    from ..resolvers import ResolverContext

log = structlog.get_logger(__name__)

# Ordered exactly as the original ``add_framework_edges`` invoked them — the
# order is load-bearing because ``_add_edge_if_new`` is first-wins.
_HANDLERS: list[FrameworkHandler] = [
    *pytest_edges.HANDLERS,  # always runs
    *test_runner_setup.HANDLERS,
    *test_path_strings.HANDLERS,
    *alembic_runner.HANDLERS,
    *vscode_extension.HANDLERS,
    *django.HANDLERS,
    *fastapi.HANDLERS,
    *flask.HANDLERS,
    *python_job_roots.HANDLERS,  # Celery autodiscover and Airflow DAG modules
    *home_assistant.HANDLERS,  # Home Assistant platform modules and config flows
    *aspnet.HANDLERS,  # ASP.NET edges, then the any-C# extension-method scan
    *dotnet_discovery.HANDLERS,  # types a .NET framework finds by assembly scan
    *dotnet_roots.HANDLERS,
    *unity.HANDLERS,  # scenes, prefabs and assets to the scripts they use
    *rails.HANDLERS,
    *laravel.HANDLERS,
    *symfony.HANDLERS,
    *spring.HANDLERS,
    *jakarta.HANDLERS,
    *camel.HANDLERS,
    *apex_rest.HANDLERS,
    *quarkus.HANDLERS,
    *micronaut.HANDLERS,
    *android_manifest.HANDLERS,
    *apple_plist.HANDLERS,
    *harmonyos.HANDLERS,
    *flutter.HANDLERS,
    *express.HANDLERS,
    *angular.HANDLERS,
    *lwc.HANDLERS,
    *pascal_forms.HANDLERS,
    *next_app.HANDLERS,
    *hono.HANDLERS,
    *remix.HANDLERS,
    *react_router.HANDLERS,
    # Files a JS framework declared in a package.json loads from where they sit.
    *js_conventions.HANDLERS,
    *trpc.HANDLERS,
    *go.HANDLERS,
    # `class_name Foo` registers a project-global identifier other scripts use
    # with no import at all: Godot's own name table, and the largest remaining
    # dead-code false positive once scene edges land.
    *godot.HANDLERS,
    *gtest.HANDLERS,
    *rust.HANDLERS,
    *typo3.HANDLERS,
    *aws_lambda.HANDLERS,
    # Salesforce Aura bundles: markup names its Apex controller, controller
    # functions and child components; nothing is an import.
    *aura.HANDLERS,
    # Salesforce Visualforce: markup names its Apex controller and bound members.
    *visualforce.HANDLERS,
    # JCL steps to programs and PROCs, COBOL programs to BMS mapsets.
    *mainframe.HANDLERS,
    # C# P/Invoke and JNI declarations to the C/C++ functions they bind.
    *native_bridges.HANDLERS,
    # Last, so an LWC or Aura handler's own edge to the same file wins.
    *salesforce_metadata.HANDLERS,
]


def add_framework_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, ParsedFile],
    ctx: ResolverContext,
    tech_stack: list[str] | None = None,
) -> int:
    """Add synthetic edges for framework-mediated relationships.

    *tech_stack* is the names :func:`~repowise.core.ingestion.tech_stack.detect_tech_stack`
    returns; each handler asks it through :meth:`DetectionContext.uses`.
    Returns the number of edges added.
    """
    path_set = set(parsed_files.keys())
    stack_lower = {s.lower() for s in (tech_stack or [])}
    dctx = DetectionContext(
        stack_lower=stack_lower,
        parsed_files=parsed_files,
        ctx=ctx,
        path_set=path_set,
    )

    count = 0
    for handler in _HANDLERS:
        # One framework's failure leaves the edges of the others.
        try:
            if handler.detect(dctx):
                count += handler.add_edges(graph, parsed_files, ctx, path_set)
        except MemoryError:
            raise
        except Exception as exc:
            log.warning(
                "framework_edges_failed", framework=type(handler).__name__, error=str(exc)
            )
    return count


__all__ = [
    "DetectionContext",
    "FrameworkHandler",
    "_add_edge_if_new",
    "add_framework_edges",
    "read_text",
]
