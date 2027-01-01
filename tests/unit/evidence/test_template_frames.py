"""Jinja template frames: joined to the template line they ran, never to a Python symbol."""

from __future__ import annotations

import json
from typing import Any, cast

import jinja2
import pytest

from repowise.core.evidence import parse_evidence
from repowise.core.evidence.action_row import _row_label, action_row
from repowise.core.evidence.format_v1 import template_row_id, template_row_line
from repowise.core.evidence.ingest import TEMPLATE_FILE, join_entries
from repowise.core.evidence.profile_convert import convert_profile
from repowise.core.evidence.profile_formats import profile_formats
from repowise.core.evidence.verdict import _fn
from repowise.core.frame_resolver import (
    FrameLanguage,
    ProfileFrame,
    jinja_template_line,
    resolve_frames,
)
from repowise.core.workspace.repo_index import IndexedSymbol

ROOT = "/work/repo"
LIST = "app/templates/list.html"
BASE = "app/templates/base.html"
LIST_SOURCE = """{% extends "base.html" %}
{% block content %}
<h1>{{ department.name }}</h1>
<p>{{ department.incidents | length | thousands }} documented</p>
{% for officer in officers %}<li>{{ officer.job_title() }}</li>{% endfor %}
{% endblock %}
"""
BASE_SOURCE = """<html><body>
{% block content %}{% endblock %}
</body></html>
"""
SOURCES = {LIST: LIST_SOURCE.splitlines(), BASE: BASE_SOURCE.splitlines()}
HTML = cast("FrameLanguage", "html")


def _compiled_line(source: str, template_line: int, *, enable_async: bool = False) -> int:
    """The compiled line Jinja wrote for *template_line* (what a profiler records)."""
    env = jinja2.Environment(enable_async=enable_async)
    env.filters["thousands"] = str
    code = env.compile(source, raw=True)
    pairs = code.rsplit("debug_info = '", 1)[1].split("'")[0].split("&")
    return max(int(c) for t, c in (p.split("=") for p in pairs) if int(t) == template_line)


def _tpl(path: str, line: int, function: str, column: int | None = None) -> ProfileFrame:
    return ProfileFrame(f"{ROOT}/{path}", line, HTML, function=function, column=column)


def _resolve(*frames: ProfileFrame, **kw: Any):
    kw.setdefault("read_lines", SOURCES.get)
    return resolve_frames(frames, root=ROOT, symbols_by_file={}, **kw)


JINJA_RUNTIME = ProfileFrame(
    "/usr/lib/python3.12/site-packages/jinja2/runtime.py", 1, "python", function="Context.call"
)
SYNC_RENDER = ProfileFrame(
    "/usr/lib/python3.12/site-packages/jinja2/environment.py",
    1,
    "python",
    function="Template.render",
)
ASYNC_RENDER = ProfileFrame(
    "/usr/lib/python3.12/site-packages/jinja2/environment.py",
    1,
    "python",
    function="Template.render_async",
)


# -- the join --------------------------------------------------------------------


def test_a_block_frame_joins_the_template_line_it_ran() -> None:
    frame = _tpl(LIST, _compiled_line(LIST_SOURCE, 4), "block_content")
    res = _resolve(SYNC_RENDER, frame)
    (hit,) = res.resolved
    assert (hit.path, hit.symbol, hit.template_line) == (LIST, None, 4)


def test_the_compiled_function_must_be_the_frames() -> None:
    frame = _tpl(LIST, _compiled_line(LIST_SOURCE, 4), "root")
    assert _resolve(SYNC_RENDER, frame).skipped == {"outside_root": 1, "unmapped_template": 1}


def test_a_qualified_macro_name_must_match_its_scope() -> None:
    source = "{% macro row(o) %}<td>{{ o.name }}</td>{% endmacro %}\n{{ row(x) }}\n"
    line = _compiled_line(source, 1)
    sources = {"t/m.html": source.splitlines()}
    good = _resolve(
        SYNC_RENDER, _tpl("t/m.html", line, "root.<locals>.macro"), read_lines=sources.get
    )
    bad = _resolve(
        SYNC_RENDER, _tpl("t/m.html", line, "block_x.<locals>.macro"), read_lines=sources.get
    )
    assert [r.template_line for r in good.resolved] == [1]
    assert bad.skipped == {"outside_root": 1, "unmapped_template": 1}


