"""error_convert: raw error groups joined through the one resolver, failing closed."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from repowise.core.evidence.error_convert import (
    cap_frames,
    cap_groups,
    convert_errors,
    file_workload,
    sample_commit,
    select_series,
    transaction_route,
)
from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_formats.error_run import (
    ErrorGroup,
    ErrorRun,
    ErrorSample,
    RawFrame,
)
from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.database import create_engine, init_db
from repowise.core.persistence.models import HealthFileMetric, HttpRoute, Repository, WikiSymbol

OLD = {
    "app/users.py": "def get_user(k):\n    return load(k)\n",
    "app/db.py": "def load(k):\n    return {}[k]\n",
}
NEW = {
    "app/users.py": "import os\n\n\ndef get_user(k):\n    return load(k)\n",
    "app/db.py": "def load(k):\n    return {}[k]\n",
}
SPANS = {"app/users.py::get_user": (4, 5), "app/db.py::load": (1, 2)}
AT = datetime(2026, 12, 5, 10, tzinfo=UTC)
WINDOW = (datetime(2026, 12, 5, tzinfo=UTC), datetime(2026, 12, 6, tzinfo=UTC))


def _commit(repo, root: Path, files: dict[str, str], message: str) -> str:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    repo.index.add(list(files))
    return repo.index.commit(message).hexsha


@pytest.fixture
def indexed(tmp_path: Path) -> tuple[Path, str, str]:
    """A checkout indexed at NEW whose history holds OLD: (root, old, new)."""
    import git as gitpython

    repo = gitpython.Repo.init(tmp_path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
    old = _commit(repo, tmp_path, OLD, "old")
    new = _commit(repo, tmp_path, NEW, "new")
    repo.close()

    async def build() -> None:
        (tmp_path / ".repowise").mkdir()
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / '.repowise' / 'wiki.db'}")
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                session.add(
                    Repository(id="r1", name="t", local_path=str(tmp_path), url="", head_commit=new)
                )
                await session.flush()
                session.add(
                    HttpRoute(
                        repository_id="r1",
                        method="GET",
                        path="/api/users/{id}",
                        file_path="app/users.py",
                        line=4,
                        framework="flask",
                        handler_symbol_id="app/users.py::get_user",
                    )
                )
                for path in sorted({sid.split("::")[0] for sid in SPANS}):
                    session.add(HealthFileMetric(repository_id="r1", file_path=path))
                for sid, (start, end) in SPANS.items():
                    path, name = sid.split("::")
                    session.add(
                        WikiSymbol(
                            repository_id="r1",
                            file_path=path,
                            symbol_id=sid,
                            name=name,
                            qualified_name=name,
                            kind="function",
                            start_line=start,
                            end_line=end,
                        )
                    )
        finally:
            await engine.dispose()

    asyncio.run(build())
    return tmp_path, old, new


def _frame(
    function: str,
    path: str,
    line: int,
    *,
    root: Path | None = None,
    in_app: bool | None = True,
    chain: int = 0,
    platform: str = "python",
    abs_path: str = "",
) -> RawFrame:
    return RawFrame(
        function,
        path,
        abs_path or (str(root / path) if root else ""),
        "",
        line,
        None,
        in_app,
        chain,
        platform,
    )


def _group(frames: tuple[RawFrame, ...], release: str | None, **kw) -> ErrorGroup:
    sample = ErrorSample(
        event="ab" * 16,
        at=AT,
        frames=frames,
        release=release,
        transaction=kw.pop("transaction", None),
        route=kw.pop("route", None),
        method=kw.pop("method", None),
    )
    base = dict(
        provider_id="sentry:sentry.io/acme/api:1",
        workload="sentry:sentry.io/acme/api",
        environment="production",
        type="KeyError",
        handled=False,
        level="error",
        status="unresolved",
        count=5,
        users=2,
        first_seen=AT,
        last_seen=AT,
        seen_scope="window",
        sample=sample,
    )
    base.update(kw)
    return ErrorGroup(**base)


def _code(root: Path, index: str):
    from repowise.core.evidence.add import _error_commit_code, _index_edits

    edits = _index_edits(root, index)
    return lambda commit: _error_commit_code(root, index, edits, commit)


def _convert(root: Path, index: str, *groups: ErrorGroup, fmt: str = "sentry-issues", **kw) -> dict:
    async def run() -> dict:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                out = await convert_errors(
                    session,
                    "r1",
                    ErrorRun(fmt, groups, WINDOW),
                    runtime_root=str(root),
                    checkout_root=root,
                    code_for=_code(root, index),
                    **kw,
                )
                return out.document
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _frames(doc: dict, i: int = 0) -> list[dict]:
    return doc["errors"][i]["sample"]["frames"]


def test_sample_at_the_indexed_commit_joins_app_frames_and_skips_libraries(indexed) -> None:
    root, _, new = indexed
    frames = (
        _frame("load", "app/db.py", 2, root=root),
        _frame("get_user", "app/users.py", 5, root=root),
        _frame(
            "dispatch",
            "flask/app.py",
            9,
            abs_path="/venv/lib/site-packages/flask/app.py",
            in_app=False,
        ),
    )
    doc = _convert(root, new, _group(frames, new))
    (entry,) = doc["errors"]
    assert entry["group"] == "sentry:sentry.io/acme/api:1" and len(entry["fingerprint"]) == 64
    assert entry["sample"]["commit_sha"] == new
    assert _frames(doc) == [
        {
            "path": "app/db.py",
            "function": "load",
            "start_line": 1,
            "in_app": True,
            "chain": 0,
            "depth": 0,
            "line": 2,
        },
        {
            "path": "app/users.py",
            "function": "get_user",
            "start_line": 4,
            "in_app": True,
            "chain": 0,
            "depth": 1,
            "line": 5,
        },
        {"in_app": False, "reason": "library", "chain": 0, "depth": 2, "line": 9},
    ]


def test_release_not_a_full_sha_joins_nothing(indexed) -> None:
    root, _, new = indexed
    for release in (None, "1.4.2", new[:12], f"api@{new}"):
        doc = _convert(root, new, _group((_frame("load", "app/db.py", 2, root=root),), release))
        assert doc["errors"][0]["sample"]["commit_sha"] is None
        assert _frames(doc) == [
            {"in_app": True, "reason": "release_unknown", "chain": 0, "depth": 0, "line": 2}
        ]


def test_release_git_cannot_read_joins_nothing(indexed) -> None:
    root, _, new = indexed
    doc = _convert(root, new, _group((_frame("load", "app/db.py", 2, root=root),), "f" * 40))
    assert _frames(doc)[0]["reason"] == "release_unreadable"


def test_older_release_joins_only_files_unchanged_since(indexed) -> None:
    root, old, new = indexed
    frames = (
        _frame("load", "app/db.py", 2, root=root),
        _frame("get_user", "app/users.py", 2, root=root),
    )
    doc = _convert(root, new, _group(frames, old.upper()))
    db, users = _frames(doc)
    assert db["path"] == "app/db.py" and db["function"] == "load"
    assert users == {
        "in_app": True,
        "reason": "changed_since_release",
        "chain": 0,
        "depth": 1,
        "line": 2,
    }


def test_in_app_false_never_joins_even_inside_the_repo(indexed) -> None:
    root, _, new = indexed
    doc = _convert(
        root, new, _group((_frame("load", "app/db.py", 2, root=root, in_app=False),), new)
    )
    assert _frames(doc) == [
        {"in_app": False, "reason": "library", "chain": 0, "depth": 0, "line": 2}
    ]


def test_installed_copy_of_app_code_stops_instead_of_joining(indexed) -> None:
    root, _, new = indexed
    frame = _frame("load", "app/db.py", 2, abs_path="/usr/lib/python3.12/site-packages/app/db.py")
    doc = _convert(root, new, _group((frame,), new))
    assert _frames(doc) == [
        {"in_app": True, "reason": "installed_copy", "chain": 0, "depth": 0, "line": 2}
    ]


def test_absolute_path_outside_the_runtime_root_is_never_reread_by_its_filename(indexed) -> None:
    root, _, new = indexed
    elsewhere = _frame(
        "load", "app/db.py", 2, abs_path="/srv/elsewhere/app/db.py"
    )  # no --runtime-root
    relative_only = RawFrame("load", "app/db.py", "", "", 2, None, True, 0, "python")
    doc = _convert(root, new, _group((elsewhere, relative_only), new))
    first, second = _frames(doc)
    assert first == {"in_app": True, "reason": "outside_root", "chain": 0, "depth": 0, "line": 2}
    assert second["path"] == "app/db.py"


def test_otel_frames_without_in_app_flag(indexed) -> None:
    root, _, new = indexed
    frames = (
        _frame("raw_decode", "/usr/lib/python3.12/json/decoder.py", 355, in_app=None),
        _frame("load", str(root / "app/db.py"), 2, in_app=None),
    )
    group = _group(
        frames,
        new,
        provider_id=None,
        workload="otel:api",
        seen_scope="events",
        route="/api/users/{id}",
        method="GET",
    )
    doc = _convert(root, new, group, fmt="otlp-json")
    (entry,) = doc["errors"]
    assert entry["group"].startswith("fp:")
    lib, load = entry["sample"]["frames"]
    assert lib["in_app"] is False and lib["reason"] == "library"
    assert load["path"] == "app/db.py", entry
    assert (entry["sample"]["method"], entry["sample"]["route"]) == ("GET", "/api/users/{id}")


def test_unflagged_frame_outside_the_runtime_root_stops_raised_in(indexed) -> None:
    root, _, new = indexed
    # A container path with no --runtime-root: not a library location, so it is not passed over.
    frames = (
        _frame("helper", "/app/vendor_less/helper.py", 3, in_app=None),
        _frame("load", str(root / "app/db.py"), 2, in_app=None),
    )
    group = _group(frames, new, provider_id=None, workload="otel:api", seen_scope="events")
    first, second = _frames(_convert(root, new, group, fmt="otlp-json"))
    assert first == {"in_app": True, "reason": "outside_root", "chain": 0, "depth": 0, "line": 3}
    assert second["path"] == "app/db.py"


def test_indexed_commit_git_cannot_read_joins_nothing(indexed, monkeypatch) -> None:
    from repowise.core.evidence import add

    root, _, new = indexed
    monkeypatch.setattr(add, "_is_commit", lambda root, commit: False)
    doc = _convert(root, new, _group((_frame("load", "app/db.py", 2, root=root),), new))
    assert _frames(doc)[0]["reason"] == "release_unreadable"


def test_event_with_no_app_frame_and_no_id_is_counted_not_stored(indexed) -> None:
    root, _, new = indexed
    lib = _frame("raw_decode", "/usr/lib/python3.12/json/decoder.py", 355, in_app=None)
    group = _group((lib,), new, provider_id=None, workload="otel:api", seen_scope="events")
    group = replace(group, sample=replace(group.sample, event=None))
    doc = _convert(root, new, group, fmt="otlp-json")
    assert doc["errors"] == [] and doc["skipped"] == {"no_group": 1}


def _add_symbol(root: Path, path: str, name: str, start: int, end: int) -> None:
    async def run() -> None:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                session.add(HealthFileMetric(repository_id="r1", file_path=path))
                session.add(
                    WikiSymbol(
                        repository_id="r1",
                        file_path=path,
                        symbol_id=f"{path}::{name}",
                        name=name,
                        qualified_name=name,
                        kind="function",
                        start_line=start,
                        end_line=end,
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_javascript_frame_joins_by_the_line_that_ran_and_its_name(indexed) -> None:
    root, _, new = indexed
    (root / "app" / "users.js").write_text("function getUser() {\n  return x.y\n}\n")
    _add_symbol(root, "app/users.js", "getUser", 1, 3)
    right = _frame("getUser", "app/users.js", 2, root=root, platform="node")
    other = _frame("listUsers", "app/users.js", 2, root=root, platform="node")
    doc = _convert(root, new, _group((right, other), new))
    joined, mismatch = _frames(doc)
    assert (joined["path"], joined["function"]) == ("app/users.js", "getUser")
    assert mismatch == {
        "in_app": True,
        "reason": "second_signal_mismatch",
        "chain": 0,
        "depth": 1,
        "line": 2,
    }


def test_go_frame_joins_by_the_line_that_ran_and_its_qualified_name(indexed) -> None:
    root, _, new = indexed
    (root / "app" / "main.go").write_text("package main\n\nfunc handler() {\n\tpanic(1)\n}\n")
    _add_symbol(root, "app/main.go", "handler", 3, 5)
    frame = RawFrame("main.handler", "", str(root / "app/main.go"), "", 4, None, None, 0, "go")
    panic = RawFrame(
        "panic", "", "/usr/local/go/src/runtime/panic.go", "", 860, None, None, 0, "go"
    )
    recover = RawFrame(
        "main.recordPanics.func1", "", str(root / "app/main.go"), "", 4, None, None, 0, "go"
    )
    # The recovery ran above the panic: looked past, so the panicking function is named.
    handler, _, joined = _frames(_convert(root, new, _group((recover, panic, frame), new)))
    assert handler == {
        "in_app": False,
        "reason": "panic_handler",
        "chain": 0,
        "depth": 0,
        "line": 4,
    }
    assert (joined["path"], joined["function"]) == ("app/main.go", "handler")
    # Two panics: the raising frame cannot be told, so the first repository frame stops.
    stops = _frames(_convert(root, new, _group((recover, panic, recover, panic, frame), new)))
    assert stops[0]["reason"] == "nested_panic" and stops[0]["in_app"] is True
    # Library frames above the last panic survive the cut, so the stop holds.
    libs = tuple(replace(recover, in_app=False, line=i + 1) for i in range(3))
    apps = tuple(replace(recover, line=i + 1) for i in range(30))
    off = replace(panic, in_app=False)
    stops = _frames(_convert(root, new, _group((*libs, off, *libs, off, *apps, frame), new)))
    assert stops[0]["reason"] == "nested_panic"
    # A -trimpath runtime panic frame (no directory) is the marker and passed over.
    trimmed = replace(panic, abs_path="runtime/panic.go", in_app=None)
    *_, joined = _frames(_convert(root, new, _group((recover, trimmed, frame), new)))
    assert joined["function"] == "handler"
    # An app's own internal/runtime/panic.go is no marker: the stack is a capture site.
    own = replace(panic, abs_path=str(root / "internal/runtime/panic.go"), in_app=True)
    assert _frames(_convert(root, new, _group((own, frame), new)))[0]["reason"] == "capture_site"
    # Thirty recovery frames cannot crowd the panicking frame out of the cut.
    crowd = tuple(replace(recover, line=i + 1) for i in range(30))
    *_, joined = _frames(_convert(root, new, _group((*crowd, panic, frame), new)))
    assert joined["function"] == "handler"
    # An app file under the runtime root named src/runtime/panic.go is no marker either.
    inroot = replace(panic, abs_path=str(root / "src/runtime/panic.go"), in_app=None)
    assert (
        _frames(_convert(root, new, _group((inroot, frame), new)))[0]["reason"] != "panic_handler"
    )
    # A -trimpath frame of the module's own (no @version, a dot in its first
    # segment) is never read as a library, even with /go/src/ in its name.
    own_trim = RawFrame(
        "example.com/go/src/lib.boom",
        "",
        "example.com/go/src/lib/boom.go",
        "",
        3,
        None,
        None,
        0,
        "go",
    )
    first = _frames(_convert(root, new, _group((recover, panic, own_trim, frame), new)))[2]
    assert first["in_app"] is True and "path" not in first
    # A filename alone (no directory) is never passed over as a library.
    bare = RawFrame("handlers.fail", "handlers/fail.go", "", "", 3, None, None, 0, "go")
    assert (
        _frames(_convert(root, new, _group((recover, panic, bare, frame), new)))[2]["in_app"]
        is True
    )
    # A repository path that looks like a GOROOT still counts as the capture site.
    goroot_like = RawFrame(
        "main.capture", "", str(root / "go/src/app/main.go"), "", 4, None, True, 0, "go"
    )
    (site,) = _frames(_convert(root, new, _group((goroot_like,), new)))
    assert site["reason"] == "capture_site"
    # Even a library frame above the last panic stops: it is not the panic reported.
    lib = replace(recover, in_app=False)
    stops = _frames(_convert(root, new, _group((lib, panic, recover, panic, frame), new)))
    assert stops[0] == {"in_app": True, "reason": "nested_panic", "chain": 0, "depth": 0, "line": 4}
    # No panic: the stack is where the error was recorded, which names no raising function.
    (site,) = _frames(_convert(root, new, _group((frame,), new)))
    assert site == {"in_app": True, "reason": "capture_site", "chain": 0, "depth": 0, "line": 4}
    # sentry-go drops a recovered panic's runtime frames, so a fatal sample reads the same.
    (site,) = _frames(_convert(root, new, _group((frame,), new, level="fatal")))
    assert site["reason"] == "capture_site"
    # Unflagged OTel Go frames (no SDK language) follow the same rules.
    unsaid = replace(frame, platform="")
    (site,) = _frames(_convert(root, new, _group((unsaid,), new)))
    assert site["reason"] == "capture_site"
    # The panic frame below the 30-frame cut still turns the rule on.
    marked = replace(panic, in_app=False)  # sentry marks the runtime not in-app: cut first
    deep = (
        recover,
        marked,
        *[replace(recover, line=i + 1) for i in range(30)],
        recover,
        marked,
        frame,
    )
    stops = _frames(_convert(root, new, _group(deep, new)))
    assert stops[0]["reason"] == "nested_panic"


def test_fingerprint_groups_merge_and_no_message_written(indexed) -> None:
    root, _, new = indexed
    frames = (_frame("load", "app/db.py", 2, root=root),)
    a = _group(frames, new, provider_id=None, count=1, users=None, seen_scope="events")
    b = replace(
        a,
        sample=replace(a.sample, event="cd" * 16, at=AT.replace(hour=11)),
        last_seen=AT.replace(hour=11),
    )
    doc = _convert(root, new, a, b, fmt="sentry-event")
    (entry,) = doc["errors"]
    assert entry["count"] == 2 and entry["sample"]["event"] == "cd" * 16
    assert "message" not in json.dumps(doc) and "value" not in json.dumps(doc)


# --- pure rules --------------------------------------------------------------


def test_sample_commit_full_sha_only() -> None:
    sha = "a" * 40
    assert sample_commit(ErrorSample(None, None, release=sha.upper())) == sha
    assert sample_commit(ErrorSample(None, None, release="1.2.3", revision=sha)) == sha
    for release in ("1.2.3", sha[:39], "app@" + sha, "z" * 40):
        assert sample_commit(ErrorSample(None, None, release=release)) is None


def test_transaction_route_rule() -> None:
    stored = (frozenset({"/api/users/{param}", "/health"}), frozenset({"/health"}))
    assert transaction_route("/api/users/<int:id>", "GET", stored) == ("GET", "/api/users/<int:id>")
    assert transaction_route("/api/users/{id}", "GET", stored) == ("GET", "/api/users/{id}")
    assert transaction_route("GET /api/users/:id", None, stored) == ("GET", "/api/users/:id")
    assert transaction_route("POST /api/users/:id", "GET", stored) == (None, None)
    assert transaction_route("/health", "GET", stored) == ("GET", "/health")
    for name in (
        "users.views.get_user",
        "/api/users/42",
        "/api/users",
        "/api/users/{id}?x=1",
        "/HEALTH/",
        "//private.example/users/{id}",
        "/users/{id}/orders/alice",
    ):
        assert transaction_route(name, "GET", stored) == (None, None), name
    assert transaction_route("/api/users/{id}", None, stored) == (None, None)


def test_series_one_per_run() -> None:
    a = _group((), None, workload="otel:api", provider_id=None)
    b = replace(a, workload="otel:worker")
    with pytest.raises(EvidenceFormatError, match="several workloads"):
        select_series(ErrorRun("otlp-json", (a, b), WINDOW), None, None)
    groups, env, cut = select_series(ErrorRun("otlp-json", (a, b), WINDOW), "otel:api", None)
    assert groups == [a] and env == "production" and cut == {"other_workload": 1}
    unnamed = replace(a, environment=None)
    groups, env, cut = select_series(ErrorRun("otlp-json", (a, unnamed), WINDOW), "otel:api", None)
    assert groups == [a] and env == "production" and cut == {"other_environment": 1}


def test_the_workload_a_file_names_is_its_one_service() -> None:
    a = _group((), None, workload="otel:api", provider_id=None)
    unnamed = replace(a, workload=None)
    assert file_workload(ErrorRun("otlp-json", (a, unnamed), WINDOW)) == "otel:api"
    assert file_workload(ErrorRun("sentry-event", (unnamed,), WINDOW)) is None
    with pytest.raises(EvidenceFormatError, match="several workloads"):
        file_workload(ErrorRun("otlp-json", (a, replace(a, workload="otel:web")), WINDOW))


def test_frame_cap_prefers_app_frames_and_keeps_depth() -> None:
    frames = (
        *(_frame("lib", "x.py", i + 1, in_app=False) for i in range(40)),
        _frame("app", "a.py", 1),
    )
    kept = cap_frames(frames)
    assert len(kept) == 30
    assert kept[-1] == (40, frames[-1]) and kept[0] == (0, frames[0])


def test_group_cap_ranks_users_then_count() -> None:
    groups = [(_group((), None, users=None, count=i), "f", f"k{i}") for i in range(600)]
    kept, cut = cap_groups(groups)
    assert cut == 100 and kept[0][0].count == 599


# --- end to end: a sentry-issues export through ingest and E1's store ---------


def _export(release: str, root: Path) -> bytes:
    event = {
        "eventID": "ab" * 16,
        "dateCreated": "2026-12-05T10:00:00Z",
        "platform": "python",
        "release": {"version": release},
        "tags": [{"key": "transaction", "value": "/api/users/<int:id>"}],
        "entries": [
            {
                "type": "request",
                "data": {"method": "GET", "url": "https://x/api/users/7?token=t0ken"},
            },
            {
                "type": "exception",
                "data": {
                    "values": [
                        {
                            "type": "KeyError",
                            "value": "alice@example.com",
                            "mechanism": {"handled": False},
                            "stacktrace": {
                                "frames": [
                                    {
                                        "filename": "flask/app.py",
                                        "absPath": "/venv/lib/site-packages/flask/app.py",
                                        "function": "dispatch",
                                        "lineNo": 9,
                                        "inApp": False,
                                    },
                                    {
                                        "filename": "app/users.py",
                                        "absPath": "/srv/app/app/users.py",
                                        "function": "get_user",
                                        "lineNo": 5,
                                        "inApp": True,
                                    },
                                    {
                                        "filename": "app/db.py",
                                        "absPath": "/srv/app/app/db.py",
                                        "function": "load",
                                        "lineNo": 2,
                                        "inApp": True,
                                    },
                                ]
                            },
                        }
                    ]
                },
            },
        ],
    }
    return json.dumps(
        {
            "repowise_sentry_export": 1,
            "instance": "sentry.io",
            "org": "acme",
            "project": "api",
            "environment": "production",
            "window": {"start": "2026-12-05T00:00:00Z", "end": "2026-12-06T00:00:00Z"},
            "issues": [
                {
                    "id": "4211",
                    "count": 812,
                    "users": 97,
                    "first_seen": "2026-12-05T01:00:00Z",
                    "last_seen": "2026-12-05T11:00:00Z",
                    "seen_scope": "window",
                    "status": "unresolved",
                    "level": "error",
                    "sample": event,
                }
            ],
            "truncated": 0,
        }
    ).encode()


def _ingest(root: Path, data: bytes, **options) -> tuple[dict, list]:
    from sqlalchemy import select

    from repowise.core.evidence.add import ingest_evidence
    from repowise.core.persistence.models import EvidenceErrorGroup

    async def run() -> tuple[dict, list]:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                payload = await ingest_evidence(
                    session,
                    repo,
                    data,
                    repo_path=root,
                    checkout_root=root,
                    workload="sentry:sentry.io/acme/api",
                    workload_class=None,
                    **options,
                )
                rows = (await session.execute(select(EvidenceErrorGroup))).scalars().all()
                return payload, rows
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_export_end_to_end_runtime_root_places_raised_in(indexed) -> None:
    root, _, new = indexed
    payload, rows = _ingest(root, _export(new, root), runtime_root="/srv/app")
    assert payload["stored"] is True and payload["environment"] == "production"
    (row,) = rows
    assert (
        row.group_key == "sentry:sentry.io/acme/api:4211" and row.count == 812 and row.users == 97
    )
    assert row.raised_symbol_id == "app/db.py::load" and row.raised_line == 2
    assert row.sample_commit == new and (row.method, row.route) == ("GET", "/api/users/<int:id>")
    assert row.handler_symbol_id == "app/users.py::get_user"
    stored = json.dumps([str(getattr(row, c.name)) for c in row.__table__.columns])
    for secret in ("alice@example.com", "t0ken", "/srv/app", "site-packages"):
        assert secret not in stored


def test_export_end_to_end_release_unknown_names_no_function(indexed) -> None:
    root, _, _ = indexed
    _, rows = _ingest(root, _export("2.0.1", root), runtime_root="/srv/app")
    (row,) = rows
    assert row.raised_symbol_id is None and row.raised_reason == "release_unknown"


def test_unflagged_jvm_frames_of_two_classes_are_two_groups(tmp_path: Path) -> None:
    from repowise.core.evidence.error_convert import group_events

    def jvm(cls: str) -> ErrorGroup:
        frame = RawFrame(f"Acme.{cls}.run", f"{cls}.java", "", "", 4, None, None, 0, "java")
        lib = RawFrame("java.lang.Thread.run", "Thread.java", "", "", 833, None, None, 0, "java")
        return _group(
            (frame, lib), None, provider_id=None, workload="otel:api", seen_scope="events"
        )

    keyed, dropped = group_events([jvm("First"), jvm("Second")], str(tmp_path))
    assert dropped == 0 and len({key for _, _, key in keyed}) == 2


def test_converter_reasons_survive_the_v1_reader() -> None:
    from repowise.core.evidence.format_v1 import error_entry

    for reason in (
        "installed_copy",
        "module_body",
        "template",
        "outside_root",
    ):
        entry, why = error_entry(
            {
                "type": "KeyError",
                "count": 1,
                "group": "fp:x",
                "sample": {"frames": [{"in_app": True, "reason": reason, "chain": 0, "depth": 0}]},
            }
        )
        assert why is None and entry is not None
        assert entry["frames"][0]["reason"] == reason
