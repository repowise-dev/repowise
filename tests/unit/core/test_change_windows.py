"""Briefing windows over real git histories: "since last visit" by change
identity, rewritten history, release branches, merge shapes, time zones and
stable ranking across windows."""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from repowise.core import attribution
from repowise.core.changes import briefing as br
from repowise.core.changes.reconstruct import reconstruct_changes
from repowise.core.changes.store import refresh_changes

#: 2026-03-10 12:00:00 UTC.
T0 = 1_773_144_000


class _Repo:
    """A git repo whose every commit has an exact committer time and offset."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Ann")
        self.git("config", "user.email", "ann@example.com")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args: str, at: int = T0, tz: str = "+0000") -> str:
        env = {
            **os.environ,
            "GIT_AUTHOR_DATE": f"{at} {tz}",
            "GIT_COMMITTER_DATE": f"{at} {tz}",
        }
        return subprocess.run(
            ["git", *args], cwd=self.root, env=env, check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, path: str, message: str, *, at: int, tz: str = "+0000") -> str:
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"def f_{abs(hash((path, at))) % 10_000}():\n    return {at}\n", "utf-8")
        self.git("add", path, at=at, tz=tz)
        self.git("commit", "-q", "-m", message, at=at, tz=tz)
        return self.git("rev-parse", "HEAD")

    def merge(self, branch: str, message: str, *, at: int) -> str:
        self.git("merge", "-q", "--no-ff", branch, "-m", message, at=at)
        return self.git("rev-parse", "HEAD")


@pytest.fixture(autouse=True)
def _quiet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(attribution, "user_config_path", lambda: tmp_path / "home" / "c.yaml")
    monkeypatch.setattr(br, "prose_wanted", lambda _root: False)


@pytest.fixture
async def store(tmp_path: Path):
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import get_session

    r = _Repo(tmp_path / "repo")
    r.commit("README.md", "Initial commit", at=T0 - 60 * 86_400)
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    factory = create_session_factory(engine)
    async with get_session(factory) as session:
        repo_id = (await upsert_repository(session, name="repo", local_path=str(r.root))).id
    yield r, factory, repo_id
    await engine.dispose()


async def _index(factory, repo_id: str, r: _Repo, *, rebuild: bool = False) -> None:
    from repowise.core.persistence.database import get_session

    async with get_session(factory) as session:
        await refresh_changes(session, repo_id, r.root, rebuild=rebuild)


async def _brief(factory, repo_id: str, r: _Repo, **req) -> dict:
    out = await br.briefing(factory, repo_id, r.root, br.Request(**req), wait=None)
    assert out is not None
    return out


async def _window_ids(factory, repo_id: str, r: _Repo, **req) -> list[str]:
    from repowise.core.persistence.database import get_session

    request = br.Request(**req)
    async with get_session(factory) as session:
        window = await br.resolve_window(
            session, repo_id, request.window, request.since, request.after
        )
        rows = await br.window_rows(session, repo_id, window)
    return [row.change_id for row in rows]


async def _next_visit(factory, repo_id: str, r: _Repo, last: dict) -> list[str]:
    """The change ids a reader who saw *last* gets on their next visit."""
    w = last["window"]
    return await _window_ids(
        factory,
        repo_id,
        r,
        window="since",
        since=datetime.fromisoformat(w["until"]),
        after=w["cursor"],
    )


# -- since last visit, by identity ----------------------------------------------------


@pytest.mark.asyncio
async def test_a_change_merged_in_the_same_second_and_indexed_later_shows_next_visit(store):
    r, factory, repo_id = store
    r.commit("src/a.py", "feat: a (#1)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)
    seen = await _brief(factory, repo_id, r)
    assert seen["window"]["cursor"] and seen["window"]["history_reset"] is False
    r.commit("src/b.py", "feat: b (#2)", at=T0)  # same second as #1
    await _index(factory, repo_id, r)
    assert await _next_visit(factory, repo_id, r, seen) == ["pr-2"]
    # The old timestamp rule (one second after the marker) would have lost it.
    old = await _window_ids(
        factory,
        repo_id,
        r,
        window="since",
        since=datetime.fromisoformat(seen["window"]["until"]) + timedelta(seconds=1),
    )
    assert old == []


@pytest.mark.asyncio
async def test_a_backdated_change_indexed_after_the_visit_still_shows(store):
    r, factory, repo_id = store
    r.commit("src/a.py", "feat: a (#1)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)
    seen = await _brief(factory, repo_id, r)
    r.commit("src/b.py", "feat: b (#2)", at=T0 - 3_600)  # committer clock an hour behind
    await _index(factory, repo_id, r)
    assert await _next_visit(factory, repo_id, r, seen) == ["pr-2"]


@pytest.mark.asyncio
async def test_nothing_new_reads_as_nothing_new_even_after_a_full_rebuild(store):
    r, factory, repo_id = store
    r.commit("src/a.py", "feat: a (#1)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)
    seen = await _brief(factory, repo_id, r)
    await _index(factory, repo_id, r, rebuild=True)  # `repowise init` again
    assert await _next_visit(factory, repo_id, r, seen) == []
    again = await _brief(
        factory,
        repo_id,
        r,
        window="since",
        since=datetime.fromisoformat(seen["window"]["until"]),
        after=seen["window"]["cursor"],
    )
    assert again["window"]["changes"] == 0 and again["window"]["history_reset"] is False


@pytest.mark.asyncio
async def test_a_force_push_to_older_history_says_history_was_reset(store):
    r, factory, repo_id = store
    base = r.commit("src/a.py", "feat: a (#1)", at=T0)
    r.commit("src/b.py", "feat: b (#2)", at=T0 + 60)
    await _index(factory, repo_id, r, rebuild=True)
    seen = await _brief(factory, repo_id, r)
    r.git("reset", "-q", "--hard", base)
    await _index(factory, repo_id, r)  # off history: the store rebuilds
    out = await _brief(
        factory,
        repo_id,
        r,
        window="since",
        since=datetime.fromisoformat(seen["window"]["until"]),
        after=seen["window"]["cursor"],
    )
    assert out["window"]["history_reset"] is True
    assert out["window"]["changes"] == 0
    # The store now ends no later than the marker: a reader must take this
    # older cursor as the baseline (since-marker.ts does on history_reset).
    assert (
        br.parse_cursor(out["window"]["cursor"])[0] <= br.parse_cursor(seen["window"]["cursor"])[0]
    )
    # The new cursor is a fresh baseline: the next visit is not reset again.
    nxt = await _brief(
        factory,
        repo_id,
        r,
        window="since",
        since=datetime.fromisoformat(out["window"]["until"]),
        after=out["window"]["cursor"],
    )
    assert nxt["window"]["history_reset"] is False
    assert nxt["window"]["history_rebuilt"] is False


@pytest.mark.asyncio
async def test_rewritten_history_shows_the_rewritten_changes(store):
    r, factory, repo_id = store
    base = r.commit("src/a.py", "feat: a (#1)", at=T0)
    r.commit("src/b.py", "feat: b (#2)", at=T0 + 60)
    await _index(factory, repo_id, r, rebuild=True)
    seen = await _brief(factory, repo_id, r)
    r.git("reset", "-q", "--hard", base)
    r.commit("src/b.py", "feat: b, reworked (#3)", at=T0 + 30)
    await _index(factory, repo_id, r)
    assert await _next_visit(factory, repo_id, r, seen) == ["pr-3"]


@pytest.mark.asyncio
async def test_a_release_branch_merged_after_the_visit_brings_its_prs_into_the_new_window(store):
    r, factory, repo_id = store
    r.git("checkout", "-q", "-b", "release", at=T0)
    r.commit("src/fix.py", "fix: guard (#5)", at=T0)  # squash on the release branch
    r.git("checkout", "-q", "-b", "feature", at=T0)
    r.commit("src/feat.py", "feat: x", at=T0 + 60)
    r.git("checkout", "-q", "release", at=T0)
    r.merge("feature", "Merge pull request #6 from me/feature\n\nfeat: x", at=T0 + 120)
    r.git("checkout", "-q", "main", at=T0)
    r.commit("src/main.py", "feat: main (#7)", at=T0 + 3_600)
    await _index(factory, repo_id, r, rebuild=True)
    seen = await _brief(factory, repo_id, r)  # the visit, before the release lands
    merge = r.merge("release", "Merge branch 'release'", at=T0 + 7_200)
    await _index(factory, repo_id, r)
    assert sorted(await _next_visit(factory, repo_id, r, seen)) == ["pr-5", "pr-6"]
    # Both landed on main with the merge, not when they landed on the branch.
    out = await _brief(factory, repo_id, r)
    landed = {c["id"]: c["merged_at"] for t in out["themes"] for c in t["changes"]}
    when = datetime.fromtimestamp(T0 + 7_200, tz=UTC).isoformat()
    assert landed.get("pr-5") == when and landed.get("pr-6") == when
    # The bookkeeping merge itself is dropped: nothing is left to it.
    assert f"merge-{merge}" not in await _window_ids(factory, repo_id, r, window="30d")
    # The next update starts from the merge that landed them, not from inside
    # it: nothing is read twice and the merge does not come back.
    after = await _brief(factory, repo_id, r)
    r.commit("src/later.py", "feat: later (#8)", at=T0 + 9_000)
    await _index(factory, repo_id, r)
    assert await _next_visit(factory, repo_id, r, after) == ["pr-8"]
    assert f"merge-{merge}" not in await _window_ids(factory, repo_id, r, window="30d")


@pytest.mark.asyncio
async def test_a_store_built_afresh_reads_as_reset_not_as_all_history(store, tmp_path):
    from repowise.core.persistence.crud import delete_changes
    from repowise.core.persistence.database import get_session

    r, factory, repo_id = store
    r.commit("src/a.py", "feat: a (#1)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)
    seen = await _brief(factory, repo_id, r)
    r.commit("src/b.py", "feat: b (#2)", at=T0 + 60)
    async with get_session(factory) as session:  # a new database, `init --force`
        await delete_changes(session, repo_id)
    await _index(factory, repo_id, r, rebuild=True)
    out = await _brief(
        factory,
        repo_id,
        r,
        window="since",
        since=datetime.fromisoformat(seen["window"]["until"]),
        after=seen["window"]["cursor"],
    )
    assert out["window"]["history_reset"] is True
    # Said apart from a rewrite: the reader's exact place is lost, so the UI
    # can say the window is by merge date, not "the changes stored since".
    assert out["window"]["history_rebuilt"] is True
    # Counted from the reader's date, not every change in the new store.
    ids = await _window_ids(
        factory,
        repo_id,
        r,
        window="since",
        since=datetime.fromisoformat(seen["window"]["until"]),
        after=seen["window"]["cursor"],
    )
    assert sorted(ids) == ["pr-1", "pr-2"]  # the marker's own change shows again, inclusive
    assert out["window"]["changes"] == 2


@pytest.mark.asyncio
async def test_no_cursor_is_handed_out_while_an_index_runs(store, monkeypatch):
    r, factory, repo_id = store
    r.commit("src/a.py", "feat: a (#1)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)
    monkeypatch.setattr(br, "index_running", lambda _root: True)
    out = await br.briefing(factory, repo_id, r.root, br.Request(), wait=0)
    assert out["window"]["cursor"] is None


@pytest.mark.asyncio
async def test_a_window_longer_than_the_indexed_history_says_where_history_starts(store):
    r, factory, repo_id = store
    r.commit("src/a.py", "feat: a (#1)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)
    out = await _brief(factory, repo_id, r, window="30d")
    # The store's oldest change is the seed, 60 days back: 30 days are covered.
    assert out["window"]["history_from"] is None
    from sqlalchemy import delete

    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import Change

    async with get_session(factory) as session:  # the commit limit cut older history
        await session.execute(delete(Change).where(Change.change_id != "pr-1"))
    out = await _brief(factory, repo_id, r, window="30d")
    assert out["window"]["history_from"] == datetime.fromtimestamp(T0, tz=UTC).isoformat()


# -- merge shapes ------------------------------------------------------------------------


def _reconstructed(r: _Repo):
    from repowise.core.git_repo import Repo

    repo = Repo(r.root)
    try:
        return reconstruct_changes(repo, "github", limit=100)
    finally:
        repo.close()


def test_an_update_from_a_change_split_out_of_a_merge_does_not_read_the_merge_again(tmp_path):
    from repowise.core.git_repo import Repo

    r = _Repo(tmp_path / "repo")
    r.commit("README.md", "Initial commit", at=T0)
    r.git("checkout", "-q", "-b", "release", at=T0)
    r.commit("src/fix.py", "fix: guard (#5)", at=T0 + 10)
    r.git("checkout", "-q", "-b", "feature", at=T0)
    r.commit("src/feat.py", "feat: x", at=T0 + 20)
    r.git("checkout", "-q", "release", at=T0)
    pr6 = r.merge("feature", "Merge pull request #6 from me/feature\n\nfeat: x", at=T0 + 30)
    r.git("checkout", "-q", "main", at=T0)
    r.commit("src/main.py", "feat: main (#7)", at=T0 + 40)
    r.merge("release", "Merge branch 'release'", at=T0 + 50)
    r.commit("src/later.py", "feat: later (#8)", at=T0 + 60)
    # pr-6 shares the merge's time, so it can be the newest stored change an
    # update starts from; its head is off the main line.
    landed = datetime.fromtimestamp(T0 + 50, tz=UTC)
    repo = Repo(r.root)
    try:
        got = reconstruct_changes(
            repo, "github", limit=100, since_sha=pr6, taken={}, since_at=landed
        )
        # Without the time it was stored at, the landing merge cannot be trusted.
        assert reconstruct_changes(repo, "github", limit=100, since_sha=pr6, taken={}) is None
    finally:
        repo.close()
    assert [c.change_id for c in got] == ["pr-8"]


def test_a_main_line_rewritten_around_a_split_out_change_rebuilds(tmp_path):
    from repowise.core.git_repo import Repo

    r = _Repo(tmp_path / "repo")
    base = r.commit("README.md", "Initial commit", at=T0)
    r.git("checkout", "-q", "-b", "release", at=T0)
    pr5 = r.commit("src/fix.py", "fix: guard (#5)", at=T0 + 10)
    r.git("checkout", "-q", "main", at=T0)
    r.merge("release", "Merge branch 'release'", at=T0 + 50)
    # Force-push: main rebuilt from base with other work, the release merged anew.
    r.git("reset", "-q", "--hard", base, at=T0)
    r.commit("src/other.py", "feat: other (#9)", at=T0 + 60)
    r.merge("release", "Merge branch 'release'", at=T0 + 70)
    repo = Repo(r.root)
    try:
        got = reconstruct_changes(
            repo,
            "github",
            limit=100,
            since_sha=pr5,
            taken={},
            since_at=datetime.fromtimestamp(T0 + 50, tz=UTC),
        )
    finally:
        repo.close()
    assert got is None  # the caller rebuilds, so pr-9 is not skipped


def test_a_back_merged_branch_inside_a_release_merge_claims_only_its_own_commits(tmp_path):
    r = _Repo(tmp_path / "repo")
    r.commit("README.md", "Initial commit", at=T0)
    r.git("checkout", "-q", "-b", "release", at=T0)
    r.commit("src/r1.py", "fix: on release (#20)", at=T0 + 10)
    r.git("checkout", "-q", "-b", "feature", at=T0)
    r.commit("src/f1.py", "f1", at=T0 + 20)
    r.git("checkout", "-q", "main", at=T0)
    main_work = r.commit("src/m.py", "feat: main work (#21)", at=T0 + 30)
    r.git("checkout", "-q", "feature", at=T0)
    r.merge("main", "Merge branch 'main' into feature", at=T0 + 40)  # back-merge
    r.commit("src/f2.py", "f2", at=T0 + 50)
    r.git("checkout", "-q", "release", at=T0)
    r.merge("feature", "Merge pull request #22 from me/feature\n\nfeat: f", at=T0 + 60)
    r.git("checkout", "-q", "main", at=T0)
    r.merge("release", "Merge branch 'release'", at=T0 + 70)
    got = {c.change_id: c for c in _reconstructed(r)}
    assert set(got) >= {"pr-20", "pr-21", "pr-22"}
    assert main_work not in got["pr-22"].commit_shas
    assert got["pr-20"].commit_shas == [got["pr-20"].head_sha]
    shas = [s for c in got.values() for s in c.commit_shas]
    assert len(shas) == len(set(shas))


def test_named_squash_and_unnamed_merges_group_as_documented(tmp_path):
    r = _Repo(tmp_path / "repo")
    r.commit("README.md", "Initial commit", at=T0)
    # A named merge: one change, its branch commits inside.
    r.git("checkout", "-q", "-b", "named", at=T0)
    r.commit("src/n1.py", "n1", at=T0 + 10)
    r.commit("src/n2.py", "n2", at=T0 + 20)
    r.git("checkout", "-q", "main", at=T0)
    r.merge("named", "Merge pull request #10 from me/named\n\nfeat: named", at=T0 + 30)
    # A squash: one change.
    r.commit("src/s.py", "feat: squashed (#11)", at=T0 + 40)
    # An unnamed merge carrying a squash and a loose commit: the squash comes
    # out on its own, the merge keeps the loose commit.
    r.git("checkout", "-q", "-b", "side", at=T0)
    r.commit("src/carried.py", "fix: carried (#12)", at=T0 + 50)
    r.commit("src/loose.py", "wip loose", at=T0 + 60)
    r.git("checkout", "-q", "main", at=T0)
    merge = r.merge("side", "Merge branch 'side'", at=T0 + 70)
    got = {c.change_id: c for c in _reconstructed(r)}
    assert len(got["pr-10"].commit_shas) == 2 and got["pr-10"].shape == "merge"
    assert got["pr-11"].shape == "squash"
    assert got["pr-12"].commit_shas and {p for p, _, _ in got["pr-12"].files} == {"src/carried.py"}
    rest = got[f"merge-{merge}"]
    assert {p for p, _, _ in rest.files} == {"src/loose.py"}
    # The carried change landed with the merge.
    assert got["pr-12"].merged_at == got[f"merge-{merge}"].merged_at
    # No commit is counted twice.
    shas = [s for c in got.values() for s in c.commit_shas]
    assert len(shas) == len(set(shas))


def test_a_residual_merge_reads_structure_only_for_its_own_files():
    from types import SimpleNamespace

    from repowise.core.analysis.change_health.sources import FileChange, RevisionPair
    from repowise.core.changes.collect import _own_paths

    pair = RevisionPair(
        "m^",
        "m",
        "b" * 40,
        "m" * 40,
        False,
        [
            FileChange("src/carried.py", None, "added"),
            FileChange("src/loose.py", None, "added"),
        ],
    )
    files = '[{"path": "src/loose.py", "added": 1, "deleted": 0}]'
    residual = SimpleNamespace(identity_kind="merge", files_json=files, files_changed=1)
    assert [c.head_path for c in _own_paths(pair, residual).changes] == ["src/loose.py"]
    # A named change, or a capped file list, reads the whole diff.
    named = SimpleNamespace(identity_kind="pr", files_json=files, files_changed=1)
    assert len(_own_paths(pair, named).changes) == 2
    capped = SimpleNamespace(identity_kind="merge", files_json=files, files_changed=1_500)
    assert len(_own_paths(pair, capped).changes) == 2


# -- time zones -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_equivalent_instants_select_the_same_changes(store):
    r, factory, repo_id = store
    # Committed in four zones; the US one across the 2026-03-08 DST change.
    r.commit("src/a.py", "feat: a (#1)", at=T0 - 3 * 86_400, tz="-0800")  # PST
    r.commit("src/b.py", "feat: b (#2)", at=T0 - 86_400, tz="-0700")  # PDT
    r.commit("src/c.py", "feat: c (#3)", at=T0, tz="+0530")
    r.commit("src/d.py", "feat: d (#4)", at=T0 + 60, tz="+0000")
    await _index(factory, repo_id, r, rebuild=True)
    instant = datetime.fromtimestamp(T0 - 2 * 86_400, tz=UTC)
    from datetime import timezone

    zones = [UTC, timezone(timedelta(hours=5, minutes=30)), timezone(timedelta(hours=-7))]
    picked = [
        sorted(await _window_ids(factory, repo_id, r, window="since", since=instant.astimezone(z)))
        for z in zones
    ]
    assert picked == [["pr-2", "pr-3", "pr-4"]] * 3


# -- window endpoints --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_until_is_the_newest_change_in_the_window_and_inclusive(store):
    from repowise.core.persistence.crud import ChangeFilter, list_changes
    from repowise.core.persistence.database import get_session

    r, factory, repo_id = store
    r.commit("src/a.py", "feat: a (#1)", at=T0)
    r.commit("src/b.py", "feat: b (#2)", at=T0 + 60)
    await _index(factory, repo_id, r, rebuild=True)
    out = await _brief(factory, repo_id, r)
    until = datetime.fromisoformat(out["window"]["until"])
    assert until == datetime.fromtimestamp(T0 + 60, tz=UTC)
    # Replaying the shown window through the list filter keeps its newest change.
    async with get_session(factory) as session:
        rows, _ = await list_changes(
            session,
            repo_id,
            ChangeFilter(since=datetime.fromisoformat(out["window"]["since"]), through=until),
            limit=None,
        )
    assert len(rows) == out["window"]["changes"] == 2


def test_a_cursor_is_checked():
    with pytest.raises(ValueError):
        br.Request(window="since", since=datetime.now(UTC), after="garbage")
    with pytest.raises(ValueError):
        br.Request(window="7d", after=br.format_cursor(datetime.now(UTC), "ab" * 20))
    with pytest.raises(ValueError):  # before the first year in UTC
        br.parse_cursor(f"0001-01-01T00:00:00+05:00~{'ab' * 20}")
    at = datetime(2026, 3, 10, 12, 0, 0, 123456, tzinfo=UTC)
    assert br.parse_cursor(br.format_cursor(at, "ab" * 20)) == (at, "ab" * 20)


# -- ranking stable across windows -------------------------------------------------------


@pytest.mark.asyncio
async def test_opening_another_window_leaves_a_windows_ranking_as_it_was(store, monkeypatch):
    from repowise.core.changes import ranking

    r, factory, repo_id = store
    monkeypatch.setattr(ranking, "STRUCTURE_CHANGES", 1)
    big = "\n".join(f"def f{i}():\n    return {i}\n" for i in range(40))
    (r.root / "src").mkdir(exist_ok=True)
    (r.root / "src" / "big.py").write_text(big, "utf-8")
    r.git("add", ".", at=T0 - 20 * 86_400)
    r.git("commit", "-q", "-m", "feat: big (#1)", at=T0 - 20 * 86_400)
    r.commit("src/small.py", "feat: small (#2)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)
    first = await _brief(factory, repo_id, r, window="30d")
    # 7d holds only the small change, so it reads (and keeps) its shape.
    await _brief(factory, repo_id, r, window="7d")
    again = await _brief(factory, repo_id, r, window="30d")
    assert again["coverage"] == first["coverage"]
    assert again["ranked"] == first["ranked"]
    assert again["shape"] == first["shape"]


# -- what the window did to the public interface ----------------------------------------


def _write(r: _Repo, files: dict[str, str], message: str, *, at: int) -> str:
    for path, text in files.items():
        file = r.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, "utf-8")
    r.git("add", "-A", at=at)
    r.git("commit", "-q", "-m", message, at=at)
    return r.git("rev-parse", "HEAD")


@pytest.mark.asyncio
async def test_what_might_break_is_the_difference_between_the_windows_two_ends(store):
    r, factory, repo_id = store
    day = 86_400
    base = "def keep():\n    pass\n\n\ndef old():\n    pass\n\n\ndef back():\n    pass\n"
    _write(r, {"src/api.py": base, "src/other.py": "x = 1\n"}, "feat: api (#1)", at=T0 - 20 * day)
    born = base + "\n\ndef brief():\n    pass\n"
    _write(r, {"src/api.py": born.replace("def back", "def gone")}, "feat: brief (#2)", at=T0 - 3 * day)
    gone = base.replace("def old():\n    pass\n\n\n", "")
    _write(r, {"src/api.py": gone}, "refactor: drop (#3)", at=T0 - 2 * day)
    # Newer changes to the file, and elsewhere, that broke nothing.
    _write(r, {"src/api.py": gone + "\n\nLATER = 1\n"}, "feat: later (#4)", at=T0 - day)
    _write(r, {"src/other.py": "x = 2\n"}, "fix: other (#5)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)

    out = await _brief(factory, repo_id, r)
    # ``brief`` was born and removed inside the window, ``back`` was removed
    # and restored: neither breaks a reader who was on its first commit.
    assert [(b["symbol"], b["change_id"], b["certainty"]) for b in out["might_break"]] == [
        ("old", "pr-3", "measured")
    ]
    assert out["coverage"]["complete"] is True


@pytest.mark.asyncio
async def test_the_compare_reads_what_the_index_parsed(store, monkeypatch):
    from repowise.core.analysis.change_health import analyzer
    from repowise.core.ingestion import compute_content_hash
    from repowise.core.ingestion.parse_cache import ParseCache

    r, factory, repo_id = store
    old, new = "def keep():\n    pass\n\n\ndef old():\n    pass\n", "def keep():\n    pass\n"
    _write(r, {"src/api.py": old}, "feat: api (#1)", at=T0 - 20 * 86_400)
    _write(r, {"src/api.py": new}, "refactor: drop (#2)", at=T0)
    parse, parsed = analyzer._parse_one, []
    monkeypatch.setattr(
        analyzer, "_parse_one", lambda info, raw, c: parsed.append(raw) or parse(info, raw, c)
    )
    cache = ParseCache(r.root / ".repowise")
    info = analyzer._file_info("src/api.py", "python", new.encode())
    cache.put(parse(info, new.encode(), None), compute_content_hash(new.encode()))
    cache._path.parent.mkdir(exist_ok=True)
    cache.save()
    before = cache._path.read_bytes()

    await _index(factory, repo_id, r, rebuild=True)
    out = await _brief(factory, repo_id, r)
    assert [b["symbol"] for b in out["might_break"]] == ["old"]
    # Only the older side is parsed, and the index's file is left as it was.
    assert parsed == [old.encode()]
    assert cache._path.read_bytes() == before


@pytest.mark.asyncio
async def test_a_break_inside_a_merged_branch_is_named_by_the_change_that_carried_it(store):
    r, factory, repo_id = store
    two = "def one():\n    pass\n\n\ndef two():\n    pass\n"
    _write(r, {"src/api.py": two}, "feat: api (#1)", at=T0 - 20 * 86_400)
    r.git("checkout", "-q", "-b", "release", at=T0)
    _write(r, {"src/api.py": "def one():\n    pass\n"}, "fix: drop two (#5)", at=T0)
    r.git("checkout", "-q", "main", at=T0)
    r.commit("src/main.py", "feat: main (#7)", at=T0 + 60)
    r.merge("release", "Merge branch 'release'", at=T0 + 7_200)
    await _index(factory, repo_id, r, rebuild=True)
    out = await _brief(factory, repo_id, r)
    assert [(b["symbol"], b["change_id"]) for b in out["might_break"]] == [("two", "pr-5")]


@pytest.mark.asyncio
async def test_a_window_from_the_first_commit_breaks_nobody(store, tmp_path):
    from types import SimpleNamespace

    from repowise.core.changes import interface

    r, _factory, _repo_id = store
    head = r.commit("src/a.py", "feat: a (#1)", at=T0)
    first = r.git("rev-parse", "HEAD^")

    def rows(root: Path) -> list:
        shas = r.git("rev-list", "HEAD").split() if root == r.root else [head]
        return [SimpleNamespace(change_id=s, head_sha=s, merged_at=None) for s in shas]

    ends = interface.window_ends(str(r.root), rows(r.root))
    assert (ends.base, ends.head) == ("", head)
    assert (await interface.compare_window(None, "r", r.root, ends, [])).rows == []
    newest = interface.window_ends(str(r.root), rows(r.root)[:1])
    assert (newest.base, newest.head) == (first, head)
    # A shallow clone's first commit is only where its history was cut.
    cut = tmp_path / "cut"
    r.git("clone", "-q", "--depth", "1", r.root.as_uri(), str(cut))
    ends = interface.window_ends(str(cut), rows(cut))
    assert "history starts inside" in interface.missing_history(str(cut), ends, [])
    gone = SimpleNamespace(change_id="x", head_sha="0" * 40, merged_at=None)
    assert interface.missing_history(str(cut), ends, [gone]) == interface.NOT_HERE


_TWO = "def one():\n    pass\n\n\ndef two():\n    pass\n"


@pytest.mark.asyncio
async def test_a_checkout_that_left_the_indexed_commit_does_not_move_the_window(store):
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import Repository

    r, factory, repo_id = store
    start = _write(r, {"src/api.py": _TWO}, "feat: api (#1)", at=T0 - 20 * 86_400)
    head = _write(r, {"src/api.py": "def one():\n    pass\n"}, "fix: drop two (#5)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)
    async with get_session(factory) as session:
        (await session.get(Repository, repo_id)).head_commit = head
    # A branch from before the window, with work of its own.
    r.git("checkout", "-q", "-b", "feature", start)
    _write(r, {"src/api.py": "def two():\n    pass\n"}, "wip", at=T0 + 60)

    out = await _brief(factory, repo_id, r)
    assert [(b["symbol"], b["change_id"]) for b in out["might_break"]] == [("two", "pr-5")]
    assert out["coverage"]["complete"] is True


@pytest.mark.asyncio
async def test_a_window_with_a_change_off_the_main_line_is_not_compared(store):
    from repowise.core.changes.brief_text import brief_lines

    r, factory, repo_id = store
    start = _write(r, {"src/api.py": _TWO}, "feat: api (#1)", at=T0 - 20 * 86_400)
    _write(r, {"src/api.py": "def one():\n    pass\n"}, "fix: drop two (#5)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)
    r.git("checkout", "-q", "-b", "feature", start)  # and no indexed commit is stored

    out = await _brief(factory, repo_id, r)
    cov = out["coverage"]
    assert (out["might_break"], cov["api_checked"], cov["complete"]) == ([], 0, False)
    assert cov["structure_pending"] == 0
    text = "\n".join(brief_lines(out))
    assert br.NOTHING_BREAKS not in text
    assert "were not checked: not every commit of this window is in this clone." in text


@pytest.mark.asyncio
async def test_of_two_changes_one_merge_carried_the_one_that_broke_it_is_named(store):
    r, factory, repo_id = store
    _write(r, {"src/api.py": _TWO}, "feat: api (#1)", at=T0 - 20 * 86_400)
    r.git("checkout", "-q", "-b", "release", at=T0)
    one = "def one():\n    pass\n"
    _write(r, {"src/api.py": one}, "fix: drop two (#5)", at=T0)
    _write(r, {"src/api.py": one + "\n\nLATER = 1\n"}, "feat: later (#6)", at=T0 + 60)
    r.git("checkout", "-q", "main", at=T0)
    r.commit("src/main.py", "feat: main (#7)", at=T0 + 120)
    r.merge("release", "Merge branch 'release'", at=T0 + 7_200)
    # A newer change that drops a line only naming the symbol.
    _write(r, {"src/api.py": one + "\n\n# was: two\n"}, "docs: note (#8)", at=T0 + 8_000)
    _write(r, {"src/api.py": one}, "docs: drop the note (#9)", at=T0 + 9_000)
    await _index(factory, repo_id, r, rebuild=True)
    out = await _brief(factory, repo_id, r)
    assert [(b["symbol"], b["change_id"]) for b in out["might_break"]] == [("two", "pr-5")]


@pytest.mark.asyncio
async def test_a_file_rewritten_under_a_new_name_names_the_change_that_renamed_it(store):
    r, factory, repo_id = store
    body = _TWO + "\n\ndef three():\n    return [1, 2, 3]\n"
    _write(r, {"src/api.py": body}, "feat: api (#1)", at=T0 - 20 * 86_400)
    _write(r, {"src/api.py": body + "\n\nLATER = 1\n"}, "feat: later (#2)", at=T0 - 60)
    (r.root / "src/api.py").unlink()
    _write(r, {"src/new.py": body}, "refactor: rename (#3)", at=T0)
    # Rewritten since, so the two ends do not read as one renamed file.
    _write(r, {"src/new.py": "".join(f"def n{i}():\n    pass\n" for i in range(30))}, "feat: new (#4)", at=T0 + 60)
    await _index(factory, repo_id, r, rebuild=True)
    out = await _brief(factory, repo_id, r)
    assert {(b["symbol"], b["change_id"]) for b in out["might_break"]} == {
        ("one", "pr-3"), ("two", "pr-3"), ("three", "pr-3")
    }


@pytest.mark.asyncio
async def test_a_compare_that_failed_is_made_again_after_its_wait(store, monkeypatch):
    from repowise.core.changes import interface

    r, factory, repo_id = store
    _write(r, {"src/api.py": _TWO}, "feat: api (#1)", at=T0 - 20 * 86_400)
    _write(r, {"src/api.py": "def one():\n    pass\n"}, "fix: drop two (#5)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)

    async def broken(*_args):
        raise OSError("git is locked")

    with monkeypatch.context() as patch:
        patch.setattr(interface, "compare_window", broken)
        out = await _brief(factory, repo_id, r)
    assert "could not be read" in out["coverage"]["api_reason"]
    interface._RUNS.failures.clear()
    out = await _brief(factory, repo_id, r)
    assert [b["symbol"] for b in out["might_break"]] == ["two"]


@pytest.mark.asyncio
async def test_a_window_whose_commits_arrive_later_is_compared_then(store, monkeypatch):
    from repowise.core.changes import interface

    r, factory, repo_id = store
    _write(r, {"src/api.py": _TWO}, "feat: api (#1)", at=T0 - 20 * 86_400)
    _write(r, {"src/api.py": "def one():\n    pass\n"}, "fix: drop two (#5)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)
    with monkeypatch.context() as patch:
        patch.setattr(interface, "missing_history", lambda *_args: interface.NOT_HERE)
        out = await _brief(factory, repo_id, r)
    assert out["coverage"]["api_reason"] == interface.NOT_HERE
    out = await _brief(factory, repo_id, r)
    assert [b["symbol"] for b in out["might_break"]] == ["two"]


@pytest.mark.asyncio
async def test_a_git_that_fails_is_not_read_as_a_missing_commit(store, monkeypatch):
    from repowise.core.changes import interface

    r, factory, repo_id = store
    _write(r, {"src/api.py": _TWO}, "feat: api (#1)", at=T0 - 20 * 86_400)
    _write(r, {"src/api.py": "def one():\n    pass\n"}, "fix: drop two (#5)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)

    def broken(*_args):
        raise ValueError("git is locked")

    monkeypatch.setattr(interface, "_main_line", broken)
    out = await _brief(factory, repo_id, r)
    assert out["coverage"]["api_reason"] == interface.UNREADABLE


@pytest.mark.asyncio
async def test_a_break_no_change_of_the_window_made_is_counted(store, monkeypatch):
    from repowise.core.changes import interface
    from repowise.core.changes.brief_text import brief_lines

    r, factory, repo_id = store
    _write(r, {"src/api.py": _TWO}, "feat: api (#1)", at=T0 - 20 * 86_400)
    _write(r, {"src/api.py": "def one():\n    pass\n"}, "fix: drop two (#5)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)
    monkeypatch.setattr(interface, "change_behind", lambda _root, _ends, api, *_rest: [None] * len(api))
    out = await _brief(factory, repo_id, r)
    cov = out["coverage"]
    assert (out["might_break"], cov["api_outside"], cov["complete"]) == ([], 1, False)
    text = "\n".join(brief_lines(out))
    assert "Not listed: 1 break made by commits outside this window's changes." in text


@pytest.mark.asyncio
async def test_a_removal_the_merge_itself_made_is_named_by_the_merge(store):
    r, factory, repo_id = store
    _write(r, {"src/api.py": _TWO, "src/b.py": "b = 1\n"}, "feat: api (#1)", at=T0 - 20 * 86_400)
    r.git("checkout", "-q", "-b", "release", at=T0)
    _write(r, {"src/b.py": "b = 2\n"}, "fix: b (#5)", at=T0)
    _write(r, {"src/api.py": _TWO + "\n\nLATER = 1\n"}, "feat: later (#6)", at=T0 + 60)
    # No change claims this one, so the merge stays a change of its own.
    _write(r, {"src/c.py": "c = 1\n"}, "wip", at=T0 + 90)
    r.git("checkout", "-q", "main", at=T0)
    r.commit("src/main.py", "feat: main (#7)", at=T0 + 120)
    r.git("merge", "--no-ff", "--no-commit", "release", at=T0 + 7_200)
    merge = _write(r, {"src/api.py": "def one():\n    pass\n"}, "Merge branch 'release'", at=T0 + 7_200)
    await _index(factory, repo_id, r, rebuild=True)
    out = await _brief(factory, repo_id, r)
    assert [(b["symbol"], b["change_id"]) for b in out["might_break"]] == [("two", f"merge-{merge}")]


@pytest.mark.asyncio
async def test_a_failed_patch_read_names_no_change_and_is_made_again(store, monkeypatch):
    from repowise.core.changes import interface

    r, factory, repo_id = store
    _write(r, {"src/api.py": _TWO}, "feat: api (#1)", at=T0 - 20 * 86_400)
    _write(r, {"src/api.py": "def one():\n    pass\n"}, "fix: drop two (#5)", at=T0)
    await _index(factory, repo_id, r, rebuild=True)

    def broken(*_args):
        raise ValueError("git log failed")

    with monkeypatch.context() as patch:
        patch.setattr(interface, "_patches", broken)
        out = await _brief(factory, repo_id, r)
    assert (out["might_break"], out["coverage"]["complete"]) == ([], False)
    interface._RUNS.failures.clear()
    out = await _brief(factory, repo_id, r)
    assert [(b["symbol"], b["change_id"]) for b in out["might_break"]] == [("two", "pr-5")]


def test_a_commit_outside_the_window_owns_a_row_only_by_its_declaration(tmp_path):
    from types import SimpleNamespace

    from repowise.core.changes.interface import Ends, change_behind

    r = _Repo(tmp_path / "r")
    sign = "def two(\n    a{},\n):\n    pass\n"
    base = _write(r, {"src/api.py": sign.format("=1") + "\n\ndef old():\n    pass\n"}, "a", at=T0)
    ours = _write(r, {"src/api.py": sign.format("") + "\n\ndef old():\n    pass\n"}, "b", at=T0 + 1)
    head = _write(r, {"src/api.py": sign.format("") + "\n\nY = 1\n"}, "c", at=T0 + 2)
    row = SimpleNamespace(change_id="ours", head_sha=ours, files_json='[{"path": "src/api.py"}]')
    api = [
        {"symbol": "two", "change": "signature", "path": "src/api.py"},
        {"symbol": "old", "change": "removed", "path": "src/api.py", "symbol_id": "old"},
    ]
    signs = {"old": "def old()"}
    found = change_behind(str(r.root), Ends(base, head), api, [row], signatures=signs)
    assert found == ["ours", None]


def test_a_symbol_whose_name_is_part_of_its_keyword_still_finds_its_declaration():
    from repowise.core.changes.interface import _Seek

    seek = _Seek({"symbol": "on", "change": "removed"}, {"a.ts"}, "export function on(x: string)")
    seek.read("newer", "a.ts", ["-  call(on);"])
    seek.read("older", "a.ts", ["-export function on(x: string) {"])
    assert seek.found == "older"


@pytest.mark.asyncio
async def test_a_break_made_between_two_renames_is_kept(store):
    r, factory, repo_id = store
    body = _TWO + "\n\ndef three():\n    return [1, 2, 3]\n"
    _write(r, {"src/a.py": body}, "feat: api (#1)", at=T0 - 20 * 86_400)
    r.git("mv", "src/a.py", "src/b.py")
    _write(r, {}, "refactor: b (#2)", at=T0 - 60)
    _write(r, {"src/b.py": body.replace("def two():\n    pass\n\n\n", "")}, "fix: drop two (#3)", at=T0)
    r.git("mv", "src/b.py", "src/c.py")
    _write(r, {}, "refactor: c (#4)", at=T0 + 60)
    await _index(factory, repo_id, r, rebuild=True)
    out = await _brief(factory, repo_id, r)
    assert [b["symbol"] for b in out["might_break"]] == ["two"]
