"""Functions handed over as values, constants that rename one, and classes a flow enters at."""

from __future__ import annotations

import time
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import jinja2
import networkx as nx
import pytest

from repowise.core import generation
from repowise.core.generation.flow_given import body_code, given_site, is_read
from repowise.core.generation.flow_pages import FlowPlan, _CallIndex, trace_steps
from repowise.core.generation.flow_trace import FlowStep, Implementation
from repowise.core.generation.onboarding.subkinds.how_it_works import _called, _first_calls
from repowise.core.generation.page_generator.flow import flow_context, flow_diagram


def _site(source: str, name: str = "work"):
    lines = source.split("\n")
    return given_site(lines, body_code(lines, 1, len(lines)), 1, name)


@pytest.mark.parametrize(
    "source",
    [
        "def run():\n    pool.submit(work, order)",
        "def run():\n    names.sort(key=work)",
        "def run():\n    submit(\n        jobs.work,\n    )",
        "def run(db=Depends(work)):\n    pass",
        "def run():\n    Starlette(on_startup=[self.work, other])",
        "function run() {\n  items.map(work);\n}",
        "function run() {\n  save({ retry: work });\n}",
        "function run() {\n  emitter.on('x', this.work.bind(this));\n}",
        "func run() {\n\tcmd := &cobra.Command{Use: \"x\", RunE: work}\n}",
        "fn run() {\n    rows.map(Row::work)\n}",
        "function run() {\n  useCallback<Row>(work);\n}",
        "const run = memo(work);",
        "def run():\n    handlers[kind](work)",
        "function run() {\n  this.on?.(work);\n}",
        "function run() {\n  pool.submit(work as Handler);\n}",
        "fn run() {\n    spawn::<Fut>(work)\n}",
        "void Run() {\n    var c = new Command { Handler = work };\n}",
    ],
)
def test_an_argument_of_a_call_is_handed_over(source):
    assert _site(source).relation == "passes_to"


@pytest.mark.parametrize(
    "source",
    [
        "def run(method):\n    if method == work:\n        pass",
        "def run(method):\n    return method in [work, other]",
        "def run():\n    # submit(work)\n    pass",
        'def run():\n    log("(work)")',
        "function run(x: ReturnType<typeof work>) {}",
        "function run() {\n  this.handler = work;\n}",
        "function run() {\n  if (work) {\n    go();\n  }\n}",
        "def run():\n    work.delay(order)",
        "def run():\n    return table[work]",
        "def run():\n    submit(workers, rework)",
        "def run(items, work):\n    pass",
        "func (s *S) run() error {\n\ts.handler = work\n}",
        "function run(): void {\n  this.handler = work\n}",
        "function run() {\n  if (a) {\n    go()\n  } else {\n    h = work\n  }\n}",
        "function run() {\n  useEffect(() => {\n    ref.current = work\n  }, [])\n}",
        "function run() {\n  query(`\n    submit(work)\n  `);\n}",
        "def run(items, cb=work):\n    pass",
        "public async Task run(Order work) {\n}",
        "def run():\n    def inner(items, work):\n        pass",
        "func run() {}\nfunc (s *Server) other(work, x int) {}",
        "function run() {\n  const { a } = await import (work);\n}",
        "function run() {\n  return (x) => (work);\n}",
        "function run() {\n  return size > (work);\n}",
        'def run():\n    """Calls\n    submit(work)\n    """',
        "function run() {\n  /* old:\n  submit(work)\n  */\n}",
    ],
)
def test_a_name_elsewhere_is_not_handed_over(source):
    assert _site(source) is None


def test_the_block_around_the_call_names_how_it_runs():
    assert _site("function run() {\n  items.forEach(work);\n}").context == "loop"
    assert _site("function run() {\n  load().catch(work);\n}").context == "handler"
    assert _site("def run():\n    if late:\n        submit(work)").context == "conditional"


def test_a_property_is_a_value_and_not_a_function_handed_over():
    assert is_read(["class A {", "  get url() {"], 2)
    assert is_read(["@property", "def url(self):"], 2)
    assert is_read(["@property", "def url(self):"], 1)
    assert is_read(["@property", "@cache", "def url(self):"], 3)
    assert not is_read(["def other(self): ...", "def url(self):"], 2)
    assert not is_read(["@property", "def other(self): ...", "def url(self):"], 3)
    assert not is_read(["  get url() { return 1; }", "  save() {"], 2)


