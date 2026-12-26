"""``init`` and ``update`` with ``contracts.in_repo`` off and on (the default)."""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.settings.writers import reset_value
from repowise.core.workspace import contracts, repo_contracts
from repowise.core.workspace.extractors import base


def _git(cwd, *args) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def git_repo(tmp_path, sample_repo_path, monkeypatch):
    dest = tmp_path / "gitrepo"
    shutil.copytree(sample_repo_path, dest)
    db_path = dest / ".repowise" / "wiki.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{db_path}")
    _git(dest, "init", "-q")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-qm", "init")
    return dest


def _index(repo) -> None:
    runner = CliRunner()
    r = runner.invoke(cli, ["init", str(repo), "--index-only"], catch_exceptions=False)
    assert r.exit_code == 0, r.output
    (repo / "utils" / "extra.py").write_text("def extra():\n    return 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "more")
    r = runner.invoke(cli, ["update", str(repo), "--index-only"], catch_exceptions=False)
    assert r.exit_code == 0, r.output


def test_off_init_and_update_never_extract(git_repo, monkeypatch) -> None:
    ran = []

    async def _record(*_a, **_k):
        ran.append(1)

    (git_repo / ".repowise" / "config.yaml").write_text("contracts:\n  in_repo: false\n")
    monkeypatch.setattr(repo_contracts, "run_repo_contract_extraction", _record)
    _index(git_repo)

    assert not ran
    assert not repo_contracts.repo_contracts_path(git_repo).exists()


def test_an_index_from_before_the_default_gets_contracts_without_a_commit(git_repo) -> None:
    config = git_repo / ".repowise" / "config.yaml"
    config.write_text("contracts:\n  in_repo: false\n")
    runner = CliRunner()
    r = runner.invoke(cli, ["init", str(git_repo), "--index-only"], catch_exceptions=False)
    assert r.exit_code == 0, r.output
    assert not repo_contracts.repo_contracts_path(git_repo).exists()
    reset_value(git_repo, "contracts.in_repo")

    r = runner.invoke(cli, ["update", str(git_repo), "--index-only"], catch_exceptions=False)

    assert r.exit_code == 0, r.output
    assert repo_contracts.repo_contracts_path(git_repo).is_file()


def test_by_default_init_and_update_write_the_repo_contracts(git_repo) -> None:
    _index(git_repo)

    path = repo_contracts.repo_contracts_path(git_repo)
    assert path.is_file()
    assert "gitrepo" in path.read_text(encoding="utf-8")


def test_init_and_update_extract_from_the_files_they_walked(git_repo, monkeypatch) -> None:
    calls = {"held": 0, "walk": 0}

    def _count(name, real):
        def counted(*args, **kwargs):
            calls[name] += 1
            return real(*args, **kwargs)

        return counted

    monkeypatch.setattr(contracts, "_extract_one_repo", _count("held", contracts._extract_one_repo))
    monkeypatch.setattr(base, "iter_source_files", _count("walk", base.iter_source_files))
    runner = CliRunner()
    for command in ("init", "update"):
        route = git_repo / f"{command}_routes.py"
        route.write_text(f"@app.get('/{command}')\ndef {command}_route():\n    pass\n")
        os.utime(route, (1_700_000_000, 1_700_000_000))
        _git(git_repo, "add", "-A")
        _git(git_repo, "commit", "-qm", command)
        calls.update(held=0, walk=0)
        r = runner.invoke(cli, [command, str(git_repo), "--index-only"], catch_exceptions=False)
        assert r.exit_code == 0, r.output
        assert calls["held"], command
        assert not calls["walk"], command
        stored = repo_contracts.repo_contracts_path(git_repo).read_text(encoding="utf-8")
        assert f"/{command}" in stored
