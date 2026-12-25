from __future__ import annotations

import pytest

from repowise.core.ingestion.parser import ASTParser
from tests.unit.ingestion.parser._helpers import _make_file_info


@pytest.mark.parametrize(
    ("path", "language", "source", "outer", "inner", "receiver"),
    [
        (
            "Example.java",
            "java",
            b"class Example { void use(Service service) { service.factory(1).run(); } }",
            "run",
            "factory",
            "service",
        ),
        (
            "example.cpp",
            "cpp",
            b"void use(Service service) { service.factory(1).run(); }",
            "run",
            "factory",
            "service",
        ),
        (
            "Example.cs",
            "csharp",
            b"class Example { void Use(Service service) { service.Factory(1).Run(); } }",
            "Run",
            "Factory",
            "service",
        ),
        (
            "example.ts",
            "typescript",
            b"function use(service: Service) { service.factory(1).run(); }",
            "run",
            "factory",
            "service",
        ),
    ],
)
def test_chained_call_carries_structural_inner_call(
    parser: ASTParser,
    path: str,
    language: str,
    source: bytes,
    outer: str,
    inner: str,
    receiver: str,
) -> None:
    parsed = parser.parse_file(_make_file_info(path, language), source)
    call = next(
        c for c in parsed.calls if c.target_name == outer and getattr(c, "receiver_call", None)
    )

    assert call.receiver_name is None
    assert call.receiver_call is not None
    assert call.receiver_call.target_name == inner
    assert call.receiver_call.receiver_name == receiver
    assert call.receiver_call.argument_count == 1


@pytest.mark.parametrize(
    ("receiver", "expected"),
    [
        ("new Foo()", "Foo"),
        ("new Foo<String>()", "Foo"),
        ("((Foo) x)", "Foo"),
        ("this.field", "field"),
        ("a.b", "a.b"),
        ("this.a.b", "this.a.b"),
        ("Outer.Inner", "Outer.Inner"),
        ("new p.Foo()", None),
        ("X.CONST", None),
        ("Outer.this", None),
    ],
)
def test_a_java_inner_call_keeps_the_receiver_it_has_outside_a_chain(
    receiver: str, expected: str | None
) -> None:
    source = f"class Example {{ void use() {{ {receiver}.factory(1).run(); }} }}"
    parsed = ASTParser().parse_file(_make_file_info("Example.java", "java"), source.encode())

    chained = next(call for call in parsed.calls if call.target_name == "run")
    alone = next(call for call in parsed.calls if call.target_name == "factory")
    assert chained.receiver_call is not None
    assert chained.receiver_call.receiver_name == expected
    assert alone.receiver_name == expected
