"""An update that only our renderer asked for keeps the pages a model wrote."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.helpers import release_update_lock
from repowise.cli.main import cli

from .update_parity.fixture_repo import BEFORE, build

_KINDS = ("module_page", "repo_overview", "onboarding")


def _run(repo: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> str:
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    result = CliRunner().invoke(cli, [*args, str(repo), "--no-workspace"], catch_exceptions=False)
    release_update_lock(repo)
    assert result.exit_code == 0, result.output
    return result.output


def _pages(repo: Path) -> dict[str, tuple[str, str, str]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        rows = db.execute("SELECT id, content, provider_name, freshness_status FROM wiki_pages")
        return {page: (text, by, fresh) for page, text, by, fresh in rows}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A wiki built from code in which `generate` wrote some pages with a model."""
    root = tmp_path / "shop"
    build(root, BEFORE)
    (root / ".repowise").mkdir()
    flags = "--no-prose --yes --no-editor-setup --no-hook --no-agents --embedder mock"
    _run(root, monkeypatch, "init", *flags.split())
    with closing(sqlite3.connect(root / ".repowise" / "wiki.db")) as db, db:
        db.execute(
            "UPDATE wiki_pages SET provider_name = 'some-model', model_name = 'm', content = 'Prose.'"
            f" WHERE page_type IN {_KINDS}"
        )
    return root


def _written_by_model(repo: Path) -> set[str]:
    return {page for page, (text, by, _) in _pages(repo).items() if (text, by) == ("Prose.", "some-model")}


@pytest.mark.parametrize("cause", ["renderer", "changed_file", "lost_commit"])
def test_an_update_keeps_the_pages_a_model_wrote(repo, monkeypatch, cause: str) -> None:
    before = _written_by_model(repo)
    assert {page.partition(":")[0] for page in before} == set(_KINDS)
    if cause == "renderer":
        path = repo / ".repowise" / "state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**state, "renderer_fingerprint": "older"}), encoding="utf-8")
    else:
        (repo / "shop/money.py").write_text("def cents(v):\n    return v\n", encoding="utf-8")
        who = ["git", "-c", "user.name=t", "-c", "user.email=t@e.x"]
        subprocess.run([*who, "commit", "-qam", "change"], cwd=repo, check=True)
        if cause == "lost_commit":
            path = repo / ".repowise" / "state.json"
            state = json.loads(path.read_text(encoding="utf-8"))
            path.write_text(json.dumps({**state, "last_sync_commit": "0" * 40}), encoding="utf-8")
    said = _run(repo, monkeypatch, "update", "--index-only", "--no-agents")
    assert ("no longer in the git" in " ".join(said.split())) == (cause == "lost_commit")
    pages = _pages(repo)
    lost = {page: pages.get(page, ("gone",))[1:] for page in before - _written_by_model(repo)}
    assert not lost, lost
    # Kept as current: an update does not mark a chapter stale when one of its files changed.
    assert {pages[page][2] for page in before} == {"fresh"}
    # The pages built from code follow the new renderer, and still link to the kept ones.
    if cause != "changed_file":
        assert {by for page, (_, by, _) in pages.items() if page not in before} == {"template"}
        with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
            parents = {row[0] for row in db.execute("SELECT parent_page_id FROM wiki_pages")}
        assert before & parents


def test_unreadable_pages_wait_for_the_next_update(repo, monkeypatch) -> None:
    from repowise.cli.commands.update_cmd import deterministic

    before = _written_by_model(repo)
    path = repo / ".repowise" / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**state, "renderer_fingerprint": "older"}), encoding="utf-8")

    async def unread(*_a, **_k):
        return None

    with monkeypatch.context() as patch:
        patch.setattr(deterministic, "load_prior_page_ids", lambda *a, **k: {})
        patch.setattr(deterministic, "model_wrote_pages", unread)
        _run(repo, monkeypatch, "update", "--index-only", "--no-agents")
    assert _written_by_model(repo) == before
    assert json.loads(path.read_text(encoding="utf-8"))["renderer_fingerprint"] == "older"
    _run(repo, monkeypatch, "update", "--index-only", "--no-agents")
    assert _written_by_model(repo) == before
    assert json.loads(path.read_text(encoding="utf-8"))["renderer_fingerprint"] != "older"


def test_the_page_of_a_changed_file_is_written_again() -> None:
    from repowise.cli.commands.update_cmd.deterministic import pages_to_keep, whole_render_prior
    from repowise.core.generation.page_generator import PriorPage

    def page(by: str, status: str = "fresh") -> PriorPage:
        return PriorPage("", "", "", provider_name=by, freshness_status=status)

    prior = {
        "module_page:shop": page("some-model"),
        "file_page:shop/a.py": page("some-model"),
        "symbol_spotlight:shop/a.py::f": page("some-model"),
        "flow_page:shop/a.py::main": page("some-model"),
        "file_page:shop/b.py": page("some-model"),
        "file_page:shop/c.py": page("template"),
        "file_page:shop/gone.py": page("some-model", "tombstone"),
    }
    kept = pages_to_keep(prior, ["shop/a.py"])
    assert kept == {"module_page:shop", "flow_page:shop/a.py::main", "file_page:shop/b.py"}
    linkable = whole_render_prior(prior, kept)
    assert {pid for pid, page in linkable.items() if page.freshness_status == "fresh"} == kept
