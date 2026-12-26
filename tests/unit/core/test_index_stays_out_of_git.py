"""``git add -A`` beside an index takes the files a team shares and nothing else."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from repowise.core import repo_config
from repowise.core.repo_config import (
    SHARED_FILES,
    create_repowise_dir,
    remove_unused_repowise_dir,
    save_repo_env_key,
)

_LEGACY = "# repowise owner-digest key (local)\n/events.key\n\n# repowise API keys (local)\n/.env\n"

_SHARED = (*SHARED_FILES, "styles/terse/style.yaml", "styles/terse/templates/file_page.j2")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "core.excludesFile=", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    return tmp_path


def _fill(repo: Path) -> None:
    index = repo / ".repowise"
    for name in ("wiki.db", "state.json", ".env", "events.key", "vectors/seg-1", *_SHARED):
        path = index / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text("x", encoding="utf-8")


def _added(repo: Path) -> set[str]:
    _git(repo, "add", "-A")
    return set(_git(repo, "ls-files").split())


@pytest.mark.parametrize("before", [None, _LEGACY, _LEGACY.replace("\n", "\r\n")])
def test_only_the_shared_files_are_added(repo: Path, before: str | None) -> None:
    if before is not None:
        (repo / ".repowise").mkdir()
        (repo / ".repowise" / ".gitignore").write_text(before, encoding="utf-8", newline="")

    create_repowise_dir(repo)
    _fill(repo)

    assert _added(repo) == {f".repowise/{name}" for name in _SHARED}


@pytest.mark.parametrize("own", ["", "/wiki.db\n", _LEGACY + "/reports/\n"])
def test_a_file_the_user_wrote_is_left_as_it_is(repo: Path, own: str) -> None:
    (repo / ".repowise").mkdir()
    gitignore = repo / ".repowise" / ".gitignore"
    gitignore.write_text(own, encoding="utf-8")

    create_repowise_dir(repo)

    assert gitignore.read_text(encoding="utf-8") == own


def test_a_tracked_file_stays_tracked(repo: Path) -> None:
    (repo / ".repowise").mkdir()
    (repo / ".repowise" / "notes.md").write_text("kept", encoding="utf-8")
    _added(repo)

    create_repowise_dir(repo)

    assert ".repowise/notes.md" in _added(repo)


def test_a_saved_key_needs_no_rule_of_its_own(repo: Path) -> None:
    create_repowise_dir(repo)
    before = (repo / ".repowise" / ".gitignore").read_text(encoding="utf-8")

    save_repo_env_key(repo, "OPENAI_API_KEY", "sk-fake")

    assert (repo / ".repowise" / ".gitignore").read_text(encoding="utf-8") == before
    assert ".repowise/.env" not in _added(repo)


def test_the_user_config_folder_gets_no_ignore_file(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(repo_config, "user_config_dir", lambda: tmp_path / ".repowise")

    create_repowise_dir(tmp_path)

    assert not (tmp_path / ".repowise" / ".gitignore").exists()


@pytest.mark.parametrize("where", [".gitignore", ".git/info/exclude"])
def test_the_rules_of_a_repo_that_ignores_the_index_still_decide(repo: Path, where: str) -> None:
    rules = "/.repowise/*\n!/.repowise/decisions.yaml\n"
    (repo / where).write_text(rules, encoding="utf-8")

    create_repowise_dir(repo)
    _fill(repo)

    assert _added(repo) - {".gitignore"} == {".repowise/decisions.yaml"}


def test_a_rule_for_a_part_of_the_index_is_not_enough(repo: Path) -> None:
    (repo / ".gitignore").write_text("*.db\n*.json\n", encoding="utf-8")

    create_repowise_dir(repo)

    assert (repo / ".repowise" / ".gitignore").exists()


def test_an_unused_folder_goes_with_its_ignore_file(repo: Path) -> None:
    create_repowise_dir(repo)
    remove_unused_repowise_dir(repo)
    assert not (repo / ".repowise").exists()

    index = create_repowise_dir(repo)
    (index / ".env").write_text("KEY=x", encoding="utf-8")
    remove_unused_repowise_dir(repo)
    assert {p.name for p in index.iterdir()} == {".env", ".gitignore"}


def test_a_rule_taken_away_is_noticed_by_a_running_server(repo: Path) -> None:
    rule = repo / ".gitignore"
    rule.write_text(".repowise/\n", encoding="utf-8")
    create_repowise_dir(repo)
    assert not (repo / ".repowise" / ".gitignore").exists()

    rule.unlink()
    create_repowise_dir(repo)

    assert (repo / ".repowise" / ".gitignore").exists()
