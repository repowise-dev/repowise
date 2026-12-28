"""Rows an earlier index mined from a private file are not served, and unreviewed ones go."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

from sqlalchemy import select

from repowise.core.analysis.decisions.manifest import load_manifest
from repowise.core.changes.collect import _decisions
from repowise.core.persistence.crud import (
    bulk_upsert_decisions,
    count_decisions_by_status,
    get_decision,
    get_decision_health_summary,
    list_decisions,
    purge_private_decisions,
)
from repowise.core.persistence.crud.authority import (
    accept_decision,
    count_decisions_by_lane,
    list_candidates,
)
from repowise.core.persistence.decision_manifest import (
    export_manifest,
    import_manifest,
    refresh_manifest,
)
from repowise.core.persistence.models import DecisionEvidence, DecisionRecord
from tests.unit.persistence.helpers import insert_repo


async def _records(session) -> tuple[str, dict[str, str]]:
    repo = await insert_repo(session)
    ids = {}
    for title, source, file, status in (
        ("mined", "inline_marker", "deploy/secrets.yaml", "proposed"),
        ("mined and dismissed", "inline_marker", "deploy\\secrets.yaml", "dismissed"),
        ("said about the file", "session", ".npmrc", "proposed"),
        ("mined from code", "inline_marker", "src/app.py", "proposed"),
        ("no file", "cli", None, "proposed"),
    ):
        rec = DecisionRecord(
            repository_id=repo.id, title=title, source=source, evidence_file=file, status=status
        )
        session.add(rec)
        await session.flush()
        ids[title] = rec.id
    return repo.id, ids


SERVED = {"said about the file", "mined from code", "no file"}


async def test_reads_leave_them_out_and_counts_agree(async_session):
    repo_id, ids = await _records(async_session)
    rows = await list_decisions(async_session, repo_id, include_dismissed=True)
    assert {r.title for r in rows} == SERVED
    assert {r.title for r, _ in await list_candidates(async_session, repo_id)} == SERVED
    assert (await count_decisions_by_status(async_session, repo_id))["total"] == 3
    assert (await count_decisions_by_lane(async_session, repo_id))["total"] == 3
    health = await get_decision_health_summary(async_session, repo_id)
    assert {r.title for r in health["proposed_awaiting_review"]} == SERVED
    assert await get_decision(async_session, ids["mined"]) is None
    assert await get_decision(async_session, ids["said about the file"]) is not None


async def test_a_page_is_full_when_one_is_left_out(async_session):
    repo_id, _ = await _records(async_session)
    assert len(await list_decisions(async_session, repo_id, limit=3)) == 3


async def test_the_repair_deletes_only_unreviewed_ones(async_session):
    repo_id, _ = await _records(async_session)
    assert await purge_private_decisions(async_session, repo_id) == 1
    assert await purge_private_decisions(async_session, repo_id) == 0
    left = set(await async_session.scalars(select(DecisionRecord.title)))
    assert left == {*SERVED, "mined and dismissed"}


def _mined(file: str, text: str, confidence: float, **fields) -> dict:
    return {
        "title": "Keep the pool at two",
        "decision": text,
        "rationale": f"why, from {file}",
        "source": "inline_marker",
        "status": "proposed",
        "evidence_file": file,
        "evidence_line": 1,
        "source_quote": text,
        "affected_files": [file],
        "confidence": confidence,
        "verification": "exact",
        **fields,
    }


async def test_the_repair_keeps_a_decision_that_has_evidence_elsewhere(async_session):
    repo = await insert_repo(async_session)
    (rec_id,) = await bulk_upsert_decisions(
        async_session,
        repo.id,
        [
            _mined("src/app.py", "keep the pool at two, ordinary words", 0.5),
            _mined("deploy/prod.env", "keep the pool at two, other words", 0.9),
        ],
    )
    assert (await async_session.get(DecisionRecord, rec_id)).evidence_file == "deploy/prod.env"
    dropped: list[str] = []

    async def delete_many(ids):
        dropped.extend(ids)

    store = SimpleNamespace(delete_many=delete_many)
    assert await purge_private_decisions(async_session, repo.id, vector_store=store) == 1
    assert await purge_private_decisions(async_session, repo.id, vector_store=store) == 0

    rec = await get_decision(async_session, rec_id)
    assert (rec.evidence_file, rec.decision) == ("src/app.py", "keep the pool at two, ordinary words")
    assert json.loads(rec.affected_files_json) == ["src/app.py"]
    stored = json.dumps({c.key: str(getattr(rec, c.key)) for c in DecisionRecord.__table__.columns})
    assert "prod.env" not in stored
    assert "other words" not in stored
    files = await async_session.scalars(select(DecisionEvidence.evidence_file))
    assert list(files) == ["src/app.py"]
    assert dropped == [f"decision:{rec_id}"]


async def test_a_change_names_no_decision_mined_from_a_private_file(async_session):
    repo = await insert_repo(async_session)
    for title, file in (("From the env file", "deploy/prod.env"), ("From the code", "src/app.py")):
        await bulk_upsert_decisions(
            async_session,
            repo.id,
            [_mined(file, title, 0.9, title=title, affected_files=["src/app.py"])],
        )
    rows = await _decisions(async_session, repo.id, ["src/app.py"])
    assert [row["title"] for row in rows] == ["From the code"]


async def test_the_manifest_leaves_it_out_and_reads_no_removal(async_session, tmp_path):
    repo = await insert_repo(async_session)
    ids = {}
    for title, file in (("From the env file", "deploy/prod.env"), ("From the code", "src/app.py")):
        (ids[title],) = await bulk_upsert_decisions(
            async_session, repo.id, [_mined(file, title, 0.9, title=title)]
        )
        rec = await async_session.get(DecisionRecord, ids[title])
        rec.source = "session"  # So the first export writes both, as an earlier version did.
        await accept_decision(async_session, rec, accepter="dev", evidence=["a1b2c3d"])
    (tmp_path / ".repowise").mkdir()
    assert (await export_manifest(async_session, repo.id, tmp_path))[0] == 2
    git = ["git", "-C", str(tmp_path), "-c", "user.name=Dev", "-c", "user.email=dev@example.com"]
    for args in (["init", "-q"], ["add", "-f", ".repowise"], ["commit", "-qm", "seed"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    hidden = await async_session.get(DecisionRecord, ids["From the env file"])
    hidden.source = "inline_marker"
    await async_session.flush()

    assert await refresh_manifest(async_session, repo.id, tmp_path) == ("written", 1)
    assert [e.title for e in load_manifest(tmp_path)[0]] == ["From the code"]
    # The committed file still names it: export left it out, nobody removed it.
    assert await refresh_manifest(async_session, repo.id, tmp_path) == ("unchanged", 1)

    outcome = await import_manifest(async_session, repo.id, tmp_path)
    assert (outcome.unchanged, outcome.created, outcome.skipped) == ([ids["From the code"]], [], [])
    assert hidden.status == "active"
