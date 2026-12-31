"""The update that re-scores every file also renders the whole wiki built from code."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands.update_cmd import command, deterministic, persistence
from repowise.cli.helpers import release_update_lock
from repowise.cli.main import cli
from repowise.core.generation import PageGenerator
from repowise.core.providers.embedding.base import MockEmbedder

from .update_parity.fixture_repo import BEFORE, STEPS, build
from .update_parity.replays import shown
from .update_parity.store_compare import Difference, compare

_WIKI = ("wiki_pages", "page_fts")
_REFRESHED = "Whole wiki refresh"


def _run(repo: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> str:
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    result = CliRunner().invoke(cli, [*args, str(repo), "--no-workspace"], catch_exceptions=False)
    release_update_lock(repo)
    assert result.exit_code == 0, result.output
    return result.output


def _init(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    flags = "--no-prose --yes --no-editor-setup --no-hook --no-agents --embedder mock"
    (repo / ".repowise").mkdir()
    _run(repo, monkeypatch, "init", *flags.split())


def _update(
    repo: Path, monkeypatch: pytest.MonkeyPatch, commit: str = "", *, due: bool = False, **files: str
) -> str:
    """An update to *commit*, or to a new one of *files*; *due* is a week after the last re-score."""
    monkeypatch.setenv("REPOWISE_FULL_RESCORE_INTERVAL_DAYS", "0" if due else "10000")
    if commit:
        _git(repo, "checkout", "-q", commit)
    else:
        for name, text in files.items():
            (repo / "shop" / f"{name}.py").write_text(text, encoding="utf-8", newline="\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "change")
    return _run(repo, monkeypatch, "update", "--index-only", "--no-agents")


def _git(repo: Path, *args: str) -> None:
    who = ["-c", "user.name=t", "-c", "user.email=t@e.x", "-c", "core.autocrlf=false"]
    subprocess.run(["git", *who, *args], cwd=repo, check=True, capture_output=True)


def _state(repo: Path) -> dict:
    return json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))


def _pages(repo: Path) -> dict[str, tuple]:
    """Text, digest, version and time of every current page."""
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        rows = db.execute(
            "SELECT id, content, digest, version, updated_at FROM wiki_pages"
            " WHERE freshness_status != 'tombstone'"
        ).fetchall()
    return {page_id: tuple(row) for page_id, *row in rows}



@pytest.fixture(scope="module")
def indexed(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[str]]:
    """An indexed repository, and the commits after the index."""
    root = tmp_path_factory.mktemp("weekly") / "shop"
    commits = build(root, (*BEFORE, *STEPS[:11]))[len(BEFORE) - 1 :]
    _git(root, "checkout", "-q", commits[0])
    with pytest.MonkeyPatch.context() as monkeypatch:
        _init(root, monkeypatch)
    shutil.copytree(root / ".repowise", root.parent / "first")
    return root, commits


def _put_back(repo: Path, store: Path, commit: str) -> None:
    """The repository at *commit* with a copy of *store*. A store knows its path, so it
    is not used at another one."""
    _git(repo, "checkout", "-q", commit)
    shutil.rmtree(repo / ".repowise")
    shutil.copytree(store, repo / ".repowise")


@pytest.fixture
def repo(indexed: tuple[Path, list[str]]) -> Path:
    root, commits = indexed
    _put_back(root, root.parent / "first", commits[0])
    return root


def _wiki_differences(update: Path, fresh: Path) -> list[Difference]:
    found, _ = compare(update, fresh)
    return [d for d in found if d.label.startswith(_WIKI)]


def test_after_ten_commits_the_wiki_equals_a_fresh_one(indexed, repo, tmp_path, monkeypatch) -> None:
    _, *ten, last = indexed[1]
    assert len(ten) == 10
    for commit in ten:
        _update(repo, monkeypatch, commit)

    fresh = tmp_path / "fresh" / "shop"
    shutil.copytree(repo, fresh, ignore=shutil.ignore_patterns(".repowise"))
    _git(fresh, "checkout", "-q", last)
    _init(fresh, monkeypatch)

    # The same commit without the refresh, to show that it has something to do.
    store, after_ten = repo / ".repowise", tmp_path / "after_ten"
    shutil.copytree(store, after_ten)
    _update(repo, monkeypatch, last)
    found = _wiki_differences(store, fresh / ".repowise")
    kinds = {d.label.partition("[")[2].partition("]")[0] for d in found}
    assert {"module_page", "repo_overview", "onboarding"} <= kinds

    _put_back(repo, after_ten, ten[-1])
    before = _pages(repo)
    _update(repo, monkeypatch, last, due=True)
    # How often a page was written is the history of the store, not its content.
    left = [d for d in _wiki_differences(store, fresh / ".repowise") if not d.label.endswith(".version")]
    assert not left, shown(left)
    after = _pages(repo)
    for page in before.keys() & after.keys():
        if before[page][0] == after[page][0]:
            assert before[page][2:] == after[page][2:], page


def test_only_changed_pages_are_embedded_again(repo, monkeypatch) -> None:
    calls: list[list[str]] = []

    class _Embedder(MockEmbedder):
        async def embed(self, texts, *args, **kwargs):
            calls.append(list(texts))
            return await super().embed(texts, *args, **kwargs)

    monkeypatch.setattr(deterministic, "deterministic_embedder_name", lambda *_a, **_k: "test")
    monkeypatch.setattr("repowise.cli.providers.build_embedder", lambda *_: _Embedder())
    _update(repo, monkeypatch, due=True, money="def round_cents(value):\n    return value\n")
    assert sum(map(len, calls)) > 20

    # The whole wiki again at the same commit: no call at all.
    calls.clear()
    with monkeypatch.context() as forced:
        forced.setattr(command, "coverage_unread", lambda _path: True)
        assert _REFRESHED in _run(repo, forced, "update", "--index-only", "--no-agents")
    assert calls == []

    before = _pages(repo)
    _update(repo, monkeypatch, due=True, money="def round_cents(value):\n    return value or 0\n")
    after = _pages(repo)
    changed = {p for p in after if before.get(p, ())[:2] != after[p][:2]}
    embedded = [text for texts in calls for text in texts]
    assert "file_page:shop/money.py" in changed
    assert len(changed) < len(after) / 2
    assert len(embedded) == len(changed)
    for page in changed:
        assert any(after[page][0] in text for text in embedded), page


def test_a_re_score_at_the_same_commit_does_not_skip_the_next_week(repo, monkeypatch) -> None:
    with monkeypatch.context() as forced:
        forced.setattr(command, "coverage_unread", lambda _path: True)
        assert _REFRESHED in _run(repo, forced, "update", "--index-only", "--no-agents")
    assert "wiki_refresh" not in _state(repo)
    assert _REFRESHED in _update(repo, monkeypatch, due=True, money="A = 1\n")


def _no_whole_render(monkeypatch: pytest.MonkeyPatch) -> None:
    render = deterministic.regenerate_deterministic_pages

    def broken(*, degraded: list[str], full_scope: bool, **kwargs) -> list:
        if full_scope:
            degraded.append("Template page refresh: broken")
            return []
        return render(degraded=degraded, full_scope=False, **kwargs)

    monkeypatch.setattr(deterministic, "regenerate_deterministic_pages", broken)


def _no_knowledge_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(command, "_refresh_knowledge_graph", lambda *a: a[-1].append("broken"))


def _no_store_read(monkeypatch: pytest.MonkeyPatch) -> None:
    async def unknown(_repo_path: Path) -> None:
        return None

    monkeypatch.setattr(deterministic, "model_wrote_pages", unknown)


@pytest.mark.parametrize("fail", [_no_whole_render, _no_knowledge_graph, _no_store_read])
def test_a_refresh_that_failed_twice_is_still_owed(repo, monkeypatch, fail) -> None:
    before = _pages(repo)
    with monkeypatch.context() as broken:
        fail(broken)
        _update(repo, broken, due=True, money="def first():\n    return 1\n")
        stamp = _state(repo)["last_full_rescore_at"]
        assert _state(repo)["wiki_refresh"] == "owed"
        _update(repo, broken, money="def second():\n    return 1\n")
        assert _state(repo)["wiki_refresh"] == "owed"
    # The changed file's page did not wait, and no other file's page was touched for nothing.
    after = _pages(repo)
    assert "second" in after["file_page:shop/money.py"][0]
    assert after["file_page:shop/size.py"] == before["file_page:shop/size.py"]

    assert _REFRESHED in _update(repo, monkeypatch, money="A = 3\n")
    assert "wiki_refresh" not in _state(repo)
    assert _state(repo)["last_full_rescore_at"] == stamp  # health was not due
    assert _REFRESHED not in _update(repo, monkeypatch, money="A = 4\n")


def test_a_page_that_always_fails_is_tried_once_more(repo, monkeypatch) -> None:
    async def broken(*_args, **_kwargs):
        raise RuntimeError("broken")

    before = _pages(repo)
    monkeypatch.setattr(PageGenerator, "generate_module_page", broken)
    _update(repo, monkeypatch, due=True, money="A = 1\n")
    assert _state(repo)["wiki_refresh"] == "owed"
    assert _REFRESHED in _update(repo, monkeypatch, money="A = 2\n")
    assert "wiki_refresh" not in _state(repo)
    assert _REFRESHED not in _update(repo, monkeypatch, money="A = 3\n")
    modules = {page for page in before if page.startswith("module_page:")}
    assert modules and modules <= _pages(repo).keys()  # none was retired


def test_a_forced_re_score_renders_the_wiki_too(repo, monkeypatch) -> None:
    """Or it would start the week again and leave the pages behind."""
    monkeypatch.setenv("REPOWISE_FULL_RESCORE_INTERVAL_DAYS", "10000")
    monkeypatch.setattr(command, "coverage_unread", lambda _path: True)
    assert _REFRESHED in _run(repo, monkeypatch, "update", "--index-only", "--no-agents")


def test_deferred_docs_leave_the_refresh_owed(repo, monkeypatch) -> None:
    monkeypatch.setenv("REPOWISE_FULL_RESCORE_INTERVAL_DAYS", "0")
    (repo / "shop" / "money.py").write_text("A = 1\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "change")
    _run(repo, monkeypatch, "update", "--index-only", "--defer-docs", "--no-agents")
    assert _state(repo)["wiki_refresh"] == "owed"
    assert _REFRESHED in _update(repo, monkeypatch, money="A = 2\n")


def test_health_that_keeps_failing_does_not_render_the_wiki_each_time(repo, monkeypatch) -> None:
    """The changed files are scored without it, which does not count as health succeeding."""

    async def broken(*_args, **_kwargs):
        raise RuntimeError("no memory")

    with monkeypatch.context() as failing:
        failing.setattr(persistence, "rescore_health_from_store", broken)
        first = _update(repo, failing, due=True, money="def first():\n    return 1\n")
        assert _REFRESHED in first
        assert "re-score skipped: no memory" in first
        assert _state(repo)["wiki_refresh"] == "written"
        assert _state(repo)["health_analyzer_version"] == 0  # owed, whatever the week says
        # Not due by the week now, yet health tries again; the wiki was written already.
        second = _update(repo, failing, money="def second():\n    return 1\n")
        assert "re-score skipped: no memory" in second
        assert _REFRESHED not in second
        assert _state(repo)["wiki_refresh"] == "written"

    third = _update(repo, monkeypatch, money="def third():\n    return 1\n")
    assert _REFRESHED not in third
    assert "wiki_refresh" not in _state(repo)
    assert _state(repo)["health_analyzer_version"] > 0
    assert _REFRESHED in _update(repo, monkeypatch, due=True, money="A = 4\n")


def test_pages_a_model_wrote_are_not_replaced(repo, monkeypatch) -> None:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db, db:
        db.execute(
            "UPDATE wiki_pages SET provider_name = 'some-model', content = 'Prose.'"
            " WHERE page_type = 'repo_overview'"
        )
    assert _REFRESHED not in _update(repo, monkeypatch, due=True, money="A = 1\n")
    assert "wiki_refresh" not in _state(repo)
    assert "Prose." in {text for text, *_ in _pages(repo).values()}
