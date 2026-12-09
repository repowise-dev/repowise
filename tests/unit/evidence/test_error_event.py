"""The ``error_event`` kind: its v1 reader, group identity, the ``stack`` join and its store."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from repowise.core.evidence import EVIDENCE_FORMAT, parse_evidence
from repowise.core.evidence.error_groups import (
    MAX_FRAMES,
    MAX_GROUPS_PER_RUN,
    SampleCode,
    fingerprint,
    provider_group_key,
)
from repowise.core.evidence.ingest import (
    IndexedSymbol,
    cap_entries,
    entry_paths,
    join_entries,
    symbol_lookup,
)
from repowise.core.persistence import create_engine, create_session_factory, get_session
from repowise.core.persistence.models import EvidenceErrorGroup, EvidenceRun
from tests.unit.cli.test_evidence_cmd import _indexed_copy
from tests.unit.evidence.test_add import _ingest
from tests.unit.persistence.test_function_blame_commit_shas_migration import _alembic_config

SHA = "a" * 40
GROUP = "sentry:sentry.io/acme/api:4211"


def _frame(path, function, line=10, **extra):
    return {"path": path, "function": function, "line": line, "in_app": True, "chain": 0, **extra}


def _entry(**extra):
    entry = {
        "group": GROUP,
        "type": "KeyError",
        "handled": False,
        "level": "error",
        "status": "unresolved",
        "count": 812,
        "users": 97,
        "first_seen": "2026-12-05T01:00:00Z",
        "last_seen": "2026-12-06T02:00:00+00:00",
        "seen_scope": "window",
        "sample": {
            "event": "9f1c",
            "commit_sha": SHA,
            "method": "get",
            "route": "/api/users/{id}",
            "frames": [_frame("src/app.py", "build", 2, start_line=1)],
        },
    }
    entry.update(extra)
    return entry


def _doc(*entries, **extra) -> str:
    return json.dumps(
        {
            "format": EVIDENCE_FORMAT,
            "kind": "error_event",
            "window": {"start": "2026-12-05T00:00:00Z", "end": "2026-12-06T00:00:00Z"},
            "errors": list(entries),
            **extra,
        }
    )


# --- the v1 reader --------------------------------------------------------------


def test_an_error_entry_reads_counts_and_one_sample_and_nothing_else() -> None:
    raw = _entry(message="secret token=abc", user={"email": "a@b.c"})
    doc = parse_evidence(_doc(raw))
    assert (doc.kind, doc.value_kind, doc.unit) == ("error_event", None, "count")
    (entry,) = doc.entries
    assert entry == {
        "group_key": GROUP,
        "fingerprint": entry["fingerprint"],
        "type": "KeyError",
        "handled": False,
        "level": "error",
        "status": "unresolved",
        "count": 812,
        "users": 97,
        "first_seen": datetime(2026, 12, 5, 1, tzinfo=UTC),
        "last_seen": datetime(2026, 12, 6, 2, tzinfo=UTC),
        "seen_scope": "window",
        "sample_event": "9f1c",
        "sample_commit": SHA,
        "method": "GET",
        "route": "/api/users/{id}",
        "frames": [
            {
                "path": "src/app.py",
                "function": "build",
                "line": 2,
                "start_line": 1,
                "in_app": True,
                "chain": 0,
                "depth": 0,
                "reason": None,
            }
        ],
        "frames_cut": 0,
    }
    assert "secret" not in json.dumps(entry, default=str)


def test_bad_entries_are_skipped_by_reason() -> None:
    no_frames = _entry(group=None, sample={"frames": []})
    doc = parse_evidence(
        _doc(_entry(), _entry(), _entry(type=None), _entry(count="5"), no_frames, "x")
    )
    assert len(doc.entries) == 1
    assert doc.skipped == {
        "duplicate": 1,
        "no_type": 1,
        "no_value": 1,
        "no_group": 1,
        "not_an_object": 1,
    }


def test_a_sample_url_or_short_release_is_never_kept() -> None:
    sample = {"commit_sha": "1a2b3c", "method": "GET", "route": "/api/users/42?x=1", "frames": []}
    (entry,) = parse_evidence(_doc(_entry(sample=sample))).entries
    assert (entry["sample_commit"], entry["method"], entry["route"]) == (None, None, None)


def test_frames_keep_the_outermost_exception_first_and_cut_at_30() -> None:
    frames = [_frame("src/app.py", f"cause{i}", chain=1) for i in range(3)]
    frames += [_frame("src/app.py", f"f{i}") for i in range(40)]
    (entry,) = parse_evidence(_doc(_entry(sample={"frames": frames}))).entries
    assert len(entry["frames"]) == MAX_FRAMES and entry["frames_cut"] == 13
    assert [f["function"] for f in entry["frames"][:2]] == ["f0", "f1"]
    # Depth is the frame's place in the document, kept through the sort.
    assert entry["frames"][0]["depth"] == 3


def test_an_unplaced_frame_keeps_its_reason_and_reads_in_app_only_when_said() -> None:
    frames = [
        {"function": "get", "in_app": True, "reason": "not_indexed"},
        {"path": "/srv/app/x.py", "function": "f"},
        {"function": "requests.get", "reason": "library"},
    ]
    (entry,) = parse_evidence(_doc(_entry(sample={"frames": frames}))).entries
    assert [(f["in_app"], f["reason"]) for f in entry["frames"]] == [
        (True, "not_indexed"),
        # A path given and refused is still a repository frame: raised_in stops there.
        (True, "absolute_path"),
        (False, "library"),
    ]


def test_the_fingerprint_ignores_lines_and_library_frames() -> None:
    a = [_frame("src/app.py", "build", 2), {"function": "lib", "in_app": False}]
    b = [_frame("src/app.py", "build", 99)]
    assert fingerprint("KeyError", a) == fingerprint("KeyError", b)
    assert fingerprint("KeyError", a) != fingerprint("ValueError", a)
    assert fingerprint("KeyError", a) != fingerprint("KeyError", [{**a[0], "chain": 1}])


def test_a_group_with_no_provider_id_is_keyed_by_its_fingerprint_or_its_event() -> None:
    (by_fp,) = parse_evidence(_doc(_entry(group=None))).entries
    assert by_fp["group_key"] == f"fp:{by_fp['fingerprint']}"
    library_only = {"event": "e1", "frames": [{"function": "lib", "in_app": False}]}
    (alone,) = parse_evidence(_doc(_entry(group=None, sample=library_only))).entries
    assert alone["group_key"] == "event:e1"
    assert provider_group_key("sentry", "sentry.io", "acme/api", "4211") == GROUP


# --- the stack join --------------------------------------------------------------

_BY_FILE = {
    "src/app.py": symbol_lookup(
        [
            IndexedSymbol("src/app.py::build", "build", "build", 1),
            IndexedSymbol("src/app.py::Reader.read", "Reader.read", "read", 30),
            IndexedSymbol("src/app.py::Writer.read", "Writer.read", "read", 50),
        ]
    ),
    "src/vendor/lib.py": symbol_lookup([IndexedSymbol("src/vendor/lib.py::v", "v", "v", 1)]),
    "lib/shared.py": symbol_lookup([IndexedSymbol("lib/shared.py::run", "run", "run", 1)]),
}
_ORIGINS = {
    "src/app.py": "production",
    "src/vendor/lib.py": "vendored",
    "lib/shared.py": "production",
}
_OK = {SHA: SampleCode()}


def _joined(frames, samples=_OK, routes=(), **sample):
    raw = _entry(sample={"commit_sha": SHA, "frames": frames, **sample})
    doc = parse_evidence(_doc(raw))
    return join_entries(doc, _BY_FILE, _ORIGINS, frozenset(), routes=routes, samples=samples)


def test_raised_in_is_the_innermost_repo_frame_past_libraries_and_vendored_code() -> None:
    joined = _joined(
        [
            {"function": "dict.__getitem__", "in_app": False, "reason": "library"},
            {"function": "json.loads", "in_app": True, "reason": "outside_repo"},
            _frame("src/vendor/lib.py", "v"),
            _frame("src/app.py", "build", 7),
            _frame("src/app.py", "Reader.read", 33, start_line=30),
        ]
    )
    (row,) = joined.rows
    assert (row["raised_symbol_id"], row["raised_line"], row["raised_reason"]) == (
        "src/app.py::build",
        7,
        None,
    )
    assert json.loads(row["frames_json"]) == [
        {"symbol_id": None, "reason": "library", "depth": 0, "chain": 0},
        {"symbol_id": None, "reason": "outside_repo", "depth": 1, "chain": 0},
        {"symbol_id": None, "reason": "vendored", "depth": 2, "chain": 0},
        {"symbol_id": "src/app.py::build", "reason": None, "depth": 3, "chain": 0},
        {"symbol_id": "src/app.py::Reader.read", "reason": None, "depth": 4, "chain": 0},
    ]
    assert joined.matched == 1 and not joined.unlinked


def test_an_unplaced_repo_frame_is_never_passed_for_the_next_one_up() -> None:
    joined = _joined(
        [
            {"function": "get_user", "in_app": True, "reason": "not_indexed"},
            _frame("src/app.py", "build"),
        ]
    )
    (row,) = joined.rows
    assert (row["raised_symbol_id"], row["raised_reason"]) == (None, "not_indexed")
    assert joined.unlinked == {"not_indexed": 1}


def test_an_ambiguous_bare_name_joins_only_through_its_start_line() -> None:
    (row,) = _joined([_frame("src/app.py", "read", 52)]).rows
    assert (row["raised_symbol_id"], row["raised_reason"]) == (None, "ambiguous_symbol")
    (row,) = _joined([_frame("src/app.py", "read", 52, start_line=50)]).rows
    assert row["raised_symbol_id"] == "src/app.py::Writer.read"


def test_raised_in_comes_from_the_outermost_exception_only() -> None:
    cause = _frame("src/app.py", "build", chain=1)
    (row,) = _joined([{"function": "lib", "in_app": False}, cause]).rows
    assert (row["raised_symbol_id"], row["raised_reason"]) == (None, "no_app_frame")


@pytest.mark.parametrize(
    ("samples", "reason"),
    [
        ({}, "release_unknown"),
        ({SHA: SampleCode(refused="release_unreadable")}, "release_unreadable"),
        ({SHA: SampleCode(changed=frozenset({"src/app.py"}))}, "changed_since_release"),
    ],
)
def test_a_sample_release_that_cannot_be_checked_joins_no_frame(samples, reason) -> None:
    (row,) = _joined([_frame("src/app.py", "build")], samples=samples).rows
    assert (row["raised_symbol_id"], row["raised_reason"]) == (None, reason)
    assert json.loads(row["frames_json"])[0]["reason"] == reason


def test_the_sample_route_joins_its_handler() -> None:
    routes = [
        SimpleNamespace(method="GET", path="/api/users/{id}", handler_symbol_id="src/app.py::build")
    ]
    (row,) = _joined(
        [_frame("src/app.py", "build")], routes=routes, method="GET", route="/api/users/:id"
    ).rows
    assert (row["method"], row["route"], row["handler_symbol_id"]) == (
        "GET",
        "/api/users/:id",
        "src/app.py::build",
    )


def test_entry_paths_name_the_sample_frames() -> None:
    doc = parse_evidence(_doc(_entry()))
    assert entry_paths(doc) == {"src/app.py"}


def test_the_group_cap_keeps_the_groups_with_the_most_users_before_the_join() -> None:
    entries = [
        _entry(group=f"g{i}", users=None if i % 7 == 0 else i, count=i + 1)
        for i in range(MAX_GROUPS_PER_RUN + 20)
    ]
    doc, cut = cap_entries(parse_evidence(_doc(*entries)))
    assert cut == 20 and len(doc.entries) == MAX_GROUPS_PER_RUN
    assert doc.entries[0]["group_key"] == f"g{MAX_GROUPS_PER_RUN + 19}"
    assert all(e["users"] is not None for e in doc.entries[:400])


# --- the store ---------------------------------------------------------------------


@pytest.fixture
def indexed(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    root, head = tmp_path, _indexed_copy(tmp_path, tmp_path_factory)
    db = sqlite3.connect(root / ".repowise" / "wiki.db")
    with db:
        db.execute("UPDATE repositories SET head_commit = ?", (head,))
    db.close()
    return root, head


def _stored(root: Path) -> tuple[list, list]:
    async def read() -> tuple[list, list]:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                runs = list((await session.execute(select(EvidenceRun))).scalars())
                rows = list((await session.execute(select(EvidenceErrorGroup))).scalars())
                return runs, rows
        finally:
            await engine.dispose()

    return asyncio.run(read())


def _sample(commit, frames=None):
    return {"commit_sha": commit, "frames": frames or [_frame("src/app.py", "build", 2)]}


def test_an_error_run_is_stored_with_each_group_checked_at_its_own_commit(indexed) -> None:
    root, head = indexed
    data = _doc(
        _entry(group="placed", sample=_sample(head)),
        _entry(group="no_release", sample=_sample(None)),
        _entry(group="unfetched", sample=_sample("b" * 40)),
    ).encode()

    payload = _ingest(root, data, workload="sentry:sentry.io/acme/api", workload_class=None)

    assert payload["stored"] is True and payload["class"] == "production"
    assert payload["unlinked"] == {"release_unknown": 1, "release_unreadable": 1}
    assert payload["frames_truncated"] == 0
    assert [w["code"] for w in payload["warnings"]] == ["error_release_unchecked"]
    (run,), rows = _stored(root)
    assert (run.kind, run.workload_class, run.units_total, run.units_matched) == (
        "error_event",
        "production",
        3,
        3,
    )
    by_key = {r.group_key: r for r in rows}
    assert by_key["placed"].raised_symbol_id == "src/app.py::build"
    assert by_key["placed"].raised_line == 2
    assert by_key["no_release"].raised_reason == "release_unknown"
    assert by_key["unfetched"].raised_reason == "release_unreadable"


def test_an_empty_window_stores_an_empty_run(indexed) -> None:
    root, _ = indexed
    payload = _ingest(root, _doc().encode(), workload="otel:api", workload_class=None)
    assert payload["stored"] is True and payload["rows_written"] == 0
    (run,), rows = _stored(root)
    assert run.kind == "error_event" and rows == []
    assert run.window_end == datetime(2026, 12, 6)


def test_an_index_with_no_commit_joins_no_error_frame(indexed) -> None:
    root, head = indexed
    db = sqlite3.connect(root / ".repowise" / "wiki.db")
    with db:
        db.execute("UPDATE repositories SET head_commit = NULL")
    db.close()
    payload = _ingest(
        root, _doc(_entry(sample=_sample(head))).encode(), workload="w", workload_class=None
    )
    assert payload["unlinked"] == {"index_commit_unknown": 1}


def test_a_new_error_workload_past_the_cap_is_not_stored(indexed) -> None:
    from repowise.core.evidence.ingest import EvidenceCaps

    root, head = indexed
    caps = EvidenceCaps(10, 10, 5, 50, max_error_workloads=1)
    data = _doc(_entry(sample=_sample(head))).encode()
    assert _ingest(root, data, workload="a", workload_class=None, caps=caps)["stored"] is True
    # The same workload again is the series it already is.
    assert _ingest(root, data, workload="a", workload_class=None, caps=caps)["stored"] is True
    refused = _ingest(root, data, workload="b", workload_class=None, caps=caps)
    assert (refused["stored"], refused["reason"]) == (False, "max_workloads")


def test_a_class_flag_is_refused_for_an_error_run(indexed) -> None:
    from repowise.core.evidence.add import EvidenceRefusedError

    root, _ = indexed
    with pytest.raises(EvidenceRefusedError, match="production by what it measures"):
        _ingest(root, _doc().encode(), workload="w", workload_class="load_test")


def test_the_migration_creates_and_drops_the_table(tmp_path: Path) -> None:
    from alembic import command

    db_path = tmp_path / "wiki.db"
    config = _alembic_config(db_path)

    def tables() -> set[str]:
        conn = sqlite3.connect(db_path)
        try:
            return {r[0] for r in conn.execute("select name from sqlite_master")}
        finally:
            conn.close()

    command.upgrade(config, "0161")
    assert {
        "evidence_error_groups",
        "ix_evidence_error_groups_raised_symbol_id",
        "ix_evidence_error_groups_handler_symbol_id",
    } <= tables()
    command.downgrade(config, "0160")
    assert "evidence_error_groups" not in tables()


def test_evidence_status_says_how_many_groups_name_a_function(indexed) -> None:
    from repowise.cli.commands.evidence_cmd import _status, _status_line

    root, head = indexed
    data = _doc(_entry(group="a", sample=_sample(head)), _entry(group="b", sample=_sample(None)))
    _ingest(root, data.encode(), workload="sentry:acme/api", workload_class=None)
    (workload,) = asyncio.run(_status(root))["workloads"]
    assert workload["errors"] == {"groups": 2, "placed": 1, "unplaced": {"release_unknown": 1}}
    line = _status_line(workload)
    assert "2 groups over 12-05..12-06, 1 placed on a function." in line
    assert "1 group places no frame: set the SDK's release" in line


# --- review fixes: fail closed on every input ------------------------------------


def test_an_out_of_range_time_reads_as_unknown() -> None:
    raw = _entry(first_seen="0001-01-01T00:00:00+05:00", last_seen="9999-12-31T23:59:59-05:00")
    (entry,) = parse_evidence(_doc(raw)).entries
    assert (entry["first_seen"], entry["last_seen"]) == (None, None)


def test_a_deep_library_stack_never_cuts_the_frame_raised_in() -> None:
    frames = [{"function": f"lib{i}", "in_app": False} for i in range(40)]
    frames.append(_frame("src/app.py", "build", 2, start_line=1))
    (row,) = _joined(frames).rows
    assert row["raised_symbol_id"] == "src/app.py::build"


def test_a_converter_outside_repo_reason_wins_over_its_path() -> None:
    frames = [
        {
            "path": "/usr/lib/python3/json.py",
            "function": "loads",
            "in_app": True,
            "reason": "outside_repo",
        },
        _frame("src/app.py", "build"),
    ]
    (row,) = _joined(frames).rows
    assert row["raised_symbol_id"] == "src/app.py::build"


@pytest.mark.parametrize("leaf", ["not a frame", {"path": "/srv/app/users.py", "function": "get"}])
def test_a_malformed_leaf_stops_raised_in(leaf) -> None:
    (row,) = _joined([leaf, _frame("src/app.py", "build")]).rows
    assert row["raised_symbol_id"] is None
    assert row["raised_reason"] in ("bad_frame", "absolute_path")


def test_a_start_line_that_names_another_function_joins_nothing() -> None:
    (row,) = _joined([_frame("src/app.py", "Reader.read", 52, start_line=50)]).rows
    assert (row["raised_symbol_id"], row["raised_reason"]) == (None, "line_mismatch")


def test_an_unknown_converter_reason_reads_as_unplaced() -> None:
    frames = [{"function": "f", "in_app": True, "reason": "x" * 30}]
    (entry,) = parse_evidence(_doc(_entry(sample={"frames": frames}))).entries
    assert entry["frames"][0]["reason"] == "unplaced"


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (_entry(type="ValueError: user bob not found"), "bad_type"),
        (_entry(group="sentry:x:1 bob@example.com"), "bad_group"),
        (_entry(sample={"frames": [_frame("src/app.py", "build", chain=-1)]}), "bad_frames"),
    ],
)
def test_text_that_could_carry_a_message_or_a_bad_chain_is_refused(raw, reason) -> None:
    assert parse_evidence(_doc(raw)).skipped == {reason: 1}


def test_a_window_whose_every_entry_was_refused_is_not_stored(indexed) -> None:
    root, _ = indexed
    payload = _ingest(root, _doc(_entry(count="5")).encode(), workload="w", workload_class=None)
    assert (payload["stored"], payload["reason"]) == (False, "nothing_matched")


def test_an_error_run_needs_its_window(indexed) -> None:
    from repowise.core.evidence.add import EvidenceRefusedError

    root, _ = indexed
    data = json.dumps({"format": EVIDENCE_FORMAT, "kind": "error_event", "errors": []})
    with pytest.raises(EvidenceRefusedError, match="window"):
        _ingest(root, data.encode(), workload="w", workload_class=None)


def _commit_edit(root: Path, text: str) -> str:
    import git as gitpython

    repo = gitpython.Repo(root)
    (root / "src" / "edited.py").write_text(text)
    repo.index.add(["src/edited.py"])
    sha = repo.index.commit("edit").hexsha
    repo.close()
    return sha


def test_a_sample_at_another_commit_joins_only_files_unchanged_since(indexed) -> None:
    import git as gitpython

    root, head = indexed
    later = _commit_edit(root, "def f():\n    return 1\n")
    gitpython.Repo(root).git.checkout(head)
    frames_app = [_frame("src/app.py", "build", 2, start_line=1)]
    frames_edited = [_frame("src/edited.py", "f", 2, start_line=1)]
    tree = gitpython.Repo(root).commit(later).tree.hexsha
    data = _doc(
        _entry(group="same", sample=_sample(later, frames_app)),
        _entry(group="changed", sample=_sample(later, frames_edited)),
        _entry(group="tree", sample=_sample(tree, frames_app)),
    )
    _ingest(root, data.encode(), workload="w", workload_class=None)
    rows = {r.group_key: r for r in _stored(root)[1]}
    assert rows["same"].raised_symbol_id == "src/app.py::build"
    assert rows["changed"].raised_reason == "changed_since_release"
    # A tree id is not a commit, though git diffs it.
    assert rows["tree"].raised_reason == "release_unreadable"


def test_an_edit_on_disk_rejoins_the_same_file(indexed) -> None:
    root, head = indexed
    data = _doc(_entry(sample=_sample(head))).encode()
    _ingest(root, data, workload="w", workload_class=None)
    (root / "src" / "app.py").write_text("def build():\n    return 2\n")
    payload = _ingest(root, data, workload="w", workload_class=None)
    assert payload["restamped"] is False
    assert payload["unlinked"] == {"dirty_file": 1}


def test_the_group_cap_counts_what_it_cut_at_store(indexed) -> None:
    root, head = indexed
    entries = [_entry(group=f"g{i}", sample=_sample(head)) for i in range(MAX_GROUPS_PER_RUN + 3)]
    payload = _ingest(root, _doc(*entries).encode(), workload="w", workload_class=None)
    assert (payload["truncated"], payload["rows_written"]) == (3, MAX_GROUPS_PER_RUN)
    (run,), _ = _stored(root)
    assert (run.units_total, run.units_matched, run.units_truncated) == (
        MAX_GROUPS_PER_RUN + 3,
        MAX_GROUPS_PER_RUN,
        3,
    )


@pytest.mark.parametrize(
    "samples",
    [
        {},
        {SHA: SampleCode(refused="release_unreadable")},
        {SHA: SampleCode(changed=frozenset({"src/app.py"}))},
    ],
)
def test_a_route_joins_no_handler_the_sample_release_cannot_vouch_for(samples) -> None:
    routes = [SimpleNamespace(method="GET", path="/health", handler_symbol_id="src/app.py::build")]
    (row,) = _joined(
        [_frame("src/vendor/lib.py", "v")],
        samples=samples,
        routes=routes,
        method="GET",
        route="/health",
    ).rows
    assert row["handler_symbol_id"] is None


@pytest.mark.parametrize(
    ("service", "frames", "joined"),
    [
        ("src", ["src/app.py"], True),
        ("src/", ["src/app.py"], True),
        ("other", ["src/app.py"], False),
        (None, ["src/app.py"], True),
        (".", ["src/app.py"], True),
        # The stack also ran in another service the routes name: not this handler's request.
        ("src", ["lib/shared.py", "src/app.py"], False),
        # A handler at the repository root, the stack in another named service.
        (".", ["lib/shared.py"], False),
    ],
    ids=[
        "ran_in_it",
        "trailing_slash",
        "another_service",
        "one_service",
        "root",
        "two_services",
        "root_elsewhere",
    ],
)
def test_a_route_handler_joins_only_in_the_service_the_error_ran_in(
    service, frames, joined
) -> None:
    routes = [
        SimpleNamespace(
            method="GET",
            path="/health",
            handler_symbol_id=f"{service or 'x'}/h.py::health",
            service=service,
        ),
        SimpleNamespace(
            method="GET", path="/lib", handler_symbol_id="lib/shared.py::run", service="lib"
        ),
    ]
    names = {"src/app.py": "build", "lib/shared.py": "run"}
    stack = [_frame(path, names[path]) for path in frames]
    (row,) = _joined(stack, routes=routes, method="GET", route="/health").rows
    assert (row["handler_symbol_id"] is not None) is joined


def test_storing_an_error_run_withholds_a_dead_code_finding_on_its_stack(indexed) -> None:
    root, head = indexed
    db = sqlite3.connect(root / ".repowise" / "wiki.db")
    with db:
        repo_id, path, name, start = db.execute(
            "SELECT repository_id, file_path, name, start_line FROM wiki_symbols"
            " WHERE symbol_id = 'src/app.py::build'"
        ).fetchone()
        db.execute("DELETE FROM graph_nodes WHERE node_id = 'src/app.py::build'")
        db.execute(
            "INSERT INTO graph_nodes (id, repository_id, node_id, node_type, language,"
            " symbol_count, has_error, is_test, is_entry_point, is_reachability_root,"
            " pagerank, betweenness, community_id, community_meta_json, name, file_path,"
            " start_line, created_at)"
            " VALUES ('n1', ?, 'src/app.py::build', 'symbol', 'python', 0, 0, 0, 0, 0,"
            " 0, 0, 0, '{}', ?, ?, ?, ?)",
            (repo_id, name, path, start, datetime.now(UTC).isoformat()),
        )
        db.execute(
            "INSERT INTO dead_code_findings (id, repository_id, kind, file_path, symbol_name,"
            " confidence, reason, commit_count_90d, evidence_json, safe_to_delete, status,"
            " start_line, analyzed_at)"
            " VALUES ('f1', ?, 'unused_export', ?, ?, 1.0, 'r', 0, '[]', 1, 'open', ?, ?)",
            (repo_id, path, name, start, datetime.now(UTC).isoformat()),
        )
    db.close()

    _ingest(root, _doc(_entry(sample=_sample(head))).encode(), workload="w", workload_class=None)

    db = sqlite3.connect(root / ".repowise" / "wiki.db")
    confidence, safe, evidence = db.execute(
        "SELECT confidence, safe_to_delete, evidence_json FROM dead_code_findings"
    ).fetchone()
    db.close()
    assert (confidence, safe) == (0.3, 0)
    assert json.loads(evidence)[0].startswith("Runtime evidence saw this code run in production")
