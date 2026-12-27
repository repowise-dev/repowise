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


def test_map_value(tmp_path):
    assert targets(
        tmp_path,
        'func Process(m map[string]Worker) {\n w, ok := m["job"]\n if ok { w.ExecuteJob() }\n}',
    ) == {"sample.go::Worker::ExecuteJob"}


def test_pointer_in_if(tmp_path):
    assert targets(
        tmp_path, "func Process(m map[int]*Other) { if w, ok := m[0]; ok { w.ExecuteJob() } }"
    ) == {"sample.go::Other::ExecuteJob"}


def test_single_value(tmp_path):
    assert targets(tmp_path, "func Process(m map[int]Worker) { w := m[0]; w.ExecuteJob() }") == {
        "sample.go::Worker::ExecuteJob"
    }


def test_shadowed_map(tmp_path):
    assert not targets(
        tmp_path,
        "func Process(m map[int]Worker) { if true { m := unknown(); w, ok := m[0]; if ok { w.ExecuteJob() } } }",
    )


def test_no_guess_for_bool(tmp_path):
    assert not targets(
        tmp_path, "func Process(m map[int]Worker) { _, ok := m[0]; ok.ExecuteJob() }"
    )


def test_generic_parameter_does_not_name_package_type(tmp_path):
    assert not targets(
        tmp_path, "func Process[Worker any](m map[int]Worker) { w := m[0]; w.ExecuteJob() }"
    )


def test_multi_rhs_is_not_comma_ok(tmp_path):
    assert not targets(
        tmp_path,
        "func Process(m map[int]Worker) { w, _ := unknown(), m[0]; w.ExecuteJob() }",
    )
