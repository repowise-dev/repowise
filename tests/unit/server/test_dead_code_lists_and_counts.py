"""Every dead-code count is the length of the list it stands for, on every surface.

One rule: filter first, then fold a dead file's symbols into its row, and count
what is left. One small index is read by the CLI, REST, MCP, the summary and the
report, for the default list, each kind, the findings that need a look and what
is safe to delete.
"""

from __future__ import annotations

import asyncio
import json
import subprocess

import pytest
from click.testing import CliRunner
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from repowise.cli.commands.dead_code_cmd import dead_code_command
from repowise.core.analysis.dead_code.serving import headline_counts
from repowise.core.components.store import component_rollups
from repowise.core.persistence import crud
from repowise.core.persistence.crud.analysis.dead_code import (
    production_counts_by_repo,
    shown_production_findings,
)
from repowise.core.persistence.database import get_session, init_db
from repowise.core.report.first_look.collect import collect_first_look
from tests.unit.server.conftest import _create_test_app
from tests.unit.server.mcp.conftest import _reset_mcp_globals

#: (kind, path, symbol, confidence, safe)
_STORED = (
    ("unreachable_file", "src/dead.py", None, 0.9, False),
    ("unused_export", "src/dead.py", "sure", 0.9, False),
    ("unused_export", "src/dead.py", "likely", 0.6, False),
    ("unused_export", "src/dead.py", "doubtful", 0.4, False),
    ("unused_export", "src/dead.py", "safe_one", 0.95, True),
    ("unreachable_file", "src/maybe_dead.py", None, 0.4, False),
    ("unused_export", "src/maybe_dead.py", "listed", 0.8, False),
    ("unused_export", "src/maybe_dead.py", "hidden", 0.4, False),
    ("unused_export", "src/live.py", "safe_two", 0.9, True),
    ("unused_export", "src/live.py", "unrelated", 0.4, False),
)
_DEFAULT = {
    ("src/dead.py", None),
    ("src/dead.py", "safe_one"),
    ("src/maybe_dead.py", "listed"),
    ("src/live.py", "safe_two"),
}
_EXPORTS = {(p, s) for k, p, s, c, _safe in _STORED if k == "unused_export" and c >= 0.5}
_LOW = {("src/maybe_dead.py", None), ("src/live.py", "unrelated")}
_SAFE = {("src/dead.py", "safe_one"), ("src/live.py", "safe_two")}


class _Index:
    """One stored index and the ways to read its dead code."""

    def __init__(self, root, factory, client, repo_id: str) -> None:
        self.root, self.factory, self.client, self.repo_id = root, factory, client, repo_id

    async def cli(self, *args: str) -> set[tuple]:
        # A thread of its own: the command runs its own event loop.
        result = await asyncio.to_thread(
            CliRunner().invoke,
            dead_code_command,
            [str(self.root), "--format", "json", "--no-workspace", *args],
        )
        assert result.exit_code == 0, result.output
        return _keys(json.loads(result.output[result.output.index("[") :]))

    async def rest(self, **params) -> set[tuple]:
        answer = await self.client.get(f"/api/repos/{self.repo_id}/dead-code", params=params)
        return _keys(answer.json())

    async def mcp(self, **args) -> tuple[set[tuple], int, dict]:
        """``(the rows, the count beside them, the summary)``."""
        from repowise.server.mcp_server import get_dead_code

        answer = await get_dead_code(limit=50, **args)
        tiers = answer["tiers"].values()
        rows = [f for tier in tiers for f in tier["findings"]]
        return _keys(rows), sum(tier["count"] for tier in tiers), answer["summary"]


def _keys(rows: list[dict]) -> set[tuple]:
    found = [(r["file_path"], r["symbol_name"]) for r in rows]
    assert len(found) == len(set(found))
    return set(found)


