"""A config file no library can parse fails one way: as that library's own parse error."""

from __future__ import annotations

import ast
import json
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import pytest
import yaml
from structlog.testing import capture_logs

from repowise.core import config_text
from repowise.core.analysis.decisions.manifest import (
    ManifestConflictError,
    load_manifest,
    manifest_path,
)
from repowise.core.analysis.health.coverage.apex import parse_apex
from repowise.core.analysis.security.dismissals import dismissals_path, read_dismissals
from repowise.core.config_text import (
    MAX_DEPTH,
    load_json,
    load_toml,
    load_xml,
    load_yaml,
    load_yaml_all,
)
from repowise.core.ingestion.external_systems.cmake import parse_cmake_file_api_reply
from repowise.core.pyparse import parse_python, symtable_python
from repowise.core.workspace.extractors.base import ScanContext
from repowise.core.workspace.extractors.openapi import OpenApiExtractor
from repowise.core.workspace.extractors.topic.dapr import DaprSubscriptionDialect

_DIGITS = "9" * 6000


@pytest.fixture(autouse=True)
def _nothing_named_yet() -> None:
    config_text._named.clear()


@pytest.mark.parametrize(
    ("load", "text", "error"),
    [
        (load_json, "[" * 120_000, json.JSONDecodeError),
        (load_json, '{"a":' * 200 + "1" + "}" * 200, json.JSONDecodeError),
        (load_json, f'{{"a": {_DIGITS}}}', json.JSONDecodeError),
        (load_toml, "a = " + "[" * 5000 + "]" * 5000, tomllib.TOMLDecodeError),
        (load_toml, "a = " + "[" * 150 + "]" * 150, tomllib.TOMLDecodeError),
        (load_toml, f"a = {_DIGITS}", tomllib.TOMLDecodeError),
        (load_yaml, "a: " + "[" * 5000 + "]" * 5000, yaml.YAMLError),
        (load_yaml, "a: &a [*a]", yaml.YAMLError),
        (load_yaml, "a: 2024-13-45", yaml.YAMLError),
        (load_yaml, f"a: {_DIGITS}", yaml.YAMLError),
        (load_yaml_all, "a: 1\n---\na: 2024-13-45", yaml.YAMLError),
        (load_xml, b'<?xml version="1.0" encoding="nope"?><a/>', ET.ParseError),
    ],
    ids=[
        "json-unclosed-nesting",
        "json-nesting-the-parser-takes",
        "json-number",
        "toml-nesting",
        "toml-nesting-the-parser-takes",
        "toml-number",
        "yaml-nesting",
        "yaml-alias-of-itself",
        "yaml-date",
        "yaml-number",
        "yaml-date-in-the-second-document",
        "xml-encoding",
    ],
)
def test_a_file_past_a_limit_raises_the_librarys_error_and_is_named(
    load: Callable[..., Any], text: Any, error: type[Exception]
) -> None:
    absolute = Path("m/file").absolute()
    with capture_logs() as logs:
        for source in (absolute, "m/file"):  # two readers, two spellings
            with pytest.raises(error):
                load(text, source)
    assert [(line["event"], line["path"]) for line in logs] == [
        ("config_file_skipped", absolute.as_posix())
    ]


@pytest.mark.parametrize("load", [load_json, load_yaml])
def test_a_malformed_file_and_a_deep_real_one_behave_as_before(load: Callable[..., Any]) -> None:
    deep = "[" * MAX_DEPTH + "]" * MAX_DEPTH
    with capture_logs() as logs:
        assert load(deep, "deep") == json.loads(deep)
        with pytest.raises((json.JSONDecodeError, yaml.YAMLError)):
            load('{"a": ', "broken")
    assert logs == []


def test_each_document_and_each_file_counts_on_its_own() -> None:
    deep = "[" * MAX_DEPTH + "]" * MAX_DEPTH
    assert len(load_yaml_all(f"{deep}\n---\n{deep}", "two")) == 2
    with capture_logs() as logs:
        for name in ("package.json", "apps/shop/package.json"):
            with pytest.raises(json.JSONDecodeError):
                load_json(f'{{"a": {_DIGITS}}}', name)
    assert [line["path"] for line in logs] == ["package.json", "apps/shop/package.json"]


