"""In a store holding several repositories, a tool reads the served one's page rows."""

from __future__ import annotations

from types import SimpleNamespace

from repowise.core.persistence.crud import upsert_page
from repowise.server.mcp_server._answer_pipeline import hydrate_hits
from repowise.server.mcp_server._prose_symbols import _file_pages
from repowise.server.mcp_server.tool_answer.retrieval import _attach_page_excerpts
from repowise.server.mcp_server.tool_search.serve import _load_page_info
from tests.unit.persistence.helpers import insert_repo, make_page_kwargs

_OWN = "file_page:src/auth/service.py"
_OTHER = "file_page:src/other/only.py"


async def test_another_repositorys_page_never_reaches_a_result(setup_mcp, factory, session):
    other = await insert_repo(session, name="other", local_path="/tmp/other")
    await upsert_page(
        session,
        **make_page_kwargs(
            other.id, page_id=_OTHER, target_path="src/other/only.py", content="Other prose"
        ),
    )
    await session.commit()
    ctx = SimpleNamespace(session_factory=factory)

    def hits() -> list[dict]:
        return [{"page_id": _OWN, "score": 2.0}, {"page_id": _OTHER, "score": 1.0}]

    assert [h["page_id"] for h in await hydrate_hits(hits(), ctx)] == [_OWN]

    excerpted = hits()
    assert await _attach_page_excerpts(excerpted, ctx) == 1
    assert "excerpt" in excerpted[0]
    assert "excerpt" not in excerpted[1]

    async with factory() as reader:
        page_info, _, _ = await _load_page_info(reader, setup_mcp, hits())
        assert set(page_info) == {_OWN}
        paths = ["src/auth/service.py", "src/other/only.py"]
        assert set(await _file_pages(reader, setup_mcp, paths)) == {"src/auth/service.py"}


async def test_two_repositories_with_one_page_id_each_read_their_own(
    setup_mcp, factory, session, monkeypatch
):
    from repowise.server.mcp_server._answer_pipeline.parent_page import expand_via_parent_page
    from repowise.server.mcp_server.tool_overview import pages as overview_pages
    from repowise.server.mcp_server.tool_search.concept_lift import entry_point_rows

    other = await insert_repo(session, name="other", local_path="/tmp/other")
    paths = {"file_page": ["pkg/run.py", "pkg/check.py"], "module_page": ["pkg"]}
    for repo_id, word in ((setup_mcp, "own"), (other.id, "other")):
        for page_type, targets in paths.items():
            for path in targets:
                await upsert_page(
                    session,
                    **make_page_kwargs(
                        repo_id,
                        page_id=f"{page_type}:{path}",
                        page_type=page_type,
                        title=path,
                        target_path=path,
                        content=f"{word} text of {path}",
                        summary=f"{word} summary of {path}",
                    ),
                )
    await session.commit()
    ctx = SimpleNamespace(session_factory=factory, path="/tmp/none")

    hits = [{"page_id": f"file_page:{p}", "score": 1.0} for p in paths["file_page"]]
    hits = await hydrate_hits(hits, ctx)
    assert [h["summary"] for h in hits] == [f"own summary of {p}" for p in paths["file_page"]]
    assert await _attach_page_excerpts(hits, ctx) == 0  # none left without its text
    assert all("own text" in h["excerpt"] for h in hits)

    expanded = await expand_via_parent_page(hits, "explain the architecture of pkg", ctx, setup_mcp)
    assert "own summary of pkg" in [h["summary"] for h in expanded]
    assert not any("other" in h["summary"] for h in expanded)

    async def entry_ids(_session, _repo, _spec):
        return ["pkg/run.py"]

    monkeypatch.setattr(overview_pages, "_resolve_entry_point_ids", entry_ids)
    rows = await entry_point_rows(ctx, "what is the entry point")
    assert [r["summary"] for r in rows] == ["own summary of pkg/run.py"]