def test_a_functions_setup_code_maps_to_no_line() -> None:
    # A block's first compiled lines resolve the names it reads: only the block
    # tag's own line maps there, and no template line ran that code.
    header = _compiled_line(LIST_SOURCE, 2)
    assert jinja_template_line(LIST_SOURCE, "block_content", header) is None


def test_an_async_render_compiles_the_async_way() -> None:
    sync_line = _compiled_line(LIST_SOURCE, 4)
    async_line = _compiled_line(LIST_SOURCE, 4, enable_async=True)
    assert sync_line != async_line  # the two lay out differently, so the run must say which
    res = _resolve(ASYNC_RENDER, _tpl(LIST, async_line, "block_content"))
    assert [r.template_line for r in res.resolved] == [4]


def test_a_run_that_shows_no_render_joins_only_where_both_ways_agree() -> None:
    line = _compiled_line(LIST_SOURCE, 4)
    sync = jinja_template_line(LIST_SOURCE, "block_content", line)
    both = jinja_template_line(LIST_SOURCE, "block_content", line, enable_async=True)
    res = _resolve(JINJA_RUNTIME, _tpl(LIST, line, "block_content"))
    if sync == both:
        assert [r.template_line for r in res.resolved] == [sync]
    else:
        assert res.skipped == {"outside_root": 1, "unmapped_template": 1}


def test_a_run_with_no_jinja_frame_reads_no_frame_as_a_template() -> None:
    # A Ruby or PHP frame named ``root`` is not a template's, however its file compiles.
    frame = _tpl(LIST, _compiled_line(LIST_SOURCE, 4), "block_content")
    assert _resolve(frame).skipped == {"unsupported_language": 1}


def test_a_line_whose_mapping_moves_with_trim_blocks_is_left_out() -> None:
    source = "{% if c %}\n{{ a }}\n{% endif %}\n{{ b }}\n"
    sources = {"t/w.html": source.splitlines()}
    env = jinja2.Environment(trim_blocks=True)
    code = env.compile(source, raw=True)
    pairs = code.rsplit("debug_info = '", 1)[1].split("'")[0].split("&")
    trimmed = {int(t): int(c) for t, c in (p.split("=") for p in pairs)}
    # An app with trim_blocks ran ``{{ a }}`` (line 2) at this compiled line; the
    # default layout reads it as another line, so it joins as line 2 or not at all.
    res = _resolve(SYNC_RENDER, _tpl("t/w.html", trimmed[2], "root"), read_lines=sources.get)
    assert [r.template_line for r in res.resolved] in ([], [2])


def test_an_app_filter_is_never_folded_into_a_constant() -> None:
    from repowise.core.frame_resolver import _AnyName, _app_filter

    filters = _AnyName(jinja2.Environment().filters)
    assert filters["upper"] is str.upper or filters["upper"].__name__ == "do_upper"
    assert filters["thousands"] is _app_filter
    with pytest.raises(RuntimeError):
        _app_filter("1000")


@pytest.mark.parametrize(
    ("frame", "reason"),
    [
        # An HTML file's frame whose function Jinja never writes.
        (_tpl(LIST, 3, "onClick"), "unsupported_language"),
        # A V8 frame in a page's inline script carries a column.
        (_tpl(LIST, 3, "root", column=5), "unsupported_language"),
        (_tpl(LIST, 0, "root"), "bad_line"),
        (_tpl("app/templates/missing.html", 3, "root"), "no_source"),
        (_tpl("node_modules/pkg/t.html", 3, "root"), "vendored"),
    ],
)
def test_frames_that_are_not_a_mapped_template_line_keep_a_reason(
    frame: ProfileFrame, reason: str
) -> None:
    assert _resolve(SYNC_RENDER, frame).skipped == {"outside_root": 1, reason: 1}


def test_a_changed_template_is_dirty() -> None:
    frame = _tpl(LIST, _compiled_line(LIST_SOURCE, 4), "block_content")
    res = _resolve(SYNC_RENDER, frame, dirty_paths=[LIST])
    assert res.skipped == {"outside_root": 1, "dirty": 1}
    other = _resolve(SYNC_RENDER, frame, dirty_paths=[LIST], changed_reason="changed_since_profile")
    assert other.skipped == {"outside_root": 1, "changed_since_profile": 1}