def test_text_that_only_looks_like_a_block_comment_hides_nothing():
    assert _site("function run() {\n  glob('src/**/*.ts');\n  submit(work);\n  glob('*/x');\n}")


def test_a_very_long_line_is_read_at_once():
    lines = ["function run() { " + "a.b.c." * 20_000 + " submit(work) }"]
    code = body_code(lines, 1, 1)
    started = time.process_time()
    assert given_site(lines, code, 1, "work") is not None
    assert time.process_time() - started < 2


_SOURCES = {
    "app.py": ["def run():", "    load()", "    submit(work)", "", "alias = work", "wrapped = cached(work)"],
    "client.py": ["class Client:", "    def get(self): ...", "    def _send(self): ...", "    def put(self): ..."],
}


def _graph(**kinds: str) -> nx.DiGraph:
    g = nx.DiGraph()
    g.add_node("app.py", node_type="file", is_test=False)
    for name, line in (("run", 1), ("load", 20), ("work", 30), ("deep", 40), ("alias", 5), ("wrapped", 6)):
        g.add_node(f"app.py::{name}", node_type="symbol", name=name, file_path="app.py",
                   kind=kinds.get(name, "function"), start_line=line,
                   end_line=line if kinds.get(name) == "constant" else line + 3)
    g.add_edge("app.py::work", "app.py::deep", edge_type="calls", confidence=1.0, call_lines=[31])
    return g


def _steps(g: nx.DiGraph, root: str) -> dict:
    out = {n: sum(1 for _ in g.successors(n)) for n in g}
    steps, _ = trace_steps(_CallIndex(g, out), root, lambda path: _SOURCES.get(path, []))
    return {s.name: s for s in steps}


def test_a_function_handed_over_is_a_step_with_its_own_relation():
    g = _graph()
    g.add_edge("app.py::run", "app.py::load", edge_type="calls", confidence=1.0, call_lines=[2])
    g.add_edge("app.py::run", "app.py::work", edge_type="references", confidence=0.93)
    steps = _steps(g, "app.py::run")
    assert [(s.name, s.relation, s.call_line) for s in steps.values()] == [
        ("run", "calls", None), ("load", "calls", 2), ("work", "passes_to", 3), ("deep", "calls", 31),
    ]


def test_a_function_that_fills_a_table_hands_none_over_as_a_step(monkeypatch):
    monkeypatch.setattr("repowise.core.generation.flow_trace.MAX_GIVEN", 0)
    g = _graph()
    g.add_edge("app.py::run", "app.py::work", edge_type="references", confidence=0.93)
    assert list(_steps(g, "app.py::run")) == ["run"]


@pytest.mark.parametrize(("constant", "goes_on"), [("alias", True), ("wrapped", False)])
def test_a_constant_that_names_a_function_goes_on_to_it(constant, goes_on):
    g = _graph(alias="constant", wrapped="constant")
    g.add_edge("app.py::run", f"app.py::{constant}", edge_type="calls", confidence=1.0, call_lines=[2])
    g.add_edge(f"app.py::{constant}", "app.py::work", edge_type="references", confidence=0.93)
    steps = _steps(g, "app.py::run")
    assert "work" in steps and "deep" in steps
    if goes_on:
        assert constant not in steps
        assert (steps["work"].via.name, steps["work"].relation) == (constant, "calls")
    else:
        assert (steps[constant].relation, steps["work"].relation) == ("calls", "passes_to")


def _client() -> nx.DiGraph:
    g = nx.DiGraph()
    g.add_node("client.py", node_type="file", is_test=False)
    g.add_node("client.py::Client", node_type="symbol", name="Client", kind="class",
               file_path="client.py", start_line=1, end_line=4)
    for name, line in (("get", 2), ("_send", 3), ("put", 4)):
        g.add_node(f"client.py::Client::{name}", node_type="symbol", name=name, kind="method",
                   parent_name="Client", file_path="client.py", start_line=line, end_line=line,
                   visibility="private" if name.startswith("_") else "public")
        g.add_edge("client.py::Client", f"client.py::Client::{name}", edge_type="has_method")
    return g


