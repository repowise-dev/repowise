"""Error readers (sentry-event, sentry-issues, otlp-json): detection and normalisation only."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_formats import detect_profile_format, profile_formats
from repowise.core.evidence.profile_formats.error_run import MAX_RAW_FRAMES, RawFrame

SHA = "1a2b3c4d" * 5

# The stored event shape (the event page's JSON link): breadcrumbs before the exception.
STORED_EVENT = {
    "event_id": "9f1c" * 8,
    "level": "error",
    "platform": "python",
    "timestamp": 1765000000.5,
    "release": SHA,
    "environment": "production",
    "transaction": "/api/users/<int:id>",
    "user": {"email": "alice@example.com"},
    "request": {"method": "get", "url": "https://x/api/users/1?token=s3cret"},
    "breadcrumbs": {"values": [{"message": "x" * 100} for _ in range(60)]},
    "exception": {
        "values": [
            {
                "type": "KeyError",
                "value": "secret-message",
                "stacktrace": {
                    "frames": [
                        {
                            "filename": "app/db.py",
                            "abs_path": "/srv/app/app/db.py",
                            "function": "load",
                            "lineno": 10,
                            "in_app": True,
                            "vars": {"password": "x"},
                        },
                    ]
                },
            },
            {
                "type": "LookupError",
                "value": "secret-message-2",
                "mechanism": {"type": "flask", "handled": False},
                "stacktrace": {
                    "frames": [
                        {
                            "filename": "flask/app.py",
                            "abs_path": "/venv/lib/site-packages/flask/app.py",
                            "function": "dispatch",
                            "lineno": 1,
                            "in_app": False,
                        },
                        {
                            "filename": "app/users.py",
                            "abs_path": "/srv/app/app/users.py",
                            "function": "get_user",
                            "lineno": 88,
                            "colno": None,
                            "in_app": True,
                        },
                    ]
                },
            },
        ]
    },
}

# The REST shape (GET .../issues/{id}/events/latest/): camelCase frames, entries, tags.
REST_EVENT = {
    "id": "ab" * 16,
    "groupID": "4211",
    "eventID": "ab" * 16,
    "dateCreated": "2026-12-05T10:00:00Z",
    "platform": "node",
    "release": {"version": SHA},
    "tags": [
        {"key": "environment", "value": "production"},
        {"key": "transaction", "value": "GET /api/users/:id"},
    ],
    "entries": [
        {"type": "request", "data": {"method": "GET", "url": "https://x/api/users/7"}},
        {
            "type": "exception",
            "data": {
                "values": [
                    {
                        "type": "TypeError",
                        "value": "x is undefined",
                        "mechanism": {"handled": True},
                        "stacktrace": {
                            "frames": [
                                {
                                    "filename": "/app/node_modules/express/lib/router.js",
                                    "absPath": "/app/node_modules/express/lib/router.js",
                                    "function": "handle",
                                    "lineNo": 5,
                                    "colNo": 3,
                                    "inApp": False,
                                },
                                {
                                    "filename": "/app/src/users.js",
                                    "absPath": "/app/src/users.js",
                                    "function": "getUser",
                                    "lineNo": 12,
                                    "colNo": 9,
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


def _bytes(doc: object) -> bytes:
    return json.dumps(doc).encode()


def _read(name: str, data: bytes):
    reader = profile_formats.get(name).read_errors
    assert reader is not None
    return reader(data)


def test_stored_event_detected_past_its_breadcrumbs_and_normalised() -> None:
    data = _bytes(STORED_EVENT)
    assert data.index(b'"exception"') > 4096
    assert detect_profile_format(data) == "sentry-event"
    run = _read("sentry-event", data)
    (group,) = run.groups
    assert (group.type, group.handled, group.level, group.environment) == (
        "LookupError",
        False,
        "error",
        "production",
    )
    assert group.provider_id is None and group.workload is None and group.seen_scope == "events"
    sample = group.sample
    assert (
        sample.release == SHA
        and sample.method == "GET"
        and sample.transaction == "/api/users/<int:id>"
    )
    assert [(f.function, f.chain, f.in_app) for f in sample.frames] == [
        ("get_user", 0, True),
        ("dispatch", 0, False),
        ("load", 1, True),
    ]
    assert sample.frames[0] == RawFrame(
        "get_user", "app/users.py", "/srv/app/app/users.py", "", 88, None, True, 0, "python"
    )
    assert sample.at == datetime(2025, 12, 6, 5, 46, 40, 500000, tzinfo=UTC)


def test_no_message_user_url_or_locals_survive_reading() -> None:
    run = _read("sentry-event", _bytes(STORED_EVENT))
    text = repr(run)
    for secret in ("secret-message", "alice@example.com", "s3cret", "password", "api/users/1"):
        assert secret not in text


def test_rest_event_shape() -> None:
    data = _bytes(REST_EVENT)
    assert detect_profile_format(data) == "sentry-event"
    (group,) = _read("sentry-event", data).groups
    assert (group.type, group.handled, group.environment) == ("TypeError", True, "production")
    s = group.sample
    assert (s.event, s.release, s.transaction, s.method) == (
        "ab" * 16,
        SHA,
        "GET /api/users/:id",
        "GET",
    )
    assert [(f.path, f.line, f.column, f.in_app, f.platform) for f in s.frames] == [
        ("/app/src/users.js", 12, 9, True, "node"),
        ("/app/node_modules/express/lib/router.js", 5, 3, False, "node"),
    ]


def test_array_and_jsonl_duplicates_merge_counts() -> None:
    other = {**STORED_EVENT, "event_id": "cd" * 16, "timestamp": 1765000100.0}
    for data in (
        _bytes([STORED_EVENT, other]),
        _bytes(STORED_EVENT) + b"\n" + _bytes(other) + b"\n",
    ):
        run = _read("sentry-event", data)
        (group,) = run.groups
        assert group.count == 2 and group.sample.event == "cd" * 16
        assert run.window == (group.first_seen, group.last_seen)


def test_event_without_exception_refused_not_an_empty_run() -> None:
    message = {"event_id": "ef" * 16, "platform": "python", "message": "hello"}
    with pytest.raises(EvidenceFormatError, match="no Sentry event with an exception"):
        _read("sentry-event", _bytes(message))


def test_chained_cause_with_parent_id_stays_a_chain() -> None:
    values = [
        {
            "type": "KeyError",
            "mechanism": {
                "type": "chained",
                "source": "__cause__",
                "exception_id": 1,
                "parent_id": 0,
            },
            "stacktrace": {
                "frames": [{"filename": "a.py", "function": "a", "lineno": 1, "in_app": True}]
            },
        },
        {
            "type": "LookupError",
            "mechanism": {"type": "generic", "exception_id": 0},
            "stacktrace": {
                "frames": [{"filename": "m.py", "function": "run", "lineno": 3, "in_app": True}]
            },
        },
    ]
    event = {
        "event_id": "78" * 16,
        "platform": "python",
        "timestamp": 1765000000,
        "exception": {"values": values},
    }
    (group,) = _read("sentry-event", _bytes(event)).groups
    assert [(f.function, f.chain) for f in group.sample.frames] == [("run", 0), ("a", 1)]


def test_repeated_event_id_counts_once_and_nan_time_reads_as_none() -> None:
    run = _read("sentry-event", _bytes([STORED_EVENT, STORED_EVENT]))
    assert run.groups[0].count == 1 and run.skipped == {"duplicate_event": 1}
    nan = _bytes({**STORED_EVENT, "timestamp": "x"}).replace(b'"x"', b"NaN")
    assert _read("sentry-event", nan).groups[0].sample.at is None


def test_exception_group_keeps_only_the_reported_exception() -> None:
    values = [
        {
            "type": "ValueError",
            "mechanism": {"exception_id": 1, "parent_id": 0, "source": "exceptions[0]"},
            "stacktrace": {
                "frames": [{"filename": "a.py", "function": "a", "lineno": 1, "in_app": True}]
            },
        },
        {
            "type": "ExceptionGroup",
            "mechanism": {"exception_id": 0, "is_exception_group": True},
            "stacktrace": {
                "frames": [{"filename": "m.py", "function": "run", "lineno": 3, "in_app": True}]
            },
        },
    ]
    event = {
        "event_id": "12" * 16,
        "platform": "python",
        "timestamp": 1765000000,
        "exception": {"values": values},
    }
    (group,) = _read("sentry-event", _bytes(event)).groups
    assert group.type == "ExceptionGroup"
    assert [(f.function, f.chain) for f in group.sample.frames] == [("run", 0)]


def test_frames_capped_and_counted() -> None:
    frames = [
        {"filename": f"m{i}.py", "function": "f", "lineno": i + 1, "in_app": True}
        for i in range(300)
    ]
    event = {
        "event_id": "34" * 16,
        "platform": "python",
        "timestamp": 1765000000,
        "exception": {"values": [{"type": "E", "stacktrace": {"frames": frames}}]},
    }
    (group,) = _read("sentry-event", _bytes(event)).groups
    assert (
        len(group.sample.frames) == MAX_RAW_FRAMES
        and group.sample.frames_dropped == 300 - MAX_RAW_FRAMES
    )
    assert group.sample.frames[0].path == "m299.py"  # the leaf is kept


EXPORT = {
    "repowise_sentry_export": 1,
    "instance": "Sentry.io",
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
            "last_seen": "2026-12-05T02:00:00Z",
            "seen_scope": "window",
            "status": "unresolved",
            "level": "error",
            "sample": REST_EVENT,
        },
        {"id": "9", "count": 3, "users": None, "seen_scope": "lifetime", "sample": None},
        {"id": "bad", "count": "3"},
    ],
    "truncated": 0,
}


def test_export_scoped_groups_window_and_counts() -> None:
    data = _bytes(EXPORT)
    assert detect_profile_format(data) == "sentry-issues"
    run = _read("sentry-issues", data)
    assert run.window == (datetime(2026, 12, 5, tzinfo=UTC), datetime(2026, 12, 6, tzinfo=UTC))
    assert run.skipped == {"malformed": 1}
    first, second = run.groups
    assert first.provider_id == "sentry:sentry.io/acme/api:4211"
    assert first.workload == "sentry:sentry.io/acme/api"
    assert (first.count, first.users, first.status, first.seen_scope) == (
        812,
        97,
        "unresolved",
        "window",
    )
    assert first.type == "TypeError" and first.sample.frames
    assert (second.count, second.users, second.seen_scope, second.sample.frames) == (
        3,
        None,
        "lifetime",
        (),
    )


def test_export_issue_type_without_sample_marker_anywhere_and_port() -> None:
    doc = {
        **EXPORT,
        "instance": "sentry.acme.internal:9000",
        "issues": [{"id": "9", "count": 3, "type": "KeyError", "sample": None}],
    }
    data = json.dumps(doc, sort_keys=True).encode()
    assert not data.startswith(b'{"repowise_sentry_export"')
    assert detect_profile_format(data) == "sentry-issues"
    (group,) = _read("sentry-issues", data).groups
    assert (
        group.type == "KeyError"
        and group.provider_id == "sentry:sentry.acme.internal:9000/acme/api:9"
    )


def test_empty_export_is_an_empty_run_with_its_window() -> None:
    run = _read("sentry-issues", _bytes({**EXPORT, "issues": []}))
    assert run.groups == () and run.window is not None


@pytest.mark.parametrize(
    "change",
    [
        {"repowise_sentry_export": 2},
        {"org": ""},
        {"project": "a/b"},
        {"window": {"start": "2026-12-05T00:00:00"}},
    ],
)
def test_export_refusals(change: dict) -> None:
    with pytest.raises(EvidenceFormatError):
        _read("sentry-issues", _bytes({**EXPORT, **change}))


PY_TRACE = (
    "Traceback (most recent call last):\n"
    '  File "/srv/app/app/users.py", line 88, in get_user\n'
    "    raise KeyError(k)\n"
    "KeyError: 'alice@example.com'\n"
)


def _attr(key: str, value: object) -> dict:
    kind = (
        "boolValue"
        if isinstance(value, bool)
        else "intValue"
        if isinstance(value, int)
        else "stringValue"
    )
    return {"key": key, "value": {kind: str(value) if kind == "intValue" else value}}


RESOURCE = {
    "attributes": [
        _attr("service.name", "api"),
        _attr("service.version", SHA),
        _attr("telemetry.sdk.language", "python"),
        _attr("deployment.environment.name", "production"),
    ]
}
EXC_EVENT = {
    "name": "exception",
    "timeUnixNano": "1765000000150000000",
    "attributes": [
        _attr("exception.type", "KeyError"),
        _attr("exception.message", "alice@example.com"),
        _attr("exception.stacktrace", PY_TRACE),
    ],
}
TRACES = {
    "resourceSpans": [
        {
            "resource": RESOURCE,
            "scopeSpans": [
                {
                    "spans": [
                        {
                            "traceId": "t",
                            "spanId": "s1",
                            "kind": 2,
                            "startTimeUnixNano": "1765000000000000000",
                            "endTimeUnixNano": "1765000001000000000",
                            "attributes": [
                                _attr("http.route", "/api/users/{id}"),
                                _attr("http.request.method", "GET"),
                                _attr("url.full", "https://x/api/users/1?token=s3cret"),
                            ],
                        },
                        {
                            "traceId": "t",
                            "spanId": "s2",
                            "parentSpanId": "s1",
                            "kind": 1,
                            "status": {"code": 2},
                            "startTimeUnixNano": "1765000000100000000",
                            "endTimeUnixNano": "1765000000200000000",
                            "events": [EXC_EVENT],
                        },
                    ]
                }
            ],
        }
    ]
}


def test_otlp_traces_route_from_the_server_span_above() -> None:
    data = _bytes(TRACES)
    assert detect_profile_format(data) == "otlp-json"
    run = _read("otlp-json", data)
    (group,) = run.groups
    assert (group.workload, group.environment, group.type, group.level) == (
        "otel:api",
        "production",
        "KeyError",
        "error",
    )
    s = group.sample
    assert (s.route, s.method, s.release) == ("/api/users/{id}", "GET", SHA)
    assert [(f.path, f.line, f.function, f.platform, f.in_app) for f in s.frames] == [
        ("/srv/app/app/users.py", 88, "get_user", "python", None)
    ]
    assert run.window == (
        datetime(2025, 12, 6, 5, 46, 40, tzinfo=UTC),
        datetime(2025, 12, 6, 5, 46, 41, tzinfo=UTC),
    )
    for secret in ("alice@example.com", "s3cret"):
        assert secret not in repr(run)


def test_otlp_route_needs_its_method_and_stops_at_the_server_span() -> None:
    doc = json.loads(json.dumps(TRACES))
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    spans[0]["attributes"] = [_attr("http.route", "/api/users/{id}")]  # no method
    (group,) = _read("otlp-json", _bytes(doc)).groups
    assert (group.sample.route, group.sample.method) == (None, None)
    spans[0]["attributes"] = []
    spans.insert(
        0,
        {
            "traceId": "t",
            "spanId": "s0",
            "kind": 2,
            "attributes": [_attr("http.route", "/other"), _attr("http.request.method", "GET")],
        },
    )
    spans[1]["parentSpanId"] = "s0"  # the server span s1 names no route: s0 is not this request's
    (group,) = _read("otlp-json", _bytes(doc)).groups
    assert group.sample.route is None


def test_otlp_logs_and_a_file_with_no_error_is_an_empty_run() -> None:
    logs = {
        "resourceLogs": [
            {
                "resource": RESOURCE,
                "scopeLogs": [
                    {
                        "logRecords": [
                            {
                                "timeUnixNano": "1765000000000000000",
                                "severityNumber": 17,
                                "body": {"stringValue": "secret body"},
                                "attributes": [
                                    _attr("exception.type", "KeyError"),
                                    _attr("exception.stacktrace", PY_TRACE),
                                ],
                            },
                            {
                                "timeUnixNano": "1765000002000000000",
                                "severityText": "INFO",
                                "attributes": [],
                            },
                        ]
                    }
                ],
            }
        ]
    }
    run = _read("otlp-json", _bytes(logs))
    (group,) = run.groups
    assert (group.level, group.sample.route) == ("error", None)
    assert "secret body" not in repr(run)
    quiet = {
        "resourceSpans": [
            {
                "resource": RESOURCE,
                "scopeSpans": [
                    {"spans": [TRACES["resourceSpans"][0]["scopeSpans"][0]["spans"][0]]}
                ],
            }
        ]
    }
    run = _read("otlp-json", _bytes(quiet))
    assert run.groups == () and run.window is not None


def test_otlp_one_event_exported_twice_counts_once_two_events_twice() -> None:
    line = _bytes(TRACES)
    run = _read("otlp-json", line + b"\n" + line + b"\n")
    (group,) = run.groups
    assert group.count == 1 and run.skipped == {"duplicate_event": 1}
    other = json.loads(line)
    other["resourceSpans"][0]["scopeSpans"][0]["spans"][1]["spanId"] = "s3"
    (group,) = _read("otlp-json", line + b"\n" + _bytes(other)).groups
    assert group.count == 2


def test_otlp_route_from_a_server_span_on_another_line() -> None:
    doc = json.loads(_bytes(TRACES))
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    server = {"resourceSpans": [{"resource": RESOURCE, "scopeSpans": [{"spans": [spans[0]]}]}]}
    inner = {"resourceSpans": [{"resource": RESOURCE, "scopeSpans": [{"spans": [spans[1]]}]}]}
    (group,) = _read("otlp-json", _bytes(inner) + b"\n" + _bytes(server)).groups
    assert (group.sample.route, group.sample.method) == ("/api/users/{id}", "GET")


def test_otlp_reported_exception_with_no_frame_keeps_chain_zero() -> None:
    trace = (
        "System.InvalidOperationException: outer ---> System.Collections.Generic.KeyNotFoundException: inner\n"
        "   at Acme.Repo.Find(Int32 id) in /src/Repo.cs:line 7\n"
        "   --- End of inner exception stack trace ---\n"
    )
    doc = json.loads(_bytes(TRACES))
    event = doc["resourceSpans"][0]["scopeSpans"][0]["spans"][1]["events"][0]
    event["attributes"] = [
        _attr("exception.type", "InvalidOperationException"),
        _attr("exception.stacktrace", trace),
    ]
    (group,) = _read("otlp-json", _bytes(doc)).groups
    assert [(f.function, f.chain) for f in group.sample.frames] == [("Acme.Repo.Find", 1)]


def test_raw_stacktrace_never_clears_a_library_flag_or_applies_off_javascript() -> None:
    value = {
        "type": "E",
        "stacktrace": {
            "frames": [{"filename": "app/x.py", "function": "f", "lineno": 2, "in_app": True}]
        },
        "raw_stacktrace": {
            "frames": [{"filename": "lib/x.py", "function": "g", "lineno": 9, "in_app": False}]
        },
    }
    for platform, expected in (("python", ("app/x.py", True)), ("javascript", ("lib/x.py", False))):
        event = {
            "event_id": "9a" * 16,
            "platform": platform,
            "timestamp": 1765000000,
            "exception": {"values": [value]},
        }
        (frame,) = _read("sentry-event", _bytes(event)).groups[0].sample.frames
        assert (frame.path, frame.in_app) == expected


def test_symbolicated_javascript_reads_raw_positions_with_processed_names() -> None:
    value = {
        "type": "TypeError",
        "stacktrace": {
            "frames": [
                {
                    "filename": "webpack://src/users.ts",
                    "function": "getUser",
                    "lineno": 40,
                    "colno": 2,
                    "in_app": True,
                }
            ]
        },
        "raw_stacktrace": {
            "frames": [
                {
                    "filename": "app:///dist/main.js",
                    "abs_path": "app:///dist/main.js",
                    "function": "a",
                    "lineno": 1,
                    "colno": 5120,
                }
            ]
        },
    }
    event = {
        "event_id": "56" * 16,
        "platform": "javascript",
        "timestamp": 1765000000,
        "exception": {"values": [value]},
    }
    (frame,) = _read("sentry-event", _bytes(event)).groups[0].sample.frames
    assert (frame.abs_path, frame.line, frame.column, frame.function, frame.in_app) == (
        "app:///dist/main.js",
        1,
        5120,
        "getUser",
        True,
    )


def test_sdk_payload_with_event_id_after_a_long_exception_is_detected() -> None:
    frames = [
        {
            "filename": f"m{i}.py",
            "abs_path": f"/work/repo/m{i}.py",
            "function": "f",
            "lineno": i + 1,
            "in_app": True,
        }
        for i in range(80)
    ]
    event = {
        "level": "error",
        "exception": {"values": [{"type": "KeyError", "stacktrace": {"frames": frames}}]},
        "event_id": "1f20b12eaa4e47e8a028f9d0bba7fc94",
        "timestamp": "2026-12-08T04:36:36.727367Z",
        "platform": "python",
    }
    data = _bytes(event)
    assert data.index(b'"event_id"') > 4096
    assert detect_profile_format(data) == "sentry-event"


def test_sentry_go_list_form_exception_is_read() -> None:
    frames = [
        {
            "function": "FindOneArticle",
            "module": "example.com/api/articles",
            "abs_path": "/work/repo/articles/models.go",
            "lineno": 160,
            "in_app": True,
        }
    ]
    event = {
        "environment": "production",
        "event_id": "ab" * 16,
        "level": "fatal",
        "platform": "go",
        "exception": [
            {"type": "*errors.errorString", "value": "x", "stacktrace": {"frames": frames}}
        ],
    }
    data = _bytes(event)
    assert detect_profile_format(data) == "sentry-event"
    (group,) = _read("sentry-event", data).groups
    assert group.type == "*errors.errorString" and group.level == "fatal"
    assert group.sample.frames[0].function == "FindOneArticle"


def _minidump_event(frames: list[dict]) -> dict:
    return {
        "event_id": "cd" * 16,
        "platform": "native",
        "level": "fatal",
        "exception": {
            "values": [
                {
                    "type": "SIGSEGV / SEGV_MAPERR / 0x4",
                    "value": "Fatal Error: SIGSEGV / SEGV_MAPERR / 0x4",
                    "mechanism": {"type": "minidump", "handled": False, "synthetic": True},
                    "stacktrace": {"frames": frames},
                }
            ]
        },
    }


def test_minidump_type_is_its_signal_and_unruled_in_app_flags_are_unsaid() -> None:
    frames = [
        {"function": "main", "abs_path": "/src/app/main.cpp", "lineno": 9, "in_app": False,
         "package": "/out/app", "trust": "cfi"},
        {"function": "crash", "abs_path": "/src/app/main.cpp", "lineno": 4, "in_app": False,
         "package": "/out/app", "trust": "context"},
    ]  # fmt: skip
    (group,) = _read("sentry-event", _bytes(_minidump_event(frames))).groups
    # The code and the faulting address (different every run) are not the type.
    assert group.type == "SIGSEGV"
    # With no stack trace rule, Sentry calls every native frame not in-app: unsaid.
    leaf = group.sample.frames[0]
    assert (leaf.function, leaf.in_app, leaf.package, leaf.trust) == (
        "crash",
        None,
        "/out/app",
        "context",
    )
    assert all(f.in_app is None for f in group.sample.frames)


def test_minidump_with_an_in_app_frame_keeps_every_flag() -> None:
    frames = [
        {"function": "main", "abs_path": "/src/app/main.cpp", "lineno": 9, "in_app": True},
        {"function": "abort", "package": "libc.so.6", "in_app": False},
    ]
    (group,) = _read("sentry-event", _bytes(_minidump_event(frames))).groups
    assert [f.in_app for f in group.sample.frames] == [False, True]


def test_export_minidump_issue_type_without_sample_is_its_signal() -> None:
    doc = {
        **EXPORT,
        "issues": [{"id": "9", "count": 3, "type": "SIGABRT / SI_TKILL / 0x0", "sample": None}],
    }
    (group,) = _read("sentry-issues", _bytes(doc)).groups
    assert group.type == "SIGABRT"


def test_android_event_keeps_its_native_frames_flags() -> None:
    frames = [
        {"function": "onClick", "module": "com.acme.Main", "filename": "Main.java", "lineno": 9,
         "in_app": True, "platform": "java"},
        {"function": "crash", "package": "libacme.so", "in_app": False, "platform": "native"},
    ]  # fmt: skip
    event = {**_minidump_event(frames), "platform": "java"}
    (group,) = _read("sentry-event", _bytes(event)).groups
    assert [f.in_app for f in group.sample.frames] == [False, True]


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("SIGSEGV / SEGV_MAPERR / 0x4", "SIGSEGV"),
        ("EXC_BAD_ACCESS / KERN_INVALID_ADDRESS / 0x10", "EXC_BAD_ACCESS"),
        ("EXCEPTION_ACCESS_VIOLATION_READ / 0x0", "EXCEPTION_ACCESS_VIOLATION_READ"),
        ("Acme.Errors.Bad / Worse", "Acme.Errors.Bad / Worse"),
    ],
)
def test_only_a_crash_type_is_cut_to_its_signal(written: str, read: str) -> None:
    doc = {**EXPORT, "issues": [{"id": "9", "count": 3, "type": written, "sample": None}]}
    (group,) = _read("sentry-issues", _bytes(doc)).groups
    assert group.type == read


# --- Grafana Tempo trace-by-id ------------------------------------------------
#
# Tempo answers GET /api/traces/<id> (v1) and /api/v2/traces/<id> (v2) with its
# own JSON encoder (grafana/tempo pkg/tempopb/trace_json.go): ids as base64,
# enums by name, 64-bit numbers quoted, zero values left out; v1 names the
# trace's resourceSpans "batches" (MarshalToJSONV1, and the
# TraceByIDHTTPFinalJSONMatchesJsonpb test in modules/frontend/combiner), v2 wraps
# it as {"trace": {"resourceSpans": [...]}, "metrics": {...}, "status": ...}.
# These tests re-encode a real collector capture that way, one response per trace.

_TEMPO_KIND = {0: None, 1: "SPAN_KIND_INTERNAL", 2: "SPAN_KIND_SERVER", 3: "SPAN_KIND_CLIENT"}
_TEMPO_STATUS = {0: None, 1: "STATUS_CODE_OK", 2: "STATUS_CODE_ERROR"}


def _tempo_span(span: dict) -> dict:
    import base64

    out = dict(span)
    for key in ("traceId", "spanId", "parentSpanId"):
        if span.get(key):
            out[key] = base64.b64encode(bytes.fromhex(span[key])).decode()
    out.pop("kind", None)
    if _TEMPO_KIND.get(span.get("kind", 0)):
        out["kind"] = _TEMPO_KIND[span["kind"]]
    if isinstance(span.get("status"), dict):
        status = {k: v for k, v in span["status"].items() if k != "code"}
        if _TEMPO_STATUS.get(span["status"].get("code", 0)):
            status["code"] = _TEMPO_STATUS[span["status"]["code"]]
        out["status"] = status
    return out


def _tempo_traces(capture: bytes) -> list[list[dict]]:
    """The capture's resourceSpans re-encoded as Tempo does, grouped one trace each."""
    traces: dict[str, list[dict]] = {}
    for line in capture.decode().splitlines():
        for rs in json.loads(line)["resourceSpans"]:
            for scope in rs["scopeSpans"]:
                for span in scope["spans"]:
                    one = {**rs, "scopeSpans": [{**scope, "spans": [_tempo_span(span)]}]}
                    traces.setdefault(span["traceId"], []).append(one)
    return list(traces.values())


