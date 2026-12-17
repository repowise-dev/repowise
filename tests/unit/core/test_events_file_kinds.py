"""The file-level event kinds: security findings, health regressions, new error groups."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from repowise.core.events import snapshot as snapshot_mod
from repowise.core.events.diff import band_drops, diff_snapshots, repo_occurrences
from repowise.core.events.model import KINDS, REPO_ROW
from tests.unit.evidence import test_error_convert

indexed = test_error_convert.indexed  # the fixture, shared


def _repo(security=None, health=None):
    return {
        "definition": REPO_ROW,
        "security": {"basis": "measured", "version": 10, "findings": security or {}},
        "health": {
            "basis": "measured",
            "version": 2,
            "findings": health or {},
            "snapshot_id": None,
        },
    }


# ---------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------


def test_the_new_kinds_are_on_by_default_with_versioned_types():
    for name in ("security_finding_introduced", "health_regression", "new_error_group"):
        assert KINDS[name].default_on
        assert KINDS[name].type.startswith("dev.repowise.") and KINDS[name].type.endswith(".0.1.0")


def test_a_new_security_finding_is_introduced_once():
    before = _repo({"k1": ["aws_key", "high", "a.py", 3, "c-aws_key"]})
    after = _repo(
        {
            "k1": ["aws_key", "high", "a.py", 9, "c-aws_key"],
            "k2": ["eval_call", "high", "b.py", 4, "c-eval_call"],
        }
    )
    found = repo_occurrences(before, after)
    assert found == [
        (
            "security_finding_introduced",
            None,
            "k2",
            {
                "basis": "measured",
                "severity": "high",
                "finding_kind": "eval_call",
                "file": "b.py",
                "line": 4,
            },
        )
    ]
    # The same set again, or the first run with no repository row, is nothing.
    assert repo_occurrences(after, after) == []
    assert repo_occurrences(None, after) == []


def test_a_scanner_bump_or_a_capped_set_is_not_findings_appearing():
    before = _repo({})
    after = _repo({"k2": ["eval_call", "high", "b.py", 4, "c-eval_call"]})
    bumped = {**after, "security": {**after["security"], "version": 11}}
    assert repo_occurrences(before, bumped) == []
    capped = {**before, "security": {"basis": "capped", "version": 10}}
    assert repo_occurrences(capped, after) == []


def test_a_new_high_health_finding_is_a_regression_with_its_function():
    after = _repo(health={"hf_1": ["complexity", "high", "a.py", "handle"]})
    [(kind, component, subject, ev)] = repo_occurrences(_repo(), after)
    assert (kind, component, subject) == ("health_regression", None, "finding:hf_1")
    assert ev["reason"] == "high_finding" and ev["function"] == "handle"
    assert ev["severity"] == "high"


def test_component_rules_never_read_the_repository_row():
    after = _repo({"k2": ["eval_call", "high", "b.py", 4, "c-eval_call"]})
    assert diff_snapshots({REPO_ROW: _repo()}, {REPO_ROW: after}) == []


def test_a_finding_that_moved_with_its_file_is_not_new():
    before = _repo(
        {"k1": ["eval_call", "high", "a.py", 3, "c1"]},
        {"hf_1": ["complexity", "high", "a.py", "handle"]},
    )
    after = _repo(
        {
            "k2": ["eval_call", "high", "b.py", 3, "c1"],
            "k3": ["eval_call", "high", "b.py", 9, "c2"],
        },
        {
            "hf_2": ["complexity", "high", "b.py", "handle"],
            "hf_3": ["complexity", "high", "b.py", "other"],
        },
    )
    # What the edit added to the moved file still fires.
    moved = repo_occurrences(before, after, {"a.py": "b.py"})
    assert [subject for _k, _c, subject, _ev in moved] == ["k3", "finding:hf_3"]
    # With no rename between the two, or the original still there (a copy), all are new.
    assert len(repo_occurrences(before, after)) == 4
    kept = _repo(
        {**before["security"]["findings"], **after["security"]["findings"]},
        {**before["health"]["findings"], **after["health"]["findings"]},
    )
    assert len(repo_occurrences(before, kept, {"a.py": "b.py"})) == 4


def test_band_drops_only_out_of_the_green_and_only_in_production():
    previous = {"a.py": 7.5, "b.py": 9.0, "t/test_a.py": 7.5, "c.py": 6.0, "d.py": 5.0}
    current = {
        "a.py": 6.0,
        "b.py": 7.2,
        "t/test_a.py": 3.0,
        "c.py": 3.5,
        "d.py": 6.0,
        "new.py": 2.0,
    }
    origins = {p: "production" for p in current} | {"t/test_a.py": "test"}
    found = {s: ev for _k, _c, s, ev in band_drops(previous, current, origins, "fair")}
    # good -> fair fires; excellent -> good stays green; a test file, an
    # improvement and a file new since the earlier scores do not.
    assert set(found) == {"band:a.py", "band:c.py"}
    assert found["band:a.py"]["previous_band"] == "good" and found["band:a.py"]["band"] == "fair"
    assert found["band:a.py"]["severity"] == "low"
    assert found["band:c.py"]["band"] == "at_risk" and found["band:c.py"]["severity"] == "high"


def test_a_band_drop_fires_at_needs_work_or_worse_by_default():
    previous = {"fair.py": 8.0, "needs.py": 8.0, "risk.py": 8.0, "slid.py": 6.0}
    current = {"fair.py": 6.0, "needs.py": 5.0, "risk.py": 3.0, "slid.py": 5.0}
    origins = dict.fromkeys(current, "production")

    def fired(*threshold):
        return [ev["file"] for _k, _c, _s, ev in band_drops(previous, current, origins, *threshold)]

    # A file that slid to Fair unannounced still fires when it reaches Needs work.
    assert fired() == ["needs.py", "risk.py", "slid.py"]
    assert fired("fair") == ["fair.py", "needs.py", "risk.py", "slid.py"]
    assert fired("at_risk") == ["risk.py"]


@pytest.mark.parametrize("value", ["good", "Fair", "", 5, ["fair"], True])
def test_an_unknown_regression_band_keeps_the_default_and_is_named(tmp_path, value):
    from repowise.core.events.store import load_event_settings

    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "config.yaml").write_text(
        json.dumps({"events": {"health_regression_band": value}}), encoding="utf-8"
    )
    settings = load_event_settings(tmp_path)
    assert settings.health_regression_band == "needs_work"
    assert [e.split(":")[0] for e in settings.errors] == ["events.health_regression_band"]


# ---------------------------------------------------------------------------
# Through the store: record_snapshot and the jsonl sink
# ---------------------------------------------------------------------------


@pytest.fixture
async def repo_db(tmp_path: Path):
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import get_session

    root = tmp_path / "repo"
    (root / ".repowise").mkdir(parents=True)
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    factory = create_session_factory(engine)
    async with get_session(factory) as session:
        repo = await upsert_repository(session, name="repo", local_path=str(root))
        repo_id = repo.id
    yield factory, repo_id, root
    await engine.dispose()


async def _seed(factory, rows):
    from repowise.core.persistence.database import get_session

    async with get_session(factory) as session:
        for row in rows:  # one at a time, so a group follows its run
            session.add(row)
            await session.flush()


async def _snapshot(factory, repo_id, head, monkeypatch, now):
    """``record_snapshot`` with the real repository facts and no components."""
    from repowise.core.events.store import record_snapshot
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import Repository

    async def _no_components(*_a, **_k):
        return None, {}

    monkeypatch.setattr(snapshot_mod, "_components", _no_components)
    monkeypatch.setattr(snapshot_mod, "current_stamp", lambda: "s1")
    async with get_session(factory) as session:
        (await session.get(Repository, repo_id)).head_commit = head
        return await record_snapshot(session, repo_id, now=now)


def _security(repo_id, path, kind, severity, line, snippet):
    from repowise.core.persistence.models import SecurityFinding

    return SecurityFinding(
        repository_id=repo_id,
        file_path=path,
        kind=kind,
        severity=severity,
        snippet=snippet,
        line_number=line,
        commit_sha="",
    )


def _health_file(repo_id, path, origin):
    from repowise.core.persistence.models import HealthFileMetric

    return HealthFileMetric(repository_id=repo_id, file_path=path, code_origin=origin, nloc=10)


def _health_snapshot(repo_id, scores, taken_at):
    from repowise.core.persistence.models import HealthSnapshot

    return HealthSnapshot(
        repository_id=repo_id,
        taken_at=taken_at,
        average_health=8.0,
        per_file_scores_json=json.dumps(scores),
        analyzer_version=1,
    )


def _health_finding(repo_id, public_id, path, severity, function="handle", eligible=True):
    from repowise.core.persistence.models import HealthFinding

    return HealthFinding(
        repository_id=repo_id,
        file_path=path,
        biomarker_type="complex_method",
        severity=severity,
        function_name=function,
        public_id=public_id,
        queue_eligible=eligible,
    )


@pytest.mark.asyncio
async def test_file_level_kinds_reach_the_jsonl_sink_once(repo_db, monkeypatch):
    from repowise.core.events.store import list_events
    from repowise.core.persistence.database import get_session

    factory, repo_id, root = repo_db
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    await _seed(
        factory,
        [
            _health_file(repo_id, "app/a.py", "production"),
            _health_file(repo_id, "tests/test_a.py", "test"),
            _health_snapshot(repo_id, {"app/a.py": 8.0, "tests/test_a.py": 8.0}, t0),
            _security(repo_id, "app/old.py", "eval_call", "high", 2, "eval(x)"),
        ],
    )
    assert await _snapshot(factory, repo_id, "a" * 40, monkeypatch, t0) == []

    # The next commit: a new secret, a new low finding, a file out of the
    # green, a test file falling, and two new high health findings, one on a
    # test file.
    await _seed(
        factory,
        [
            _security(repo_id, "app/cfg.py", "aws_access_key", "high", 7, "key = 'AKIA****'"),
            _security(repo_id, "tests/fixture.py", "hardcoded_password", "low", 1, "pw = '****'"),
            _health_snapshot(
                repo_id, {"app/a.py": 5.0, "tests/test_a.py": 2.0}, t0 + timedelta(hours=1)
            ),
            _health_finding(repo_id, "hf_prod", "app/a.py", "high"),
            _health_finding(repo_id, "hf_test", "tests/test_a.py", "critical"),
            _health_finding(repo_id, "hf_low", "app/a.py", "medium"),
            # A history-only marker the default queue leaves out.
            _health_finding(repo_id, "hf_history", "app/a.py", "critical", eligible=False),
        ],
    )
    events = await _snapshot(factory, repo_id, "b" * 40, monkeypatch, t0 + timedelta(hours=2))
    got = sorted((e.kind, e.evidence.get("reason"), e.evidence["file"], e.severity) for e in events)
    assert got == [
        ("health_regression", "band_drop", "app/a.py", "medium"),
        ("health_regression", "high_finding", "app/a.py", "high"),
        ("security_finding_introduced", None, "app/cfg.py", "high"),
    ]
    assert all(e.component is None and e.base_commit_sha == "a" * 40 for e in events)

    sink = (root / ".repowise" / "events.jsonl").read_text(encoding="utf-8")
    lines = [json.loads(line) for line in sink.splitlines()]
    assert sorted(line["id"] for line in lines) == sorted(e.id for e in events)
    assert {line["type"] for line in lines} == {
        KINDS["health_regression"].type,
        KINDS["security_finding_introduced"].type,
    }
    # The matched text and the snippet never leave.
    assert "AKIA" not in sink and "key =" not in sink and "subject" not in lines[0]

    # An update on the same commit does nothing; a later commit with the same
    # findings and no new scores records nothing new.
    assert await _snapshot(factory, repo_id, "b" * 40, monkeypatch, t0 + timedelta(hours=3)) == []
    assert await _snapshot(factory, repo_id, "c" * 40, monkeypatch, t0 + timedelta(hours=4)) == []
    async with get_session(factory) as session:
        assert len(await list_events(session, repo_id)) == 3
    assert len(sink.splitlines()) == len(
        (root / ".repowise" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    )


async def _facts_and_rows_read(factory, repo_id, fact, monkeypatch):
    """*fact* of the repository row, and how many rows its findings read
    fetched from the database cursor, in chunks of two."""
    from sqlalchemy.dialects.sqlite.aiosqlite import AsyncAdapt_aiosqlite_ss_cursor as Cursor

    from repowise.core.persistence.database import get_session

    fetched = []

    def _counted(fetch):
        def _fetch(*args, **kwargs):
            rows = fetch(*args, **kwargs)
            fetched.append(len(rows))
            return rows

        return _fetch

    with monkeypatch.context() as patch:
        patch.setattr(snapshot_mod, "FINDING_CHUNK", 2)
        for name in ("fetchmany", "fetchall"):
            patch.setattr(Cursor, name, _counted(getattr(Cursor, name)))
        async with get_session(factory) as session:
            facts = await getattr(snapshot_mod, fact)(session, repo_id)
    return facts, sum(fetched)


@pytest.mark.asyncio
async def test_the_security_read_stops_past_the_cap_and_repeats_do_not_fill_it(
    repo_db, monkeypatch
):
    monkeypatch.setattr(snapshot_mod, "MAX_TRACKED_FINDINGS", 3)
    factory, repo_id, _root = repo_db
    # Five identical lines of one file are one finding, so with two more the
    # seven rows are exactly the cap.
    repeats = [_security(repo_id, "a.py", "eval_call", "high", n, "eval(x)") for n in range(1, 6)]
    others = [_security(repo_id, p, "eval_call", "high", 1, "eval(x)") for p in ("b.py", "c.py")]
    await _seed(factory, [*repeats, *others])
    facts, _ = await _facts_and_rows_read(factory, repo_id, "_security_facts", monkeypatch)
    assert facts["basis"] == "measured"
    assert {f[2] for f in facts["findings"].values()} == {"a.py", "b.py", "c.py"}

    await _seed(factory, [_security(repo_id, "d.py", "eval_call", "high", 1, "eval(x)")])
    facts, _ = await _facts_and_rows_read(factory, repo_id, "_security_facts", monkeypatch)
    assert facts["basis"] == "capped" and "findings" not in facts

    await _seed(
        factory,
        [_security(repo_id, f"z{n}.py", "eval_call", "high", 1, "eval(x)") for n in range(20)],
    )
    facts, read = await _facts_and_rows_read(factory, repo_id, "_security_facts", monkeypatch)
    assert facts["basis"] == "capped" and 4 <= read <= 10  # of 28


@pytest.mark.asyncio
async def test_the_health_read_stops_past_the_cap_and_filtered_rows_do_not_fill_it(
    repo_db, monkeypatch
):
    monkeypatch.setattr(snapshot_mod, "MAX_TRACKED_FINDINGS", 3)
    factory, repo_id, _root = repo_db
    await _seed(
        factory,
        [
            _health_file(repo_id, "app/a.py", "production"),
            _health_file(repo_id, "app/gen.py", "generated"),
            *[_health_finding(repo_id, f"hf_gen{n}", "app/gen.py", "high") for n in range(5)],
            # No stored origin: the path decides.
            _health_finding(repo_id, "hf_unscored_test", "tests/test_b.py", "high"),
            _health_finding(repo_id, "hf_unscored", "app/b.py", "high"),
            _health_finding(repo_id, "hf_1", "app/a.py", "high"),
            _health_finding(repo_id, "hf_2", "app/a.py", "critical"),
        ],
    )
    facts, _ = await _facts_and_rows_read(factory, repo_id, "_health_facts", monkeypatch)
    assert facts["basis"] == "measured"
    assert set(facts["findings"]) == {"hf_unscored", "hf_1", "hf_2"}

    await _seed(factory, [_health_finding(repo_id, "hf_3", "app/a.py", "high")])
    facts, _ = await _facts_and_rows_read(factory, repo_id, "_health_facts", monkeypatch)
    assert facts["basis"] == "capped" and "findings" not in facts

    await _seed(
        factory, [_health_finding(repo_id, f"hf_z{n}", "app/a.py", "high") for n in range(20)]
    )
    facts, read = await _facts_and_rows_read(factory, repo_id, "_health_facts", monkeypatch)
    assert facts["basis"] == "capped" and 4 <= read <= 12  # of 30


@pytest.mark.asyncio
async def test_a_kind_switched_off_stores_nothing(repo_db, monkeypatch):
    factory, repo_id, root = repo_db
    (root / ".repowise" / "config.yaml").write_text(
        "events:\n  kinds: {security_finding_introduced: false}\n", encoding="utf-8"
    )
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    assert await _snapshot(factory, repo_id, "a" * 40, monkeypatch, t0) == []
    await _seed(factory, [_security(repo_id, "app/cfg.py", "eval_call", "high", 7, "eval(y)")])
    assert await _snapshot(factory, repo_id, "b" * 40, monkeypatch, t0 + timedelta(hours=1)) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("config", "bands"),
    [("", []), ("events:\n  health_regression_band: fair\n", ["fair"])],
)
async def test_the_configured_band_decides_what_is_stored(repo_db, monkeypatch, config, bands):
    factory, repo_id, root = repo_db
    (root / ".repowise" / "config.yaml").write_text(config, encoding="utf-8")
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    await _seed(
        factory,
        [
            _health_file(repo_id, "app/a.py", "production"),
            _health_snapshot(repo_id, {"app/a.py": 8.0}, t0),
        ],
    )
    assert await _snapshot(factory, repo_id, "a" * 40, monkeypatch, t0) == []
    await _seed(factory, [_health_snapshot(repo_id, {"app/a.py": 6.0}, t0 + timedelta(hours=1))])
    events = await _snapshot(factory, repo_id, "b" * 40, monkeypatch, t0 + timedelta(hours=2))
    assert [e.evidence["band"] for e in events] == bands


def _renamed_in_git(root, top):
    """The commits before and after ``app/old.py`` is renamed ``app/new.py``, in a repo at *top*."""
    import subprocess

    def git(*args):
        ident = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        done = subprocess.run(
            ["git", *ident, *args], cwd=top, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def commit():
        git("add", "--", str(root / "app"))
        git("commit", "-qm", "change")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git("config", "diff.relative", "true")  # a user's setting never changes the answer
    (root / "app").mkdir()
    (root / "app" / "old.py").write_text("def run(x):\n    return eval(x)\n", encoding="utf-8")
    first = commit()
    (root / "app" / "old.py").rename(root / "app" / "new.py")
    return first, commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("score", "severity", "fired"),
    [
        (8.0, "critical", []),
        (5.0, "critical", [("band_drop", "app/new.py", "good", "needs_work")]),
        # No tracked finding moved, so the score alone has to look the rename up.
        (5.0, "low", [("band_drop", "app/new.py", "good", "needs_work")]),
    ],
)
async def test_a_renamed_file_regresses_only_when_its_health_fell(
    repo_db, monkeypatch, score, severity, fired
):
    from sqlalchemy import update

    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import HealthFinding

    factory, repo_id, root = repo_db
    first, second = _renamed_in_git(root, root)
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    await _seed(
        factory,
        [
            _health_file(repo_id, "app/old.py", "production"),
            _health_file(repo_id, "app/new.py", "production"),
            _health_snapshot(repo_id, {"app/old.py": 7.5}, t0),
            _health_finding(repo_id, "hf_old", "app/old.py", severity),
        ],
    )
    assert await _snapshot(factory, repo_id, first, monkeypatch, t0) == []

    async with get_session(factory) as session:
        await session.execute(
            update(HealthFinding).values(file_path="app/new.py", public_id="hf_new")
        )
    later = t0 + timedelta(hours=1)
    await _seed(factory, [_health_snapshot(repo_id, {"app/new.py": score}, later)])
    events = await _snapshot(factory, repo_id, second, monkeypatch, later)
    got = [
        (e.evidence["reason"], e.evidence["file"], e.evidence["previous_band"], e.evidence["band"])
        for e in events
    ]
    assert got == fired


@pytest.mark.asyncio
@pytest.mark.parametrize("below_top_level", [False, True])
async def test_a_git_rename_does_not_introduce_its_finding_again(
    repo_db, monkeypatch, below_top_level
):
    from sqlalchemy import update

    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import SecurityFinding

    factory, repo_id, root = repo_db
    first, second = _renamed_in_git(root, root.parent if below_top_level else root)
    await _seed(factory, [_security(repo_id, "app/old.py", "eval_call", "high", 2, "eval(x)")])
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    assert await _snapshot(factory, repo_id, first, monkeypatch, t0) == []

    async with get_session(factory) as session:
        await session.execute(update(SecurityFinding).values(file_path="app/new.py"))
    assert await _snapshot(factory, repo_id, second, monkeypatch, t0 + timedelta(hours=1)) == []

    # The next run reads the moved finding as the one it already held.
    await _seed(factory, [_security(repo_id, "app/new.py", "eval_call", "high", 9, "eval(y)")])
    later = await _snapshot(factory, repo_id, "c" * 40, monkeypatch, t0 + timedelta(hours=2))
    assert [(e.kind, e.evidence["line"]) for e in later] == [("security_finding_introduced", 9)]


# ---------------------------------------------------------------------------
# New production error groups, recorded at evidence ingestion
# ---------------------------------------------------------------------------


def _error_run(repo_id, run_id, day):
    from repowise.core.persistence.models import EvidenceRun

    return EvidenceRun(
        id=run_id,
        repository_id=repo_id,
        run_key=run_id,
        kind="error_event",
        format="repowise-evidence-v1",
        source="cli",
        workload_name="sentry:sentry.io/acme/api",
        workload_class="production",
        environment="production",
        unit="count",
        commit_sha="d" * 40,
        window_start=datetime(2026, 12, day, tzinfo=UTC),
        window_end=datetime(2026, 12, day + 1, tzinfo=UTC),
        measured_at=datetime(2026, 12, day + 1, tzinfo=UTC),
    )


def _error_group(repo_id, run_id, key, **kw):
    from repowise.core.persistence.models import EvidenceErrorGroup

    fn = "app/api.py::get_user"
    base = {
        "run_id": run_id,
        "group_key": key,
        "repository_id": repo_id,
        "fingerprint": "f" * 64,
        "exc_type": "KeyError",
        "handled": False,
        "level": "error",
        "count": 9,
        "users": 3,
        "raised_symbol_id": fn,
        "raised_line": 12,
        "frames_json": json.dumps([{"symbol_id": fn, "reason": None, "depth": 0, "chain": 0}]),
        "method": None,
        "route": None,
    }
    base.update(kw)
    return EvidenceErrorGroup(**base)


async def _record(factory, repo_id, run_id):
    from repowise.core.events.store import record_error_groups
    from repowise.core.persistence.database import get_session

    async with get_session(factory) as session:
        return await record_error_groups(session, repo_id, run_id)


@pytest.mark.asyncio
async def test_a_new_production_error_group_is_one_event(repo_db):
    factory, repo_id, root = repo_db
    await _seed(factory, [_error_run(repo_id, "p1", 1), _error_group(repo_id, "p1", "sentry:old")])
    # The first run of a workload is its baseline.
    assert await _record(factory, repo_id, "p1") == []

    await _seed(
        factory,
        [
            _error_run(repo_id, "p2", 2),
            _error_group(repo_id, "p2", "sentry:old"),
            _error_group(
                repo_id,
                "p2",
                "sentry:new",
                level="fatal",
                method="GET",
                route="/users/{id}",
                handler_symbol_id="app/api.py::users",
            ),
            _error_group(repo_id, "p2", "sentry:other", method="GET", route="/users/alice"),
        ],
    )
    events = await _record(factory, repo_id, "p2")
    by_key = {e.evidence["group_key"]: e for e in events}
    assert set(by_key) == {"sentry:new", "sentry:other"}
    new = by_key["sentry:new"]
    assert new.kind == "new_error_group" and new.severity == "critical"
    assert new.commit_sha == "d" * 40
    assert new.evidence["function"] == "app/api.py::get_user"
    assert new.evidence["route"] == "/users/{id}" and new.evidence["count"] == 9
    # A route that joined no stored route may be a raw request path: left out.
    assert by_key["sentry:other"].evidence["route"] is None

    lines = (root / ".repowise" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert sorted(json.loads(line)["id"] for line in lines) == sorted(by_key[k].id for k in by_key)
    # Re-adding the run stores and delivers nothing again.
    assert await _record(factory, repo_id, "p2") == []
    assert len((root / ".repowise" / "events.jsonl").read_text(encoding="utf-8").splitlines()) == 2


def test_evidence_add_of_a_window_with_a_new_group_records_it(indexed) -> None:
    """Through ``ingest_evidence``: the second window's new issue is one event
    on the jsonl sink, nothing the reader dropped reaches it, and adding the
    same window again sends nothing."""
    from tests.unit.evidence.test_errors_export import _bytes, _datadog, _ingest

    root, _, new = indexed
    first = _datadog(new)
    _ingest(root, _bytes(first), runtime_root="/srv/app")
    assert not (root / ".repowise" / "events.jsonl").exists()

    second = _datadog(new)
    second["window"] = {"start": "2026-12-06T00:00:00Z", "end": "2026-12-07T00:00:00Z"}
    second["issues"].append({**second["issues"][0], "id": 4212, "type": "ValueError"})
    _ingest(root, _bytes(second), runtime_root="/srv/app")
    sink = (root / ".repowise" / "events.jsonl").read_text(encoding="utf-8")
    (line,) = [json.loads(x) for x in sink.splitlines()]
    assert line["type"] == KINDS["new_error_group"].type
    evidence = line["data"]["evidence"]
    assert evidence["group_key"].endswith(":4212") and evidence["function"] == "app/db.py::load"
    assert (evidence["method"], evidence["route"]) == ("GET", "/api/users/{id}")
    assert evidence["count"] == 812 and evidence["users"] == 97
    for secret in ("alice@example.com", "u-17", "/srv/app", "KeyError: '"):
        assert secret not in sink
    _ingest(root, _bytes(second), runtime_root="/srv/app")
    assert (root / ".repowise" / "events.jsonl").read_text(encoding="utf-8") == sink


@pytest.mark.asyncio
async def test_the_first_run_after_an_upgrade_is_a_baseline(repo_db, monkeypatch):
    """A previous run stored before the repository row existed fires nothing."""
    from repowise.core.events.store import record_snapshot
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import Repository

    factory, repo_id, _root = repo_db
    t0 = datetime(2026, 12, 1, tzinfo=UTC)

    async def _old_facts(*_a, **_k):
        return {}

    monkeypatch.setattr(snapshot_mod, "collect_facts", _old_facts)
    monkeypatch.setattr(snapshot_mod, "current_stamp", lambda: "s1")
    async with get_session(factory) as session:
        (await session.get(Repository, repo_id)).head_commit = "a" * 40
        assert await record_snapshot(session, repo_id, now=t0) == []
    monkeypatch.undo()
    await _seed(
        factory,
        [
            _security(repo_id, "app/cfg.py", "eval_call", "high", 7, "eval(y)"),
            _health_file(repo_id, "app/a.py", "production"),
            _health_finding(repo_id, "hf_prod", "app/a.py", "high"),
        ],
    )
    assert await _snapshot(factory, repo_id, "b" * 40, monkeypatch, t0 + timedelta(hours=1)) == []


@pytest.mark.asyncio
async def test_scores_from_another_analyzer_version_are_not_compared(repo_db, monkeypatch):
    factory, repo_id, _root = repo_db
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    await _seed(
        factory,
        [
            _health_file(repo_id, "app/a.py", "production"),
            _health_snapshot(repo_id, {"app/a.py": 8.0}, t0),
        ],
    )
    assert await _snapshot(factory, repo_id, "a" * 40, monkeypatch, t0) == []
    newer = _health_snapshot(repo_id, {"app/a.py": 3.0}, t0 + timedelta(hours=1))
    newer.analyzer_version = 2
    await _seed(factory, [newer])
    assert await _snapshot(factory, repo_id, "b" * 40, monkeypatch, t0 + timedelta(hours=2)) == []


@pytest.mark.asyncio
async def test_a_savepoint_release_is_not_the_commit_events_wait_for(repo_db, monkeypatch):
    """Callers record inside a savepoint; an outer rollback after its release
    must still deliver nothing."""
    from repowise.core.events.store import record_snapshot
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import Repository

    factory, repo_id, root = repo_db
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    assert await _snapshot(factory, repo_id, "a" * 40, monkeypatch, t0) == []
    await _seed(factory, [_security(repo_id, "app/cfg.py", "eval_call", "high", 7, "eval(y)")])
    sink = root / ".repowise" / "events.jsonl"
    with pytest.raises(RuntimeError):
        async with get_session(factory) as session:
            (await session.get(Repository, repo_id)).head_commit = "b" * 40
            async with session.begin_nested():
                assert len(await record_snapshot(session, repo_id, now=t0 + timedelta(hours=1))) == 1
            assert not sink.exists()
            raise RuntimeError("the caller's commit fails")
    assert not sink.exists()
    # The retry delivers it once, at the outer commit.
    async with get_session(factory) as session:
        (await session.get(Repository, repo_id)).head_commit = "b" * 40
        async with session.begin_nested():
            (event,) = await record_snapshot(session, repo_id, now=t0 + timedelta(hours=2))
        assert not sink.exists()
    assert [json.loads(x)["id"] for x in sink.read_text(encoding="utf-8").splitlines()] == [event.id]
