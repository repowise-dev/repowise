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


def test_promoted_method(tmp_path):
    assert targets(
        tmp_path, "type Service struct{ Worker }\nfunc Process(s Service) { s.ExecuteJob() }"
    ) == {"sample.go::Worker::ExecuteJob"}


def test_nested_pointer_embed(tmp_path):
    assert targets(
        tmp_path,
        "type Inner struct{ *Worker }\ntype Service struct{ Inner }\nfunc Process(s *Service) { s.ExecuteJob() }",
    ) == {"sample.go::Worker::ExecuteJob"}


def test_ambiguous(tmp_path):
    assert not targets(
        tmp_path, "type Service struct{ Worker; Other }\nfunc Process(s Service) { s.ExecuteJob() }"
    )


def test_field_hides_method(tmp_path):
    assert not targets(
        tmp_path,
        "type Service struct{ Worker; ExecuteJob func() }\nfunc Process(s Service) { s.ExecuteJob() }",
    )


def test_own_method_wins(tmp_path):
    assert targets(
        tmp_path,
        "type Service struct{ Worker }\nfunc (s Service) ExecuteJob() {}\nfunc Process(s Service) { s.ExecuteJob() }",
    ) == {"sample.go::Service::ExecuteJob"}


def test_same_method_through_two_embedding_paths_is_ambiguous(tmp_path):
    assert not targets(
        tmp_path,
        "type Left struct{ Worker }\ntype Right struct{ Worker }\n"
        "type Service struct{ Left; Right }\nfunc Process(s Service) { s.ExecuteJob() }",
    )


def test_shallower_path_wins_over_longer_one(tmp_path):
    assert targets(
        tmp_path,
        "type Left struct{ Worker }\ntype Service struct{ Worker; Left }\n"
        "func Process(s Service) { s.ExecuteJob() }",
    ) == {"sample.go::Worker::ExecuteJob"}