def _compact(doc: object) -> bytes:
    return json.dumps(doc, separators=(",", ":")).encode()


def _groups(run) -> list[tuple]:
    return sorted(
        (g.workload, g.type, g.count, g.sample.route, g.sample.method, g.sample.release,
         tuple((f.path, f.line, f.function) for f in g.sample.frames))
        for g in run.groups
    )


def _capture() -> bytes:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "fixtures" / "evidence" / "errors" / "otlp"
    return (root / "traces_python_flask.json").read_bytes()


def test_tempo_v1_and_v2_trace_by_id_read_like_the_collector_file() -> None:
    capture = _capture()
    expected = _groups(_read("otlp-json", capture))
    assert expected and any(g[3] for g in expected)
    traces = _tempo_traces(capture)
    v1 = b"\n".join(_compact({"batches": t}) for t in traces)
    v2 = b"\n".join(
        _compact({"trace": {"resourceSpans": t}, "metrics": {"inspectedBytes": "100"}})
        for t in traces
    )
    for data in (v1, v2):
        assert detect_profile_format(data) == "otlp-json"
        assert _groups(_read("otlp-json", data)) == expected


def test_tempo_variants_partial_not_found_pretty_and_pre_2_names() -> None:
    capture = _capture()
    expected = _groups(_read("otlp-json", capture))
    traces = _tempo_traces(capture)
    lines = [
        # v2 as some versions write it: the trace keeps the v1 "batches" name.
        _compact({"trace": {"batches": traces[0]}, "status": "PARTIAL", "message": "cut"}),
        # Not found: metrics only, no trace.
        _compact({"metrics": {"inspectedBytes": "10"}}),
    ]
    for t in traces[1:]:
        # Tempo before 2.0: instrumentationLibrarySpans.
        old = [
            {"resource": rs["resource"], "instrumentationLibrarySpans": rs["scopeSpans"]}
            for rs in t
        ]
        lines.append(_compact({"batches": old}))
    data = b"\n".join(lines)
    assert detect_profile_format(data) == "otlp-json"
    assert _groups(_read("otlp-json", data)) == expected
    pretty = json.dumps({"batches": traces[0]}, indent=1).encode()
    assert detect_profile_format(pretty) == "otlp-json"


