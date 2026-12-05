"""``evidence.verdict``: whether to act on each measured row of a run, and why not."""

from __future__ import annotations

from repowise.core.evidence.next_step import explain
from repowise.core.evidence.verdict import RunRow, run_verdicts

APP = "src/app.py"


def _row(symbol: str, inside: list[dict], drivers: list[dict] | None = None, lang: str = "python"):
    row = {
        "symbol_id": symbol,
        "inside": inside,
        "drivers": drivers or [],
        "workload_name": "app",
        "workload_class": "entry_point",
    }
    return RunRow(symbol, explain(row, lang), drivers or [])


def _driver(symbol: str, share: float) -> dict:
    return {"symbol": symbol, "name": symbol.rsplit("::", 1)[-1], "share": share}


STAT_WALK = [
    {
        "name": "is_file",
        "kind": "library",
        "share": 0.6,
        "leaf": {"name": "stat", "kind": "native", "share": 0.6},
    },
    {"name": "rglob", "kind": "library", "share": 0.3},
]


SOCKET = {"name": "writev", "kind": "native", "share": 0.35}


def test_a_row_with_a_step_acts_and_one_without_says_why_not() -> None:
    rows = [
        _row(f"{APP}::walk", STAT_WALK),
        _row(f"{APP}::busy", [{"name": "busy", "kind": "own", "share": 0.9}]),
        _row(
            f"{APP}::mixed",
            [
                {"name": "json.loads", "kind": "library", "share": 0.3},
                {"name": "busy", "kind": "own", "share": 0.3},
            ],
        ),
    ]
    v = run_verdicts(rows)
    assert v[f"{APP}::walk"].kind == "act" and v[f"{APP}::walk"].reason is None
    assert v[f"{APP}::busy"].kind == "investigate"
    assert (
        v[f"{APP}::busy"].reason == "90% of its time is its own code, and no callee names the cost"
    )
    assert v[f"{APP}::mixed"].reason.startswith("no one kind of call holds half its time")


def test_silent_families_say_whether_the_time_waits_or_is_the_work() -> None:
    write = _row(
        "lib/response.js::send",
        [{"name": "end", "kind": "library", "share": 0.72, "leaf": SOCKET}],
        lang="javascript",
    )
    spine = _row(f"{APP}::route", [{"name": "dispatch_request", "kind": "library", "share": 0.8}])
    save = _row(
        "m.go::SaveOne",
        [
            {
                "name": "gorm.io/gorm.(*DB).Save",
                "kind": "library",
                "share": 1.0,
                "leaf": {"name": "runtime.cgocall", "kind": "native", "share": 1.0},
            },
        ],
        lang="go",
    )
    v = run_verdicts([write, spine, save], "load_test")
    assert v["lib/response.js::send"].kind == "waits"
    assert "sends the response" in v["lib/response.js::send"].reason
    assert v[f"{APP}::route"].kind == "expected"
    # A database write with no rule: never "nothing to do", only no rule.
    assert v["m.go::SaveOne"].kind == "investigate"
    assert "no rule names a batch" in v["m.go::SaveOne"].reason
    # Outside a run that serves requests, ``end`` may close a file: no wait claimed.
    cli = run_verdicts([write], "entry_point")["lib/response.js::send"]
    assert cli.kind == "investigate" and "a write no rule reads here" in cli.reason
    # A ``write`` whose time is no socket write (a JSON file store) never waits on a response.
    store = _row(
        "src/store.ts::save",
        [
            {
                "name": "write",
                "kind": "library",
                "share": 0.99,
                "leaf": {"name": "stringify", "kind": "native", "share": 0.98},
            }
        ],
        lang="javascript",
    )
    saved = run_verdicts([store], "load_test")["src/store.ts::save"]
    assert saved.kind == "investigate" and "no rule reads yet" in saved.reason
    # Engine include checks: no step, and no claim that nothing can be done.
    render = _row(
        "lib/view.js::View::render",
        [
            {
                "name": "exports.renderFile",
                "kind": "library",
                "share": 0.55,
                "leaf": {"name": "existsSync", "kind": "native", "share": 0.4},
            }
        ],
        lang="javascript",
    )
    shown = run_verdicts([render], "load_test")["lib/view.js::View::render"]
    assert shown.kind == "investigate" and "checking template files" in shown.reason


def test_a_caller_inherits_the_wait_of_the_helper_holding_its_time() -> None:
    caller = f"{APP}::render_page"
    helper = f"{APP}::Writer::flush_all"
    rows = [
        _row(caller, [{"name": "app.Writer.flush_all", "kind": "repo", "share": 0.8}]),
        _row(
            helper, [{"name": "sendall", "kind": "library", "share": 0.9}], [_driver(caller, 1.0)]
        ),
    ]
    v = run_verdicts(rows, "production")
    assert v[helper].kind == "waits"
    assert v[caller].kind == "waits" and v[caller].symbol == helper
    # The helper's reason stays on its own row.
    assert v[caller].reason == "80% of its time is in Writer.flush_all, which waits"


