"""Functions handed over as values, constants that rename one, and classes a flow enters at."""

from __future__ import annotations

from pathlib import Path

import jinja2
import networkx as nx
import pytest

from repowise.core import generation
from repowise.core.generation.flow_given import body_code, given_site, is_read
from repowise.core.generation.flow_pages import FlowPlan, _CallIndex, trace_steps
from repowise.core.generation.flow_trace import FlowStep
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


_SOURCES = {
    "app.py": ["def run():", "    load()", "    submit(work)", "", "alias = work", "wrapped = cached(work)"],
    "client.py": ["class Client:", "    def get(self): ...", "    def _send(self): ...", "    def put(self): ..."],
}


def _graph(**kinds: str) -> nx.DiGraph:
    g = nx.DiGraph()
    g.add_node("app.py", node_type="file", is_test=False)
    for name, line in (("run", 1), ("load", 20), ("work", 30), ("deep", 40), ("alias", 5), ("wrapped", 6)):
        g.add_node(f"app.py::{name}", node_type="symbol", name=name, file_path="app.py",
                   kind=kinds.get(name, "function"), start_line=line, end_line=line + 3)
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
    steps = _steps(_client(), "client.py::Client")
    assert [(s.name, s.relation) for s in steps.values()] == [
        ("Client", "calls"), ("Client.get", "has_method"), ("Client.put", "has_method"),
    ]


def test_a_class_further_down_opens_nothing():
    g = _client()
    g.add_node("app.py::run", node_type="symbol", name="run", kind="function",
               file_path="app.py", start_line=1, end_line=2)
    g.add_edge("app.py::run", "client.py::Client", edge_type="calls", confidence=1.0, call_lines=[2])
    assert list(_steps(g, "app.py::run")) == ["run", "Client"]


def _told(*steps: tuple[str, str, str]) -> tuple[str, str, str]:
    """The keyless page, the diagram and How It Works of a flow of (name, relation, context)."""
    rows = [
        FlowStep(f"app.py::{name}", name, "app.py", n, n + 1, min(n - 1, 1), min(n - 2, 0), n,
                 context=context, relation=relation)
        for n, (name, relation, context) in enumerate(steps, start=1)
    ]
    plan = FlowPlan(rows[0].symbol_id, "Run", tuple(rows), 1, 1.0)
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(Path(generation.__file__).parent / "templates"),
        undefined=jinja2.StrictUndefined,
    )
    page = env.get_template("stub/flow_page.j2").render(ctx=flow_context(plan, nx.DiGraph(), {}, {}))
    return page, flow_diagram(plan, {}), " ".join(_first_calls(plan))


def test_a_function_handed_over_is_never_said_to_be_called():
    page, diagram, first = _told(
        ("run", "calls", "always"),
        ("load", "calls", "always"),
        ("work", "passes_to", "loop"),
        ("late", "passes_to", "early_exit"),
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


def test_what_is_handed_over_never_takes_the_place_of_a_call():
    lines = ["def run():", *(f"    call{i}()" for i in range(8)), "    submit(work)"]
    g = _graph()
    for i in range(8):
        g.add_node(f"app.py::call{i}", node_type="symbol", name=f"call{i}", kind="function",
                   file_path="app.py", start_line=50 + i, end_line=50 + i)
        g.add_edge("app.py::run", f"app.py::call{i}", edge_type="calls", confidence=1.0,
                   call_lines=[2 + i])
    g.add_edge("app.py::run", "app.py::work", edge_type="references", confidence=0.93)
    out = {n: sum(1 for _ in g.successors(n)) for n in g}
    steps, _ = trace_steps(_CallIndex(g, out), "app.py::run", lambda path: lines)
    assert [s.name for s in steps] == ["run", *(f"call{i}" for i in range(8))]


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