def test_the_log_does_not_quote_the_value_a_parser_refused() -> None:
    with capture_logs() as logs, pytest.raises(yaml.YAMLError) as raised:
        load_yaml("lead: !!int alice@example.com", "teams.yml")
    assert "alice" not in f"{logs}{raised.value}"
    assert [line["path"] for line in logs] == ["teams.yml"]


def test_aliases_that_multiply_do_not_multiply_the_work() -> None:
    lines = ["a0: &a0 [x]"]
    lines += [f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 9)}]" for i in range(1, 40)]
    assert len(load_yaml("\n".join(lines), "f")) == 40


@pytest.mark.parametrize("source", ["x = 1\0", "x = '\ud800'"], ids=["nul", "surrogate"])
def test_python_no_parser_reads_is_a_syntax_error(source: str) -> None:
    for parse in (parse_python, symtable_python):
        with pytest.raises(SyntaxError):
            parse(source)
    assert isinstance(parse_python("x = 1"), ast.Module)


@pytest.mark.parametrize("error", [ValueError, RecursionError, MemoryError])
def test_python_nested_past_the_parser_is_a_syntax_error(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    """How deep that is, and what is raised, depends on the platform and the Python version."""

    def give_up(*_: object, **__: object) -> None:
        raise error

    monkeypatch.setattr("ast.parse", give_up)
    monkeypatch.setattr("symtable.symtable", give_up)
    for parse in (parse_python, symtable_python):
        with pytest.raises(SyntaxError):
            parse("x")


def test_a_cmake_reply_no_library_loads_leaves_the_other_targets(tmp_path: Path) -> None:
    reply = tmp_path / "build" / ".cmake" / "api" / "v1" / "reply"
    reply.mkdir(parents=True)
    (reply / "target-app.json").write_text('{"name": "app", "type": "EXECUTABLE"}')
    (reply / "target-bad.json").write_text(f'{{"x": {_DIGITS}}}')
    (reply / "target-list.json").write_text("[]")
    assert [t.name for t in parse_cmake_file_api_reply(tmp_path) or []] == ["app"]


@pytest.mark.parametrize("example", ["2024-02-30", _DIGITS])
def test_a_dapr_manifest_no_library_loads_names_no_topic(example: str) -> None:
    text = f"apiVersion: dapr.io/v1alpha1\nkind: Subscription\nx: {example}\n"
    assert DaprSubscriptionDialect().extract(ScanContext("r", "s.yaml", ".yaml", text)) == []


def test_an_apex_report_nested_past_reading_covers_nothing() -> None:
    assert parse_apex("[" * 120_000).files == []


def test_nesting_inside_an_ordered_map_counts() -> None:
    with pytest.raises(yaml.YAMLError):
        load_yaml("!!omap [{a: " + "[" * 101 + "]" * 101 + "}]", "f")


@pytest.mark.parametrize(
    ("load", "text"),
    [
        (load_json, '{"a": "b"}'),
        (load_toml, 'a = "b"'),
        (load_yaml, "a: b"),
        (lambda text, source: load_yaml_all(text, source)[0], "a: b"),
        (lambda text, source: {"a": load_xml(text, source).text}, "<a>b</a>"),
    ],
    ids=["json", "toml", "yaml", "yaml-all", "xml"],
)
def test_a_byte_order_mark_is_skipped(load: Callable[[str, str], Any], text: str) -> None:
    assert load(f"\ufeff{text}", "f") == {"a": "b"}


def test_a_team_file_that_is_not_utf8_reads_as_invalid(tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    dismissals_path(tmp_path).write_bytes(b"\xff")
    manifest_path(tmp_path).write_bytes(b"\xff")
    assert read_dismissals(tmp_path) == []
    with pytest.raises(ManifestConflictError):
        load_manifest(tmp_path)


@pytest.mark.parametrize("example", ["2024-02-30", _DIGITS])
def test_an_openapi_document_no_library_loads_leaves_the_others(
    tmp_path: Path, example: str
) -> None:
    good = "openapi: 3.0.0\npaths:\n  /orders:\n    get: {responses: {'200': {description: ok}}}\n"
    for folder, text in (("a", f"openapi: 3.0.0\nx-date: {example}\npaths: {{}}\n"), ("b", good)):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "openapi.yaml").write_text(text, encoding="utf-8")
    stats: dict[str, int] = {}
    found = OpenApiExtractor().extract(tmp_path, "repo", stats=stats)
    assert [c.file_path for c in found] == ["b/openapi.yaml"]
    assert stats["openapi_documents_unresolved"] == 1
