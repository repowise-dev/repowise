"""Unit tests for the related-pages metadata backfill."""

from __future__ import annotations

import json
from collections import Counter
from types import SimpleNamespace

import networkx as nx
from sqlalchemy import select

from repowise.core.generation.related_pages import file_import_edges
from repowise.core.persistence.crud import (
    backfill_related_pages,
    upsert_git_metadata_bulk,
    upsert_page,
)
from repowise.core.persistence.models import Page
from tests.unit.persistence.helpers import insert_repo, make_page_kwargs


async def _insert_page(session, repo_id: str, path: str, **overrides):
    return await upsert_page(
        session,
        **make_page_kwargs(
            repo_id,
            page_id=f"file_page:{path}",
            target_path=path,
            title=path,
            **overrides,
        ),
    )


async def _related_of(session, page_id: str) -> list[dict] | None:
    row = (await session.execute(select(Page).where(Page.id == page_id))).scalars().one()
    return json.loads(row.metadata_json or "{}").get("related_pages")


async def test_backfill_heals_pages_without_related_metadata(async_session):
    """Pre-feature pages get related_pages from one backfill run."""
    repo = await insert_repo(async_session)
    await _insert_page(async_session, repo.id, "a.py")
    await _insert_page(async_session, repo.id, "b.py")

    changed = await backfill_related_pages(async_session, repo.id, import_edges=[("a.py", "b.py")])

    assert changed == 2  # a gets imports, b gets imported-by
    rel = await _related_of(async_session, "file_page:a.py")
    assert [(r["reason"], r["target_page_id"]) for r in rel] == [("imports", "file_page:b.py")]


async def test_backfill_reads_siblings_from_the_module_page(async_session):
    """A page an update wrote again has lost them; its module page has not."""
    repo = await insert_repo(async_session)
    for path in ("a.py", "b.py", "m.py"):
        await _insert_page(async_session, repo.id, path)
    await upsert_page(
        async_session,
        **make_page_kwargs(
            repo.id,
            page_id="module_page:m",
            page_type="module_page",
            target_path="m",
            metadata={"file_paths": ["a.py", "m.py"]},
        ),
    )

    await backfill_related_pages(async_session, repo.id, import_edges=[("a.py", "b.py")])

    assert [
        (r["reason"], r["target_page_id"])
        for r in await _related_of(async_session, "file_page:a.py")
    ] == [("imports", "file_page:b.py"), ("same-module", "file_page:m.py")]


async def test_backfill_keeps_siblings_no_module_page_records(async_session):
    repo = await insert_repo(async_session)
    sibling = {
        "target_page_id": "file_page:m.py",
        "title": "m.py",
        "reason": "same-module",
        "weight": 0.0,
    }
    await upsert_page(  # shares its path with the sibling, and is read first
        async_session,
        **make_page_kwargs(
            repo.id, page_id="api_contract:m.py", page_type="api_contract", target_path="m.py"
        ),
    )
    await _insert_page(async_session, repo.id, "a.py", metadata={"related_pages": [sibling]})
    await _insert_page(async_session, repo.id, "b.py")
    await _insert_page(async_session, repo.id, "m.py")

    await backfill_related_pages(async_session, repo.id, import_edges=[("a.py", "b.py")])

    rel = await _related_of(async_session, "file_page:a.py")
    assert [r["reason"] for r in rel] == ["imports", "same-module"]
    assert rel[1] == sibling


async def test_kept_siblings_count_towards_the_caps(async_session):
    """No page lists more than 5 pages per reason and 12 in all, with kept siblings too."""
    repo = await insert_repo(async_session)
    kept = [
        {
            "target_page_id": f"file_page:s{n}.py",
            "title": f"s{n}.py",
            "reason": "same-module",
            "weight": 0.0,
        }
        for n in range(5)
    ]
    await _insert_page(async_session, repo.id, "a.py", metadata={"related_pages": kept})
    for n in range(5):
        for path in (f"i{n}.py", f"u{n}.py", f"s{n}.py"):
            await _insert_page(async_session, repo.id, path)
    edges = [("a.py", f"i{n}.py") for n in range(5)] + [(f"u{n}.py", "a.py") for n in range(5)]

    await backfill_related_pages(async_session, repo.id, import_edges=edges)

    rel = await _related_of(async_session, "file_page:a.py")
    assert Counter(r["reason"] for r in rel) == {"imports": 5, "imported-by": 5, "same-module": 2}
    assert rel[10:] == kept[:2]


