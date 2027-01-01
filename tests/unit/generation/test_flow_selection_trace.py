"""Flow pages: declared entries are picked, the trace skips plumbing, the material covers every step."""

from __future__ import annotations

from dataclasses import replace

import networkx as nx
import pytest

from repowise.core.entries.declared import declared_entries
from repowise.core.entries.model import API, CLI, KIND_LABELS, PROGRAM, ROUTE, TOOL, Entry
from repowise.core.generation.flow_call_sites import call_context
from repowise.core.generation.flow_entries import DocSection, doc_mentions
from repowise.core.generation.flow_pages import select_flow_plans
from repowise.core.generation.page_generator.flow import flow_context, ground_flow_citations
from repowise.core.generation.page_generator.flow_material import (
    build_material,
    options_summary,
)


def _add(g: nx.DiGraph, node: str, start: int, end: int, **attrs) -> None:
    path, name = node.split("::", 1)
    g.add_node(path, node_type="file", is_test=False)
    g.add_node(node, node_type="symbol", kind="function", name=name, file_path=path,
               start_line=start, end_line=end, visibility="public", **attrs)


def _call(g: nx.DiGraph, caller: str, callee: str, line: int) -> None:
    g.add_edge(caller, callee, edge_type="calls", confidence=1.0, call_lines=[line])


def _wide(g: nx.DiGraph, root: str, prefix: str, n: int = 14) -> None:
    """Give *root* a reach across several files so it qualifies as an operation."""
    for i in range(n):
        node = f"{prefix}/m{i % 4}.py::work{i}"
        _add(g, node, 1 + i * 3, 2 + i * 3)
        _call(g, root, node, 50 + i)


def _declared_plans(g: nx.DiGraph, docs=(), read=lambda _path: [], **names) -> list:
    """The plans of the entries *g*'s decorators declare."""
    entries = declared_entries(g, read, **names)
    return select_flow_plans(g, entries=entries, docs=docs, read=read)


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def test_a_declared_command_is_picked_even_when_production_code_calls_it():
    g = nx.DiGraph()
    _add(g, "cli/cmds.py::init_command", 10, 40, decorators=['@cli.command("init")'])
    _add(g, "cli/cmds.py::update_command", 50, 60)
    _wide(g, "cli/cmds.py::init_command", "engine")
    # A second command reuses init: the old rule ("nothing calls it") dropped init.
    _call(g, "cli/cmds.py::update_command", "cli/cmds.py::init_command", 55)
    plans = _declared_plans(g, program="tool")
    init = next(p for p in plans if p.entry_id == "cli/cmds.py::init_command")
    assert init.kind == CLI
    assert init.public == "tool init"
    assert init.title == "How tool init works"


def test_one_function_serving_two_methods_is_named_with_both():
    g = nx.DiGraph()
    _add(g, "app/auth.py::register", 1, 40)
    _wide(g, "app/auth.py::register", "engine")
    names = ["GET /register", "POST /register", "GET /signup"]
    entries = [Entry("app/auth.py::register", ROUTE, name) for name in names]
    (plan,) = select_flow_plans(g, entries=entries)
    assert plan.names == ("GET /register", "POST /register")
    assert plan.public == "GET or POST /register"
    assert plan.title == "How a request to GET or POST /register is handled"


def test_documented_entries_outrank_bigger_undocumented_ones():
    g = nx.DiGraph()
    _add(g, "srv/a.py::get_big", 1, 9, decorators=["@mcp.tool()"])
    _add(g, "srv/b.py::get_answer", 1, 9, decorators=["@mcp.tool()"])
    _wide(g, "srv/a.py::get_big", "big", n=16)
    _wide(g, "srv/b.py::get_answer", "ans", n=13)
    docs = [DocSection("README.md", "Tools", 1, 9, "", ("get_answer(question)",))] * 5
    plans = _declared_plans(g, docs=docs)
    assert [p.entry_id for p in plans][:2] == ["srv/b.py::get_answer", "srv/a.py::get_big"]
    assert plans[0].title == "How the get_answer tool answers a call"


