"""A run of blank lines is read once: no blank line starts a match of its own.

Counted, not timed: a pattern that can start at each blank line above its text
reads the rest of the run again from each, so the work grows with the square.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from repowise.core.analysis.health.complexity.deprecation import _MARKER_RE
from repowise.core.generation.concept_tree.vocabulary import _SOURCE_PROSE
from repowise.core.generation.onboarding.slots import _NEXT_LINE
from repowise.core.ingestion.dynamic_hints.c import _iter_func_defs, _scan_source
from repowise.core.ingestion.external_systems.bazel import _KWARG_RE, _RULE_CALL_RE
from repowise.core.ingestion.framework_edges.jakarta import _JAKARTA_INJECT_FIELD_RE
from repowise.core.ingestion.framework_edges.salesforce_metadata import _CCI_NS_RE
from repowise.core.ingestion.framework_edges.spring import (
    _JAVA_FINAL_FIELD_RE,
    _SPRING_BEAN_METHOD_RE,
)
from repowise.core.ingestion.framework_routes import (
    _ASPNET_GROUP_RE,
    _ASPNET_MAP_RE,
    _GO_ROUTE_RE,
    _JAXRS_TYPE_RE,
)
from repowise.core.ingestion.resolvers.dotnet.namespace_map import _TYPE_DECL_RE
from repowise.core.ingestion.traverser import _API_SPEC_VERSION_KEY, _is_api_contract
from repowise.core.workspace.extractors.topic import csharp_events
from repowise.core.workspace.java_queries import _HISTORY_TABLE_RE, _IMPORT_RE
from repowise.core.workspace.service_names.dockerfile import _ENV_RE, _FROM_RE, _START_RE
from repowise.core.workspace.service_names.k8s_workload import _KIND_RE
from repowise.core.workspace.service_names.spring import _PROPERTY_RE
from repowise.core.workspace.service_names.spring_gateway import _PROPERTY_RE as _GATEWAY_RE

_LINES = [
    (_API_SPEC_VERSION_KEY, b"openapi: 3.1.0"),
    (_ENV_RE, "ENV A=b"),
    (_FROM_RE, "FROM python:3.12 AS base"),
    (_START_RE, 'CMD ["serve"]'),
    (_KIND_RE, "kind: Deployment"),
    (_PROPERTY_RE, "spring.application.name=orders"),
    (_GATEWAY_RE, "spring.cloud.gateway.routes[0].uri=lb://orders"),
    (_IMPORT_RE, "import java.util.List;"),
    (_RULE_CALL_RE, "cc_library("),
    (_KWARG_RE, "name = "),
    (_MARKER_RE, "// Deprecated: use b"),
    (_JAVA_FINAL_FIELD_RE, "private final Orders orders;"),
    (_JAXRS_TYPE_RE, "public class Orders"),
    (_TYPE_DECL_RE, "public sealed class Orders"),
    (_SOURCE_PROSE[".py"], '"""Orders."""'),
]


@pytest.mark.parametrize(("pattern", "line"), _LINES, ids=[str(n) for _, n in _LINES])
def test_only_the_line_itself_starts_a_match(pattern: re.Pattern, line: str | bytes) -> None:
    blank = b"\n" * 20 if isinstance(line, bytes) else "\n" * 20
    text = blank + line
    assert [i for i in range(len(blank) + 1) if pattern.match(text, i)] == [len(blank)]
    found = pattern.search(text)
    assert found is not None and found.start() == len(blank)


@pytest.mark.parametrize(
    ("pattern", "call"),
    [
        (_ASPNET_MAP_RE, 'orders.MapGet("/a", List)'),
        (_ASPNET_GROUP_RE, 'orders = app.MapGroup("/v1")'),
        (_GO_ROUTE_RE, 'orders.GET("/a", list)'),
    ],
)
def test_a_route_call_starts_only_at_the_front_of_its_receiver(pattern: re.Pattern, call: str) -> None:
    assert [i for i in range(len(call)) if pattern.match(call, i)] == [0]


@pytest.mark.parametrize("pattern", [_ASPNET_MAP_RE, _GO_ROUTE_RE])
def test_a_route_call_on_its_own_line_starts_only_at_the_front_of_the_blanks(
    pattern: re.Pattern,
) -> None:
    head = ")" + "\n" * 20
    call = '.MapGet("/a", List)' if pattern is _ASPNET_MAP_RE else '.GET("/a", list)'
    assert [i for i in range(len(head) + 1) if pattern.match(head + call, i)] == [1]


@pytest.mark.parametrize(
    "text",
    ["openapi: 3.1.0\n", '{\n  "openapi": "3.0.0"\n}', '{ "swagger": "2.0" }', "\r\n\r\nopenapi: 3.1.0"],
)
def test_an_api_spec_is_known_by_its_version_key(tmp_path: Path, text: str) -> None:
    spec = tmp_path / "openapi.yaml"
    spec.write_bytes(text.encode())
    assert _is_api_contract(spec, "yaml")
    spec.write_bytes(b"\n" * 20 + b"openapi-generator: x\n")
    assert not _is_api_contract(spec, "yaml")


def test_modifiers_and_blank_lines_between_an_annotation_and_its_member_are_read() -> None:
    assert _JAKARTA_INJECT_FIELD_RE.search("@Inject\n\n  private\n final Orders<A> orders;")[1] == "Orders"
    assert _SPRING_BEAN_METHOD_RE.search("@Bean\n\n  public static\n Orders orders(")[1] == "Orders"
    declared = csharp_events._TYPE_DECL_RE.search("record Paid<T>\n (int Id)\n : Event<T> , IPaid\n{")
    assert (declared["name"], declared["bases"]) == ("Paid", "Event<T> , IPaid")


def test_a_c_definition_is_read_from_the_first_line_of_its_head() -> None:
    text = "#include <a.h>\n\n\nstatic int\nhandle(int a) { a++;\n}\nvoid *skipped(void) { ; }\nint\nrun (void)\n{ }\n"
    assert [name for _, name in _iter_func_defs(text)] == ["handle", "run"]
    assert _scan_source(text, "a.c", source_file=True)[0] == [["handle", False], ["run", True]]


def test_an_earlier_next_line_is_replaced_with_the_blank_lines_above_it() -> None:
    assert _NEXT_LINE.sub("\n", "a\n\n\nNext: **b**\n") == "a\n"


@pytest.mark.parametrize("blank", ["\n", "   \n", "\t\t\n", "\n\n \t\n", "  "])
def test_a_key_under_a_blank_line_or_an_indent_is_read(blank: str) -> None:
    assert _CCI_NS_RE.search(f"project:\n{blank}namespace: acme")[1] == "acme"
    assert _HISTORY_TABLE_RE.search(f"flyway:\n{blank}table: history")


def test_a_key_on_line_two_under_an_empty_first_line_is_read() -> None:
    assert _CCI_NS_RE.search("\nnamespace: acme")[1] == "acme"
    assert _HISTORY_TABLE_RE.search("\nflyway:\n\ntable: history")


def test_a_key_at_the_margin_right_under_another_is_not_read() -> None:
    assert not _CCI_NS_RE.search("project:\nnamespace: acme")
    assert not _HISTORY_TABLE_RE.search("flyway:\ntable: history")
