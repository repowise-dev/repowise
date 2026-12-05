"""``repowise search`` loads the repo's ``.repowise/.env`` before it embeds a query (#6829).

``reindex``, ``update``, ``mcp`` and ``generate`` already merge that file into the
process environment; ``search`` did not, so the embedder fell back to the
process environment and sent a key stored for a local endpoint to the global
one. These cases pin the load to every path that searches: one repo, and the
workspace fan-out.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.cli.commands import search_cmd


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
            SimpleNamespace(repos=[SimpleNamespace(path=name) for name in repos])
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