def _two_doors(second: str) -> nx.DiGraph:
    """A ``health`` command and *second* entry, each with its own front code, both running one engine."""
    g = nx.DiGraph()
    _add(g, "cli/health.py::health_command", 1, 9, decorators=['@cli.command("health")'])
    _add(g, "srv/tool.py::get_health", 1, 9, decorators=[second])
    _add(g, "engine/core.py::analyze", 1, 9)
    _wide(g, "engine/core.py::analyze", "eng")
    for front, prefix in (("cli/health.py::health_command", "clif"), ("srv/tool.py::get_health", "srvf")):
        _wide(g, front, prefix)
        _call(g, front, "engine/core.py::analyze", 60)
    return g


def test_a_command_and_a_tool_running_one_engine_get_one_page_under_the_better_documented():
    docs = [DocSection("docs/a.md", "Tools", 1, 9, "", ("get_health(targets)",))] * 3
    docs.append(DocSection("docs/b.md", "CLI", 1, 9, "", ("tool health",)))
    plans = _declared_plans(_two_doors("@mcp.tool()"), program="tool", docs=docs)
    assert [p.public for p in plans] == ["get_health"]
    # Two commands of one CLI sharing that engine are two operations.
    plans = _declared_plans(_two_doors('@cli.command("check")'), program="tool", docs=docs)
    assert sorted(p.public for p in plans) == ["tool check", "tool health"]


def test_an_engine_most_entries_run_does_not_merge_them():
    g = _two_doors("@mcp.tool()")
    # Two more entries run the same engine: it is shared plumbing now.
    for n, deco in enumerate(['@cli.command("a")', '@cli.command("b")']):
        node = f"cli/more{n}.py::extra{n}"
        _add(g, node, 1, 9, decorators=[deco])
        _wide(g, node, f"more{n}")
        _call(g, node, "engine/core.py::analyze", 60)
    plans = _declared_plans(g, program="tool")
    assert {"get_health", "tool health"} <= {p.public for p in plans}


def test_undeclared_roots_fill_only_the_lower_half_of_the_budget():
    g = nx.DiGraph()
    for n in range(6):
        root = f"pkg{n}/main.py::job{n}"
        _add(g, root, 1, 9)
        _wide(g, root, f"pkg{n}/w")
    assert len(select_flow_plans(g, code_file_count=10)) == 3


def test_the_readme_first_example_is_walked_before_better_mentioned_entries():
    g = nx.DiGraph()
    _add(g, "srv/a.py::get_big", 1, 9, decorators=["@mcp.tool()"])
    _add(g, "cli/b.py::serve_command", 1, 9, decorators=['@cli.command("serve")'])
    _wide(g, "srv/a.py::get_big", "big", n=16)
    _wide(g, "cli/b.py::serve_command", "srv", n=13)
    docs = [
        DocSection("README.md", "Intro", 1, 3, "", ()),
        DocSection("README.md", "Quickstart", 4, 9, "", ("tool serve --port 8000",)),
        *[DocSection("docs/tools.md", "Tools", 1, 9, "", ("get_big(x)",))] * 5,
    ]
    plans = _declared_plans(g, program="tool", docs=docs)
    assert [p.public for p in plans] == ["tool serve", "get_big"]


def test_doc_mentions_count_code_as_typed_not_prose():
    entry = Entry("cli.py::run_command", CLI, "tool run")
    sections = [
        DocSection("README.md", "Run", 1, 5, "", ("tool run --port 8000",)),
        DocSection("docs/x.md", "Other", 1, 5, "", ("tool runner",)),
    ]
    assert doc_mentions(entry, sections) == 1
    assert doc_mentions(Entry("t.py::get_x", TOOL, "get_x"), [DocSection("a.md", "", 1, 2, "", ("x = get_x(1)",))]) == 1


@pytest.mark.parametrize(
    ("kind", "name", "span", "other"),
    [
        (CLI, "app sync", "app sync --all", "run app sync"),
        (PROGRAM, "app", "app", "apps"),
        (ROUTE, "GET /orders/{param}/lines", "curl /orders/{id}/lines", "/v1/orders/{id}/lines"),
        (ROUTE, "GET /{param}", "/{id}", "/orders/{id}"),
        (API, "Session.execute", "session.execute(query)", "session.executed"),
        (API, "Session.execute", "Session.execute", "executes"),
        (TOOL, "get_x", "from app import get_x", "target_x(1)"),
    ],
)
def test_doc_mentions_find_every_form_the_pattern_allows(kind, name, span, other):
    def section(text: str) -> DocSection:
        return DocSection("a.md", "", 1, 2, "", ("unrelated", text))

    entry = Entry("a.py::f", kind, name)
    assert doc_mentions(entry, [section(span), section(other)]) == 1