def test_a_class_a_flow_enters_at_opens_its_public_methods():
    g = _client()
    g.add_node("base.py::Base", node_type="symbol", name="Base", kind="interface",
               file_path="base.py", start_line=1, end_line=2)
    g.add_edge("client.py::Client", "base.py::Base", edge_type="implements", confidence=0.9)
    steps = _steps(g, "client.py::Client")
    assert [(s.name, s.relation) for s in steps.values()] == [
        ("Client", "calls"), ("Client.get", "has_method"), ("Client.put", "has_method"),
    ]


def test_a_class_without_public_methods_opens_the_ones_it_has():
    g = _client()
    g.remove_nodes_from(["client.py::Client::get", "client.py::Client::put"])
    assert list(_steps(g, "client.py::Client")) == ["Client", "Client._send"]


def test_a_class_further_down_opens_nothing():
    g = _client()
    g.add_node("app.py::run", node_type="symbol", name="run", kind="function",
               file_path="app.py", start_line=1, end_line=2)
    g.add_edge("app.py::run", "client.py::Client", edge_type="calls", confidence=1.0, call_lines=[2])
    assert list(_steps(g, "app.py::run")) == ["run", "Client"]


def _templates() -> jinja2.Environment:
    return jinja2.Environment(
        loader=jinja2.FileSystemLoader(Path(generation.__file__).parent / "templates"),
        undefined=jinja2.StrictUndefined,
    )


def _told(*steps: tuple[str, str, str], under=None) -> tuple[str, str, str]:
    """The keyless page, the diagram and How It Works of a flow of (name, relation, context).

    *under* is a step of the last one.
    """
    rows = [
        FlowStep(f"app.py::{name}", name, "app.py", n, n + 1, min(n - 1, 1), min(n - 2, 0), n,
                 context=context, relation=relation)
        for n, (name, relation, context) in enumerate(steps, start=1)
    ]
    if under:
        name, relation, context = under
        rows.append(FlowStep(f"app.py::{name}", name, "app.py", 9, 9, 2, len(rows) - 1, 9,
                             context=context, relation=relation))
    plan = FlowPlan(rows[0].symbol_id, "Run", tuple(rows), 1, 1.0)
    page = _templates().get_template("stub/flow_page.j2").render(ctx=flow_context(plan, nx.DiGraph(), {}, {}))
    return page, flow_diagram(plan, {}), " ".join(_first_calls(plan))


def test_a_function_handed_over_is_never_said_to_be_called():
    page, diagram, first = _told(
        ("run", "calls", "always"),
        ("load", "calls", "always"),
        ("work", "passes_to", "loop"),
        ("late", "passes_to", "early_exit"),
        under=("retry", "calls", "handler"),
    )
    assert "`load` `app.py:2-3`, called by step 1\n" in page
    assert "`work` `app.py:3-4`, handed over as a value by step 1 in a loop" in page
    assert "the calls that carry it and the functions it hands over" in page
    assert "Other ways it ends" not in page
    assert "S1 --> S2" in diagram and "S1 -.-> S3" in diagram
    assert first == "load"


def test_the_methods_of_a_class_are_not_told_as_an_order():
    page, diagram, first = _told(("Client", "calls", "always"), ("Client.get", "has_method", "always"))
    assert "`Client.get` `app.py:2-3`, a method of the class in step 1" in page
    assert "in the order the code makes them" not in page
    assert "S1 --- S2" in diagram
    assert first == ""


@pytest.mark.parametrize(("count", "calls", "given"), [(7, 7, True), (8, 8, False), (9, 9, False), (17, 16, False)])
def test_what_is_handed_over_never_takes_the_place_of_a_call(count, calls, given):
    lines = ["def run():", *(f"    call{i}()" for i in range(count)), "    submit(work)"]
    g = _graph()
    g.nodes["app.py::run"]["end_line"] = len(lines)
    for i in range(count):
        g.add_node(f"app.py::call{i}", node_type="symbol", name=f"call{i}", kind="function",
                   file_path="app.py", start_line=50 + i, end_line=50 + i)
        g.add_edge("app.py::run", f"app.py::call{i}", edge_type="calls", confidence=1.0,
                   call_lines=[2 + i])
    g.add_edge("app.py::run", "app.py::work", edge_type="references", confidence=0.93)
    out = {n: sum(1 for _ in g.successors(n)) for n in g}
    steps, _ = trace_steps(_CallIndex(g, out), "app.py::run", lambda path: lines)
    names = [s.name for s in steps]
    assert (sum(n.startswith("call") for n in names), "work" in names) == (calls, given)


