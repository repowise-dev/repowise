"""The workspace briefing: facts read from each member's index, one model call for
the text over them, and the text kept until what it is about changes."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from structlog.testing import capture_logs

from repowise.core import single_flight
from repowise.core.persistence.crud import upsert_changes
from repowise.core.persistence.models import Page, Repository
from repowise.core.update_lock import (
    init_in_progress,
    release_workspace_lock,
    update_workspace_lock,
)
from repowise.core.workspace import briefing as wb
from repowise.core.workspace import briefing_local as local
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig, ensure_workspace_data_dir
from repowise.core.workspace.origins import LinkStrategy
from repowise.core.workspace.registry import open_repo_db, repo_db_path
from repowise.core.workspace.system_graph import (
    SystemEdge,
    SystemGraph,
    SystemNode,
    _GraphBuilder,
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
    for bad in (None, "", "I cannot do that.", '{"overview": "cut o', '{"overview": 3}'):
        assert wb.read_reply(bad, built, wb.WorkspaceText()) is None
    half = wb.read_reply('{"overview": "A shop.", "changed": null}', built, wb.WorkspaceText())
    assert half == wb.WorkspaceText("A shop.", None)
    # So is work that rests on nothing the material listed.
    for work in (_item("web/pr-1", "api/pr-99"), {"title": "No changes"}, "words"):
        got = wb.read_reply(_reply(work), built, wb.WorkspaceText())
        assert got == wb.WorkspaceText("A shop.", None)
    assert wb.read_reply(_reply(_item("web/pr-1")), built, wb.WorkspaceText()).changed == []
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
    titled = [
        wb.build_briefing(
            [wb.RepoChanges(a, "", [_change(1, title=t)]) for a in ("web", "api")],
            [LINK], WINDOW,
        )
        for t in ("Pay by card", "Pay by bank transfer")
    ]  # fmt: skip
    assert titled[0].key != titled[1].key  # a corrected title is another text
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


def test_a_long_purpose_is_cut_once_for_the_model_and_the_reader():
    built = _built(purpose="word " * 5000)
    shown = built.facts["repos"][0]["purpose"]
    assert len(shown) <= 400 and shown.endswith("…")
    assert f"- web: {shown}" in built.material


def _table_edge(*links: tuple[str, float]) -> SystemGraph:
    """web and api joined on tables by (strategy, confidence) *links*, built as an update does."""
    graph = _GraphBuilder({})
    for n, (strategy, confidence) in enumerate(links):
        graph.add_edge("web", "api", "db", "exact", confidence, f"data::t{n}", strategy)
    nodes = [SystemNode(id=a, repo=a, service_path=None, name=a) for a in ("web", "api")]
    return SystemGraph(generated_at="", nodes=nodes, edges=list(graph._edges.values()))


def _told(links: list[wb.RepoLink]) -> list[str]:
    lines = _built(links=links).material.splitlines()
    return [ln.split(": ", 1)[1] for ln in lines if ln.startswith("- web -> api")]


NAMED = "names the same database tables (possibly in separate databases)"
USED = "uses database tables of names it declares (likely, not certainly, the same database)"


@pytest.mark.parametrize(
    ("links", "same_name", "told"),
    [
        ([(LinkStrategy.SHARED_TABLE, 0.85)], True, NAMED),
        ([(LinkStrategy.EXACT_ID, 0.7)], False, USED),
        # Both on one edge: the strongest speaks, and what it says is true of the edge.
        ([(LinkStrategy.SHARED_TABLE, 0.6), (LinkStrategy.EXACT_ID, 0.7)], False, USED),
        ([(LinkStrategy.EXACT_ID, 0.7), (LinkStrategy.SHARED_TABLE, 0.85)], True, NAMED),
    ],
)
def test_a_table_only_named_is_told_apart_from_one_that_is_queried(links, same_name, told):
    got = wb.repo_links(_table_edge(*links))
    assert got == [wb.RepoLink("web", "api", "db", len(links), same_name)]
    assert _told(got) == [told]


def test_a_query_found_where_only_names_matched_writes_the_overview_again():
    named, used = (_built(links=(wb.RepoLink("web", "api", "db", 1, s),)) for s in (True, False))
    assert named.overview_key != used.overview_key
    both = [wb.RepoLink("web", "api", "db", 2, True), wb.RepoLink("web", "api", "db", 1)]
    assert _told(both) == [NAMED, USED]


def test_a_cursor_reads_back_and_anything_else_is_refused():
    cursors = {"web": f"{NOW.isoformat()}~{'a' * 40}", "api": f"{NOW.isoformat()}~{'b' * 40}"}
    assert wb.parse_cursor(wb.format_cursor(cursors)) == cursors
    assert wb.format_cursor({}) is None
    deep = base64.urlsafe_b64encode(b"[" * 5000).decode()
    early = wb.format_cursor({"web": f"0001-01-01T00:00:00+05:00~{'a' * 40}"})
    for bad in ("x", "e30", "é", "bnVsbA", "WzFd", "eyJ3ZWIiOiJ4In0", "eyJ3ZWIiOjF9", deep, early):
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
        {"window": "since", "since": datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=5)))},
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


def _execute(repo: Path, sql: str) -> None:
    with contextlib.closing(sqlite3.connect(repo_db_path(repo))) as db:
        db.execute(sql)
        db.commit()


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
    _execute(ws.root / "api", "DROP TABLE health_findings")
    assert (await ws.read(prose=False))["unread"] == []
    _execute(ws.root / "api", "DROP TABLE changes")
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


@pytest.mark.parametrize("content", ["{", "[]", '{"version": 0}', '{"version": 1, "overviews": 3}'])
async def test_a_corrupt_text_file_reads_as_empty_and_is_written_again(ws, monkeypatch, content):
    provider = _use(monkeypatch, _reply(overview="Ein Geschäft."))
    path = ws.root / ".repowise-workspace" / local.BRIEFINGS_FILENAME
    path.write_text(content, encoding="utf-8")
    assert (await ws.read())["overview"] == "Ein Geschäft."
    assert list(json.loads(path.read_bytes())["overviews"].values()) == ["Ein Geschäft."]
    assert (await ws.read())["prose_status"] == "ready" and len(provider.systems) == 1


async def test_one_members_bad_value_is_that_members_alone(ws):
    _execute(ws.root / "api", "UPDATE changes SET merged_at = 'garbage'")
    with capture_logs() as logs:
        got = await ws.read(prose=False)
    assert got["unread"] == ["api"] and [r["alias"] for r in got["repos"]] == ["web"]
    assert [(e["log_level"], e["repo"]) for e in logs] == [("warning", "api")]


async def test_a_member_unread_for_a_moment_does_not_cost_a_second_overview(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    await ws.read()
    real, down = local._changes, True

    async def flaky(member, linked):
        if down and member.alias == "api":
            raise OSError("locked")
        return await real(member, linked)

    monkeypatch.setattr(local, "_changes", flaky)
    local._BUILT.clear()
    got = await ws.read()
    assert got["unread"] == ["api"] and got["prose_status"] == "writing"
    down = False  # nothing on disk moved, and the member is back all the same
    got = await ws.read()
    assert got["unread"] == [] and got["prose_status"] == "ready"
    assert len(provider.systems) == 1


async def test_a_member_unread_for_good_does_not_hold_the_text_for_ever(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    repo_db_path(ws.root / "api").write_bytes(b"damaged" * 500)
    assert (await ws.read())["prose_status"] == "writing" and provider.systems == []
    monkeypatch.setattr(local, "RETRY_SECONDS", 0.0)
    got = await ws.read()
    assert got["prose_status"] == "ready" and got["unread"] == ["api"]
    assert (await ws.read())["prose_status"] == "ready" and len(provider.systems) == 1


async def test_another_readers_success_does_not_release_a_build_without_the_member(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    real, built = local._built, []

    async def overtaken(root, roots, req):
        built.append(await real(root, roots, req))
        local._note_unread(roots, req.window, [])  # another reader has read every member since
        return built[-1]

    monkeypatch.setattr(local, "_built", overtaken)
    repo_db_path(ws.root / "api").write_bytes(b"damaged" * 500)
    got = await ws.read()
    assert got["unread"] == ["api"] and got["prose_status"] == "writing"
    assert built and provider.systems == []


async def test_a_member_that_fails_late_does_not_set_where_the_window_starts(ws):
    real = local._changes

    async def failing(member, linked):
        if member.alias == "web":
            raise ValueError("a row that does not parse")
        return await real(member, linked)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(local, "_changes", failing)
        got = await ws.read(prose=False)
    assert got["unread"] == ["web"] and got["repos"][0]["changes"] == 2
    assert got["window"]["until"] == (NOW - timedelta(days=365)).isoformat()
    assert got["window"]["since"] == (NOW - timedelta(days=372)).isoformat()


async def test_the_good_half_of_a_reply_is_kept_and_only_the_rest_asked_again(ws, monkeypatch):
    provider = _use(monkeypatch, '{"overview": "A \\ud83d shop.", "changed": null}')
    year = {"since": NOW - timedelta(days=500)}
    for _ in range(2):
        got = await ws.read("since", **year)
        assert (got["overview"], got["prose_status"]) == ("A ? shop.", "failed")
    assert len(provider.systems) == 1
    local._RUNS.failures.clear()  # as after the wait
    provider.reply = _reply()
    got = await ws.read("since", **year)
    assert (got["overview"], got["prose_status"]) == ("A ? shop.", "ready")
    assert '"overview"' not in provider.systems[1]


async def test_a_write_that_waited_its_turn_looks_again_before_it_pays(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    async with local._turn(ws.root.resolve()):
        assert (await ws.read(wait=0.0))["prose_status"] == "writing"
        reader = asyncio.create_task(ws.read())
        await asyncio.sleep(0.2)
        lock = init_in_progress(ws.root / "api")
        lock.__enter__()
    try:
        assert (await reader)["prose_status"] == "writing" and provider.systems == []
    finally:
        lock.__exit__(None, None, None)
    assert (await ws.read())["prose_status"] == "ready"


async def test_a_workspace_update_holds_the_text_back(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    assert update_workspace_lock(ws.root) is None
    try:
        assert (await ws.read())["prose_status"] == "writing" and provider.systems == []
    finally:
        release_workspace_lock(ws.root)
    assert (await ws.read())["prose_status"] == "ready"


async def test_text_the_file_does_not_take_is_served_and_written_later(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    path = ws.root / ".repowise-workspace" / local.BRIEFINGS_FILENAME
    path.mkdir()
    for _ in range(2):
        assert (await ws.read())["prose_status"] == "ready"
        local._RUNS.failures.clear()  # as after the wait
    assert len(provider.systems) == 1
    path.rmdir()
    await ws.read("since", since=NOW - timedelta(days=500))  # the next text written takes it along
    local._UNWRITTEN.clear()
    assert (await ws.read())["overview"] == "A shop."
    assert sum('"overview"' in s for s in provider.systems) == 1


async def test_unwritten_text_is_written_after_the_wait_without_another_call(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    path = ws.root / ".repowise-workspace" / local.BRIEFINGS_FILENAME
    path.mkdir()
    await ws.read()
    path.rmdir()
    await ws.read()
    assert not path.exists()  # not tried on every poll
    local._RUNS.failures.clear()  # as after the wait
    await ws.read()
    await asyncio.gather(*local._RUNS.tasks.values())
    assert (
        "A shop." in path.read_text(encoding="utf-8") and ws.root.resolve() not in local._UNWRITTEN
    )
    assert len(provider.systems) == 1


async def test_a_file_that_never_reads_is_a_failure_and_not_tried_on_every_poll(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    calls = 0

    def refused(*_args):
        nonlocal calls
        calls += 1
        raise PermissionError(13, "in use")

    monkeypatch.setattr(local, "_kept", refused)
    assert (await ws.read(wait=0.0))["prose_status"] == "writing"
    await asyncio.gather(*local._RUNS.tasks.values(), return_exceptions=True)
    for _ in range(3):
        assert (await ws.read(wait=0.0))["prose_status"] == "failed"
    assert calls == 5 and provider.systems == []  # one a request, and the one task's


async def test_a_cancelled_read_closes_every_index_it_opened(ws, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncEngine

    from repowise.core.workspace import registry

    opened, closed, slow = [], [], asyncio.Event()
    real_open, real_dispose, real_window = (
        registry.open_repo_db, AsyncEngine.dispose, local.resolve_window
    )  # fmt: skip

    async def opening(root, **kw):
        engine, sessions = await real_open(root, **kw)
        opened.append(engine)
        return engine, sessions

    async def window(*args):
        if len(opened) == 2 and not slow.is_set():
            slow.set()
            await asyncio.Event().wait()  # one member never finishes opening
        return await real_window(*args)

    async def dispose(self, *args, **kw):
        closed.append(self)
        await real_dispose(self, *args, **kw)

    monkeypatch.setattr(registry, "open_repo_db", opening)
    monkeypatch.setattr(local, "resolve_window", window)
    monkeypatch.setattr(AsyncEngine, "dispose", dispose)
    reader = asyncio.create_task(ws.read(prose=False))
    await slow.wait()
    await asyncio.sleep(0.3)  # the other member has opened by now
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader
    assert len(opened) == 2 and {id(e) for e in closed} == {id(e) for e in opened}


async def test_a_file_that_cannot_be_read_for_a_moment_loses_and_costs_nothing(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    await ws.read()
    path = ws.root / ".repowise-workspace" / local.BRIEFINGS_FILENAME
    before, read_bytes, refusals = path.read_bytes(), Path.read_bytes, 0

    def refused(self: Path) -> bytes:
        nonlocal refusals
        if self == path:
            refusals += 1
            raise PermissionError(13, "in use")
        return read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", refused)
    assert (await ws.read())["prose_status"] == "failed"
    built = next(iter(local._BUILT.values()))[1]
    local._keep(ws.root, built, wb.WorkspaceText("Another.", None))
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    assert refusals == 3 and path.read_bytes() == before
    local._UNWRITTEN.clear()
    assert (await ws.read())["prose_status"] == "ready" and len(provider.systems) == 1


async def test_a_malformed_item_is_dropped_and_not_served(ws, monkeypatch):
    provider = _use(monkeypatch, _reply(_item("web/pr-1", "api/pr-1")))
    year = {"since": NOW - timedelta(days=500)}
    await ws.read("since", **year)
    path = ws.root / ".repowise-workspace" / local.BRIEFINGS_FILENAME
    data = json.loads(path.read_text(encoding="utf-8"))
    ((key, items),) = data["since"].items()
    data["since"][key] = [{"title": "No changes"}, 3, *items]
    path.write_text(json.dumps(data), encoding="utf-8")
    got = await ws.read("since", **year)
    assert [i["title"] for i in got["changed"]] == ["Checkout works"]
    # With nothing usable left the text is missing, not "nothing spanned".
    data["since"][key] = [{"title": "No changes"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert [i["title"] for i in (await ws.read("since", **year))["changed"]] == ["Checkout works"]
    assert len(provider.systems) == 2


async def test_many_since_windows_leave_the_standing_text_in_place(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    await _store(ws.root / "api", [_row(3, NOW)])
    await ws.read()
    built = next(iter(local._BUILT.values()))[1]
    for n in range(local.KEPT + 5):
        facts = {**built.facts, "window": {**built.facts["window"], "kind": "since"}}
        local._keep(
            ws.root, replace(built, key=f"k{n}", facts=facts), wb.WorkspaceText("A shop.", [])
        )
    assert (await ws.read())["prose_status"] == "ready" and len(provider.systems) == 1


async def test_a_half_surrogate_in_the_file_is_served_clean_and_blocks_no_write(ws, monkeypatch):
    provider = _use(monkeypatch, _reply())
    await ws.read()
    path = ws.root / ".repowise-workspace" / local.BRIEFINGS_FILENAME
    path.write_text(path.read_text("utf-8").replace("A shop.", "A \\ud800 shop."), "utf-8")
    assert (await ws.read())["overview"] == "A ? shop."
    _link(ws.root, "http", "event")
    assert (await ws.read())["prose_status"] == "ready"
    assert len(json.loads(path.read_bytes())["overviews"]) == len(provider.systems) == 2


def test_two_event_loops_at_once_each_pay_at_most_once_and_the_text_stays(ws, monkeypatch):
    """The turn is per loop: the documented limit is one repeated call, never a lost answer."""
    provider = _use(monkeypatch, _reply(_item("web/pr-1", "api/pr-1")))
    year = {"since": NOW - timedelta(days=500)}
    together = threading.Barrier(2)

    def reader() -> dict:
        together.wait(timeout=30)
        return asyncio.run(ws.read("since", **year))

    with ThreadPoolExecutor(2) as pool:
        got = [f.result(timeout=60) for f in [pool.submit(reader) for _ in range(2)]]
    assert [g["prose_status"] for g in got] == ["ready"] * 2
    paid = len(provider.systems)
    assert 1 <= paid <= 2
    assert asyncio.run(ws.read("since", **year))["prose_status"] == "ready"
    texts = local._with(local._load(ws.root), local._UNWRITTEN.get(ws.root.resolve(), {}))
    assert len(texts["overviews"]) == len(texts["since"]) == 1
    assert len(provider.systems) == paid


def test_two_windows_at_once_work_in_a_second_event_loop(ws, monkeypatch):
    _use(monkeypatch, _reply())

    async def both() -> list[str]:
        local._BUILT.clear()
        path = ws.root / ".repowise-workspace" / local.BRIEFINGS_FILENAME
        path.unlink(missing_ok=True)
        got = await asyncio.gather(
            ws.read("since", since=NOW - timedelta(days=500)), ws.read("30d")
        )
        return [g["prose_status"] for g in got]

    for _ in range(3):
        assert asyncio.run(both()) == ["ready", "ready"]
    assert len([root for root, _ in local._WRITING if root == ws.root.resolve()]) == 1
