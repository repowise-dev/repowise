"""External package markers have no local directory."""

from tests.unit.ingestion.test_chained_receiver_calls import _edges


def test_standard_library_does_not_bind_to_module_root(tmp_path):
    files = {
        "client.go": (
            "go",
            'package sample\nimport "strings"\nfunc Build(){ strings.Join(nil, "") }',
        ),
        "local.go": ("go", "package sample\nfunc Join() {}"),
    }
    assert not _edges(tmp_path, files, {"client.go": {"strings": "external:strings"}})


def test_real_root_package_is_still_visible(tmp_path):
    files = {
        "client/use.go": (
            "go",
            'package client\nimport "example.org/sample"\nfunc Build(){ sample.Join() }',
        ),
        "main.go": ("go", "package sample\nfunc Main() {}"),
        "local.go": ("go", "package sample\nfunc Join() {}"),
    }
    edges = _edges(tmp_path, files, {"client/use.go": {"example.org/sample": "main.go"}})
    assert {(a, b) for a, b, _, _ in edges} == {("client/use.go::Build", "local.go::Join")}