@pytest.fixture
async def index(tmp_path, monkeypatch):
    import repowise.server.mcp_server as mcp_mod

    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    root = tmp_path.resolve()
    (root / ".gitignore").write_text(".repowise/\n")
    for args in (
        ("init", "-q"),
        ("config", "user.email", "a@example.com"),
        ("config", "user.name", "A"),
        ("add", "."),
        ("commit", "-q", "-m", "init"),
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()
    (root / ".repowise").mkdir()
    (root / ".repowise" / "state.json").write_text(json.dumps({"last_sync_commit": head}))
    engine = create_async_engine(f"sqlite+aiosqlite:///{(root / '.repowise/wiki.db').as_posix()}")
    await init_db(engine)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with get_session(factory) as session:
        repo = await crud.upsert_repository(session, name="repo", local_path=str(root))
        rows = [
            {
                "kind": kind,
                "file_path": path,
                "symbol_name": symbol,
                "symbol_kind": symbol and "function",
                "confidence": confidence,
                "reason": "Nothing uses it",
                "lines": 4,
                "start_line": line,
                "end_line": line + 3,
                "safe_to_delete": safe,
            }
            for line, (kind, path, symbol, confidence, safe) in enumerate(_STORED, 1)
        ]
        await crud.replace_dead_code_findings(session, repo.id, rows)
    app = _create_test_app()
    app.state.engine, app.state.session_factory = engine, factory
    _reset_mcp_globals(mcp_mod)
    mcp_mod._session_factory, mcp_mod._repo_path = factory, str(root)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield _Index(root, factory, client, repo.id)
    _reset_mcp_globals(mcp_mod)
    await engine.dispose()


async def _summary(index: _Index) -> dict:
    return (await index.client.get(f"/api/repos/{index.repo_id}/dead-code/summary")).json()


async def test_the_default_list_and_its_count(index) -> None:
    rows, count, mcp_summary = await index.mcp()
    assert await index.cli() == await index.rest() == rows == _DEFAULT

    async with get_session(index.factory) as session:
        stored = await crud.get_dead_code_findings(session, index.repo_id)
        report = (await collect_first_look(session, index.repo_id)).section("dead_code")
    counts = {
        "mcp rows": count,
        "mcp summary": mcp_summary["total_findings"],
        "rest summary": (await _summary(index))["total_findings"],
        "init and update line": headline_counts(stored, {})["total_findings"],
        "report": report.facts["open_findings"],
    }
    assert counts == dict.fromkeys(counts, len(_DEFAULT))


@pytest.mark.parametrize(
    ("kind", "expected"),
    [("unused_export", _EXPORTS), ("unreachable_file", {("src/dead.py", None)})],
)
async def test_the_list_of_one_kind_and_its_count(index, kind, expected) -> None:
    rows, count, mcp_summary = await index.mcp(kind=kind)
    assert await index.cli("--kind", kind) == await index.rest(kind=kind) == rows == expected

    async with get_session(index.factory) as session:
        stored = await crud.get_dead_code_findings(session, index.repo_id)
        shown, _outside = await shown_production_findings(session, index.repo_id, kinds=(kind,))
        by_repo = await production_counts_by_repo(session, (kind,))
    counts = {
        "mcp rows": count,
        "mcp filtered": mcp_summary["filtered_findings"],
        "mcp summary": mcp_summary["by_kind"][kind],
        "rest summary": (await _summary(index))["by_kind"][kind],
        "overview": len(shown),
        "dashboard": by_repo[index.repo_id],
        "init and update line": headline_counts(stored, {})["by_kind"][kind],
    }
    assert counts == dict.fromkeys(counts, len(expected))


async def test_the_findings_that_need_a_look_and_their_count(index) -> None:
    rows, count, mcp_summary = await index.mcp(tier="low")
    assert await index.rest(tier="low") == rows == _LOW
    everything = await index.cli("--min-confidence", "0.4")
    assert everything == await index.rest(min_confidence=0.4) == _DEFAULT | _LOW

    async with get_session(index.factory) as session:
        stored = await crud.get_dead_code_findings(session, index.repo_id)
        report = (await collect_first_look(session, index.repo_id)).section("dead_code")
    counts = {
        "mcp rows": count,
        "mcp summary": mcp_summary["need_a_look"],
        "rest summary": (await _summary(index))["need_a_look"],
        "init and update line": headline_counts(stored, {})["need_a_look"],
        "report": report.facts["need_a_look"],
    }
    assert counts == dict.fromkeys(counts, len(_LOW))


async def test_what_is_safe_to_delete_and_its_count(index) -> None:
    rows, count, mcp_summary = await index.mcp(safe_only=True)
    assert await index.cli("--safe-only") == await index.rest(safe_only=True) == rows == _SAFE

    async with get_session(index.factory) as session:
        report = (await collect_first_look(session, index.repo_id)).section("dead_code")
    counts = {
        "mcp rows": count,
        "mcp summary": mcp_summary["safe_to_delete_count"],
        "rest summary": (await _summary(index))["safe_to_delete_count"],
        "report": report.facts["safe"],
    }
    assert counts == dict.fromkeys(counts, len(_SAFE))


async def test_a_component_snapshot_counts_the_list_of_everything_stored(index) -> None:
    files = {"src": ["src/dead.py", "src/maybe_dead.py", "src/live.py"]}
    async with get_session(index.factory) as session:
        rollup = (
            await component_rollups(session, index.repo_id, files, set(), every_stored=True)
        )["src"]

    assert rollup["dead_code"]["findings"] == len(_DEFAULT | _LOW)
