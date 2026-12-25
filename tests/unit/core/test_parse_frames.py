"""stack_trace.parse_frames: every printed frame, in order, columns and the exception chain kept."""

from __future__ import annotations

from repowise.core.stack_trace import TraceFrame, parse_frames, parse_trace

PY_CHAIN = """Traceback (most recent call last):
  File "/srv/app/app/db.py", line 10, in load
    return d[k]
KeyError: 'x'

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "/srv/app/app/api.py", line 5, in view
    return get_user(1)
  File "/srv/app/app/users.py", line 88, in get_user
    raise LookupError("x") from e
  File "/srv/app/app/users.py", line 88, in get_user
    raise LookupError("x") from e
LookupError: x
"""


def test_python_chain_reported_exception_first_leaf_first_duplicates_kept() -> None:
    assert parse_frames(PY_CHAIN) == [
        TraceFrame("/srv/app/app/users.py", 88, None, "get_user", 0),
        TraceFrame("/srv/app/app/users.py", 88, None, "get_user", 0),
        TraceFrame("/srv/app/app/api.py", 5, None, "view", 0),
        TraceFrame("/srv/app/app/db.py", 10, None, "load", 1),
    ]


def test_python_message_text_adds_no_frame_or_block() -> None:
    text = (
        "Traceback (most recent call last):\n"
        '  File "/app/real.py", line 2, in real\n'
        'ValueError: File "/app/wrong.py", line 2, in wrong; Traceback (most recent call last):\n'
    )
    assert parse_frames(text) == [TraceFrame("/app/real.py", 2, None, "real", 0)]


def test_python_keeps_runtime_frames_parse_trace_drops() -> None:
    text = (
        "Traceback (most recent call last):\n"
        '  File "/srv/app/app/api.py", line 5, in view\n'
        '  File "/usr/lib/python3.12/json/decoder.py", line 355, in raw_decode\n'
        "ValueError: x\n"
    )
    assert [f.path for f in parse_frames(text)] == [
        "/usr/lib/python3.12/json/decoder.py",
        "/srv/app/app/api.py",
    ]
    assert [f.path for f in parse_trace(text)] == ["/srv/app/app/api.py"]


def test_python_exception_group_members_are_not_the_chain() -> None:
    text = (
        "  + Exception Group Traceback (most recent call last):\n"
        '  |   File "/app/main.py", line 3, in run\n'
        "  | ExceptionGroup: two (2 sub-exceptions)\n"
        "  +-+---------------- 1 ----------------\n"
        "    | Traceback (most recent call last):\n"
        '    |   File "/app/a.py", line 1, in a\n'
        "    | ValueError: a\n"
    )
    assert parse_frames(text) == []


def test_jvm_caused_by_and_suppressed() -> None:
    text = (
        "java.lang.IllegalStateException: boom\n"
        "\tat com.acme.Svc.run(Svc.java:42)\n"
        "\tat com.acme.Ctl.get(Ctl.java:10)\n"
        "\tSuppressed: java.io.IOException: s\n"
        "\t\tat com.acme.X.close(X.java:3)\n"
        "Caused by: java.lang.NullPointerException\n"
        "\tat com.acme.Repo.find(Repo.java:7)\n"
        "\tat java.base/java.lang.Thread.run(Native Method)\n"
        "\t... 2 more\n"
    )
    assert parse_frames(text) == [
        TraceFrame("Svc.java", 42, None, "com.acme.Svc.run", 0),
        TraceFrame("Ctl.java", 10, None, "com.acme.Ctl.get", 0),
        TraceFrame("Repo.java", 7, None, "com.acme.Repo.find", 1),
        TraceFrame("", None, None, "java.lang.Thread.run", 1),
    ]


def test_dotnet_inner_exception_frames_printed_first_read_as_the_cause() -> None:
    text = (
        "System.InvalidOperationException: outer ---> System.Collections.Generic.KeyNotFoundException: inner\n"
        "   at Acme.Repo.Find(Int32 id) in /src/Repo.cs:line 7\n"
        "   --- End of inner exception stack trace ---\n"
        "   at Acme.Ctl.Get(Int32 id) in /src/Ctl.cs:line 12\n"
        "   at Acme.Mid.Invoke(HttpContext ctx)\n"
    )
    assert parse_frames(text) == [
        TraceFrame("/src/Ctl.cs", 12, None, "Acme.Ctl.Get", 0),
        TraceFrame("", None, None, "Acme.Mid.Invoke", 0),
        TraceFrame("/src/Repo.cs", 7, None, "Acme.Repo.Find", 1),
    ]


def test_go_reads_the_failing_goroutine_only() -> None:
    text = (
        "panic: runtime error: index out of range\n\n"
        "goroutine 7 [running]:\n"
        "main.handler(0xc000)\n"
        "\t/app/main.go:20 +0x1d\n"
        "net/http.HandlerFunc.ServeHTTP(...)\n"
        "\t/usr/local/go/src/net/http/server.go:2136 +0x29\n"
        "goroutine 1 [IO wait]:\n"
        "main.other()\n"
        "\t/app/x.go:3 +0x1\n"
    )
    assert parse_frames(text) == [
        TraceFrame("/app/main.go", 20, None, "main.handler", 0),
        TraceFrame(
            "/usr/local/go/src/net/http/server.go", 2136, None, "net/http.HandlerFunc.ServeHTTP", 0
        ),
    ]


def test_javascript_keeps_columns_and_order() -> None:
    text = (
        "TypeError: x is undefined\n"
        "    at getUser (/app/src/users.js:12:9)\n"
        "    at async Router.handle (/app/node_modules/express/lib/router.js:5:3)\n"
        "    at /app/src/index.js:3:1\n"
    )
    assert parse_frames(text) == [
        TraceFrame("/app/src/users.js", 12, 9, "getUser", 0),
        TraceFrame("/app/node_modules/express/lib/router.js", 5, 3, "async Router.handle", 0),
        TraceFrame("/app/src/index.js", 3, 1, None, 0),
    ]


def test_bounds_long_lines_blanked() -> None:
    text = (
        "Traceback (most recent call last):\n"
        + '  File "/a.py", line 1, in f'
        + " " * 600
        + "\nE: x\n"
    )
    assert parse_frames(text) == []