def test_the_base_of_a_class_is_not_a_step_it_calls():
    g = _client()
    g.add_node("base.py::Base", node_type="symbol", name="Base", kind="class",
               file_path="base.py", start_line=1, end_line=2)
    g.add_edge("client.py::Client", "base.py::Base", edge_type="extends", confidence=0.9)
    assert "Base" not in _steps(g, "client.py::Client")


def test_a_function_that_is_called_later_moves_to_its_caller():
    g = _graph()
    g.add_edge("app.py::run", "app.py::load", edge_type="calls", confidence=1.0, call_lines=[2])
    g.add_edge("app.py::run", "app.py::work", edge_type="references", confidence=0.93)
    g.add_edge("app.py::load", "app.py::work", edge_type="calls", confidence=1.0, call_lines=[21])
    out = {n: sum(1 for _ in g.successors(n)) for n in g}
    steps, _ = trace_steps(_CallIndex(g, out), "app.py::run", lambda path: _SOURCES.get(path, []))
    assert [(s.name, s.relation, s.parent) for s in steps] == [
        ("run", "calls", -1), ("load", "calls", 0), ("work", "calls", 1), ("deep", "calls", 2),
    ]


def test_a_constant_that_compares_names_nothing():
    g = _graph(alias="constant")
    g.add_edge("app.py::run", "app.py::alias", edge_type="calls", confidence=1.0, call_lines=[2])
    g.add_edge("app.py::alias", "app.py::work", edge_type="references", confidence=0.93)
    lines = ["def run():", "    alias()", "", "", "alias = other == work"]
    out = {n: sum(1 for _ in g.successors(n)) for n in g}
    steps, _ = trace_steps(_CallIndex(g, out), "app.py::run", lambda path: lines)
    assert [s.name for s in steps] == ["run", "alias"]


def test_how_it_works_follows_calls_alone():
    rows = [
        FlowStep(name, name, "app.py", 1, 2, 1, parent, 1, relation=relation)
        for name, relation, parent in [
            ("run", "calls", -1), ("work", "passes_to", 0), ("under", "calls", 1), ("load", "calls", 0),
        ]
    ]
    assert _called(FlowPlan("run", "Run", tuple(rows), 1, 1.0)) == ["run", "load"]


def test_a_function_whose_declaration_it_answers_itself_keeps_its_place():
    g = _graph()
    g.add_node("app.py::base", node_type="symbol", name="base", kind="method", is_declaration=True,
               file_path="base.py", start_line=1, end_line=1)
    g.add_edge("app.py::run", "app.py::work", edge_type="references", confidence=0.93)
    g.add_edge("app.py::work", "app.py::base", edge_type="calls", confidence=1.0, call_lines=[31])
    g.add_edge("app.py::base", "app.py::work", edge_type="dispatches_to", confidence=1.0)
    assert list(_steps(g, "app.py::run"))[:2] == ["run", "work"]


def test_a_moved_function_opens_nothing_below_the_depth_limit():
    g = _graph()
    chain = ["run", "a", "b", "c", "work"]
    for name in chain[1:4]:
        g.add_node(f"app.py::{name}", node_type="symbol", name=name, kind="function",
                   file_path="app.py", start_line=60, end_line=61)
        for i in range(12):  # heavier than ``work``, so opened before it
            g.add_node(f"p{i}/{name}.py::x{i}", node_type="symbol", name=f"output{i}", kind="function",
                       file_path=f"p{i}/{name}.py", start_line=1, end_line=1)
            g.add_edge(f"app.py::{name}", f"p{i}/{name}.py::x{i}", edge_type="calls", confidence=1.0)
    for caller, callee in pairwise(chain):
        g.add_edge(f"app.py::{caller}", f"app.py::{callee}", edge_type="calls", confidence=1.0)
    g.remove_edge("app.py::run", "app.py::a")
    g.add_edge("app.py::run", "app.py::a", edge_type="calls", confidence=1.0, call_lines=[2])
    g.add_edge("app.py::run", "app.py::work", edge_type="references", confidence=0.93)
    steps = _steps(g, "app.py::run")
    assert (steps["work"].relation, steps["work"].depth) == ("calls", 4)
    assert "deep" not in steps


