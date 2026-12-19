"""``repowise update`` follows a document extractor installed, upgraded or removed."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.core.ingestion import extractor_claims
from repowise.core.ingestion.change_detector import ChangeDetector
from repowise.core.ingestion.document_extractors import document_extractors
from repowise.core.ingestion.extractor_claims import (
    EXTRACTOR_CLAIMS_KEY,
    ClaimChanges,
    compare_claims,
    extractor_claims_moved,
    resolve_claim_changes,
)
from tests.unit.ingestion.document_extractor_spawn_plugin import SpawnExtractor

SPAWN_PLUGIN = "tests.unit.ingestion.document_extractor_spawn_plugin:register"
NAME = "spawn-test-extractor"


def _install(monkeypatch, calls: Path, version: str = "1") -> None:
    monkeypatch.setenv("REPOWISE_PLUGINS", SPAWN_PLUGIN)
    monkeypatch.setenv("REPOWISE_TEST_EXTRACTOR_CALLS", str(calls))
    monkeypatch.setenv("REPOWISE_TEST_EXTRACTOR_FAIL", "0")
    monkeypatch.setenv("REPOWISE_TEST_EXTRACTOR_VERSION", version)
    document_extractors.register(NAME, SpawnExtractor())


def _uninstall(monkeypatch) -> None:
    monkeypatch.setattr(document_extractors, "_impls", {})
    monkeypatch.setattr(document_extractors, "_chosen", None)
    monkeypatch.delenv("REPOWISE_PLUGINS", raising=False)


def _calls(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _state(repo: Path) -> dict:
    return json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))


async def _document_rows(repo: Path, path: str) -> tuple[bool, int]:
    """(file node present, live document sections) for *path* in wiki.db."""
    from sqlalchemy import select

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.persistence.models import GraphNode, Page

    engine = create_engine(resolve_db_url(repo))
    try:
        async with get_session(create_session_factory(engine)) as session:
            node = await session.scalar(
                select(GraphNode.id).where(GraphNode.node_id == path).limit(1)
            )
            sections = (
                await session.execute(
                    select(Page.id).where(
                        Page.page_type == "document_section",
                        Page.target_path == path,
                        Page.freshness_status != "tombstone",
                    )
                )
            ).all()
            return node is not None, len(sections)
    finally:
        await engine.dispose()


def _indexed_repo(tmp_path: Path, *, workspace: bool, stamp: dict | None) -> Path:
    """A repo with a committed ``spec.xyz``, indexed with the registry as it is now."""
    from repowise.cli.helpers import save_state
    from tests.unit.cli.test_update_e2e import _git, _index_full, _make_git_repo
    from tests.unit.cli.test_workspace_docs_pointer import (
        CURRENT_GIT_HISTORY,
        CURRENT_STORE_FORMAT,
        _make_workspace,
    )

    repo = _make_workspace(tmp_path) if workspace else _make_git_repo(tmp_path)
    (repo / "docs").mkdir()
    (repo / "docs" / "spec.xyz").write_bytes(b"\x00binary spec body")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add document")
    _index_full(repo)
    state = {
        "last_sync_commit": _git(repo, "rev-parse", "HEAD"),
        "docs_enabled": False,
        **CURRENT_GIT_HISTORY,
        **CURRENT_STORE_FORMAT,
    }
    if stamp is not None:
        state[EXTRACTOR_CLAIMS_KEY] = stamp
    save_state(repo, state)
    return repo


def _update(repo: Path, monkeypatch, *, workspace: bool = False) -> str:
    from repowise.cli.main import cli
    from repowise.core.update_lock import release_update_lock

    monkeypatch.chdir(repo.parent)
    args = ["update", "--workspace"] if workspace else ["update", str(repo), "--no-workspace"]
    try:
        result = CliRunner().invoke(cli, args)
    finally:
        # CliRunner does not exit the process and run the CLI's atexit cleanup.
        release_update_lock(repo)
    assert result.exit_code == 0, result.output
    return result.output


def _forbid_claim_work(monkeypatch) -> None:
    def _fail(*_args, **_kwargs):
        raise AssertionError("no extractor change was owed")

    monkeypatch.setattr(ChangeDetector, "_claim_change_diffs", _fail)
    monkeypatch.setattr(extractor_claims, "_indexed_extensions", _fail)


DOC = "docs/spec.xyz"


@pytest.mark.parametrize("workspace", [False, True])
def test_update_follows_an_extractor_installed_upgraded_and_removed(
    tmp_path, extractor_registry, monkeypatch, workspace
):
    calls = tmp_path / "calls.txt"
    repo = _indexed_repo(tmp_path, workspace=workspace, stamp={})
    assert asyncio.run(_document_rows(repo, DOC)) == (False, 0)

    _install(monkeypatch, calls)
    _update(repo, monkeypatch, workspace=workspace)
    node, sections = asyncio.run(_document_rows(repo, DOC))
    assert node and sections > 0
    assert _calls(calls) == ["spec.xyz"]
    assert _state(repo)[EXTRACTOR_CLAIMS_KEY] == {".xyz": [NAME, "1"]}

    # Nothing moved: no listing, no store read, no extraction.
    with monkeypatch.context() as quiet:
        _forbid_claim_work(quiet)
        _update(repo, monkeypatch, workspace=workspace)
    assert _calls(calls) == ["spec.xyz"]

    _install(monkeypatch, calls, version="2")
    _update(repo, monkeypatch, workspace=workspace)
    assert _calls(calls) == ["spec.xyz", "spec.xyz"]
    assert asyncio.run(_document_rows(repo, DOC))[0]
    assert _state(repo)[EXTRACTOR_CLAIMS_KEY] == {".xyz": [NAME, "2"]}

    _uninstall(monkeypatch)
    _update(repo, monkeypatch, workspace=workspace)
    assert asyncio.run(_document_rows(repo, DOC)) == (False, 0)
    assert _state(repo)[EXTRACTOR_CLAIMS_KEY] == {}


def test_unstamped_index_built_with_the_extractor_is_not_re_extracted(
    tmp_path, extractor_registry, monkeypatch
):
    calls = tmp_path / "calls.txt"
    _install(monkeypatch, calls)
    repo = _indexed_repo(tmp_path, workspace=False, stamp=None)
    assert asyncio.run(_document_rows(repo, DOC))[0]
    extracted = _calls(calls)

    monkeypatch.setattr(ChangeDetector, "_claim_change_diffs", lambda *_a: pytest.fail("rework"))
    output = _update(repo, monkeypatch)
    assert "Already up to date" in output
    assert _calls(calls) == extracted
    assert _state(repo)[EXTRACTOR_CLAIMS_KEY] == {".xyz": [NAME, "1"]}


def test_unstamped_index_picks_up_an_extractor_installed_after_it(
    tmp_path, extractor_registry, monkeypatch
):
    calls = tmp_path / "calls.txt"
    repo = _indexed_repo(tmp_path, workspace=False, stamp=None)
    _install(monkeypatch, calls)
    _update(repo, monkeypatch)
    node, sections = asyncio.run(_document_rows(repo, DOC))
    assert node and sections > 0


def test_unstamped_index_with_no_extractor_owes_nothing(tmp_path, extractor_registry, monkeypatch):
    _forbid_claim_work(monkeypatch)
    assert not extractor_claims_moved({"last_sync_commit": "abc"})
    assert not asyncio.run(resolve_claim_changes(tmp_path, {"last_sync_commit": "abc"}))
    repo = _indexed_repo(tmp_path, workspace=False, stamp=None)
    assert "Already up to date" in _update(repo, monkeypatch)
    assert _state(repo)[EXTRACTOR_CLAIMS_KEY] == {}


def test_released_extension_drops_the_source_of_a_rename(tmp_path, extractor_registry, monkeypatch):
    from tests.unit.cli.test_update_e2e import _git

    _install(monkeypatch, tmp_path / "calls.txt")
    repo = _indexed_repo(tmp_path, workspace=False, stamp=None)
    _git(repo, "mv", DOC, "docs/moved.xyz")
    _git(repo, "commit", "-m", "move document")
    _uninstall(monkeypatch)
    changes = ClaimChanges(released=frozenset({".xyz"}))
    detector = ChangeDetector(repo)
    diffs = detector.with_claim_changes(detector.get_changed_files("HEAD~1", "HEAD"), changes)
    by_path = {diff.path: diff for diff in diffs}
    assert by_path["docs/moved.xyz"].status == "deleted"
    assert by_path["docs/moved.xyz"].unindexable
    assert by_path[DOC].status == "deleted"


def test_compare_claims_sorts_extensions_by_what_moved():
    stored = {".a": ("one", "1"), ".b": ("one", "1"), ".c": ("one", "1")}
    current = {".a": ("one", "1"), ".b": ("two", "1"), ".d": ("one", "1")}
    assert compare_claims(stored, current) == ClaimChanges(
        claimed=frozenset({".d"}), reclaimed=frozenset({".b"}), released=frozenset({".c"})
    )
    assert not compare_claims(stored, dict(stored))