# ---------------------------------------------------------------------------
# Trace
# ---------------------------------------------------------------------------


_SOURCE = {
    "app/run.py": [
        "def run():",  # 1
        "    with progress_bar():",  # 2
        "        pass",  # 3
        "    data = load()",  # 4
        "    print_summary(data)",  # 5
        "    if data.empty:",  # 6
        "        return bail()",  # 7
        "    try:",  # 8
        "        build(data)",  # 9
        "    except Exception:",  # 10
        "        recover()",  # 11
        "    for item in data:",  # 12
        "        check(item)",  # 13
    ],
}


def _traced_graph() -> nx.DiGraph:
    g = nx.DiGraph()
    _add(g, "app/run.py::run", 1, 13, decorators=['@cli.command("run")'])
    lines = {"progress_bar": 2, "load": 4, "print_summary": 5, "bail": 7, "build": 9,
             "recover": 11, "check": 13}
    for name, line in lines.items():
        node = f"app/{name}.py::{name}"
        _add(g, node, 1, 20)
        _call(g, "app/run.py::run", node, line)
    # Work under each callee so every one of them is worth a step.
    for name in lines:
        for i in range(3):
            leaf = f"lib/{name}/{i}.py::helper{i}"
            _add(g, leaf, 1, 2)
            _call(g, f"app/{name}.py::{name}", leaf, 3 + i)
    return g


def _read(path: str) -> list[str]:
    return _SOURCE.get(path, [])


def test_the_trace_skips_presentation_and_context_managers_and_classes_each_call():
    (plan,) = select_flow_plans(_traced_graph(), read=_read)
    by_name = {s.name: s for s in plan.steps}
    assert "print_summary" not in by_name and "progress_bar" not in by_name
    assert set(plan.skipped) >= {"print_summary", "progress_bar"}
    assert by_name["load"].context == "always"
    assert by_name["bail"].context == "early_exit"
    assert by_name["build"].context == "always"  # inside try, not a branch
    assert by_name["recover"].context == "handler"
    assert by_name["check"].context == "loop"
    # An error handler is one step: never expanded into its own callees.
    recover = plan.steps.index(by_name["recover"])
    assert not any(s.parent == recover for s in plan.steps)
    assert len(plan.steps) <= 20


def _kept(root: str, *callees: str) -> set[str]:
    """Names of the *callees* that become steps of a flow starting at *root*."""
    g = nx.DiGraph()
    _add(g, root, 1, 9)
    for line, node in enumerate(callees, 2):
        _add(g, node, 1, 20)
        _call(g, root, node, line)
        for i in range(3):
            leaf = f"lib/{node.rpartition('::')[2]}/{i}.py::helper{i}"
            _add(g, leaf, 1, 2)
            _call(g, node, leaf, 3 + i)
    (plan,) = select_flow_plans(g, entries=[Entry(root, CLI, "run")])
    return {s.name for s in plan.steps} & {c.rpartition("::")[2] for c in callees}


def test_a_folder_the_flow_starts_in_says_nothing_about_its_callees():
    store, notice = "ui/src/store/orders.ts::saveOrder", "ui/src/notices/bar.ts::openBar"
    assert _kept("ui/src/views/app.ts::run", store, notice) == {"saveOrder"}
    # From outside, the folder is what sets the callee apart.
    assert _kept("cmd/app.ts::run", store, "db/orders.ts::insert") == {"insert"}


def test_a_name_presents_by_its_first_word_only():
    names = [
        "validate_hex_color",
        "print_summary",
        "_echo_line",
        "store_print_job",
        "_setup_logging",
        "setupLogging",
        "printSummary",
    ]
    kept = _kept("app/run.py::run", *(f"app/m{i}.py::{name}" for i, name in enumerate(names)))
    assert kept == {"validate_hex_color", "store_print_job"}