def test_a_template_that_does_not_compile_maps_no_line() -> None:
    assert jinja_template_line("{% if %}", "root", 3) is None


# -- the row ---------------------------------------------------------------------

VIEW = IndexedSymbol(
    symbol_id="app/views.py::list_officer",
    name="list_officer",
    qualified_name="list_officer",
    kind="function",
    signature="",
    file_path="app/views.py",
    start_line=10,
    end_line=30,
    visibility="public",
)
JOB = IndexedSymbol(
    symbol_id="app/models.py::Officer::job_title",
    name="job_title",
    qualified_name="Officer.job_title",
    kind="method",
    signature="",
    file_path="app/models.py",
    start_line=40,
    end_line=45,
    visibility="public",
)
SYMBOLS = {"app/views.py": [VIEW], "app/models.py": [JOB]}
SITE = "/usr/lib/python3.12/site-packages"


def _speedscope() -> bytes:
    frames = [
        {"name": "list_officer", "file": f"{ROOT}/app/views.py", "line": 20},  # 0
        {"name": "render_template", "file": f"{SITE}/flask/templating.py", "line": 150},  # 1
        {"name": "Template.render", "file": f"{SITE}/jinja2/environment.py", "line": 1301},  # 2
        {"name": "root", "file": f"{ROOT}/{LIST}", "line": _compiled_line(LIST_SOURCE, 1)},  # 3
        {"name": "root", "file": f"{ROOT}/{BASE}", "line": _compiled_line(BASE_SOURCE, 2)},  # 4
        {
            "name": "block_content",
            "file": f"{ROOT}/{LIST}",
            "line": _compiled_line(LIST_SOURCE, 4),
        },  # 5
        {"name": "Environment.getattr", "file": f"{SITE}/jinja2/environment.py", "line": 485},  # 6
        {"name": "Query.all", "file": f"{SITE}/sqlalchemy/orm/query.py", "line": 9},  # 7
        {
            "name": "block_content",
            "file": f"{ROOT}/{LIST}",
            "line": _compiled_line(LIST_SOURCE, 5),
        },  # 8
        {"name": "Officer.job_title", "file": f"{ROOT}/app/models.py", "line": 42},  # 9
    ]
    doc = {
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "py-spy@0.4.3",
        "shared": {"frames": frames},
        "profiles": [
            {
                "type": "sampled",
                "unit": "seconds",
                "samples": [[0, 1, 2, 3, 4, 5, 6, 7], [0, 1, 2, 3, 4, 8, 9], [0]],
                "weights": [8, 1, 1],
            }
        ],
    }
    return json.dumps(doc).encode()


def _convert():
    run = profile_formats.get("speedscope").read(_speedscope())
    return convert_profile(
        run, root=ROOT, symbols_by_file=SYMBOLS, read_lines=SOURCES.get, value_kind="wall"
    )


def _rows() -> dict[tuple[str, int | None], dict[str, Any]]:
    return {(e["path"], e.get("line")): e for e in _convert().document["symbols"]}


def test_a_template_line_is_a_row_with_its_self_time_driven_by_the_view() -> None:
    row = _rows()[(LIST, 4)]
    assert row["function"] == "<template>"
    assert (row["self"], row["total"]) == (8, 8)
    assert row["inside"][0]["name"] == "Environment.getattr"
    # The base layout and the child's root above it are the same render: the view drove it.
    assert row["drivers"] == [
        {"function": "list_officer", "path": "app/views.py", "line": 10, "share": 1.0}
    ]


def test_a_function_a_template_line_calls_is_driven_by_that_line() -> None:
    row = _rows()[("app/models.py", 40)]
    assert row["drivers"] == [{"function": f"{LIST}:5", "path": LIST, "line": 5, "share": 1.0}]


ROWS = "app/templates/rows.html"
ROWS_SOURCE = "".join(f"<p>{{{{ officer.job_title() }}}} {n}</p>\n" for n in range(1, 6))
VIEWS = {
    name: IndexedSymbol(
        symbol_id=f"app/views.py::{name}",
        name=name,
        qualified_name=name,
        kind="function",
        signature="",
        file_path="app/views.py",
        start_line=line,
        end_line=line + 5,
        visibility="public",
    )
    for name, line in (("view_a", 50), ("view_b", 60), ("view_c", 70), ("view_d", 80))
}


