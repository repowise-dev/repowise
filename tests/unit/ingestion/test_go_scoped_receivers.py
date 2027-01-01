"""Call-site types that a body-wide receiver table cannot express."""

import pytest

from tests.unit.ingestion.test_chained_receiver_calls import _edges

SOURCE = """package sample
type Task struct{}
type Peer struct{}
func (t Task) Run() {}
func (p Peer) Run() {}
type Queue []*Task
type Batch struct{ lists [2]Queue; queue Queue }
func (q Queue) Sort() {}
func (b Batch) Sort() {}
func (b Batch) Tasks() []*Task { return nil }
func Load() (int, *Task) { return 0,nil }
"""


def targets(tmp_path, body):
    edges = _edges(tmp_path, {"sample.go": ("go", SOURCE + body)})
    return {b.split("::", 1)[1] for a, b, _, _ in edges if a.endswith("::Process")}


@pytest.mark.parametrize(
    ("body", "target"),
    [
        ("func Process(q Queue) { q[0].Run() }", "Task::Run"),
        ("func Process(b Batch) { b.lists[0].Sort() }", "Queue::Sort"),
        ("func Process(b Batch) { b.queue.Sort() }", "Queue::Sort"),
        (
            "func Process(b Batch) { for _,q := range b.lists { for _, t := range q { t.Run() } } }",
            "Task::Run",
        ),
        (
            "func Process(b Batch) { items := b.Tasks(); for _, t := range items { t.Run() } }",
            "Task::Run",
        ),
        ("func Process(b Batch) { for _, t := range b.Tasks() { t.Run() } }", "Task::Run"),
        ("func Process(x any) { t, _ := x.(*Task); t.Run() }", "Task::Run"),
        ("func Process(t Task) { other := t; other.Run() }", "Task::Run"),
        ("func Process() { _, t := Load(); t.Run() }", "Task::Run"),
        ("func (t Task) Process(child *Task) { child.Process(&t) }", "Task::Process"),
    ],
)
def test_local_receiver(tmp_path, body, target):
    assert target in targets(tmp_path, body)


def test_type_switch_is_scoped_by_case(tmp_path):
    body = """func Process(x any) {
    switch t:=x.(type) {
    case *Task: t.Run()
    case Peer: t.Run()
    }
}"""
    assert targets(tmp_path, body) == {"Task::Run", "Peer::Run"}


@pytest.mark.parametrize(
    "body",
    [
        "func Process(x any) { switch t:=x.(type) {case Task, Peer: t.Run()} }",
        "func Process(x any) { switch t:=x.(type) {case Task: return; default: t.Run()} }",
        "func Process(q []unknown) { q[0].Run() }",
        "func Process() { t,_ := Load(); t.Run() }",
        "func Process[Task any](q []Task) { q[0].Run() }",
        "func Process() { type Task = Peer; f := func(q []Task) { q[0].Run() }; f(nil) }",
    ],
)
def test_unproven_receiver(tmp_path, body):
    assert not targets(tmp_path, body).intersection({"Task::Run", "Peer::Run"})


def test_sibling_result_and_method(tmp_path):
    files = {
        "client.go": ("go", "package sample\nfunc Process(){ _, task := Load(); task.Run() }"),
        "tasks.go": ("go", SOURCE),
    }
    assert {edge[1] for edge in _edges(tmp_path, files)} == {
        "tasks.go::Load",
        "tasks.go::Task::Run",
    }


def test_defined_scalar_and_map(tmp_path):
    body = """type Code int
func (c Code) Show() {}
type Entries map[int]Task
func (e Entries) Show() {}
func Process(c Code, e Entries) { c.Show(); e.Show() }
"""
    assert targets(tmp_path, body) == {"Code::Show", "Entries::Show"}


def test_shadowed_result_function(tmp_path):
    assert not targets(
        tmp_path, "func Process(Load func() (int, any)) { _, t := Load(); t.Run() }"
    ).intersection({"Task::Run", "Peer::Run"})


def test_same_line_case_scopes(tmp_path):
    body = "func Process(x any) { switch v:=x.(type) { case Task: v.Run(); case Peer: v.Run() } }"
    assert targets(tmp_path, body) == {"Task::Run", "Peer::Run"}


def test_no_cross_package_fallback(tmp_path):
    files = {
        "client.go": ("go", "package sample\nfunc Process(q []Task) { q[0].Run() }"),
        "foreign.go": ("go", SOURCE.replace("package sample", "package sample_test")),
    }
    assert not _edges(tmp_path, files)


def test_test_only_declarations_do_not_type_production_calls(tmp_path):
    files = {
        "client.go": ("go", SOURCE + "func Process() { _, t := testLoad(); t.Run() }"),
        "helper_test.go": (
            "go",
            "package sample\nfunc testLoad() (int, Task) { return 0, Task{} }",
        ),
    }
    assert not any(b.endswith("::Run") for _, b, _, _ in _edges(tmp_path, files))


def test_local_type_hides_package_type(tmp_path):
    body = """func Process(x any) {
    type Task = Peer
    switch v := x.(type) { case Task: v.Run() }
}"""
    assert "Task::Run" not in targets(tmp_path, body)


@pytest.mark.parametrize(
    "body",
    [
        "func Process() { var q Queue; q[0].Run() }",
        "type Alias = Task\nfunc Process(q []Alias) { q[0].Run() }",
        "type Derived Queue\nfunc Process(q Derived) { q[0].Run() }",
        "func Process(q ...Task) { q[0].Run() }",
    ],
)
def test_element_types(tmp_path, body):
    assert targets(tmp_path, body) == {"Task::Run"}


def test_method_offset_is_the_target_token(tmp_path):
    from repowise.core.ingestion.languages.go_scoped_receivers import PackageSites
    from repowise.core.ingestion.languages.go_selector_types import go_file_facts
    from tests.unit.ingestion.test_chained_receiver_calls import _parse_all

    source = SOURCE + "func Process(x Task) { /* ä */ x.Run() }"
    parsed = _parse_all(tmp_path, {"sample.go": ("go", source)})["sample.go"]
    call = next(c for c in parsed.calls if c.target_name == "Run")
    assert call.start_byte == source.encode().index(b"Run() }")
    sites = PackageSites(
        lambda _: ("sample.go",), lambda _: source.encode(), lambda _: go_file_facts(source)
    )
    assert sites.owner("sample.go", call.start_byte) == "Task"


@pytest.mark.parametrize(
    "body",
    [
        "type NewTask Task\nfunc Process(q []NewTask) { q[0].Run() }",
        "type A B\ntype B A\nfunc Process(q A) { q[0].Run() }",
        "type A = B\ntype B = A\nfunc Process(q []A) { q[0].Run() }",
    ],
)
def test_no_method_inheritance_or_alias_cycles(tmp_path, body):
    assert not targets(tmp_path, body)


def test_select_receive_shadows_only_in_its_case(tmp_path):
    body = """func Process(q Queue, ch chan Peer) {
    t := q[0]
    select { case t, ok := <-ch: if ok { t.Run() } }
    _ = t
}"""
    assert "Task::Run" not in targets(tmp_path, body)
    assert "Task::Run" in targets(tmp_path, body.replace("_ = t", "t.Run()"))
