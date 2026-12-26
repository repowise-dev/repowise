"""``callers`` says when production code calls the name in files the graph has no edge from."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from repowise.core.persistence.models import GraphEdge, GraphNode, Repository
from repowise.server.mcp_server.tool_context.call_graph import _resolve_call_graph

_NOW = datetime(2026, 3, 19, 12, 0, 0, tzinfo=UTC)
TARGET = "app/registry.py::Registry::push_update"
TEST = "tests/test_registry.py::test_push"
VIEW = "app/views.py::save"

FILES = {
    "app/registry.py": "class Registry:\n    def push_update(self):\n        pass\n",
    "app/views.py": "def save(r: Registry):\n    r.push_update()\n",
    "app/untyped.py": "def run(hass):\n    hass.data['r'].push_update()\n",
    "app/words.py": "x = 1  # r.push_update()\n",
    "tests/test_registry.py": "def test_push(r):\n    r.push_update()\n",
    "tests/test_other.py": "def test_other(r):\n    r['r'].push_update()\n",
}


async def _callers(
    session, root, sources: list[str], files: dict[str, str] = FILES, target: str = TARGET, edges=()
) -> dict:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    repo = (await session.execute(select(Repository))).scalars().first()
    for node_id in (target, *sources):
        session.add(
            GraphNode(
                repository_id=repo.id,
                node_id=node_id,
                node_type="symbol",
                name=node_id.split("::")[-1],
                file_path=node_id.split("::")[0],
                kind="method" if node_id == target else "function",
                language="python",
                start_line=1,
                end_line=3,
                created_at=_NOW,
            )
        )
    for source, called, kind in (*((s, target, "calls") for s in sources), *edges):
        session.add(
            GraphEdge(
                repository_id=repo.id,
                source_node_id=source,
                target_node_id=called,
                edge_type=kind,
                confidence=0.95,
                created_at=_NOW,
            )
        )
    await session.flush()
    reply: dict = {}
    await _resolve_call_graph(
        session, repo, target, "symbol", reply, want_callers=True, repo_root=root
    )
    return reply


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sources", "said"),
    [
        ([TEST], "2 production files call this name"),
        ([TEST, VIEW], "1 more production file calls this name"),
    ],
)
async def test_listed_callers_name_the_calls_the_graph_could_not_resolve(
    setup_mcp, session, tmp_path, sources, said
):
    reply = await _callers(session, tmp_path, sources)

    assert {c["symbol_id"] for c in reply["callers"]} == set(sources)
    assert reply["callers_unresolved"] == (
        f'{said}, unresolved by the graph: search_codebase("push_update").'
    )


@pytest.mark.asyncio
async def test_callers_are_served_alone_when_every_call_is_resolved(setup_mcp, session, tmp_path):
    files = {path: text for path, text in FILES.items() if path != "app/untyped.py"}

    reply = await _callers(session, tmp_path, [TEST, VIEW], files)

    assert len(reply["callers"]) == 2
    assert "callers_unresolved" not in reply


@pytest.mark.asyncio
async def test_an_empty_list_keeps_its_basis_alone(setup_mcp, session, tmp_path):
    reply = await _callers(session, tmp_path, [])

    assert reply["callers"] == []
    assert "callers_basis" in reply and "callers_unresolved" not in reply


@pytest.mark.asyncio
async def test_a_one_word_name_is_not_counted(setup_mcp, session, tmp_path):
    files = {path: text.replace("push_update", "push") for path, text in FILES.items()}

    reply = await _callers(session, tmp_path, [TEST], files, "app/registry.py::Registry::push")

    assert reply["callers"] and "callers_unresolved" not in reply


@pytest.mark.asyncio
async def test_a_caller_of_a_wrapper_is_not_read_as_a_caller_of_the_name(
    setup_mcp, session, tmp_path
):
    # A test helper of the same name forwards, and production code calls only the helper.
    helper = "tests/helpers.py::push_update"

    reply = await _callers(
        session, tmp_path, [helper], edges=[("app/jobs.py::nightly", helper, "calls")]
    )

    assert [c.get("via_wrapper") for c in reply["callers"]] == [None, helper]
    assert reply["callers_unresolved"].startswith("2 production files call this name")
