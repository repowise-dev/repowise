"""``repowise search`` loads the repo's ``.repowise/.env`` before it embeds a query (#6829).

``reindex``, ``update``, ``mcp`` and ``generate`` already merge that file into the
process environment; ``search`` did not, so the embedder fell back to the
process environment and sent a key stored for a local endpoint to the global
one. These cases pin the load to every path that searches: one repo, and the
workspace fan-out.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.cli.commands import search_cmd
from repowise.core.providers.llm.resolve import repo_getenv


class _Stop(Exception):
    """Raised by the search stub so the command stops right after the load."""


def _repo(tmp_path: Path, name: str) -> Path:
    repo = tmp_path / name
    (repo / ".repowise").mkdir(parents=True)
    return repo


def _target(*, repo_path: Path | None = None, repos: list[Path] | None = None) -> SimpleNamespace:
    workspace = repos is not None
    return SimpleNamespace(
        is_workspace=workspace,
        repo_path=None if workspace else repo_path,
        ws_root=(repo_path if workspace else None),
        ws_config=(
            SimpleNamespace(
                repos=[SimpleNamespace(path=name, alias=f"{name}-alias") for name in repos]
            )
            if workspace
            else None
        ),
        repo_filter=None,
        primary_path=lambda: repos[0] if repos else None,
        notice=lambda *_a, **_kw: None,
    )


def _patch(monkeypatch, target, loaded: list[Path], searched: list[Path]) -> None:
    monkeypatch.setattr("repowise.cli.helpers.resolve_command_target", lambda **_kw: target)
    monkeypatch.setattr("repowise.cli.helpers.ensure_repowise_dir", lambda _path: None)
    monkeypatch.setattr("repowise.cli.ui.load_dotenv", loaded.append)

    def _run(repo_path, *_args, **_kwargs):
        searched.append(Path(repo_path))
        raise _Stop

    monkeypatch.setattr(search_cmd, "_run_search", _run)


def _search(*, search_all: bool = False) -> None:
    search_cmd.search_command.callback(
        query="where is the config read",
        path=None,
        mode="hybrid",
        limit=5,
        repo_alias=None,
        search_all=search_all,
        no_workspace=True,
        fmt="json",
        full=False,
    )


def test_one_repo_loads_its_env_before_the_query_is_embedded(tmp_path, monkeypatch) -> None:
    repo = _repo(tmp_path, "one")
    loaded: list[Path] = []
    searched: list[Path] = []
    _patch(monkeypatch, _target(repo_path=repo), loaded, searched)

    with pytest.raises(_Stop):
        _search()

    assert loaded == [repo]
    assert searched == [repo]


def test_every_fanned_out_repo_loads_its_own_env(tmp_path, monkeypatch) -> None:
    first = _repo(tmp_path, "one")
    second = _repo(tmp_path, "two")
    loaded: list[Path] = []
    searched: list[Path] = []
    target = _target(repos=[first.name, second.name])
    target.ws_root = tmp_path
    _patch(monkeypatch, target, loaded, searched)

    with pytest.raises(_Stop):
        _search(search_all=True)

    # The stub stops on the first repo, so the first load is the assertion:
    # it must happen for that repo, before its search is issued.
    assert loaded == [first]
    assert searched == [first]


def _repo_with_env(tmp_path: Path, name: str, base_url: str) -> Path:
    repo = _repo(tmp_path, name)
    (repo / ".repowise" / ".env").write_text(
        f"OPENAI_BASE_URL={base_url}\nOPENAI_API_KEY=key-{name}\n", encoding="utf-8"
    )
    return repo


def test_fan_out_does_not_leak_one_repo_env_into_the_next(tmp_path, monkeypatch) -> None:
    """load_dotenv never overwrites, so each repo has to start from the same process env."""
    first = _repo_with_env(tmp_path, "one", "http://one.invalid")
    second = _repo_with_env(tmp_path, "two", "http://two.invalid")
    third = _repo(tmp_path, "three")  # ships no .env at all
    for key in ("OPENAI_BASE_URL", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)

    # The address as the provider resolver sees it: load_dotenv keeps an
    # unconfirmed one out of os.environ.
    getenv = repo_getenv(None)
    seen: dict[str, tuple[str | None, str | None]] = {}
    target = _target(repos=[first.name, second.name, third.name])
    target.ws_root = tmp_path
    monkeypatch.setattr("repowise.cli.helpers.resolve_command_target", lambda **_kw: target)
    monkeypatch.setattr("repowise.cli.helpers.ensure_repowise_dir", lambda _path: None)

    def _run(repo_path, *_args, **_kwargs):
        seen[Path(repo_path).name] = (
            getenv("OPENAI_BASE_URL"),
            os.environ.get("OPENAI_API_KEY"),
        )
        return {"results": []}

    monkeypatch.setattr(search_cmd, "_run_search", _run)

    _search(search_all=True)

    assert seen == {
        "one": ("http://one.invalid", "key-one"),
        "two": ("http://two.invalid", "key-two"),
        "three": (None, None),
    }
    # And the command leaves the process environment as it found it.
    assert getenv("OPENAI_BASE_URL") is None
    assert os.environ.get("OPENAI_API_KEY") is None


def test_configured_db_url_allows_search_without_local_repowise_dir(tmp_path, monkeypatch) -> None:
    """With REPOWISE_DB_URL set, search proceeds even when .repowise/ is absent (#8572)."""
    repo = tmp_path / "checkout"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{tmp_path / 'shared.db'}")

    loaded: list[Path] = []
    searched: list[Path] = []
    monkeypatch.setattr(
        "repowise.cli.helpers.resolve_command_target",
        lambda **_kw: _target(repo_path=repo),
    )
    monkeypatch.setattr("repowise.cli.ui.load_dotenv", loaded.append)

    def _run(repo_path, *_args, **_kwargs):
        searched.append(Path(repo_path))
        raise _Stop

    monkeypatch.setattr(search_cmd, "_run_search", _run)

    with pytest.raises(_Stop):
        _search()

    assert loaded == [repo]
    assert searched == [repo]
    assert not (repo / ".repowise").exists()
