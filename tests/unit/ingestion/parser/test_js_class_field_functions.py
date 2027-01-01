"""A JavaScript class field holding a function is a symbol.

TypeScript got this for ``public_field_definition`` in #2302. JavaScript's
grammar names the same member ``field_definition`` and its name ``property``,
so ``static create = (...) => {}`` in a ``.js`` class had no symbol, and calls
made inside it were not keyed to it.
"""

from __future__ import annotations

from repowise.core.ingestion.parser import ASTParser
from tests.unit.ingestion.parser._helpers import _make_file_info

SOURCE = b"""\
class Thing {
  static create = (name) => new Thing(name);
  handler = () => { return save(1); };
  named = function () { return 2; };
  unparenthesized = x => x;
  #hidden = () => 3;
  loader = async (id) => id;
  wrapped = ((evt) => track(evt));
  count = 0;
  items = [1, 2, 3];
}
"""


def _symbols(parser: ASTParser, path: str = "src/thing.js"):
    return parser.parse_file(_make_file_info(path, "javascript"), SOURCE)


def test_function_fields_are_methods_of_the_class(parser: ASTParser) -> None:
    members = {
        s.name: (s.kind, s.signature) for s in _symbols(parser).symbols if s.parent_name == "Thing"
    }
    assert members == {
        "create": ("method", "create(name)"),
        "handler": ("method", "handler()"),
        "named": ("method", "named()"),
        "unparenthesized": ("method", "unparenthesized(x)"),
        "#hidden": ("method", "#hidden()"),
        "loader": ("method", "loader(id)"),
        "wrapped": ("method", "wrapped(evt)"),
    }


def test_async_arrow_field_is_async(parser: ASTParser) -> None:
    loader = next(s for s in _symbols(parser).symbols if s.name == "loader")
    assert loader.is_async


def test_call_inside_a_field_function_is_keyed_to_it(parser: ASTParser) -> None:
    (call,) = [c for c in _symbols(parser).calls if c.target_name == "save"]
    assert call.caller_symbol_id == "src/thing.js::Thing::handler"


def test_call_inside_a_parenthesized_field_function_is_keyed_to_it(parser: ASTParser) -> None:
    (call,) = [c for c in _symbols(parser).calls if c.target_name == "track"]
    assert call.caller_symbol_id == "src/thing.js::Thing::wrapped"


def test_jsx_file_agrees(parser: ASTParser) -> None:
    names = {s.name for s in _symbols(parser, "src/thing.jsx").symbols}
    assert names == {s.name for s in _symbols(parser).symbols}
