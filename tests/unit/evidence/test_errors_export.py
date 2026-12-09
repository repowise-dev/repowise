"""errors-export: any tracker's grouped errors, read and placed like a Sentry export."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_formats import detect_profile_format, profile_formats
from tests.unit.evidence import test_error_convert

_ingest = test_error_convert._ingest
indexed = test_error_convert.indexed  # the fixture, shared

WINDOW = {"start": "2026-12-05T00:00:00Z", "end": "2026-12-06T00:00:00Z"}

#: What a Rollbar plugin writes: an item and its last occurrence's frames,
#: oldest call first as Rollbar lists them.
ROLLBAR_FRAMES = [
    {
        "filename": "/venv/lib/python3.12/site-packages/flask/app.py",
        "function": "dispatch_request",
        "lineno": 9,
        "in_app": False,
    },
    {"filename": "/srv/app/app/users.py", "function": "get_user", "lineno": 5},
    {"filename": "/srv/app/app/db.py", "function": "load", "lineno": 2},
]

PY_TRACE = (
    "Traceback (most recent call last):\n"
    '  File "/srv/app/app/users.py", line 5, in get_user\n'
    "    return load(k)\n"
    '  File "/srv/app/app/db.py", line 2, in load\n'
    "    return {}[k]\n"
    "KeyError: 'alice@example.com'\n"
)
JAVA_TRACE = (
    "java.lang.IllegalStateException: order 42 for bob@example.com\n"
    "\tat com.acme.orders.OrderService.place(OrderService.java:88)\n"
    "\tat com.acme.orders.OrderController.create(OrderController.java:31)\n"
    "Caused by: java.sql.SQLException: timeout\n"
    "\tat com.acme.orders.OrderRepo.save(OrderRepo.java:12)\n"
    "\t... 2 more\n"
)
JS_TRACE = (
    "TypeError: Cannot read properties of undefined (reading 'id')\n"
    "    at getUser (/srv/app/src/users.js:14:22)\n"
    "    at Layer.handle (/srv/app/node_modules/express/lib/router/layer.js:95:5)\n"
)


def _doc(provider: str, sample: dict | None, **issue: object) -> dict:
    return {
        "repowise_errors_export": 1,
        "provider": provider,
        "instance": "API.Example.com",
        "scope": "acme-api",
        "environment": "production",
        "window": WINDOW,
        "issues": [
            {
                "id": 4211,
                "type": "KeyError",
                "message": "KeyError: 'alice@example.com'",
                "count": 812,
                "users": 97,
                "handled": False,
                "level": "error",
                "status": "active",
                "first_seen": "2026-12-05T01:00:00Z",
                "last_seen": "2026-12-05T11:00:00Z",
                "seen_scope": "window",
                "person": {"id": "u-17", "email": "alice@example.com"},
                "sample": sample,
                **issue,
            }
        ],
        "a_field_from_a_newer_plugin": True,
    }


def _rollbar(release: str) -> dict:
    return _doc(
        "rollbar",
        {
            "event": "occ-9001",
            "release": release,
            "method": "get",
            "route": "/api/users/{id}",
            "platform": "python",
            "frames_order": "caller_first",
            "frames": ROLLBAR_FRAMES,
            "request": {"url": "https://x/api/users/7?token=t0ken", "user_ip": "10.0.0.7"},
        },
    )


def _datadog(commit: str, trace: str = PY_TRACE, platform: str = "python") -> dict:
    return _doc(
        "datadog",
        {
            "commit": commit,
            "method": "GET",
            "route": "GET /api/users/{id}",
            "platform": platform,
            "stacktrace": trace,
        },
    )


def _bytes(doc: dict) -> bytes:
    return json.dumps(doc).encode()


def _read(doc: dict):
    reader = profile_formats.get("errors-export").read_errors
    assert reader is not None
    return reader(_bytes(doc))


def test_structured_frames_read_leaf_first_and_scoped_by_provider() -> None:
    data = _bytes(_rollbar("1.0"))
    assert detect_profile_format(data) == "errors-export"
    run = _read(_rollbar("1.0"))
    assert run.window == (datetime(2026, 12, 5, tzinfo=UTC), datetime(2026, 12, 6, tzinfo=UTC))
    assert run.tool == "rollbar"
    (group,) = run.groups
    assert group.provider_id == "rollbar:api.example.com/acme-api:4211"
    assert group.workload == "rollbar:api.example.com/acme-api"
    assert (group.count, group.users, group.handled, group.seen_scope) == (812, 97, False, "window")
    s = group.sample
    assert [f.function for f in s.frames] == ["load", "get_user", "dispatch_request"]
    assert s.frames[2].in_app is False and s.frames[0].in_app is None
    assert (s.method, s.transaction, s.route, s.event) == (
        "GET",
        "/api/users/{id}",
        None,
        "occ-9001",
    )


@pytest.mark.parametrize(
    ("trace", "platform", "leaf", "chains"),
    [
        (PY_TRACE, "python", ("/srv/app/app/db.py", "load", 2), {0}),
        (
            JAVA_TRACE,
            "java",
            ("OrderService.java", "com.acme.orders.OrderService.place", 88),
            {0, 1},
        ),
        (JS_TRACE, "node", ("/srv/app/src/users.js", "getUser", 14), {0}),
    ],
)
def test_text_stack_parsed_as_core_parses_a_trace(trace, platform, leaf, chains) -> None:
    (group,) = _read(_datadog("ab" * 20, trace, platform)).groups
    first = group.sample.frames[0]
    assert (first.path, first.function, first.line) == leaf
    assert {f.chain for f in group.sample.frames} == chains
    assert all(f.platform == platform for f in group.sample.frames)


def test_leaf_first_frames_kept_in_order_with_chain() -> None:
    frames = [
        {"filename": "a.py", "function": "leaf", "lineno": 3},
        {"filename": "a.py", "function": "caller", "lineno": 9},
        {"filename": "b.py", "function": "cause", "lineno": 1, "chain": 1},
    ]
    sample = {"platform": "python", "frames_order": "leaf_first", "frames": frames}
    (group,) = _read(_doc("honeybadger", sample)).groups
    assert [(f.function, f.chain) for f in group.sample.frames] == [
        ("leaf", 0),
        ("caller", 0),
        ("cause", 1),
    ]


def test_no_message_user_or_request_survives_reading() -> None:
    run = _read(_rollbar("1.0"))
    text = repr(run)
    for secret in ("alice@example.com", "u-17", "t0ken", "10.0.0.7"):
        assert secret not in text


def test_issue_without_sample_and_empty_window() -> None:
    (group,) = _read(_doc("newrelic", None)).groups
    assert group.sample.frames == () and group.type == "KeyError"
    empty = _read({**_doc("newrelic", None), "issues": []})
    assert empty.groups == () and empty.window is not None


def test_empty_window_keeps_the_declared_workload_and_environment() -> None:
    from repowise.core.evidence.error_convert import file_workload, select_series

    run = _read({**_doc("newrelic", None), "issues": []})
    assert file_workload(run) == "newrelic:api.example.com/acme-api"
    assert select_series(run, None, None)[1] == "production"


def test_a_nested_marker_claims_no_file() -> None:
    event = {"event_id": "ab" * 16, "platform": "python", "extra": {"repowise_errors_export": 1}}
    assert detect_profile_format(_bytes(event)) != "errors-export"


@pytest.mark.parametrize(
    ("route", "kept"),
    [
        ("/api/users/{id}", "/api/users/{id}"),
        ("GET /users/[id]", "GET /users/[id]"),
        ("/api/users/7?token=t0ken", None),
        ("/users/[alice@example.com]", None),
        ("/users/[private value]", None),
        ("UsersController#show", None),
    ],
)
def test_only_a_path_shaped_route_is_kept(route, kept) -> None:
    doc = _rollbar("1.0")
    doc["issues"][0]["sample"]["route"] = route
    (group,) = _read(doc).groups
    assert group.sample.transaction == kept


def test_sentry_export_still_its_own_format() -> None:
    data = _bytes(
        {
            "repowise_sentry_export": 1,
            "instance": "sentry.io",
            "org": "a",
            "project": "b",
            "window": WINDOW,
            "issues": [],
        }
    )
    assert detect_profile_format(data) == "sentry-issues"


@pytest.mark.parametrize(
    "change",
    [
        {"repowise_errors_export": 2},
        {"repowise_errors_export": True},
        {"provider": None},
        {"provider": "Data Dog"},
        {"provider": "sentry"},
        {"instance": "a/b"},
        {"scope": "acme api"},
        {"scope": "a:b"},
        {"window": {"start": "2026-12-05T00:00:00"}},
        {"issues": None},
    ],
)
def test_document_refusals(change: dict) -> None:
    doc = {**_rollbar("1.0"), **change}
    with pytest.raises(EvidenceFormatError):
        _read({k: v for k, v in doc.items() if v is not None})


@pytest.mark.parametrize(
    "change",
    [
        {"id": None},
        {"id": "has space"},
        {"id": "item@1"},
        {"type": None},
        {"type": "Key Error"},
        {"count": 2**53 + 1},
        {"sample": {"frames_order": "newest_first", "frames": []}},
        {"count": "3"},
        {"count": None},
        {"seen_scope": None},
        {"first_seen": "2026-12-05T01:00:00"},
        {"sample": {"frames": ROLLBAR_FRAMES}},  # no frames_order
        {"sample": {"stacktrace": PY_TRACE}},  # no platform
        {"sample": {"platform": "python", "stacktrace": PY_TRACE, "frames": []}},
        {"sample": "Traceback"},
        {"sample": {"frames_order": "leaf_first", "frames": [{"function": "f", "chain": 10**9}]}},
    ],
)
def test_issue_refusals(change: dict) -> None:
    doc = _rollbar("1.0")
    issue = {**doc["issues"][0], **change}
    doc["issues"] = [{k: v for k, v in issue.items() if v is not None}]
    with pytest.raises(EvidenceFormatError):
        _read(doc)


def test_repeated_issue_id_refused() -> None:
    doc = _rollbar("1.0")
    doc["issues"] = doc["issues"] * 2
    with pytest.raises(EvidenceFormatError, match="repeats"):
        _read(doc)


# --- end to end: through ingest and the error store ---------------------------


def _stored_text(row) -> str:
    return json.dumps([str(getattr(row, c.name)) for c in row.__table__.columns])


@pytest.mark.parametrize("make", [_rollbar, _datadog], ids=["rollbar-frames", "datadog-text"])
def test_end_to_end_places_raised_in_and_route(indexed, make) -> None:
    root, _, new = indexed
    payload, rows = _ingest(root, _bytes(make(new)), runtime_root="/srv/app")
    assert payload["stored"] is True and payload["environment"] == "production"
    (row,) = rows
    provider = make.__name__.lstrip("_")
    assert row.group_key == f"{provider}:api.example.com/acme-api:4211"
    assert (row.count, row.users) == (812, 97)
    assert row.raised_symbol_id == "app/db.py::load" and row.raised_line == 2
    assert row.sample_commit == new and (row.method, row.route) == ("GET", "/api/users/{id}")
    assert row.handler_symbol_id == "app/users.py::get_user"
    for secret in ("alice@example.com", "u-17", "t0ken", "/srv/app", "site-packages"):
        assert secret not in _stored_text(row)


def test_end_to_end_release_not_a_sha_names_no_function(indexed) -> None:
    root, _, _ = indexed
    _, rows = _ingest(root, _bytes(_rollbar("2.0.1")), runtime_root="/srv/app")
    (row,) = rows
    assert row.raised_symbol_id is None and row.raised_reason == "release_unknown"


def test_end_to_end_unproved_route_is_no_route(indexed, tmp_path: Path) -> None:
    root, _, new = indexed
    doc = _datadog(new)
    doc["issues"][0]["sample"]["route"] = "/api/users/7"
    _, rows = _ingest(root, _bytes(doc), runtime_root="/srv/app")
    (row,) = rows
    assert row.route is None and row.handler_symbol_id is None