def test_a_wait_is_not_inherited_when_the_name_or_the_helper_time_is_ambiguous() -> None:
    caller = f"{APP}::render_page"
    sendall = [{"name": "sendall", "kind": "library", "share": 0.9}]
    calls_flush = _row(caller, [{"name": "app.flush", "kind": "repo", "share": 0.8}])
    # Two helpers the frame name ``app.flush`` cannot tell apart.
    twins = [
        calls_flush,
        _row(f"{APP}::Socket::flush", sendall, [_driver(caller, 1.0)]),
        _row(f"{APP}::flush", sendall, [_driver(caller, 1.0)]),
        _row("lib/app.py::flush", sendall, [_driver(caller, 1.0)]),
    ]
    assert run_verdicts(twins, "production")[caller].kind == "investigate"
    # The caller drives too little of the helper's time to own its wait.
    shared = [calls_flush, _row(f"{APP}::flush", sendall, [_driver(caller, 0.4)])]
    assert run_verdicts(shared, "production")[caller].kind == "investigate"


def test_a_wait_is_only_inherited_from_a_helper_its_run_saw_it_call() -> None:
    """Same name, but the helper's measured drivers do not include the caller."""
    caller = f"{APP}::render_page"
    rows = [
        _row(caller, [{"name": "app.Writer.flush_all", "kind": "repo", "share": 0.8}]),
        _row(
            f"{APP}::Writer::flush_all",
            [{"name": "sendall", "kind": "library", "share": 0.9}],
            [_driver(f"{APP}::other", 1.0)],
        ),
    ]
    assert run_verdicts(rows, "production")[caller].kind == "investigate"


def test_a_chain_of_callers_inherits_the_wait_from_the_bottom() -> None:
    top, mid, low = (f"{APP}::{n}" for n in ("top", "mid", "low"))
    rows = [
        _row(top, [{"name": "app.mid", "kind": "repo", "share": 0.7}]),
        _row(mid, [{"name": "app.low", "kind": "repo", "share": 0.9}], [_driver(top, 1.0)]),
        _row(
            low,
            [{"name": "end", "kind": "library", "share": 0.95, "leaf": SOCKET}],
            [_driver(mid, 1.0)],
        ),
    ]
    v = run_verdicts(rows, "load_test")
    assert (v[top].kind, v[top].symbol) == ("waits", mid)
    assert (v[mid].kind, v[mid].symbol) == ("waits", low)


def test_mutual_recursion_settles_without_a_wait_to_inherit() -> None:
    a, b = f"{APP}::a", f"{APP}::b"
    rows = [
        _row(a, [{"name": "app.b", "kind": "repo", "share": 0.9}], [_driver(b, 1.0)]),
        _row(b, [{"name": "app.a", "kind": "repo", "share": 0.9}], [_driver(a, 1.0)]),
    ]
    v = run_verdicts(rows)
    assert v[a].kind == v[b].kind == "investigate"


def test_an_import_is_covered_by_the_caller_whose_step_moves_it() -> None:
    caller = "pkg/state.py::read_synced_at"
    module = "pkg/database.py::<module>"
    rows = [
        _row(caller, [{"name": "_find_and_load", "kind": "import", "share": 0.83}]),
        _row(
            module,
            [{"name": "sqlalchemy", "kind": "library", "share": 0.7}],
            [_driver(caller, 1.0)],
        ),
    ]
    v = run_verdicts(rows)
    assert v[caller].kind == "act"
    assert (v[module].kind, v[module].symbol) == ("covered", caller)
    assert v[module].reason.startswith("read_synced_at drives 100% of it")


def test_a_caller_below_the_bar_or_without_an_import_step_covers_nothing() -> None:
    walker = f"{APP}::walk"
    module = "pkg/database.py::<module>"
    importer = "pkg/state.py::read_synced_at"
    below = [
        _row(importer, [{"name": "_find_and_load", "kind": "import", "share": 0.83}]),
        _row(
            module,
            [{"name": "sqlalchemy", "kind": "library", "share": 0.7}],
            [_driver(importer, 0.85)],
        ),
    ]
    other_step = [
        _row(walker, STAT_WALK),
        _row(
            module,
            [{"name": "sqlalchemy", "kind": "library", "share": 0.7}],
            [_driver(walker, 1.0)],
        ),
    ]
    assert run_verdicts(below)[module].kind == "investigate"
    assert run_verdicts(other_step)[module].kind == "investigate"


def test_rows_that_do_not_lead_or_recorded_nothing_inside_take_no_verdict() -> None:
    test_row = {"symbol_id": f"{APP}::t", "inside": STAT_WALK, "workload_class": "unit_test"}
    bare = {"symbol_id": f"{APP}::bare", "inside": None, "workload_class": "entry_point"}
    v = run_verdicts(
        [
            RunRow(f"{APP}::t", explain(test_row, "python")),
            RunRow(f"{APP}::bare", explain(bare, "python")),
        ]
    )
    assert v == {}