async def test_backfill_drops_siblings_that_left(async_session):
    """A sibling that is gone, or that a module page now places, is not kept."""
    repo = await insert_repo(async_session)

    def sibling(path):
        return {
            "target_page_id": f"file_page:{path}",
            "title": path,
            "reason": "same-module",
            "weight": 0.0,
        }

    stale = {"related_pages": [sibling("gone.py"), sibling("m.py")]}
    await _insert_page(async_session, repo.id, "loose.py", metadata=stale)
    await _insert_page(
        async_session, repo.id, "n.py", metadata={"related_pages": [sibling("x.py")]}
    )
    for path in ("m.py", "x.py"):
        await _insert_page(async_session, repo.id, path)
    await _insert_page(
        async_session,
        repo.id,
        "mod",
        page_type="module_page",
        metadata={"file_paths": ["m.py", "n.py"]},
    )

    await backfill_related_pages(async_session, repo.id, import_edges=[])

    assert await _related_of(async_session, "file_page:loose.py") == []
    of_n = await _related_of(async_session, "file_page:n.py")
    assert [r["target_page_id"] for r in of_n] == ["file_page:m.py"]


async def test_backfill_idempotent(async_session):
    """A second identical run reports zero changed rows."""
    repo = await insert_repo(async_session)
    await _insert_page(async_session, repo.id, "a.py")
    await _insert_page(async_session, repo.id, "b.py")
    edges = [("a.py", "b.py")]

    first = await backfill_related_pages(async_session, repo.id, import_edges=edges)
    second = await backfill_related_pages(async_session, repo.id, import_edges=edges)

    assert first == 2
    assert second == 0


async def test_backfill_skips_tombstoned_pages(async_session):
    repo = await insert_repo(async_session)
    await _insert_page(async_session, repo.id, "a.py")
    await _insert_page(async_session, repo.id, "gone.py", freshness_status="tombstone")

    changed = await backfill_related_pages(
        async_session, repo.id, import_edges=[("a.py", "gone.py")]
    )

    # gone.py is excluded both as a source row and from the resolution
    # index, so a.py ends up with an empty list and gone.py stays untouched.
    assert changed == 1
    assert await _related_of(async_session, "file_page:a.py") == []
    assert await _related_of(async_session, "file_page:gone.py") is None


async def test_backfill_links_a_document_by_its_first_section(async_session):
    """Whatever order the store returns the sections in."""
    repo = await insert_repo(async_session)
    await _insert_page(async_session, repo.id, "src/a.py")
    for slug, line in (("usage", 9), ("install", 5), ("shop", 1)):
        await upsert_page(
            async_session,
            **make_page_kwargs(
                repo.id,
                page_id=f"document_section:README.md#{slug}",
                page_type="document_section",
                target_path="README.md",
                title=slug,
                metadata={"start_line": line},
            ),
        )
    await backfill_related_pages(async_session, repo.id, import_edges=[("README.md", "src/a.py")])
    related = await _related_of(async_session, "file_page:src/a.py")
    assert [r["target_page_id"] for r in related] == ["document_section:README.md#shop"]


async def test_backfill_reads_every_files_stored_co_change_partners(async_session):
    """An update hands over no history, and its unchanged files still have partners."""
    repo = await insert_repo(async_session)
    for path in ("a.py", "b.py"):
        await _insert_page(async_session, repo.id, path)
    partners = json.dumps([{"file_path": "b.py", "co_change_count": 4}])
    await upsert_git_metadata_bulk(
        async_session, repo.id, [{"file_path": "a.py", "co_change_partners_json": partners}]
    )

    await backfill_related_pages(async_session, repo.id)

    related = await _related_of(async_session, "file_page:a.py")
    assert [(r["reason"], r["target_page_id"]) for r in related] == [
        ("co-changes-with", "file_page:b.py")
    ]


def test_only_import_edges_make_an_import():
    graph = nx.DiGraph()
    graph.add_edge("a.py", "b.py", edge_type="imports")
    graph.add_edge("a.py", "c.py", edge_type="co_changes")
    graph.add_edge("a.py", "a.py::f", edge_type="contains")

    assert file_import_edges(SimpleNamespace(graph=lambda: graph)) == [("a.py", "b.py")]
