"""An ADR record follows its file at HEAD: renamed, removed from the tree, or back.

A deleted ADR's record is deprecated with the commit and date that removed it,
so it reads as history and never as a rule in force. A renamed ADR keeps its
record and identity and points at the new path.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select

from repowise.core.analysis.decisions.adr_presence import (
    REMOVED_FROM_TREE,
    apply_adr_presence,
)
from repowise.core.persistence.crud.authority import (
    accepted_decision_ids,
    current_currency,
    deprecation_notes,
    latest_acceptance,
    set_pinned,
)
from repowise.core.persistence.models import (
    DecisionCandidateMeta,
    DecisionEvidence,
    DecisionRecord,
)
from tests.unit.persistence.helpers import accept, insert_repo

_ADRS = ("docs/adr/0001-queue.md", "docs/adr/0002-cache.md", "docs/adr/0003-auth.md")


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _write(repo: Path, rel: str, title: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {title}\n\n## Decision\n\nUse {title} everywhere.\n" + "line\n" * 20)


@pytest.fixture
def repo_root(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    _git(repo, "config", "commit.gpgsign", "false")
    for rel in _ADRS:
        _write(repo, rel, rel.rsplit("-", 1)[1][:-3])
    _write(repo, "src/app.py", "app")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "record the ADRs")
    return repo


async def _adr(session, repo_id: str, path: str) -> DecisionRecord:
    rec = DecisionRecord(
        repository_id=repo_id,
        title=f"Decision in {path}",
        decision=f"Follow {path}.",
        rationale="It was chosen in review.",
        source="adr",
        evidence_file=path,
        affected_files_json=json.dumps(["src/app.py"]),
        evidence_commits_json='["abc1234"]',
    )
    session.add(rec)
    await session.flush()
    session.add(
        DecisionEvidence(decision_id=rec.id, source="adr", evidence_file=path, source_rank=7)
    )
    await session.flush()
    return rec


async def _three_adrs(session):
    repo = await insert_repo(session)
    records = [await _adr(session, repo.id, path) for path in _ADRS]
    return repo, records


async def test_deleting_one_adr_among_several_retires_only_its_record(async_session, repo_root):
    repo, (queue, cache, auth) = await _three_adrs(async_session)
    _git(repo_root, "rm", "-q", _ADRS[1])
    _git(repo_root, "commit", "-q", "-m", "drop the cache ADR")
    sha, day = _git(repo_root, "log", "-1", "--format=%H %cs").split()

    result = await apply_adr_presence(async_session, repo.id, str(repo_root))

    assert result == {"moved": 0, "removed": 1, "restored": 0}
    assert cache.status == "deprecated"
    assert queue.status == auth.status == "proposed"
    notes = await deprecation_notes(async_session, [cache.id])
    assert notes[cache.id] == (f"{REMOVED_FROM_TREE} in {sha[:12]} on {day}", "import")
    # Out of the review queue as well as out of force; the id is unchanged.
    assert cache.evidence_file == _ADRS[1]
    # Idempotent.
    assert await apply_adr_presence(async_session, repo.id, str(repo_root)) == {
        "moved": 0,
        "removed": 0,
        "restored": 0,
    }


async def test_an_accepted_adr_removed_from_the_tree_is_no_longer_in_force(
    async_session, repo_root
):
    repo, (queue, _cache, _auth) = await _three_adrs(async_session)
    await accept(async_session, queue.id)
    assert queue.id in await accepted_decision_ids(async_session, repo.id, governing_only=True)
    _git(repo_root, "rm", "-q", _ADRS[0])
    _git(repo_root, "commit", "-q", "-m", "drop the queue ADR")

    await apply_adr_presence(async_session, repo.id, str(repo_root))

    assert await current_currency(async_session, queue) == "dismissed"
    assert queue.id not in await accepted_decision_ids(async_session, repo.id, governing_only=True)
    row = await latest_acceptance(async_session, queue.id)
    assert (row.action, row.artifact, row.accepter_kind) == ("deprecated", _ADRS[0], "import")
    assert row.note.startswith(REMOVED_FROM_TREE)


async def test_a_renamed_adr_moves_its_record_and_evidence(async_session, repo_root):
    repo, (_queue, _cache, auth) = await _three_adrs(async_session)
    before_id = auth.id
    (repo_root / "docs" / "decisions").mkdir()
    _git(repo_root, "mv", _ADRS[2], "docs/decisions/0003-auth.md")
    _git(repo_root, "commit", "-q", "-m", "move the auth ADR")

    result = await apply_adr_presence(async_session, repo.id, str(repo_root))

    assert result == {"moved": 1, "removed": 0, "restored": 0}
    assert auth.id == before_id and auth.status == "proposed"
    assert auth.evidence_file == "docs/decisions/0003-auth.md"
    rows = (
        (
            await async_session.execute(
                select(DecisionEvidence.evidence_file).where(
                    DecisionEvidence.decision_id == auth.id
                )
            )
        )
        .scalars()
        .all()
    )
    assert rows == ["docs/decisions/0003-auth.md"]


async def test_an_adr_brought_back_restores_its_record(async_session, repo_root):
    repo, (queue, cache, _auth) = await _three_adrs(async_session)
    await accept(async_session, queue.id)
    _git(repo_root, "rm", "-q", _ADRS[0], _ADRS[1])
    _git(repo_root, "commit", "-q", "-m", "drop two ADRs")
    await apply_adr_presence(async_session, repo.id, str(repo_root))
    _git(repo_root, "revert", "--no-edit", "HEAD")

    result = await apply_adr_presence(async_session, repo.id, str(repo_root))

    assert result == {"moved": 0, "removed": 0, "restored": 2}
    assert await current_currency(async_session, queue) == "active"
    assert cache.status == "proposed"
    meta = await async_session.get(DecisionCandidateMeta, cache.id)
    assert meta.dismissed_reason == ""


async def test_a_person_deprecation_is_never_undone(async_session, repo_root):
    from repowise.core.persistence.crud.authority import deprecate_decision

    repo, (queue, _cache, _auth) = await _three_adrs(async_session)
    await deprecate_decision(async_session, queue, reason="replaced by a design review")

    await apply_adr_presence(async_session, repo.id, str(repo_root))

    assert queue.status == "deprecated"


async def test_a_pinned_adr_stays_in_force(async_session, repo_root):
    repo, (queue, _cache, _auth) = await _three_adrs(async_session)
    await accept(async_session, queue.id)
    await set_pinned(async_session, queue, pinned=True, accepter="tester", kind="person")
    _git(repo_root, "rm", "-q", _ADRS[0])
    _git(repo_root, "commit", "-q", "-m", "drop the queue ADR")

    result = await apply_adr_presence(async_session, repo.id, str(repo_root))

    assert result["removed"] == 0
    assert await current_currency(async_session, queue) == "active"


async def test_a_shallow_or_missing_checkout_changes_nothing(async_session, tmp_path):
    repo = await insert_repo(async_session)
    rec = await _adr(async_session, repo.id, _ADRS[0])
    for root in (None, str(tmp_path / "absent"), str(tmp_path)):
        assert await apply_adr_presence(async_session, repo.id, root) == {
            "moved": 0,
            "removed": 0,
            "restored": 0,
        }
    assert rec.status == "proposed"


async def test_get_why_labels_a_removed_adr_and_bounds_its_text(async_session, repo_root):
    from repowise.server.mcp_server.tool_why.loading import _label_removed_adrs

    repo, (queue, cache, _auth) = await _three_adrs(async_session)
    cache.decision = "Use the cache. " * 60
    _git(repo_root, "rm", "-q", _ADRS[1])
    _git(repo_root, "commit", "-q", "-m", "drop the cache ADR")
    await apply_adr_presence(async_session, repo.id, str(repo_root))
    result = {
        "decisions": [
            {"id": cache.id, "title": cache.title, "decision": cache.decision},
            {"id": queue.id, "title": queue.title, "decision": queue.decision},
        ]
    }

    await _label_removed_adrs(async_session, result, [cache, queue])

    removed, live = result["decisions"]
    assert removed["removed"].startswith("from the tree in ")
    assert len(removed["decision"]) <= 300
    assert "removed" not in live and live["decision"] == queue.decision


async def test_a_later_deprecation_by_a_person_is_not_undone_when_the_file_returns(
    async_session, repo_root
):
    from repowise.core.persistence.crud.authority import deprecate_decision

    repo, (queue, _cache, _auth) = await _three_adrs(async_session)
    await accept(async_session, queue.id)
    _git(repo_root, "rm", "-q", _ADRS[0])
    _git(repo_root, "commit", "-q", "-m", "drop the queue ADR")
    await apply_adr_presence(async_session, repo.id, str(repo_root))
    # A person withdraws it again, giving no reason.
    await deprecate_decision(async_session, queue, accepter="tester")
    _git(repo_root, "revert", "--no-edit", "HEAD")

    result = await apply_adr_presence(async_session, repo.id, str(repo_root))

    assert result["restored"] == 0
    assert await current_currency(async_session, queue) == "dismissed"


async def test_a_rename_onto_a_path_a_same_titled_record_holds_moves_nothing(
    async_session, repo_root
):
    repo, (_queue, _cache, auth) = await _three_adrs(async_session)
    target = "docs/decisions/0003-auth.md"
    twin = DecisionRecord(
        repository_id=repo.id, title=auth.title, source="adr", evidence_file=target
    )
    async_session.add(twin)
    await async_session.flush()
    (repo_root / "docs" / "decisions").mkdir()
    _git(repo_root, "mv", _ADRS[2], target)
    _git(repo_root, "commit", "-q", "-m", "move the auth ADR")

    result = await apply_adr_presence(async_session, repo.id, str(repo_root))
    await async_session.flush()

    assert result["moved"] == 0
    assert auth.evidence_file == _ADRS[2]


async def test_an_uncommitted_copy_does_not_restore_authority(async_session, repo_root):
    repo, (queue, _cache, _auth) = await _three_adrs(async_session)
    await accept(async_session, queue.id)
    _git(repo_root, "rm", "-q", _ADRS[0])
    _git(repo_root, "commit", "-q", "-m", "drop the queue ADR")
    await apply_adr_presence(async_session, repo.id, str(repo_root))
    _write(repo_root, _ADRS[0], "queue")  # back on disk, never committed

    result = await apply_adr_presence(async_session, repo.id, str(repo_root))

    assert result["restored"] == 0
    assert await current_currency(async_session, queue) == "dismissed"


async def test_a_decision_under_review_when_removed_is_not_restored_to_force(
    async_session, repo_root
):
    from repowise.core.persistence.crud.authority import return_to_review

    repo, (queue, _cache, _auth) = await _three_adrs(async_session)
    await accept(async_session, queue.id)
    await return_to_review(async_session, queue, accepter="tester")
    _git(repo_root, "rm", "-q", _ADRS[0])
    _git(repo_root, "commit", "-q", "-m", "drop the queue ADR")
    await apply_adr_presence(async_session, repo.id, str(repo_root))
    _git(repo_root, "revert", "--no-edit", "HEAD")

    result = await apply_adr_presence(async_session, repo.id, str(repo_root))

    assert result["restored"] == 0
    assert await current_currency(async_session, queue) == "dismissed"


async def test_a_root_adr_moved_into_a_folder_is_followed(async_session, repo_root):
    repo = await insert_repo(async_session)
    _write(repo_root, "ADR.md", "root")
    _git(repo_root, "add", "-A")
    _git(repo_root, "commit", "-q", "-m", "a root ADR")
    rec = await _adr(async_session, repo.id, "ADR.md")
    _git(repo_root, "mv", "ADR.md", "docs/ADR.md")
    _git(repo_root, "commit", "-q", "-m", "move it into docs")

    result = await apply_adr_presence(async_session, repo.id, str(repo_root))

    assert result["moved"] == 1 and rec.evidence_file == "docs/ADR.md"


async def test_the_label_names_the_commit_that_deleted_the_last_name(async_session, repo_root):
    repo, (queue, _cache, _auth) = await _three_adrs(async_session)
    _git(repo_root, "mv", _ADRS[0], "docs/adr/0001-queues.md")
    _git(repo_root, "commit", "-q", "-m", "rename the queue ADR")
    _git(repo_root, "rm", "-q", "docs/adr/0001-queues.md")
    _git(repo_root, "commit", "-q", "-m", "drop the queue ADR")
    deleting = _git(repo_root, "rev-parse", "HEAD")

    await apply_adr_presence(async_session, repo.id, str(repo_root))

    notes = await deprecation_notes(async_session, [queue.id])
    assert deleting[:12] in notes[queue.id][0]


async def test_an_adr_renamed_then_deleted_is_restored_at_its_last_name(async_session, repo_root):
    repo, (_queue, cache, _auth) = await _three_adrs(async_session)
    _git(repo_root, "mv", _ADRS[1], "docs/adr/0002-caches.md")
    _git(repo_root, "commit", "-q", "-m", "rename the cache ADR")
    _git(repo_root, "rm", "-q", "docs/adr/0002-caches.md")
    _git(repo_root, "commit", "-q", "-m", "drop the cache ADR")
    await apply_adr_presence(async_session, repo.id, str(repo_root))
    assert cache.status == "deprecated"
    assert cache.evidence_file == "docs/adr/0002-caches.md"
    _git(repo_root, "revert", "--no-edit", "HEAD")

    result = await apply_adr_presence(async_session, repo.id, str(repo_root))

    assert result["restored"] == 1 and cache.status == "proposed"