def test_a_constant_written_over_two_lines_goes_on_to_its_function():
    g = _graph(alias="constant")
    g.add_edge("app.py::run", "app.py::alias", edge_type="calls", confidence=1.0, call_lines=[2])
    g.add_edge("app.py::alias", "app.py::work", edge_type="references", confidence=0.93)
    g.nodes["app.py::alias"]["end_line"] = 6
    lines = ["def run():", "    alias()", "", "", "const alias =", "  work as Handler;"]
    out = {n: sum(1 for _ in g.successors(n)) for n in g}
    steps, _ = trace_steps(_CallIndex(g, out), "app.py::run", lambda path: lines)
    assert [s.name for s in steps] == ["run", "work", "deep"]


def test_how_it_works_names_the_heaviest_calls_in_the_order_of_the_code():
    rows = [FlowStep("run", "run", "app.py", 1, 9, 0, -1, None)] + [
        FlowStep(f"c{i}", f"c{i}", "app.py", 1, 2, 1, 0, i, rank=rank)
        for i, rank in enumerate([6, 0, 5, 1, 2, 4, 3])
    ]
    assert _first_calls(FlowPlan("run", "Run", tuple(rows), 1, 1.0)) == ["c1", "c3", "c4", "c5", "c6"]


def test_a_call_the_full_list_has_no_room_for_is_still_one_of_its_callers_lines():
    g = _graph()
    lines = ["def run():", *(f"    call{i}()" for i in range(16))]
    g.nodes["app.py::run"]["end_line"] = len(lines)
    for i in range(16):
        g.add_node(f"app.py::call{i}", node_type="symbol", name=f"call{i}", kind="function",
                   file_path="app.py", start_line=50, end_line=90)
        g.add_edge("app.py::run", f"app.py::call{i}", edge_type="calls", confidence=1.0, call_lines=[2 + i])
    for i in range(6):
        g.add_node(f"p{i}.py::leaf{i}", node_type="symbol", name=f"leaf{i}", kind="function",
                   file_path=f"p{i}.py", start_line=1, end_line=2)
        g.add_edge("app.py::call0", f"p{i}.py::leaf{i}", edge_type="calls", confidence=1.0, call_lines=[60 + i])
    out = {n: sum(1 for _ in g.successors(n)) for n in g}
    steps, _ = trace_steps(_CallIndex(g, out), "app.py::run", lambda path: lines)
    call0 = next(s for s in steps if s.name == "call0")
    assert len(steps) == 20 and len(call0.other_calls) == 3


def _class_with(methods: int) -> nx.DiGraph:
    """A class whose first method is the heaviest: it reaches more files than the others."""
    g = _client()
    g.remove_nodes_from([n for n in list(g) if n.count("::") == 2])
    for i in range(methods):
        g.add_node(f"client.py::Client::m{i}", node_type="symbol", name=f"m{i}", kind="method",
                   parent_name="Client", file_path="client.py", start_line=2 + i, end_line=2 + i,
                   visibility="public")
        g.add_edge("client.py::Client", f"client.py::Client::m{i}", edge_type="has_method")
    for i in range(3):
        g.add_node(f"p{i}.py::leaf{i}", node_type="symbol", name=f"leaf{i}", kind="function",
                   file_path=f"p{i}.py", start_line=1, end_line=2)
        g.add_edge("client.py::Client::m0", f"p{i}.py::leaf{i}", edge_type="calls", confidence=1.0)
    return g


