"""Gather a generation run's facts into the overview's system map.

Everything here is read from what the run already holds: the parsed files and
their graph, the declared dependencies, the curated entry points and the
module pages. HTTP links are the one thing computed fresh, by running the
contract extractors over the in-memory sources, since a single-repository
index does not store them.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import structlog

from repowise.core.analysis.c4.containers import assign_containers
from repowise.core.analysis.external_systems import build_declaration_links
from repowise.core.build_units.services import NO_SERVICES, RepoServices, services_of_index
from repowise.core.code_origin import code_origin
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.support_paths import is_support_path

from ..architecture_map import SystemMap, build_system_map

log = structlog.get_logger(__name__)

_CODE_LANGUAGES = REGISTRY.code_languages()


def build_run_system_map(run: Any) -> SystemMap | None:
    """The system map for *run*, or ``None`` when the structure cannot support one."""
    files = {
        pf.file_info.path: pf.file_info.language
        for pf in run.parsed_files
        if pf.file_info.language in _CODE_LANGUAGES
        and not is_support_path(pf.file_info.path)
        and _ships(run, pf)
    }
    if not files:
        return None
    graph = run.graph_builder.graph()
    units = run.graph_builder.build_units
    services = (
        services_of_index(units, [pf.file_info.path for pf in run.parsed_files])
        if units is not None
        else NO_SERVICES
    )
    links, routes = _http_links(run, files, services)
    package_names = {path: services.name_of(path, run.repo_name) for path in services.paths}
    generated = _generated_module_targets(run)
    return build_system_map(
        files,
        ((s, t, d.get("edge_type", "")) for s, t, d in graph.edges(data=True)),
        repo_name=run.repo_name,
        weights=run.pagerank,
        services=services,
        package_names=package_names,
        entry_points=run.kg_ctx.get_entry_points(),
        # A file that defines nothing only re-exports or launches.
        barrels={pf.file_info.path for pf in run.parsed_files if not pf.symbols} & files.keys(),
        route_files=routes,
        stores=_database_clients(run.external_systems, graph),
        http_links=links,
        pages=[
            (mg.key, frozenset(mg.context_paths or mg.file_paths))
            for mg in run.sel_module_groups
            if mg.key in generated
        ],
    )


def _generated_module_targets(run: Any) -> set[str]:
    """Module targets whose page exists for the map to link to.

    A selected module group is not necessarily a page: level 4 skips empty
    modules and groups without file contexts, and a scoped run writes only the
    pages it was asked for. The map shows a link only to a page written this
    run (``module_page_content``/``completed_page_summaries``) or already
    stored from an earlier run (``_prior_pages``, or ``completed_ids`` on a
    resumed one), so a reader never lands on a page that does not exist.
    """
    targets: set[str] = set()
    for attr in ("module_page_content", "completed_page_summaries"):
        targets.update(getattr(run, attr, None) or ())
    prior = getattr(getattr(run, "gen", None), "_prior_pages", None) or {}
    for page_id in (*prior, *getattr(run, "completed_ids", ())):
        page_type, _, target = str(page_id).partition(":")
        if page_type == "module_page" and target:
            targets.add(target)
    return targets


def _ships(run: Any, pf: Any) -> bool:
    """Whether *pf* is production code by its origin, read as the health pass reads it.

    Test, tooling, generated, vendored, build, docs-example and data files are
    never a box: a monorepo's fixture apps and release scripts drew in place of
    the product.
    """
    path = pf.file_info.path
    return (
        code_origin(
            path,
            run.source_map.get(path),
            is_test=bool(pf.file_info.is_test),
            project=run.repo_name,
            repo_root=run.repo_path,
        )
        == "production"
    )


def _database_clients(external_systems: list[dict], graph: Any) -> dict[str, str]:
    """``external:*`` node id -> database client name, for runtime dependencies."""
    declarations = [
        s
        for s in external_systems
        if s.get("io_kind") == "db"
        and not s.get("is_dev_dep")
        and not is_support_path(s.get("declared_in") or "")
    ]
    if not declarations:
        return {}
    nodes = [{"node_id": n} for n in graph.nodes if str(n).startswith("external:")]
    return {link.node_id: link.name for link in build_declaration_links(declarations, nodes)}


def _http_links(
    run: Any, files: dict[str, str], services: RepoServices
) -> tuple[list[tuple[str, str]], set[str]]:
    """``(calling file, route file)`` pairs between containers, and the route files."""
    from repowise.core.workspace.extractors import HttpExtractor
    from repowise.core.workspace.extractors.base import decoded_source
    from repowise.core.workspace.matching import match_contracts
    from repowise.core.workspace.repo_routes import shared_mounts

    owner = assign_containers(services, files)
    suffixes = HttpExtractor.source_extensions()
    sources = [
        (path, suffix, decoded_source(run.source_map[path]))
        for path in files
        if path in run.source_map and (suffix := Path(path).suffix) in suffixes
    ]
    root = Path(run.repo_path or ".").resolve()
    held = getattr(run.graph_builder, "held_routes", None)
    try:
        route_reads, call_reads = shared_mounts(root, held) if run.repo_path else (None, None)
        contracts = HttpExtractor().extract(
            root, root.name, files=sources, route_reads=route_reads, call_reads=call_reads
        )
    except Exception as exc:
        # The map loses its runtime arrows, not its structure.
        log.warning("system_map.http_extraction_failed", error=str(exc))
        return [], set()
    # One service per container, so a call between containers counts as a link.
    scoped = [replace(c, service=owner.get(c.file_path)) for c in contracts]
    links = {(link.consumer_file, link.provider_file) for link in match_contracts(scoped)}
    routes = {c.file_path for c in contracts if c.role == "provider" and c.contract_type == "http"}
    return sorted(links), routes
