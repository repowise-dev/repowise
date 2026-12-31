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

from repowise.cli.commands.update_cmd import deterministic, persistence
from repowise.cli.helpers import release_update_lock
from repowise.cli.main import cli
from repowise.core.providers.embedding.base import MockEmbedder

from .update_parity.fixture_repo import BEFORE, STEPS, build
from .update_parity.replays import shown
from .update_parity.store_compare import Difference, compare

_WIKI = ("wiki_pages", "page_fts")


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
    assert "wiki_refresh" not in _state(repo)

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


def test_an_unchanged_page_keeps_its_vector(repo, monkeypatch) -> None:
    embedded: list[str] = []

    class _Embedder(MockEmbedder):
        async def embed(self, texts, *args, **kwargs):
            embedded.extend(texts)
            return await super().embed(texts, *args, **kwargs)

    monkeypatch.setattr(deterministic, "deterministic_embedder_name", lambda *_a, **_k: "test")
    monkeypatch.setattr("repowise.cli.providers.build_embedder", lambda *_: _Embedder())
    _update(repo, monkeypatch, due=True, money="def round_cents(value):\n    return value\n")
    every = len(embedded)
    before = _pages(repo)
    assert every >= len(before) - 3  # a page with next to no text has no vector

    embedded.clear()
    _update(repo, monkeypatch, due=True, money="def round_cents(value):\n    return value or 0\n")
    after = _pages(repo)
    changed = {p for p in after if p not in before or before[p][:2] != after[p][:2]}
    assert 0 < len(embedded) <= len(changed) < every / 2


def _fail(*_args, degraded: list[str], **_kwargs) -> list:
    degraded.append("Template page refresh: broken")
    return []


def test_a_refresh_that_failed_twice_is_still_owed(repo, monkeypatch) -> None:
    render = deterministic.regenerate_deterministic_pages
    monkeypatch.setattr(deterministic, "regenerate_deterministic_pages", _fail)
    _update(repo, monkeypatch, due=True, money="A = 1\n")
    stamp = _state(repo)["last_full_rescore_at"]
    assert _state(repo)["wiki_refresh"] == "owed"
    _update(repo, monkeypatch, money="A = 2\n")
    assert _state(repo)["wiki_refresh"] == "owed"

    monkeypatch.setattr(deterministic, "regenerate_deterministic_pages", render)
    assert "Weekly refresh" in _update(repo, monkeypatch, money="A = 3\n")
    assert "wiki_refresh" not in _state(repo)
    assert _state(repo)["last_full_rescore_at"] == stamp  # health was not due
    assert "Weekly refresh" not in _update(repo, monkeypatch, money="A = 4\n")


def test_deferred_docs_leave_the_refresh_owed(repo, monkeypatch) -> None:
    monkeypatch.setenv("REPOWISE_FULL_RESCORE_INTERVAL_DAYS", "0")
    (repo / "shop" / "money.py").write_text("A = 1\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "change")
    _run(repo, monkeypatch, "update", "--index-only", "--defer-docs", "--no-agents")
    assert _state(repo)["wiki_refresh"] == "owed"
    assert "Weekly refresh" in _update(repo, monkeypatch, money="A = 2\n")


def test_health_that_keeps_failing_does_not_render_the_wiki_each_time(repo, monkeypatch) -> None:
    score = persistence.run_decay_health_rescore
    monkeypatch.setattr(persistence, "run_decay_health_rescore", lambda *_a, **_k: False)
    assert "Weekly refresh" in _update(repo, monkeypatch, due=True, money="A = 1\n")
    assert "Weekly refresh" not in _update(repo, monkeypatch, due=True, money="A = 2\n")

    monkeypatch.setattr(persistence, "run_decay_health_rescore", score)
    assert "Weekly refresh" not in _update(repo, monkeypatch, due=True, money="A = 3\n")
    assert "Weekly refresh" in _update(repo, monkeypatch, due=True, money="A = 4\n")


def test_pages_a_model_wrote_are_not_replaced(repo, monkeypatch) -> None:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db, db:
        db.execute(
            "UPDATE wiki_pages SET provider_name = 'some-model', content = 'Prose.'"
            " WHERE page_type = 'repo_overview'"
        )
    assert "Weekly refresh" not in _update(repo, monkeypatch, due=True, money="A = 1\n")
    assert "wiki_refresh" not in _state(repo)
    assert "Prose." in {text for text, *_ in _pages(repo).values()}