def test_a_method_another_method_calls_moves_to_its_caller():
    g = _class_with(3)
    g.add_edge("client.py::Client::m0", "client.py::Client::m1", edge_type="calls", confidence=1.0,
               call_lines=[2])
    steps = list(_steps(g, "client.py::Client").values())
    told = {s.name: (s.relation, steps[s.parent].name) for s in steps[1:]}
    assert told["Client.m1"] == ("calls", "Client.m0")
    assert told["Client.m2"] == ("has_method", "Client")
    assert len(steps) == len({s.symbol_id for s in steps}) == 7


@pytest.mark.parametrize(("methods", "opened"), [(8, 8), (9, 6), (18, 6)])
def test_a_class_with_many_methods_leaves_room_for_what_they_do(methods, opened):
    steps = _steps(_class_with(methods), "client.py::Client").values()
    assert sum(s.relation == "has_method" for s in steps) == opened
    assert {"leaf0", "leaf1", "leaf2"} <= {s.name for s in steps}


@pytest.mark.parametrize("calls", [2, 9])
def test_a_step_names_the_jobs_it_starts_and_the_walk_stays_the_same(calls):
    g = _graph()
    for i in range(calls):
        g.add_node(f"p{i}.py::call{i}", node_type="symbol", name=f"call{i}", kind="function",
                   file_path=f"p{i}.py", start_line=1, end_line=2)
        g.add_edge("app.py::run", f"p{i}.py::call{i}", edge_type="calls", confidence=1.0, call_lines=[2])
    before = list(_steps(g, "app.py::run").values())
    for name, line in (("work", 9), ("load", 4)):
        g.add_edge("app.py::run", f"app.py::{name}", edge_type="starts_job", confidence=1.0,
                   call_lines=[line])
    after = list(_steps(g, "app.py::run").values())
    assert [job.name for job in after[0].jobs] == ["load", "work"]
    assert [replace(s, jobs=()) for s in after] == before


def test_a_job_that_is_also_called_is_a_step_and_is_still_named():
    g = _graph()
    g.add_edge("app.py::run", "app.py::load", edge_type="calls", confidence=1.0, call_lines=[2])
    g.add_edge("app.py::run", "app.py::work", edge_type="starts_job", confidence=1.0, call_lines=[3])
    g.add_edge("app.py::load", "app.py::work", edge_type="calls", confidence=1.0, call_lines=[21])
    steps = _steps(g, "app.py::run")
    assert [job.name for job in steps["run"].jobs] == ["work"]
    assert steps["work"].relation == "calls"


@pytest.mark.parametrize(
    ("jobs", "said"),
    [
        (("a",), "Starts job `a`, which runs separately."),
        (("a", "b"), "Starts jobs `a` and `b`, which run separately."),
        (("a", "b", "c"), "Starts jobs `a`, `b` and `c`, which run separately."),
        (("a", "b", "c", "d", "e"), "Starts jobs `a`, `b`, `c` and 2 more, which run separately."),
        # Two apps can each have a ``send``.
        (("a", "b", "b"), "Starts jobs `a`, `b` (`t1.py`) and `b` (`t2.py`), which run separately."),
    ],
)
def test_the_page_ends_a_step_with_the_jobs_it_starts(jobs, said):
    jobs = tuple(Implementation(f"t{n}.py::{j}", j, f"t{n}.py", 1) for n, j in enumerate(jobs))
    root = FlowStep("app.py::run", "run", "app.py", 1, 2, 0, -1, None, jobs=jobs)
    load = FlowStep("app.py::load", "load", "app.py", 3, 4, 1, 0, 2, jobs=jobs)
    plan = FlowPlan("app.py::run", "Run", (root, load), 1, 1.0)
    g = nx.DiGraph()
    g.add_node("app.py::load", docstring="Load it.")
    ctx = flow_context(plan, g, {}, {})
    page = _templates().get_template("stub/flow_page.j2").render(ctx=ctx)
    assert f"1. `run` `app.py:1-2`. {said}\n" in page
    assert f"2. `load` `app.py:3-4`, called by step 1: Load it. {said}\n" in page
    prompt = _templates().get_template("flow_page.j2").render(
        ctx=ctx | {"steps": [row | {"code": ""} for row in ctx["steps"]]}, style_states_length=True
    )
    assert prompt.count(f"\n{said}\n") == 2