def test_call_context_reads_the_enclosing_block():
    lines = _SOURCE["app/run.py"]
    assert call_context(lines, 2, 1) == "with"
    assert call_context(lines, 7, 1) == "early_exit"
    assert call_context(lines, 11, 1) == "handler"
    assert call_context(lines, 13, 1) == "loop"
    assert call_context(lines, None, 1) == "always"
    assert call_context([], 4, 1) == "always"


# ---------------------------------------------------------------------------
# Material
# ---------------------------------------------------------------------------


def test_every_step_gets_an_excerpt_with_its_call_sites():
    g = _traced_graph()
    (plan,) = _declared_plans(g, read=_read)
    material = build_material(plan, g, _read, ())
    root = material.excerpts[0]
    assert "    9         build(data)" in root  # the window around a traced call
    assert len(material.excerpts) == len(plan.steps)
    ctx = flow_context(plan, g, {}, {}, material=material)
    assert {s["name"] for s in ctx["exits"]} == {"bail", "recover"}
    assert ctx["public"] == "run" and ctx["kind"] == KIND_LABELS[CLI]


def test_a_small_code_cap_drops_the_deepest_steps_code_first():
    g = _traced_graph()
    (plan,) = select_flow_plans(g, read=_read)
    full = build_material(plan, g, _read, ()).excerpts
    tight = build_material(plan, g, _read, (), code_cap=len(full[0]) // 4).excerpts
    assert tight[0] and len(tight) == len(full)
    assert not tight[-1]


def test_options_are_summarised_one_line_each():
    out = options_summary([
        '@click.command("run")',
        '@click.option("--port", "-p", default=5000, help="The port to bind to. Defaults to 5000.")',
        '@click.option("--reload/--no-reload", help=("Enable or disable"\n " the reloader."))',
        "@pass_script_info",
    ])
    assert out.splitlines() == [
        "- @click.command(run)",
        "- option --port / -p: The port to bind to.",
        "- option --reload/--no-reload: Enable or disable the reloader.",
        "- @pass_script_info",
    ]


def test_a_narrow_citation_inside_a_step_is_kept_and_a_wrong_one_is_grounded():
    spans = {"app/run.py": [(1, 40, "run")]}
    text = "A `app/run.py:4-9` and B `app/run.py:30-90` and C `app/run.py:200-210`."
    out = ground_flow_citations(text, spans)
    assert "`app/run.py:4-9`" in out
    assert "`app/run.py:1-40`" in out
    assert "`app/run.py`" in out


def test_a_package_reexport_in_parentheses_is_public_api():
    from repowise.core.entries.model import API

    g = nx.DiGraph()
    _add(g, "pkg/app.py::serve", 1, 5)
    g.add_node("pkg/__init__.py", node_type="file")
    source = {"pkg/__init__.py": ["from .app import (", "    serve,  # the server", "    _private,", ")"]}
    entries = declared_entries(g, lambda p: source.get(p, []))
    assert [(e.kind, e.name) for e in entries] == [(API, "serve")]


def test_a_call_in_a_braced_catch_block_is_a_handler():
    lines = ["function run() {", "  try {", "    work();", "  } catch (e) {", "    recover();", "  }", "}"]
    assert call_context(lines, 3, 1) == "always"
    assert call_context(lines, 5, 1) == "handler"


def test_a_one_line_guard_return_is_an_early_exit():
    lines = ["def run(data):", "    if not data: return bail()", "    work(data)"]
    assert call_context(lines, 2, 1) == "early_exit"
    assert call_context(lines, 3, 1) == "always"


def test_an_indented_method_cites_from_its_decorators():
    from repowise.core.generation.page_generator.flow_material import decorator_start

    lines = ["class Tools:", "", "    @mcp.tool()", "    @traced", "    def get_x(self):", "        pass"]
    assert decorator_start(lines, 5) == 3


def test_a_command_is_named_after_the_script_that_reaches_it():
    g = nx.DiGraph()
    _add(g, "src/acme/cli/cmds.py::init_command", 10, 40, decorators=['@cli.command("init")'])
    _wide(g, "src/acme/cli/cmds.py::init_command", "engine")
    scripts = {"acme-admin": "acme/admin", "acme-cli": "acme/cli"}
    (plan,) = _declared_plans(g, program="acme-admin", scripts=scripts)
    assert plan.public == "acme-cli init"


def test_the_reuse_subject_follows_a_mount_outside_the_walk():
    from repowise.core.generation.page_generator.flow import _subject

    graph = _traced_graph()
    (plan,) = select_flow_plans(graph, read=_read)
    route = replace(plan, kind=ROUTE, public="GET /v1/orders")
    material = build_material(route, graph, _read, ())
    moved = replace(route, public="GET /v2/orders")
    assert _subject(route, {}, material) != _subject(moved, {}, material)


def test_the_reuse_subject_ignores_other_walkthroughs_but_follows_the_docs():
    from repowise.core.generation.page_generator.flow import _subject

    g = _traced_graph()
    (plan,) = select_flow_plans(g, read=_read)
    plain = build_material(plan, g, _read, ())
    doc = DocSection("README.md", "Run", 1, 3, "Use `run` to start.", ("run",))
    with_doc = build_material(plan, g, _read, (doc,))
    assert _subject(plan, {}, plain) == _subject(plan, {}, build_material(plan, g, _read, ()))
    assert _subject(plan, {}, plain) != _subject(plan, {}, with_doc)


# ---------------------------------------------------------------------------
# Interfaces
# ---------------------------------------------------------------------------

_INTERFACE = {
    "app/run.py": ["def run(store):", "    store.save()"],
    "app/store.py": ["class Store:", "    def save(self): ..."],
    "app/base.py": ["class Store:", "    def save(self):", "        self.check()"],
}


def _with_implementations(*names: str, base: str = "app/store.py") -> nx.DiGraph:
    g = nx.DiGraph()
    _add(g, "app/run.py::run", 1, 2, decorators=['@cli.command("run")'])
    _add(g, f"{base}::Store::save", 2, 3, parent_name="Store")
    g.nodes[f"{base}::Store::save"]["name"] = "save"
    _call(g, "app/run.py::run", f"{base}::Store::save", 2)
    for name in names:
        node = f"app/{name}.py::{name}::save"
        _add(g, node, 1, 9)
        g.add_edge(f"{base}::Store::save", node, edge_type="dispatches_to", confidence=1.0)
        _wide(g, node, name)
    return g


def _steps(g: nx.DiGraph) -> dict[str, object]:
    (plan,) = _declared_plans(g, read=lambda path: _INTERFACE.get(path, []))
    return {s.symbol_id: s for s in plan.steps}


def test_a_call_to_an_interface_goes_on_to_its_one_implementation():
    steps = _steps(_with_implementations("disk"))
    step = steps["app/disk.py::disk::save"]
    assert step.via.symbol_id == "app/store.py::Store::save"
    assert (step.call_line, step.one_of) == (2, ())
    assert "app/store.py::Store::save" not in steps
    assert any(s.path.startswith("disk/") for s in steps.values())  # and its work follows


def test_several_implementations_are_alternatives_of_one_step():
    g = _with_implementations("disk", "cloud")
    _wide(g, "app/run.py::run", "other")
    steps = _steps(g)
    step = steps["app/store.py::Store::save"]
    assert [i.path for i in step.one_of] == ["app/cloud.py", "app/disk.py"]
    assert not {"app/disk.py::disk::save", "app/cloud.py::cloud::save"} & steps.keys()


def test_an_implementation_that_does_nothing_is_still_an_alternative():
    g = _with_implementations("disk", "null")
    _wide(g, "app/run.py::run", "other")
    source = {**_INTERFACE, "app/null.py": ["def save(self):", "    pass"]}
    (plan,) = _declared_plans(g, read=lambda path: source.get(path, []))
    step = next(s for s in plan.steps if s.symbol_id == "app/store.py::Store::save")
    assert [i.path for i in step.one_of] == ["app/disk.py", "app/null.py"]


def test_a_direct_call_wins_over_one_through_the_interface_in_any_edge_order():
    source = {**_INTERFACE, "app/run.py": ["def run(s, d):", "    if s:", "        s.save()", "    d.save()"]}
    seen = set()
    calls = [("app/store.py::Store::save", 3), ("app/disk.py::disk::save", 4)]
    for ordered in (calls, calls[::-1]):
        g = _with_implementations("disk")
        g.remove_edge("app/run.py::run", "app/store.py::Store::save")
        for callee, line in ordered:
            _call(g, "app/run.py::run", callee, line)
        g.nodes["app/disk.py::disk::save"]["name"] = "save"
        (plan,) = _declared_plans(g, read=lambda path: source.get(path, []))
        step = next(s for s in plan.steps if s.path == "app/disk.py")
        seen.add((step.call_line, step.context, step.via))
    assert seen == {(4, "always", None)}


def test_a_step_names_the_interface_only_when_its_own_caller_does():
    g = nx.DiGraph()
    _add(g, "app/run.py::run", 1, 9, decorators=['@cli.command("run")'])
    for name in ("first", "second"):
        _add(g, f"app/{name}.py::{name}", 1, 9)
    _wide(g, "app/run.py::run", "other", n=3)
    _call(g, "app/run.py::run", "app/first.py::first", 2)
    _call(g, "app/run.py::run", "app/second.py::second", 3)
    _add(g, "app/store.py::Store::save", 2, 3)
    _add(g, "app/disk.py::disk::save", 1, 9)
    g.add_edge("app/store.py::Store::save", "app/disk.py::disk::save", edge_type="dispatches_to", confidence=1.0)
    # ``first`` has more callees than a page keeps and leaves the store out.
    _wide(g, "app/first.py::first", "big")
    _call(g, "app/first.py::first", "app/store.py::Store::save", 9)
    _call(g, "app/second.py::second", "app/disk.py::disk::save", 4)
    source = {**_INTERFACE, "app/second.py": ["def second(disk):", "", "", "    disk.save()"]}
    (plan,) = _declared_plans(g, read=lambda path: source.get(path, []))
    step = next(s for s in plan.steps if s.path == "app/disk.py")
    assert (plan.steps[step.parent].name, step.via) == ("second", None)


def test_a_base_method_with_its_own_work_stays_the_step():
    g = _with_implementations("disk", base="app/base.py")
    _wide(g, "app/run.py::run", "other")
    step = _steps(g)["app/base.py::Store::save"]
    assert step.via is None and [i.path for i in step.one_of] == ["app/disk.py"]


def test_a_call_to_super_runs_the_base_and_no_override():
    g = _with_implementations("disk", "cloud", base="app/base.py")
    _wide(g, "app/run.py::run", "other")
    source = {**_INTERFACE, "app/run.py": ["def run(self):", "    super().save()"]}
    (plan,) = _declared_plans(g, read=lambda path: source.get(path, []))
    step = next(s for s in plan.steps if s.symbol_id == "app/base.py::Store::save")
    assert step.one_of == () and step.via is None


def test_a_call_to_super_keeps_no_override_of_another_call():
    g = _with_implementations("disk", base="app/base.py")
    _wide(g, "app/run.py::run", "other")
    _add(g, "app/api.py::IStore::save", 2, 2, parent_name="IStore")
    g.nodes["app/api.py::IStore::save"]["name"] = "save"
    g.add_edge("app/api.py::IStore::save", "app/base.py::Store::save", edge_type="dispatches_to", confidence=1.0)
    _call(g, "app/run.py::run", "app/api.py::IStore::save", 3)
    run = ["def run(self, s):", "    super().save()", "    if s: s.save()"]
    source = {**_INTERFACE, "app/run.py": run, "app/api.py": ["class IStore:", "    def save(self): ..."]}
    (plan,) = _declared_plans(g, read=lambda path: source.get(path, []))
    step = next(s for s in plan.steps if s.symbol_id == "app/base.py::Store::save")
    assert (step.call_line, step.one_of, step.has_body) == (2, (), True)


def test_the_files_of_the_alternatives_make_the_page_stale():
    g = _with_implementations("disk", "cloud")
    _wide(g, "app/run.py::run", "other")
    (plan,) = _declared_plans(g, read=lambda path: _INTERFACE.get(path, []))
    assert {"app/disk.py", "app/cloud.py"} <= set(plan.files)
    (plan,) = _declared_plans(_with_implementations("disk"), read=lambda p: _INTERFACE.get(p, []))
    assert {"app/disk.py", "app/store.py"} <= set(plan.files)


def test_an_overload_is_answered_by_the_same_overload():
    from repowise.core.generation.flow_trace import _same_overload

    found = ["a.cs::Ai::Embed#1(Item)", "a.cs::Ai::Embed#1(string)"]
    assert _same_overload("i.cs::IAi::Embed#1(string)", found) == ("a.cs::Ai::Embed#1(string)",)
    assert _same_overload("i.cs::IAi::Embed", found) == tuple(found)
    # Another class with a single method does not hide the one with overloads.
    both = [*found, "b.cs::Bi::Embed"]
    assert _same_overload("i.cs::IAi::Embed", both) == tuple(both)


# ---------------------------------------------------------------------------
# What the page says of a step
# ---------------------------------------------------------------------------


def _page(g: nx.DiGraph) -> str:
    from pathlib import Path

    import jinja2

    from repowise.core import generation

    (plan,) = _declared_plans(g, read=lambda path: _INTERFACE.get(path, []))
    templates = Path(generation.__file__).parent / "templates"
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(templates), undefined=jinja2.StrictUndefined)
    context = flow_context(plan, g, {}, {})
    return env.get_template("stub/flow_page.j2").render(ctx=context)


