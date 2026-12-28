"""Shared helper functions for persistence unit tests.

These are module-level functions (not fixtures) so they can be imported
from any test file without conftest import restrictions.
"""

from __future__ import annotations

from sqlalchemy import select

from repowise.core.persistence.crud import save_coverage_files
from repowise.core.persistence.models import GraphNode, Repository, WikiSymbol


def make_wiki_symbol(repo_id: str, file_path: str, name: str, **overrides) -> WikiSymbol:
    """One symbol index row, the rows ``crud.count_symbols`` counts."""
    return WikiSymbol(
        repository_id=repo_id,
        file_path=file_path,
        symbol_id=f"{file_path}::{name}",
        name=name,
        qualified_name=name,
        kind="function",
        **overrides,
    )


def make_repo_kwargs(**overrides) -> dict:
    return {
        "name": "test-repo",
        "local_path": "/tmp/test-repo",
        "url": "https://github.com/example/test-repo",
        **overrides,
    }


def make_page_kwargs(repo_id: str, **overrides) -> dict:
    return {
        "page_id": "file_page:src/main.py",
        "repository_id": repo_id,
        "page_type": "file_page",
        "title": "main.py",
        "content": "# Main module\n\nEntry point for the application.",
        "target_path": "src/main.py",
        "source_hash": "abc123",
        "model_name": "mock",
        "provider_name": "mock",
        "input_tokens": 100,
        "output_tokens": 50,
        **overrides,
    }


async def insert_repo(session, **overrides) -> Repository:
    from repowise.core.persistence.crud import upsert_repository

    repo = await upsert_repository(session, **make_repo_kwargs(**overrides))
    await session.commit()
    return repo


async def accept(session, decision_id: str, *, accepter: str = "tester"):
    """Accept a stored record, the way the product does.

    Tests that need a *governing* decision must go through this rather than
    handing ``status="active"`` to ``bulk_upsert_decisions``: extraction cannot
    create authority, so a setup that fabricates one is testing a state the
    product can no longer reach.
    """
    from repowise.core.persistence.crud.authority import accept_decision
    from repowise.core.persistence.models import DecisionRecord

    record = await session.get(DecisionRecord, decision_id)
    await accept_decision(session, record, accepter=accepter)
    return record


async def legacy_adr(
    session,
    repo_id: str,
    legacy_id: str = "8d34b37b" + "0" * 24,
    title: str = "One user-pickable agent per plugin",
):
    """An accepted ADR on a random id, the way pre-derivation stores hold them."""
    from repowise.core.persistence.crud.authority import accept_decision
    from repowise.core.persistence.models import DecisionRecord

    rec = DecisionRecord(
        id=legacy_id,
        repository_id=repo_id,
        title=title,
        decision=f"{title}: do the thing",
        source="adr",
        evidence_file="docs/adr/0001.md",
    )
    session.add(rec)
    await session.flush()
    await accept_decision(
        session,
        rec,
        accepter="tester",
        reason="one agent keeps the picker short",
        scope=["src/app.py"],
        evidence=["deadbeef"],
    )
    return rec


async def supersede_pointer(session, repo_id, alias_id, successor_id) -> None:
    """The ``alias_id -> successor`` row a pre-fix supersede wrote."""
    from repowise.core.persistence.models import SUPERSEDED_REASON, DecisionAlias

    session.add(
        DecisionAlias(
            alias_id=alias_id,
            repository_id=repo_id,
            decision_id=successor_id,
            reason=SUPERSEDED_REASON,
        )
    )
    await session.flush()


async def add_file_nodes(session, repo_id: str, *paths: str) -> None:
    """Put *paths* in the index: a file is indexed while it has a file node."""
    known = set(
        await session.scalars(
            select(GraphNode.node_id).where(
                GraphNode.repository_id == repo_id, GraphNode.node_type == "file"
            )
        )
    )
    session.add_all(
        GraphNode(repository_id=repo_id, node_id=path, node_type="file")
        for path in dict.fromkeys(paths)
        if path not in known
    )
    await session.flush()


async def save_indexed_coverage(session, repo_id: str, files, **kwargs):
    """``save_coverage_files`` for files the index holds."""
    saved = await save_coverage_files(session, repo_id, files, **kwargs)
    await add_file_nodes(
        session, repo_id, *(f["file_path"] if isinstance(f, dict) else f.file_path for f in files)
    )
    return saved