def test_tempo_search_response_is_not_claimed() -> None:
    search = {"traces": [{"traceID": "5b8e", "rootServiceName": "api", "spanSets": []}]}
    assert detect_profile_format(_bytes(search)) is None
    with pytest.raises(EvidenceFormatError, match="Tempo trace batches"):
        _read("otlp-json", _bytes(search))



def test_tempo_and_collector_copies_of_one_span_count_once() -> None:
    capture = _capture()
    expected = _groups(_read("otlp-json", capture))
    v1 = b"\n".join(_compact({"batches": t}) for t in _tempo_traces(capture))
    run = _read("otlp-json", capture.rstrip(b"\n") + b"\n" + v1)
    assert _groups(run) == expected
    assert run.skipped["duplicate_event"] == sum(g[2] for g in expected)


def test_tempo_partial_trace_is_counted_and_odd_bodies_do_not_crash() -> None:
    (trace, *_) = _tempo_traces(_capture())
    partial = _compact({"trace": {"resourceSpans": trace}, "status": "PARTIAL"})
    assert _read("otlp-json", partial).skipped["partial_trace"] == 1
    with pytest.raises(EvidenceFormatError):
        _read("otlp-json", b'{"batches": ["abc", 1]}')


def test_a_logs_request_with_a_trace_key_still_reads_its_logs() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "fixtures" / "evidence" / "errors" / "otlp"
    line = (root / "logs_python_django.json").read_bytes().splitlines()[0]
    expected = _groups(_read("otlp-json", line))
    doc = json.loads(line)
    doc["trace"] = {}
    assert expected and _groups(_read("otlp-json", _compact(doc))) == expected
