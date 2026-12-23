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