def _job_title_drivers(stacks: list[tuple[str | int, int]]) -> list[dict[str, Any]]:
    """``Officer.job_title``'s drivers when each *stacks* item (a view's name, or a
    line of rows.html under a render) calls it with the given weight."""
    frames: list[dict[str, Any]] = [
        {"name": "Officer.job_title", "file": f"{ROOT}/app/models.py", "line": 42},
        {"name": "render_template", "file": f"{SITE}/flask/templating.py", "line": 150},
        {"name": "Template.render", "file": f"{SITE}/jinja2/environment.py", "line": 1301},
    ]
    samples, weights = [], []
    for caller, weight in stacks:
        if isinstance(caller, int):
            line = _compiled_line(ROWS_SOURCE, caller)
            frames.append({"name": "root", "file": f"{ROOT}/{ROWS}", "line": line})
            samples.append([1, 2, len(frames) - 1, 0])
        else:
            line = VIEWS[caller].start_line + 1
            frames.append({"name": caller, "file": f"{ROOT}/app/views.py", "line": line})
            samples.append([len(frames) - 1, 0])
        weights.append(weight)
    doc = {
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "py-spy@0.4.3",
        "shared": {"frames": frames},
        "profiles": [
            {"type": "sampled", "unit": "seconds", "samples": samples, "weights": weights}
        ],
    }
    run = profile_formats.get("speedscope").read(json.dumps(doc).encode())
    symbols = {"app/views.py": list(VIEWS.values()), "app/models.py": [JOB]}
    conv = convert_profile(
        run,
        root=ROOT,
        symbols_by_file=symbols,
        read_lines={ROWS: ROWS_SOURCE.splitlines()}.get,
        value_kind="wall",
    )
    row = next(e for e in conv.document["symbols"] if e["path"] == "app/models.py")
    return row["drivers"]


def _view(name: str, share: float) -> dict[str, Any]:
    line = VIEWS[name].start_line
    return {"function": name, "path": "app/views.py", "line": line, "share": share}


def test_a_templates_lines_compete_for_the_driver_cap_as_one_driver() -> None:
    drivers = _job_title_drivers(
        [("view_a", 8), ("view_b", 7), ("view_c", 5), (1, 1), (2, 1), (3, 1), (4, 2), (5, 1)]
    )
    # Each line (<= 8%) is lighter than view_c (19%); the template's 23% is not.
    assert drivers == [
        _view("view_a", 0.3077),
        _view("view_b", 0.2692),
        {"function": f"{ROWS}:1,2,4 (+2 lines)", "path": ROWS, "line": 4, "share": 0.2308},
    ]


def test_two_lines_of_one_template_name_both_at_the_heavier() -> None:
    drivers = _job_title_drivers([("view_a", 5), (2, 1), (5, 3)])
    assert drivers == [
        _view("view_a", 0.5556),
        {"function": f"{ROWS}:2,5", "path": ROWS, "line": 5, "share": 0.4444},
    ]


def test_drivers_with_no_template_line_are_the_heaviest_three_as_before() -> None:
    drivers = _job_title_drivers([("view_a", 4), ("view_b", 3), ("view_c", 2), ("view_d", 1)])
    assert drivers == [_view("view_a", 0.4), _view("view_b", 0.3), _view("view_c", 0.2)]


def test_a_template_driving_through_one_line_keeps_that_line() -> None:
    drivers = _job_title_drivers([("view_a", 3), (3, 1)])
    assert drivers == [
        _view("view_a", 0.75),
        {"function": f"{ROWS}:3", "path": ROWS, "line": 3, "share": 0.25},
    ]


def test_the_view_keeps_render_template_as_what_its_time_went_to() -> None:
    row = _rows()[("app/views.py", 10)]
    assert row["inside"][0]["name"] == "render_template"


