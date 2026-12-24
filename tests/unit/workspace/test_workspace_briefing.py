"""The workspace briefing: facts read from each member's index, one model call for
the text over them, and the text kept until what it is about changes."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core import single_flight
from repowise.core.persistence.crud import upsert_changes
from repowise.core.persistence.models import Page, Repository
from repowise.core.update_lock import init_in_progress
from repowise.core.workspace import briefing as wb
from repowise.core.workspace import briefing_local as local
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig, ensure_workspace_data_dir
from repowise.core.workspace.registry import open_repo_db, repo_db_path
from repowise.core.workspace.system_graph import (
    SystemEdge,
    SystemGraph,
    SystemNode,
    save_system_graph,
)

NOW = datetime(2026, 6, 30, tzinfo=UTC)
LINK = wb.RepoLink("web", "api", "http", 3)
WINDOW = {"kind": "7d", "since": None, "until": None, "cursor": None, "history_reset": False}


def _change(n: int, **over) -> wb.WorkspaceChange:
    return wb.WorkspaceChange(
        **{"id": f"pr-{n}", "title": f"change {n}", "head_sha": f"{n:040x}", "ref": f"#{n}", **over}
    )


def _built(web=(1,), api=(1,), links=(LINK,), **over) -> wb.WorkspaceBriefing:
    repos = [
        wb.RepoChanges("web", over.get("purpose", "The site."), [_change(n) for n in web]),
        wb.RepoChanges("api", "The service.", [_change(n) for n in api]),
    ]
    return wb.build_briefing(repos, links, WINDOW)


def _item(*ids: str, title: str = "Checkout works") -> dict:
    return {"title": title, "detail": "Both sides changed.", "changes": list(ids)}


def _reply(*items: dict, overview: str = "A shop.") -> str:
    return json.dumps({"overview": overview, "changed": list(items)})


class _Provider:
    provider_name = "fake"
    model_name = "fake-1"

    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply
        self.systems: list[str] = []

    async def generate(self, system, user, **kw):
        self.systems.append(system)
        await asyncio.sleep(0)
        if isinstance(self.reply, Exception):
            raise self.reply
        return SimpleNamespace(content=self.reply, stop_reason="end_turn")


# -- the reply is held to its evidence --------------------------------------------


def test_work_is_kept_only_with_listed_changes_in_two_repositories():
    text = wb.read_reply(
        _reply(
            _item("web/pr-1", "[api/pr-1]", "api/pr-99", title="Checkout — faster"),
            _item("web/pr-1", "api/pr-99", title="Cites a change the material did not list"),
            _item("web/pr-1", "web/pr-2", title="One repository"),
        ),
        _built(web=(1, 2)),
        wb.WorkspaceText(),
    )
    assert text.changed == [
        {
            "title": "Checkout, faster",
            "detail": "Both sides changed.",
            "changes": ["web/pr-1", "api/pr-1"],
        }
    ]


def test_a_fenced_reply_is_read_and_an_unusable_one_refused():
    built = _built()
    fenced = f"```json\n{_reply(_item('web/pr-1', 'api/pr-1'))}\n```"
    assert wb.read_reply(fenced, built, wb.WorkspaceText()).overview == "A shop."
    for bad in (None, "", "I cannot do that.", '{"overview": "cut o', '{"overview": "A shop."}'):
        assert wb.read_reply(bad, built, wb.WorkspaceText()) is None
    # Nothing spanning repositories is an answer, not a failure.
    assert wb.read_reply(_reply(), built, wb.WorkspaceText()).changed == []


async def test_no_call_without_links_or_with_nothing_missing():
    provider = _Provider(_reply())
    assert await wb.prose_from(provider, _built(links=())) == wb.WorkspaceText()
    kept = wb.WorkspaceText("A shop.", [])
    assert await wb.prose_from(provider, _built(), kept) == kept
    assert provider.systems == []


async def test_a_stored_build_writes_the_same_text():
    built = _built()
    stored = wb.WorkspaceBriefing.from_dict(json.loads(json.dumps(built.to_dict())))
    assert stored == built
    text = await wb.prose_from(_Provider(_reply(_item("web/pr-1", "api/pr-1"))), stored)
    shown = wb.served(stored, text, "ready")
    assert shown["changed"][0]["changes"][1] == {
        "repo": "api",
        "id": "pr-1",
        "ref": "#1",
        "title": "change 1",
    }


# -- what the text is kept under, and what the model reads --------------------------


def test_the_overview_outlives_changes_and_not_a_new_link():
    first, later = _built(), _built(web=(1, 2))
    assert first.overview_key == later.overview_key and first.key != later.key
    linked = _built(links=(LINK, wb.RepoLink("api", "web", "event", 1)))
    assert linked.overview_key != first.overview_key
    # An update that only rewords a purpose or counts a link again pays for nothing.
    same = _built(purpose="The web site.", links=(wb.RepoLink("web", "api", "http", 9),))
    assert (same.key, same.overview_key) == (first.key, first.overview_key)


def test_a_busy_repository_leaves_the_quiet_ones_their_share():
    built = _built(web=range(1, 500), api=range(1, 11))
    listed = [r["repo"] for r in built.refs.values()]
    assert listed.count("api") == 10
    assert listed.count("web") == wb.MATERIAL_CHANGES - 10
    assert built.material.count("\n- [") == wb.MATERIAL_CHANGES


def test_a_table_name_match_is_not_told_as_a_data_exchange():
    line = next(
        ln
        for ln in _built(links=(wb.RepoLink("web", "api", "db", 2),)).material.splitlines()
        if ln.startswith("- web -> api")
    )
    assert "names the same database tables" in line and "separate databases" in line
    assert "exchange" not in line and "share" not in line


def test_a_cursor_reads_back_and_anything_else_is_refused():
    cursors = {"web": f"{NOW.isoformat()}~{'a' * 40}", "api": f"{NOW.isoformat()}~{'b' * 40}"}
    assert wb.parse_cursor(wb.format_cursor(cursors)) == cursors
    assert wb.format_cursor({}) is None
    for bad in ("x", "é", "bnVsbA", "WzFd", "eyJ3ZWIiOiJ4In0", "eyJ3ZWIiOjF9"):
        with pytest.raises(ValueError):
            wb.parse_cursor(bad)


@pytest.mark.parametrize(
    "bad",
    [
        {"window": "1y"},
        {"window": "since"},
        {"since": NOW},
        {"after": "x"},
        {"window": "since", "since": NOW, "after": "x"},
    ],
)
def test_a_request_that_does_not_fit_together_is_refused(bad):
    with pytest.raises(ValueError):
        local.Request(**bad)


# -- a checkout ---------------------------------------------------------------------


def _row(n: int, merged: datetime) -> dict:
    return {
        "change_id": f"pr-{n}",
        "identity_kind": "pr",
        "identity_value": str(n),
        "shape": "squash",
        "forge": "github",
        "forge_ref": f"#{n}",
        "title": f"change {n}",
        "merged_at": merged,
        "head_sha": f"{n:040x}",
        "author_name": "Ann",
        "author_email": "ann@example.com",
        "commit_shas_json": "[]",
        "files_json": "[]",
        "files_changed": 1,
        "lines_added": 1,
        "lines_deleted": 0,
        "category": "feature",
        "metadata_source": "git",
    }


async def _store(repo: Path, rows: list[dict], *, new: bool = False) -> None:
    engine, sessions = await open_repo_db(repo, init=new)
    async with sessions() as session:
        if new:
            session.add(Repository(id=repo.name, name=repo.name, url="", local_path=str(repo)))
            await session.flush()
            session.add(
                Page(
                    id=f"repo_overview:{repo.name}",
                    repository_id=repo.name,
                    page_type="repo_overview",
                    title=repo.name,
                    content=f"# {repo.name}\n\nThis is the {repo.name} repository. It does one thing. And more.",
                    target_path=repo.name,
                    source_hash="x",
                    model_name="m",
                    provider_name="fake",
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
        await upsert_changes(session, repo.name, rows)
        await session.commit()
    await engine.dispose()


def _link(root: Path, *kinds: str) -> None:
    save_system_graph(
        SystemGraph(
            generated_at=NOW.isoformat(),
            nodes=[SystemNode(id=a, repo=a, service_path=None, name=a) for a in ("web", "api")],
            edges=[
                SystemEdge(
                    id=f"web->api:{kind}", source="web", target="api", kind=kind, weight=1,
                    confidence=1.0, match_type="exact", structural=True,
                )
                for kind in kinds
            ],
        ),
        root,
    )  # fmt: skip


@pytest.fixture
async def ws(tmp_path: Path) -> SimpleNamespace:
    """web and api, linked; api has been idle for a year."""
    for name, merged in (("web", NOW), ("api", NOW - timedelta(days=365))):
        (tmp_path / name / ".repowise").mkdir(parents=True)
        await _store(
            tmp_path / name, [_row(1, merged), _row(2, merged - timedelta(days=2))], new=True
        )
    config = WorkspaceConfig(
        repos=[RepoEntry(path="web", alias="web"), RepoEntry(path="api", alias="api")],
        default_repo="web",
    )
    ensure_workspace_data_dir(tmp_path)
    _link(tmp_path, "http")

    async def read(window: str = "7d", wait: float | None = None, **request) -> dict:
        prose = request.pop("prose", True)
        req = local.Request(window, **request)
        return await local.workspace_briefing(tmp_path, config, req, wait=wait, prose=prose)

    return SimpleNamespace(root=tmp_path, config=config, read=read)


def _use(monkeypatch, reply: str | Exception) -> _Provider:
    provider = _Provider(reply)
    monkeypatch.setattr(local, "prose_wanted", lambda _root: True)
    monkeypatch.setattr(
        "repowise.core.changes.summary.build_provider", lambda _root, _tracker: provider
    )
    return provider


async def test_the_window_counts_back_from_the_workspaces_newest_change(ws):
    got = await ws.read(prose=False)
    assert got["window"]["until"] == NOW.isoformat()
    assert got["window"]["since"] == (NOW - timedelta(days=7)).isoformat()
    assert {r["alias"]: r["changes"] for r in got["repos"]} == {"web": 2, "api": 0}
    assert got["repos"][0]["purpose"] == "This is the web repository. It does one thing."
    assert got["prose_status"] == "off" and got["unread"] == []


async def test_since_a_cursor_shows_what_each_repository_stored_after_it(ws):
    cursor = (await ws.read(prose=False))["window"]["cursor"]
    # Merged long ago and indexed only now: new to this reader.
    await _store(ws.root / "api", [_row(3, NOW - timedelta(days=400))])
    got = await ws.read("since", since=NOW, after=cursor, prose=False)
    assert {r["alias"]: r["changes"] for r in got["repos"]} == {"web": 0, "api": 1}
    assert got["window"]["cursor"] != cursor and not got["window"]["history_reset"]


async def test_a_member_that_cannot_be_read_is_named_and_keeps_its_place(ws):
    cursor = (await ws.read(prose=False))["window"]["cursor"]
    db = repo_db_path(ws.root / "api")
    db.write_bytes(b"not a database, whatever its name says" * 100)
    got = await ws.read("since", since=NOW, after=cursor, prose=False)
    assert got["unread"] == ["api"] and [r["alias"] for r in got["repos"]] == ["web"]
    assert wb.parse_cursor(got["window"]["cursor"])["api"] == wb.parse_cursor(cursor)["api"]


async def test_a_member_never_indexed_is_named_and_given_no_index(ws):
    ws.config.repos.append(RepoEntry(path="new", alias="new"))
    (ws.root / "new").mkdir()
    assert (await ws.read(prose=False))["unread"] == ["new"]
    assert list((ws.root / "new").iterdir()) == []


async def test_an_older_index_is_read_as_far_as_the_briefing_needs(ws):
    def drop(table: str) -> None:
        with contextlib.closing(sqlite3.connect(repo_db_path(ws.root / "api"))) as db:
            db.execute(f"DROP TABLE {table}")
            db.commit()

    drop("health_findings")
    assert (await ws.read(prose=False))["unread"] == []
    drop("changes")
    assert (await ws.read(prose=False))["unread"] == ["api"]


async def test_no_cursor_and_no_call_while_a_member_is_indexed(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    with init_in_progress(ws.root / "api"):
        got = await ws.read()
    assert got["window"]["cursor"] is None and got["prose_status"] == "writing"
    assert provider.systems == []
    assert (await ws.read())["window"]["cursor"]


async def test_only_the_part_that_is_missing_is_paid_for(ws, monkeypatch):
    provider = _use(monkeypatch, _reply(_item("web/pr-1", "api/pr-1")))
    first = await ws.read("since", since=NOW - timedelta(days=500))
    assert first["prose_status"] == "ready" and first["overview"] == "A shop."
    assert [c["repo"] for c in first["changed"][0]["changes"]] == ["web", "api"]
    assert await ws.read("since", since=NOW - timedelta(days=500)) == first
    assert len(provider.systems) == 1

    await _store(ws.root / "web", [_row(3, NOW)])
    assert (await ws.read("since", since=NOW - timedelta(days=500)))["prose_status"] == "ready"
    assert '"overview"' not in provider.systems[1] and '"changed"' in provider.systems[1]

    _link(ws.root, "http", "event")
    await ws.read()  # only web changed in these 7 days, so there is no work to look for
    assert '"overview"' in provider.systems[2] and '"changed"' not in provider.systems[2]
    assert len(provider.systems) == 3


async def test_repositories_without_a_link_get_no_text(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    _link(ws.root)
    assert (await ws.read())["prose_status"] == "none"
    assert provider.systems == []


async def test_readers_of_one_briefing_share_one_call_and_two_windows_one_overview(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    year = {"since": NOW - timedelta(days=500)}
    got = await asyncio.gather(ws.read("since", **year), ws.read("since", **year), ws.read())
    assert [g["prose_status"] for g in got] == ["ready"] * 3
    assert sum('"overview"' in s for s in provider.systems) == 1
    assert sum('"changed"' in s for s in provider.systems) == 1


async def test_a_reader_is_not_kept_waiting(ws, monkeypatch):
    _use(monkeypatch, _reply())
    assert (await ws.read(wait=0.0))["prose_status"] == "writing"
    await asyncio.gather(*local._RUNS.tasks.values())
    assert (await ws.read(wait=0.0))["prose_status"] == "ready"


@pytest.mark.parametrize("reply", [RuntimeError("down"), "no json here"])
async def test_a_failed_call_waits_before_it_is_tried_again(ws, monkeypatch, reply):
    provider = _use(monkeypatch, reply)
    assert (await ws.read())["prose_status"] == "failed"
    assert (await ws.read())["prose_status"] == "failed"
    assert len(provider.systems) == 1
    monkeypatch.setattr(single_flight, "RETRY_SECONDS", 0.0)
    provider.reply = _reply()
    assert (await ws.read())["prose_status"] == "ready"


@pytest.mark.parametrize(
    "content", ["{", "[]", '{"version": 0}', '{"version": 1, "overviews": [], "windows": 3}']
)
async def test_a_corrupt_text_file_reads_as_empty_and_is_written_again(ws, monkeypatch, content):
    provider = _use(monkeypatch, _reply(overview="Ein Geschäft."))
    path = ws.root / ".repowise-workspace" / local.BRIEFINGS_FILENAME
    path.write_text(content, encoding="utf-8")
    assert (await ws.read())["overview"] == "Ein Geschäft."
    assert "Geschäft" in path.read_text(encoding="utf-8")
    assert (await ws.read())["prose_status"] == "ready" and len(provider.systems) == 1
