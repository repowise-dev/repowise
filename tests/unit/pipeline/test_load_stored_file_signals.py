"""Which stored clone finding speaks for a file when a person triaged some of them."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from repowise.core.persistence import create_engine, create_session_factory, get_session
from repowise.core.persistence.crud import upsert_repository
from repowise.core.persistence.database import init_db, resolve_db_url
from repowise.core.persistence.models import HealthFileMetric, HealthFinding
from repowise.core.pipeline.incremental import load_stored_file_signals

_NOW = datetime(2026, 1, 10, tzinfo=UTC)


async def _seed(repo_path, findings: list[dict]) -> None:
    engine = create_engine(resolve_db_url(repo_path))
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            repo = await upsert_repository(
                session, name="loader-test", local_path=str(repo_path), url="https://example.test/l"
            )
            common = {"repository_id": repo.id, "file_path": "a.py"}
            session.add(HealthFileMetric(**common, score=9.0, has_test_file=True))
            for row in findings:
                days, details = row.pop("days"), json.dumps(row.pop("details"))
                session.add(
                    HealthFinding(
                        **common,
                        **row,
                        severity="low",
                        details_json=details,
                        updated_at=_NOW - timedelta(days=days),
                    )
                )
            await session.commit()
    finally:
        await engine.dispose()


def _dry(line: int, status: str, days: int) -> dict:
    return {
        "biomarker_type": "dry_violation",
        "line_start": line,
        "line_end": line + 9,
        "status": status,
        "days": days,
        "details": {"worst_clone_partner": f"{line}.py"},
    }


def _block(partner: str, status: str) -> dict:
    return {
        "biomarker_type": "duplicated_assertion_block",
        "status": status,
        "days": 0,
        "details": {"partner_file": partner},
    }


@pytest.mark.parametrize(
    ("rows", "line", "triaged"),
    [
        ([("open", 5), ("false_positive", 0)], 1, False),
        ([("false_positive", 5), ("acknowledged", 0)], 11, True),
    ],
    ids=["an open finding wins over a later triaged one", "of two triaged ones the later wins"],
)
async def test_the_finding_that_stands_speaks_for_the_file(tmp_path, rows, line, triaged) -> None:
    findings = [_dry(1 + 10 * i, status, days) for i, (status, days) in enumerate(rows)]
    await _seed(tmp_path, findings)

    stored = (await load_stored_file_signals(tmp_path))["a.py"]

    assert (stored.dry_violation["line_start"], stored.dry_triaged) == (line, triaged)


async def test_a_triaged_assertion_block_names_no_partner(tmp_path) -> None:
    await _seed(tmp_path, [_block("gone.py", "acknowledged"), _block("here.py", "open")])

    stored = (await load_stored_file_signals(tmp_path))["a.py"]

    assert stored.assertion_partners == {"here.py"}


def _gap(line: int, status: str, *actions: tuple[str, str]) -> dict:
    return {
        "biomarker_type": "coverage_gap",
        "line_start": line,
        "line_end": line + 9,
        "status": status,
        "days": 0,
        "details": {"actions": [{"kind": kind, "target_test": test} for kind, test in actions]},
    }


async def test_the_tests_that_open_findings_name_are_known_by_their_lines(tmp_path) -> None:
    add = ("add-tests", "tests/test_a.py")
    rows = [
        _gap(1, "open", ("split", "tests/other.py"), add),
        _gap(20, "acknowledged", add),
        _gap(40, "open"),
    ]
    rows[2]["details"]["actions"] = [None]
    await _seed(tmp_path, rows)

    stored = (await load_stored_file_signals(tmp_path))["a.py"]

    assert stored.named_tests == {(1, 10): "tests/test_a.py"}