def test_template_rows_join_only_for_a_template_a_frame_vouched_for() -> None:
    doc = parse_evidence(json.dumps(_convert().document))
    vouched = join_entries(doc, {LIST: TEMPLATE_FILE, BASE: TEMPLATE_FILE}, {}, frozenset())
    ids = {r["symbol_id"] for r in vouched.rows}
    assert template_row_id(LIST, 4) in ids
    # Not vouched, or an ordinary indexed file: a hand-written <template> entry never joins.
    for by_file in ({}, {LIST: {}, BASE: {}}):
        hand_written = join_entries(doc, by_file, {}, frozenset())
        assert not {i for r in hand_written.rows if (i := r["symbol_id"]) and "<template>" in i}
        assert hand_written.skipped["unknown_file"] >= 1


def test_a_template_lines_own_time_is_repo_code() -> None:
    doc = json.loads(_speedscope())
    doc["profiles"][0]["samples"].append([0, 1, 2, 3, 4, 5])  # ends on the template line
    doc["profiles"][0]["weights"].append(3)
    run = profile_formats.get("speedscope").read(json.dumps(doc).encode())
    conv = convert_profile(
        run, root=ROOT, symbols_by_file=SYMBOLS, read_lines=SOURCES.get, value_kind="wall"
    )
    # job_title's 1 s, the view's own 1 s and the template line's own 3 s.
    assert conv.repo_self == 5


def test_a_template_row_takes_no_function_worded_step() -> None:
    from repowise.core.evidence.next_step import UNNAMED, Silence, explain

    row = {
        "symbol_id": template_row_id(LIST, 4),
        "workload_class": "load_test",
        "inside": [{"name": "Environment.getattr", "kind": "library", "share": 0.99}],
        "drivers": [{"name": "list_officer", "symbol": VIEW.symbol_id, "share": 1.0}],
    }
    found = explain(row, "html")
    assert isinstance(found, Silence) and found.reason == UNNAMED
    assert found.callee == "Environment.getattr"


def test_a_template_row_reads_as_its_file_and_line() -> None:
    sid = template_row_id(LIST, 27)
    assert sid == f"{LIST}::<template>:27"
    assert template_row_line(sid) == 27
    assert template_row_line("app/views.py::list_officer") is None
    assert _fn(sid) == "list.html:27"
    assert _row_label(sid) == "template line 27"


def test_a_template_rows_measured_renderer_is_its_caller() -> None:
    from tests.unit.evidence.test_action_row import _measured

    measured = _measured(symbol_id=template_row_id(LIST, 4))
    drivers = json.dumps([{"name": "list_officer", "share": 1.0, "symbol": VIEW.symbol_id}])
    row = action_row(measured, drivers_json=drivers)
    assert row.caller_shares == {VIEW.symbol_id: 1.0}
    assert row.label == "template line 4"


def test_a_template_around_the_line_that_did_not_map_is_still_skipped_to_the_view() -> None:
    doc = json.loads(_speedscope())
    doc["shared"]["frames"][4]["name"] = "block_unknown"  # base.html's frame no longer maps
    run = profile_formats.get("speedscope").read(json.dumps(doc).encode())
    conv = convert_profile(
        run, root=ROOT, symbols_by_file=SYMBOLS, read_lines=SOURCES.get, value_kind="wall"
    )
    row = next(e for e in conv.document["symbols"] if e["path"] == LIST and e.get("line") == 4)
    assert [d["function"] for d in row["drivers"]] == ["list_officer"]


def test_the_parent_render_maps_to_the_extends_line() -> None:
    source = '{% extends "base.html" %}\n{% import "forms.html" as f %}\n'
    code = jinja2.Environment().compile(source, raw=True).splitlines()
    render = next(i for i, t in enumerate(code, 1) if "parent_template.root_render_func(" in t)
    # Jinja's own table gives the import's line 2; the work is the parent template's render.
    assert jinja_template_line(source, "root", render) == 1


def test_a_u2028_in_a_template_does_not_shift_the_mapped_line(tmp_path) -> None:
    from repowise.core.frame_resolver import checkout_reader

    source = "before\u2028after\n{% block content %}\n{{ officer.job_title() }}\n{% endblock %}\n"
    (tmp_path / "u2028.html").write_bytes(source.encode("utf-8"))
    frame = _tpl("u2028.html", _compiled_line(source, 3), "block_content")
    res = resolve_frames(
        [SYNC_RENDER, frame],
        root=ROOT,
        symbols_by_file={},
        read_lines=checkout_reader(tmp_path),
    )
    assert [r.template_line for r in res.resolved] == [3]
