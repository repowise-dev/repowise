"""Build a real per-repo index for the contract-extraction tests.

Writes an actual ``.repowise/wiki.db`` with the rows ingestion would have
persisted and opens it through :func:`open_repo_index`, so the tests exercise
the query path — repository resolution, ``file_path`` keys, external edges —
rather than a stand-in for it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete

from repowise.core.analysis.health.coverage.model import TestCoverage
from repowise.core.persistence.crud.analysis.coverage_map import save_test_coverage
from repowise.core.persistence.crud.external_call_sites import replace_external_call_sites
from repowise.core.persistence.models import GraphEdge, GraphNode, Repository, WikiSymbol
from repowise.core.workspace.registry import open_repo_db
from repowise.core.workspace.repo_index import RepoIndex, open_repo_index

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

_REPO_ID = "testrepo"


async def make_repo_index(
    repo: Path,
    symbols_by_file: Mapping[str, Sequence[Any]],
    *,
    alias: str = "backend",
    external_edges: Sequence[tuple[str, str, list[str]]] = (),
    graph_nodes: Sequence[tuple[str, bool]] = (),
    graph_edges: Sequence[tuple[str, str, str]] = (),
    coverage: Sequence[tuple[str, str, str]] = (),
    call_sites: Mapping[str, Sequence[Any]] | None = None,
    calls_complete: bool = True,
) -> RepoIndex:
    """Persist *symbols_by_file* to ``repo``'s wiki.db and open it.

    Values are ingestion ``Symbol`` objects; they are mapped onto ``WikiSymbol``
    exactly as :func:`repowise.core.persistence.crud.external_systems` does.
    *external_edges* are ``(source_file, target_node_id, imported_names)``;
    ``imported_names`` is written verbatim so a malformed payload can be tested.

    The reachability substrate is optional: *graph_nodes* are
    ``(node_id, is_test)`` file nodes, *graph_edges* are
    ``(source, target, edge_type)`` rows, and *coverage* are
    ``(test_id, test_file, source_file)`` triples written through
    :func:`save_test_coverage` so a measured row exists. *call_sites* is a
    graph build's ``external_call_sites``, stamped where *calls_complete*.
    """
    (repo / ".repowise").mkdir(parents=True, exist_ok=True)
    engine, session_factory = await open_repo_db(repo)
    async with session_factory() as session:
        session.add(
            Repository(id=_REPO_ID, name=alias, url="", local_path=str(repo))
        )
        await session.flush()  # graph_edges carries an FK onto the row above
        for rel_path, symbols in symbols_by_file.items():
            for sym in symbols:
                session.add(
                    WikiSymbol(
                        repository_id=_REPO_ID,
                        file_path=rel_path,
                        symbol_id=sym.id,
                        name=sym.name,
                        qualified_name=sym.qualified_name,
                        kind=sym.kind,
                        signature=sym.signature,
                        start_line=sym.start_line,
                        end_line=sym.end_line,
                        docstring=sym.docstring,
                        visibility=sym.visibility,
                        language=sym.language,
                        parent_name=sym.parent_name,
                    )
                )
        for source, target, names in external_edges:
            session.add(
                GraphEdge(
                    repository_id=_REPO_ID,
                    source_node_id=source,
                    target_node_id=target,
                    edge_type="imports",
                    imported_names_json=json.dumps(names),
                )
            )
        for node_id, is_test in graph_nodes:
            session.add(
                GraphNode(
                    repository_id=_REPO_ID,
                    node_id=node_id,
                    node_type="file",
                    is_test=is_test,
                )
            )
        for source, target, edge_type in graph_edges:
            session.add(
                GraphEdge(
                    repository_id=_REPO_ID,
                    source_node_id=source,
                    target_node_id=target,
                    edge_type=edge_type,
                )
            )
        if coverage:
            await save_test_coverage(
                session,
                _REPO_ID,
                [
                    TestCoverage(
                        test_id=test_id,
                        file_path=source_file,
                        covered_lines=[1],
                        test_file=test_file,
                    )
                    for test_id, test_file, source_file in coverage
                ],
                source_format="lcov",
            )
        if call_sites is not None:
            await replace_external_call_sites(
                session,
                _REPO_ID,
                call_sites,
                scope=None,
                live_paths=list(call_sites),
                complete=calls_complete,
            )
        await session.commit()
    await engine.dispose()

    index = await open_repo_index(alias, repo)
    assert index is not None
    return index


async def store_units(repo: Path) -> None:
    """Write *repo*'s files and build units to its wiki.db, as an index of it would."""
    import networkx as nx

    from repowise.core.build_units.collect import collect_build_units
    from repowise.core.build_units.model import path_language
    from repowise.core.ingestion.graph_fingerprint import graph_fingerprint
    from repowise.core.ingestion.resolvers.context import ResolverContext
    from repowise.core.persistence.crud.build_units import replace_build_units
    from repowise.core.pipeline.persist.graph import stamp_edges_parser_fingerprint

    found = (p.relative_to(repo).as_posix() for p in repo.rglob("*") if p.is_file())
    paths = {rel for rel in found if not rel.startswith((".git/", ".repowise/"))}
    ctx = ResolverContext(path_set=paths, stem_map={}, graph=nx.DiGraph(), repo_path=repo)
    (repo / ".repowise").mkdir(parents=True, exist_ok=True)
    engine, session_factory = await open_repo_db(repo)
    async with session_factory() as session:
        if await session.get(Repository, _REPO_ID) is None:
            session.add(Repository(id=_REPO_ID, name=repo.name, url="", local_path=str(repo)))
            await session.flush()
        await session.execute(delete(GraphNode).where(GraphNode.repository_id == _REPO_ID))
        for rel in sorted(paths):
            session.add(
                GraphNode(
                    repository_id=_REPO_ID,
                    node_id=rel,
                    node_type="file",
                    language=path_language(rel),
                )
            )
        await replace_build_units(session, _REPO_ID, collect_build_units(ctx))
        await stamp_edges_parser_fingerprint(session, _REPO_ID, graph_fingerprint())
        await session.commit()
    await engine.dispose()
