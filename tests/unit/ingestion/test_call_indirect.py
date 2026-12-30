from tests.unit.ingestion.test_chained_receiver_calls import _edges

GO = """package sample
type Worker struct{}
type Other struct{}
func (w Worker) ExecuteJob() {}
func (o Other) ExecuteJob() {}
"""


def targets(tmp_path, body):
    edges = _edges(tmp_path, {"sample.go": ("go", GO + body)})
    return {b for a, b, _, _ in edges if a == "sample.go::Process"}


def test_go_value(tmp_path):
    assert targets(tmp_path, "func Process(w Worker) { f := w.ExecuteJob; f() }") == {
        "sample.go::Worker::ExecuteJob"
    }


def test_go_reassigned(tmp_path):
    assert not targets(
        tmp_path, "func Process(w Worker, o Other) { f := w.ExecuteJob; f = o.ExecuteJob; f() }"
    )


def test_value_is_not_a_call(tmp_path):
    assert not targets(tmp_path, "func Process(w Worker) { f := w.ExecuteJob; _ = f }")


def rust(tmp_path, body):
    src = (
        """pub struct Worker;
pub struct Other;
impl Worker {
    pub fn run(&self) {}
}
impl Other {
    pub fn run(&self) {}
}
pub fn process(w: &Worker) {
"""
        + body
        + "\n}"
    )
    edges = _edges(tmp_path, {"lib.rs": ("rust", src)})
    return {b for a, b, _, _ in edges if a == "lib.rs::process"}


def test_rust_value(tmp_path):
    assert rust(tmp_path, "let f = Worker::run; f(w);") == {"lib.rs::Worker::run"}


def test_rust_uncalled(tmp_path):
    assert not rust(tmp_path, "let _f = Worker::run;")


def test_rust_shadowed(tmp_path):
    assert not rust(tmp_path, "let f = Worker::run; let f = |_: &Worker| {}; f(w);")


def test_go_comment_between_statements(tmp_path):
    assert targets(
        tmp_path, "func Process(w Worker) { f := w.ExecuteJob // bind\n /* invoke */ f() }"
    ) == {"sample.go::Worker::ExecuteJob"}


def test_rust_comment_between_statements(tmp_path):
    assert rust(tmp_path, "let f = Worker::run; // bind\n /* invoke */ f(w);") == {
        "lib.rs::Worker::run"
    }


def test_go_nested_selector_is_not_a_bare_owner(tmp_path):
    assert not targets(
        tmp_path,
        "type Service struct{ w struct{ ExecuteJob func() } }\nfunc Process(s Service) { f := s.w.ExecuteJob; f() }",
    )


def test_go_parenthesized_value(tmp_path):
    assert targets(tmp_path, "func Process(w Worker) { f := ((w.ExecuteJob)); f() }") == {
        "sample.go::Worker::ExecuteJob"
    }


def test_go_first_binding(tmp_path):
    assert targets(tmp_path, "func Process(w Worker) { f, x := w.ExecuteJob, 1; f(); _ = x }") == {
        "sample.go::Worker::ExecuteJob"
    }


def test_go_second_binding(tmp_path):
    assert targets(
        tmp_path,
        "func Process(w Worker, o Other) { g, f := o.ExecuteJob, /* bind */ w.ExecuteJob; f(); _ = g }",
    ) == {"sample.go::Worker::ExecuteJob"}


def test_rust_mutable_value(tmp_path):
    assert rust(tmp_path, "let mut f = Worker::run; f(w);") == {"lib.rs::Worker::run"}


def test_go_multiple_results_are_not_individual_bindings(tmp_path):
    body = """
func pair(w Worker) (func(), int) { return w.ExecuteJob, 1 }
func Process(w Worker) { f, x := pair(w); f(); _ = x }
"""
    assert targets(tmp_path, body) == {"sample.go::pair"}


def test_go_missing_expression_list():
    from repowise.core.ingestion.parser.calls import _go_items

    assert _go_items(None) == []


def test_go_method_value_from_call_keeps_only_factory_edge(tmp_path):
    body = """
func factory() Worker { return Worker{} }
func Process() { f := factory().ExecuteJob; f() }
"""
    assert targets(tmp_path, body) == {"sample.go::factory"}


def test_go_method_value_owner_shadowed_by_same_declaration(tmp_path):
    body = """
func Process(w Worker, o Other) {
    {
        f, w := w.ExecuteJob, o
        f()
        _ = w
    }
}
"""
    assert not targets(tmp_path, body)
