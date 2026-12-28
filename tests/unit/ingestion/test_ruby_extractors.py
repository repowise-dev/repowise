"""Unit tests for Ruby heritage, mixins, bindings, and constant captures."""

from __future__ import annotations

from datetime import datetime

import pytest

from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser


def _file(path: str = "foo.rb") -> FileInfo:
    return FileInfo(
        path=path,
        abs_path=f"/tmp/{path}",
        language="ruby",
        size_bytes=100,
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )


@pytest.fixture(scope="module")
def parser() -> ASTParser:
    return ASTParser()


class TestRubyHeritage:
    def test_class_extends(self, parser: ASTParser) -> None:
        src = b"class Foo < Base\nend\n"
        result = parser.parse_file(_file(), src)
        parents = {r.parent_name for r in result.heritage}
        assert "Base" in parents

    def test_include_mixin(self, parser: ASTParser) -> None:
        # Avoid stdlib names (Comparable/Enumerable) — those are filtered as
        # builtin parents. Use custom modules.
        src = b"class Foo\n  include Loggable\n  extend Cacheable\nend\n"
        result = parser.parse_file(_file(), src)
        parents = {r.parent_name for r in result.heritage}
        assert "Loggable" in parents
        assert "Cacheable" in parents


class TestRubyConstants:
    def test_top_level_constant_captured(self, parser: ASTParser) -> None:
        src = b"MAX_RETRIES = 3\nDEFAULT = :foo\n"
        result = parser.parse_file(_file(), src)
        names = {s.name for s in result.symbols}
        assert "MAX_RETRIES" in names
        assert "DEFAULT" in names


class TestRubyCompactNamespaces:
    """``class Api::UsersController`` and ``module A::B`` are symbols of their own."""

    def test_compact_class_has_a_symbol_its_members_belong_to(self, parser: ASTParser) -> None:
        src = (
            b"class Api::UsersController < ApplicationController\n"
            b"  MAX = 5\n"
            b"  def index; end\n"
            b"end\n"
        )
        result = parser.parse_file(_file(), src)
        by_id = {s.id: s for s in result.symbols}
        cls = by_id["foo.rb::Api::UsersController"]
        assert (cls.kind, cls.name, cls.parent_name) == ("class", "UsersController", "Api")
        # The id its methods and constants already name as their parent.
        assert by_id["foo.rb::Api::UsersController::index"].parent_name == "Api::UsersController"
        assert by_id["foo.rb::Api::UsersController::MAX"].parent_name == "Api::UsersController"
        assert [(h.child_name, h.parent_name, h.kind) for h in result.heritage] == [
            ("UsersController", "ApplicationController", "extends")
        ]

    def test_compact_module_and_deeper_paths(self, parser: ASTParser) -> None:
        src = b"module A::B\n  def self.x; end\nend\nclass A::B::C\n  def y; end\nend\n"
        result = parser.parse_file(_file(), src)
        kinds = {s.id: (s.kind, s.parent_name) for s in result.symbols}
        assert kinds["foo.rb::A::B"] == ("module", "A")
        assert kinds["foo.rb::A::B::C"] == ("class", "A::B")
        assert kinds["foo.rb::A::B::C::y"] == ("method", "A::B::C")

    def test_plain_and_nested_ids_are_unchanged(self, parser: ASTParser) -> None:
        src = b"module Api\n  class Foo < Bar\n    class Inner; end\n  end\nend\nclass Top; end\n"
        result = parser.parse_file(_file(), src)
        ids = {s.id for s in result.symbols}
        assert ids == {"foo.rb::Api", "foo.rb::Api::Foo", "foo.rb::Foo::Inner", "foo.rb::Top"}


class TestRubyImports:
    def test_require_statements(self, parser: ASTParser) -> None:
        src = b"require 'json'\nrequire_relative './helper'\n"
        result = parser.parse_file(_file(), src)
        modules = [imp.module_path for imp in result.imports]
        assert "json" in modules
        assert "./helper" in modules


def test_same_line_mention_keeps_the_mixin_origin() -> None:
    """``Foo.setup; include Foo`` on one line: the mixin reference survives the dedup."""
    from datetime import datetime

    from repowise.core.ingestion.models import FileInfo
    from repowise.core.ingestion.parser import ASTParser

    src = b"class Widget; Tracking.setup; include Tracking; end\n"
    info = FileInfo(
        path="app/models/widget.rb",
        abs_path="app/models/widget.rb",
        language="ruby",
        size_bytes=len(src),
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    refs = ASTParser().parse_file(info, src).type_refs
    origins = {r.origin for r in refs if r.type_name == "Tracking"}
    assert origins == {"constant", "mixin"}