def test_a_page_names_the_interface_method_a_step_is_called_through():
    page = _page(_with_implementations("disk"))
    assert "`disk.save` `app/disk.py:1-9`, called by step 1 through `Store.save`" in page


def test_a_page_lists_the_alternatives_of_a_step_and_says_only_one_runs():
    page = _page(_with_implementations("a", "b", "c", "d", "e", "f"))
    (line,) = [text for text in page.splitlines() if "One of these runs" in text]
    assert line.count("app/") == 5  # the step and four alternatives
    assert line.endswith("`app/d.py:1-9` and 2 more")


@pytest.mark.parametrize(
    ("names", "said", "box"),
    [
        (("disk",), "An override can run instead: `disk.save`", "base.py, 1 override"),
        (("cloud", "disk"), "One of these overrides can run instead: ", "base.py, 2 overrides"),
    ],
)
def test_a_base_method_with_a_body_is_not_said_to_be_replaced(names, said, box):
    from repowise.core.generation.page_generator.flow import flow_diagram

    g = _with_implementations(*names, base="app/base.py")
    assert said in _page(g)
    assert "One of these runs" not in _page(g)
    (plan,) = _declared_plans(g, read=lambda path: _INTERFACE.get(path, []))
    assert box in flow_diagram(plan, {})


