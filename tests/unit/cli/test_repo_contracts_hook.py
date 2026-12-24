"""The init/update step behind ``contracts.in_repo``: on by default, never fatal."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.cli.commands import _index_outcome
from repowise.core.workspace import repo_contracts
from repowise.core.workspace.config import WORKSPACE_CONFIG_FILENAME

_ROUTE = 'from fastapi import FastAPI\napp = FastAPI()\n\n\n@app.get("/ping")\ndef ping():\n    return 1\n'


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "r"
    (root / ".repowise").mkdir(parents=True)
    (root / "app.py").write_text(_ROUTE)
    return root


def _set(root: Path, value: str) -> None:
    (root / ".repowise" / "config.yaml").write_text(f"contracts:\n  in_repo: {value}\n")


def _member(root: Path) -> None:
    """Make *root* a member of a workspace around it."""
    (root.parent / WORKSPACE_CONFIG_FILENAME).write_text(
        f"version: 1\nrepos:\n  - path: {root.name}\n    alias: {root.name}\n"
    )


def test_off_it_writes_and_prints_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set(repo, "false")
    before = _snapshot(repo)

    async def _never(*_a, **_k):
        raise AssertionError("extraction ran with the setting off")

    monkeypatch.setattr(repo_contracts, "run_repo_contract_extraction", _never)
    _index_outcome.refresh_repo_contracts(repo)

    assert _snapshot(repo) == before
    assert capsys.readouterr() == ("", "")


def test_turning_it_off_removes_what_was_stored(repo: Path) -> None:
    before = _snapshot(repo)
    _index_outcome.refresh_repo_contracts(repo)
    assert {"contracts.json", "run_view.json"} <= {p.name for p in (repo / ".repowise").iterdir()}

    _set(repo, "false")
    _index_outcome.refresh_repo_contracts(repo)
    (repo / ".repowise" / "config.yaml").unlink()

    assert _snapshot(repo) == before


def test_a_broken_config_writes_and_removes_nothing(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _index_outcome.refresh_repo_contracts(repo)
    capsys.readouterr()
    (repo / ".repowise" / "config.yaml").write_text("contracts: [unclosed\n")
    before = _snapshot(repo)

    _index_outcome.refresh_repo_contracts(repo)

    assert _snapshot(repo) == before
    assert capsys.readouterr() == ("", "")


def test_by_default_it_writes_the_repo_contracts(repo: Path) -> None:
    _index_outcome.refresh_repo_contracts(repo)

    assert repo_contracts.repo_contracts_path(repo).is_file()


def test_a_workspace_member_keeps_its_own_only_when_it_asks(repo: Path) -> None:
    # The workspace's contracts already hold the links inside each member.
    _member(repo)
    before = _snapshot(repo)
    _index_outcome.refresh_repo_contracts(repo)
    assert _snapshot(repo) == before

    _set(repo, "true")
    _index_outcome.refresh_repo_contracts(repo)
    assert repo_contracts.repo_contracts_path(repo).is_file()


def test_a_repo_under_a_workspace_that_does_not_list_it_keeps_its_own(repo: Path) -> None:
    # The workspace file sits in the repo and names only a folder of it.
    (repo / WORKSPACE_CONFIG_FILENAME).write_text(
        "version: 1\nrepos:\n  - path: svc\n    alias: svc\n"
    )
    _index_outcome.refresh_repo_contracts(repo)

    assert repo_contracts.repo_contracts_path(repo).is_file()


def test_a_repo_without_contracts_prints_nothing(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / "app.py").write_text("def ping():\n    return 1\n")
    _index_outcome.refresh_repo_contracts(repo)
    assert "Contracts:" not in capsys.readouterr().out

    # Losing the last one is news.
    (repo / "app.py").write_text(_ROUTE)
    _index_outcome.refresh_repo_contracts(repo)
    (repo / "app.py").write_text("def ping():\n    return 1\n")
    capsys.readouterr()
    _index_outcome.refresh_repo_contracts(repo)
    assert "Contracts: 0 found" in capsys.readouterr().out


def test_a_failure_is_named_and_leaves_the_previous_file(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _index_outcome.refresh_repo_contracts(repo)
    path = repo_contracts.repo_contracts_path(repo)
    before = path.read_bytes()
    (repo / "app.py").write_text(_ROUTE + "\n# edited\n")

    async def _boom(*_a, **_k):
        raise RuntimeError("extractor crashed")

    monkeypatch.setattr(repo_contracts, "_extract", _boom)
    _index_outcome.refresh_repo_contracts(repo)  # must not raise

    assert path.read_bytes() == before
    assert "Contracts not refreshed" in capsys.readouterr().out


def test_the_setting_is_registered_on_and_rebuilds_nothing(tmp_path: Path) -> None:
    from repowise.core.repo_config import config_dependency_fingerprints
    from repowise.core.settings import registry

    setting = registry.get("contracts.in_repo")
    assert (setting.default, setting.type) == (True, "bool")

    (tmp_path / ".repowise").mkdir()
    off = config_dependency_fingerprints(tmp_path, config={})
    on = config_dependency_fingerprints(tmp_path, config={"contracts": {"in_repo": True}})
    assert {k for k in on if on[k] != off[k]} == {"state_only"}


def test_routes_left_out_are_said(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _turn_on(repo)
    (repo / "main.ts").write_text("app.setGlobalPrefix(process.env.PREFIX);\n")
    (repo / "cats.ts").write_text(
        "import { Controller, Get } from '@nestjs/common';\n"
        "@Controller('cats')\nexport class Cats {\n  @Get()\n  all() {}\n}\n"
    )

    _index_outcome.refresh_repo_contracts(repo)

    assert "1 route(s) left out" in " ".join(capsys.readouterr().out.split())
