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
from repowise.core.persistence.models import GraphNode, Page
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


async def test_siblings_count_towards_the_caps(async_session):
    """No page lists more than 5 pages per reason and 12 in all, siblings too."""
    repo = await insert_repo(async_session)
    paths = ["a.py", *(f"{kind}{n}.py" for kind in "ius" for n in range(5))]
    for path in paths:
        await _insert_page(async_session, repo.id, path)
        async_session.add(GraphNode(repository_id=repo.id, node_id=path, language="python"))
    edges = [("a.py", f"i{n}.py") for n in range(5)] + [(f"u{n}.py", "a.py") for n in range(5)]

    await backfill_related_pages(async_session, repo.id, import_edges=edges)

    rel = await _related_of(async_session, "file_page:a.py")
    assert Counter(r["reason"] for r in rel) == {"imports": 5, "imported-by": 5, "same-module": 2}


async def _siblings_after_an_update(session, modules, added, tests=(), contracts=(), unpaged=()):
    """``path -> same-module links`` once *added* are pages that no module page lists.

    *contracts* have an API page instead, and *unpaged* no page of their own.
    """
    repo = await insert_repo(session)
    listed = [path for members in modules.values() for path in members]
    for path in (*listed, *added, *contracts, *unpaged):
        if path in contracts:
            await upsert_page(
                session,
                **make_page_kwargs(
                    repo.id,
                    page_id=f"api_contract:{path}",
                    page_type="api_contract",
                    target_path=path,
                ),
            )
        elif path not in unpaged:
            await _insert_page(session, repo.id, path)
        language = "markdown" if path.endswith(".md") else "python"
        session.add(
            GraphNode(
                repository_id=repo.id, node_id=path, language=language, is_test=path in tests
            )
        )
    for target, members in modules.items():
        await upsert_page(
            session,
            **make_page_kwargs(
                repo.id,
                page_id=f"module_page:{target}",
                page_type="module_page",
                target_path=target,
                metadata={"file_paths": [*members, f"{target}/deleted.py"]},
            ),
        )

    await backfill_related_pages(session, repo.id)

    found = {}
    for path in (*listed, *added):
        related = await _related_of(session, f"file_page:{path}")
        found[path] = [r["target_page_id"].removeprefix("file_page:") for r in related]
    return found


async def test_a_new_file_joins_the_module_a_full_index_puts_it_in(async_session):
    """An update leaves the module page as it is, so the page does not list the file."""
    found = await _siblings_after_an_update(
        async_session,
        {"shop": ["shop/a.py", "shop/c.py"]},
        ["shop/b.py", "shop/test_a.py", "shop/notes.md"],
        tests=("shop/test_a.py",),
    )

    assert found == {
        "shop/a.py": ["shop/b.py", "shop/c.py"],
        "shop/b.py": ["shop/a.py", "shop/c.py"],
        "shop/c.py": ["shop/a.py", "shop/b.py"],
        "shop/test_a.py": [],
        "shop/notes.md": [],
    }


async def test_a_new_file_joins_a_wiki_of_support_files_alone(async_session):
    found = await _siblings_after_an_update(
        async_session, {"docs": ["docs/a.py", "docs/c.py"]}, ["docs/b.py"]
    )

    assert found["docs/b.py"] == ["docs/a.py", "docs/c.py"]


async def test_a_new_file_a_full_index_groups_otherwise_has_no_siblings(async_session):
    """Two modules that a full index would now make one: no guess, and theirs stay."""
    found = await _siblings_after_an_update(
        async_session,
        {"shop": ["shop/a.py", "shop/c.py"], "web": ["web/x.py", "web/y.py"]},
        ["shop/b.py"],
    )

    assert found["shop/b.py"] == []
    assert found["shop/a.py"] == ["shop/c.py"]


async def test_an_api_contract_is_not_the_code_a_wiki_of_support_files_lacks(async_session):
    """A full index sets contracts aside first, so here too the examples are the subject."""
    found = await _siblings_after_an_update(
        async_session,
        {"examples": ["examples/a.py", "examples/c.py"]},
        ["examples/b.py"],
        contracts=("api.py",),
    )

    assert found["examples/b.py"] == ["examples/a.py", "examples/c.py"]


async def test_a_near_clone_without_a_page_does_not_split_a_module(async_session):
    """A full index groups without the clones it drops; with this one the module is too big."""
    listed = [f"shop/{part}/m{n:02}.py" for part, size in (("a", 7), ("b", 6)) for n in range(size)]

    found = await _siblings_after_an_update(
        async_session, {"shop": listed}, ["shop/a/new.py"], unpaged=("shop/a/clone.py",)
    )

    assert found["shop/a/new.py"] == listed[:5]


async def test_new_files_that_make_a_module_of_their_own_are_siblings(async_session):
    """Its page is not written yet; the siblings are those a full index gives them."""
    modules = {"shop": [f"shop/a{n:02}.py" for n in range(30)]}
    added = [f"web/b{n:02}.py" for n in range(30)]

    found = await _siblings_after_an_update(async_session, modules, added)

    assert found["web/b00.py"] == added[1:6]
    assert found["shop/a00.py"] == modules["shop"][1:6]


async def test_backlinks_come_from_the_links_of_every_stored_page(async_session):
    """A page written alone has none from the pages the run left as they were."""
    repo = await insert_repo(async_session)

    def link(path, anchor):
        return {"target_page_id": f"file_page:{path}", "anchor": anchor, "kind": "file"}

    await _insert_page(async_session, repo.id, "a.py", metadata={"backlinks": []})
    await _insert_page(
        async_session,
        repo.id,
        "b.py",
        metadata={"wiki_links": [link("a.py", "z"), link("a.py", "a"), link("gone.py", "g")]},
    )
    await _insert_page(
        async_session,
        repo.id,
        "gone.py",
        freshness_status="tombstone",
        metadata={"wiki_links": [link("a.py", "a.py")]},
    )

    assert await backfill_related_pages(async_session, repo.id) == 2

    row = (
        (await async_session.execute(select(Page).where(Page.id == "file_page:a.py")))
        .scalars()
        .one()
    )
    assert json.loads(row.metadata_json)["backlinks"] == [
        {
            "source_page_id": "file_page:b.py",
            "source_title": "b.py",
            "source_page_type": "file_page",
            "anchor": "a",
        }
    ]
    assert await backfill_related_pages(async_session, repo.id) == 0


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