def test_the_diagram_counts_the_implementations_of_an_interface():
    from repowise.core.generation.page_generator.flow import flow_diagram

    g = _with_implementations("cloud", "disk")
    (plan,) = _declared_plans(g, read=lambda path: _INTERFACE.get(path, []))
    assert "store.py, 2 implementations" in flow_diagram(plan, {})


def test_a_page_shows_the_first_sentence_of_a_docstring_without_markup():
    g = _with_implementations("disk")
    g.nodes["app/disk.py::disk::save"]["docstring"] = (
        "Keep it for :class:`.Loader`. More.\n\n:param order: the order"
    )
    assert "through `Store.save`: Keep it for `Loader`.\n" in _page(g)


def test_the_reuse_subject_follows_the_implementations():
    from repowise.core.generation.page_generator.flow import _subject

    g = _with_implementations("a", "b")
    (plan,) = _declared_plans(g, read=lambda path: _INTERFACE.get(path, []))
    material = build_material(plan, g, lambda path: [], ())
    at = next(i for i, step in enumerate(plan.steps) if step.one_of)
    step = plan.steps[at]

    def subject(**changed) -> str:
        steps = [*plan.steps[:at], replace(step, **changed), *plan.steps[at + 1 :]]
        return _subject(replace(plan, steps=tuple(steps)), {}, material)

    # The files stay the same: another method of one file answers, or the base does.
    other = replace(step.one_of[0], symbol_id=step.one_of[0].symbol_id + "2")
    told = {
        subject(),
        subject(one_of=(other, *step.one_of[1:])),
        subject(has_body=not step.has_body),
        subject(via=step.one_of[0]),
        subject(parent=step.parent + 1),
        subject(jobs=(other,)),
        subject(one_of=(replace(step.one_of[0], end_line=77), *step.one_of[1:])),
    }
    assert len(told) == 7
