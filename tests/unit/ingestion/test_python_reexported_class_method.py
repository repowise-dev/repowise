"""``Class.method()`` on a class imported through package re-exports.

``from pkg import Ref`` where ``pkg/__init__.py`` re-exports ``Ref`` from a
submodule: the bare ``Ref(...)`` followed the import to the declaring file at
0.90, but ``Ref.keyword(...)`` fell to the repo-wide ``(class, method)`` match
at 0.75, since the merged-import view holds only the imported file's own
methods. The method call now takes the class the import binds.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_BASE = """\
class BaseGrammar:
    def simple(self):
        return 1


class Ref(BaseGrammar):
    def __init__(self, name):
        self.name = name

    @classmethod
    def keyword(cls, word):
        return cls(word)
"""

_FILES = {
    "pyproject.toml": "[project]\nname = 'sq'\n",
    "src/sq/__init__.py": "",
    "src/sq/core/__init__.py": "",
    "src/sq/core/parser/__init__.py": "from sq.core.parser.grammar import Ref\n",
    "src/sq/core/parser/grammar/__init__.py": "from .base import Ref\n",
    "src/sq/core/parser/grammar/base.py": _BASE,
}

_BASE_FILE = "src/sq/core/parser/grammar/base.py"


def _calls(repo: Path, caller_source: str) -> dict[tuple[str, str], tuple[str, float]]:
    for name, text in {**_FILES, "src/sq/dialects/ansi.py": caller_source}.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    parser = ASTParser()
    builder = GraphBuilder(repo_path=repo)
    for fi in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return {
        (u, v): (d.get("resolution_origin"), d.get("confidence"))
        for u, v, d in builder.build().edges(data=True)
        if d.get("edge_type") == "calls"
    }


def test_a_classmethod_call_takes_the_import_binding(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        "from sq.core.parser import Ref\n\n\ndef build():\n    return Ref.keyword('select')\n",
    )
    assert calls[("src/sq/dialects/ansi.py::build", f"{_BASE_FILE}::Ref::keyword")] == (
        "receiver_import",
        0.88,
    )


def test_an_inherited_method_is_found_on_the_bound_class(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        "from sq.core.parser import Ref\n\n\ndef build(r):\n    return Ref.simple(r)\n",
    )
    assert calls[("src/sq/dialects/ansi.py::build", f"{_BASE_FILE}::BaseGrammar::simple")] == (
        "receiver_import",
        0.88,
    )


def test_a_class_the_file_does_not_import_stays_repo_wide(tmp_path: Path) -> None:
    """Control: no import binds ``Ref``, so only the repo-wide pair match answers."""
    calls = _calls(tmp_path, "def build():\n    return Ref.keyword('select')\n")
    assert calls[("src/sq/dialects/ansi.py::build", f"{_BASE_FILE}::Ref::keyword")] == (
        "receiver_global",
        0.75,
    )


def test_a_class_imported_under_another_name(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        "from sq.core.parser.grammar import Ref as Reference\n\n\n"
        "def build():\n    return Reference.keyword('select')\n",
    )
    assert calls[("src/sq/dialects/ansi.py::build", f"{_BASE_FILE}::Ref::keyword")] == (
        "receiver_import",
        0.88,
    )


def test_a_parameter_named_like_the_class_shadows_the_import(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        "from sq.core.parser import Ref\n\n\ndef build(Ref):\n    return Ref.keyword('select')\n",
    )
    edge = calls.get(("src/sq/dialects/ansi.py::build", f"{_BASE_FILE}::Ref::keyword"))
    assert edge is None or edge[0] != "receiver_import"


def test_a_local_named_like_the_class_shadows_the_import(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        "from sq.core.parser import Ref\n\n\n"
        "def build(o):\n    Ref = o.get()\n    return Ref.keyword('select')\n",
    )
    edge = calls.get(("src/sq/dialects/ansi.py::build", f"{_BASE_FILE}::Ref::keyword"))
    assert edge is None or edge[0] != "receiver_import"


def _pkg_calls(repo: Path, files: dict[str, str]) -> dict[tuple[str, str], tuple[str, float]]:
    base = {
        "pyproject.toml": "[project]\nname = 'pkg'\n",
        "pkg/__init__.py": "",
        "pkg/util/__init__.py": "from .messaging import warn\n",
        "pkg/util/messaging.py": "def warn(msg):\n    return msg\n",
        "pkg/script.py": (
            "class ScriptDirectory:\n"
            "    @classmethod\n"
            "    def from_config(cls, config):\n"
            "        return cls()\n\n"
            "    @classmethod\n"
            "    def maybe_from_config(cls, config):\n"
            "        if not config:\n"
            "            return None\n"
            "        return cls()\n\n"
            "    @classmethod\n"
            "    def shadowed_cls(cls, config):\n"
            "        cls = config\n"
            "        return cls()\n\n"
            "    def run_env(self):\n"
            "        return 1\n"
        ),
    }
    for name, text in {**base, **files}.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    parser = ASTParser()
    builder = GraphBuilder(repo_path=repo)
    for fi in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return {
        (u, v): (d.get("resolution_origin"), d.get("confidence"))
        for u, v, d in builder.build().edges(data=True)
        if d.get("edge_type") == "calls"
    }


def test_dotted_and_quoted_dotted_annotations_type_parameter(tmp_path: Path) -> None:
    calls = _pkg_calls(
        tmp_path,
        {
            "pkg/ops.py": (
                "from pkg import script\n"
                "import pkg.script\n\n"
                "def use_imported(s: script.ScriptDirectory):\n"
                "    s.run_env()\n\n"
                "def use_quoted(s: 'pkg.script.ScriptDirectory'):\n"
                "    s.run_env()\n"
            )
        },
    )
    assert calls[("pkg/ops.py::use_imported", "pkg/script.py::ScriptDirectory::run_env")] == (
        "receiver_typed_import",
        0.88,
    )
    assert calls[("pkg/ops.py::use_quoted", "pkg/script.py::ScriptDirectory::run_env")] == (
        "receiver_typed_import",
        0.88,
    )


def test_unimported_dotted_annotation_stays_untyped(tmp_path: Path) -> None:
    calls = _pkg_calls(
        tmp_path,
        {"pkg/ops.py": ("def use_unknown(s: missing.ScriptDirectory):\n    s.run_env()\n")},
    )
    assert ("pkg/ops.py::use_unknown", "pkg/script.py::ScriptDirectory::run_env") not in calls


def test_from_import_module_follows_init_reexport(tmp_path: Path) -> None:
    calls = _pkg_calls(
        tmp_path,
        {"pkg/ops.py": ("from . import util\n\ndef run():\n    util.warn('hi')\n")},
    )
    assert calls[("pkg/ops.py::run", "pkg/util/messaging.py::warn")] == (
        "module_alias",
        0.88,
    )


def test_classmethod_returning_only_cls_types_result(tmp_path: Path) -> None:
    calls = _pkg_calls(
        tmp_path,
        {
            "pkg/command.py": (
                "from pkg.script import ScriptDirectory\n\n"
                "def current(config):\n"
                "    s = ScriptDirectory.from_config(config)\n"
                "    s.run_env()\n"
            )
        },
    )
    assert calls[("pkg/command.py::current", "pkg/script.py::ScriptDirectory::run_env")] == (
        "receiver_typed_import",
        0.88,
    )


def test_classmethod_mixed_returns_and_shadowed_cls_stay_untyped(tmp_path: Path) -> None:
    calls = _pkg_calls(
        tmp_path,
        {
            "pkg/command.py": (
                "from pkg.script import ScriptDirectory\n\n"
                "def mixed(config):\n"
                "    s = ScriptDirectory.maybe_from_config(config)\n"
                "    s.run_env()\n\n"
                "def shadowed(config):\n"
                "    s = ScriptDirectory.shadowed_cls(config)\n"
                "    s.run_env()\n"
            )
        },
    )
    assert ("pkg/command.py::mixed", "pkg/script.py::ScriptDirectory::run_env") not in calls
    assert ("pkg/command.py::shadowed", "pkg/script.py::ScriptDirectory::run_env") not in calls


def test_a_classmethod_called_on_a_subclass_builds_the_subclass(tmp_path: Path) -> None:
    calls = _pkg_calls(
        tmp_path,
        {
            "pkg/shapes.py": (
                "class Base:\n"
                "    @classmethod\n"
                "    def create(cls):\n        return cls()\n\n"
                "    def draw(self):\n        return 1\n\n"
                "class Sub(Base):\n"
                "    def draw(self):\n        return 2\n"
            ),
            "pkg/paint.py": (
                "from pkg.shapes import Base, Sub\n\n"
                "def local():\n    s = Sub.create()\n    s.draw()\n\n"
                "def chained():\n    Sub.create().draw()\n\n"
                "def base():\n    b = Base.create()\n    b.draw()\n"
            ),
        },
    )
    drawn = {pair for pair in calls if pair[1].endswith("::draw")}
    assert drawn == {
        ("pkg/paint.py::local", "pkg/shapes.py::Sub::draw"),
        ("pkg/paint.py::chained", "pkg/shapes.py::Sub::draw"),
        ("pkg/paint.py::base", "pkg/shapes.py::Base::draw"),
    }


def test_a_dotted_annotation_can_name_a_nested_class(tmp_path: Path) -> None:
    calls = _pkg_calls(
        tmp_path,
        {
            "pkg/nested.py": (
                "class Outer:\n    class Inner:\n        def go(self):\n            return 1\n\n"
                "def same_file(x: Outer.Inner):\n    x.go()\n"
            ),
            "pkg/uses.py": (
                "from pkg.nested import Outer\n\ndef imported(x: Outer.Inner):\n    x.go()\n"
            ),
        },
    )
    went = {caller for caller, callee in calls if callee.endswith("::go")}
    assert went == {"pkg/nested.py::same_file", "pkg/uses.py::imported"}


@pytest.mark.parametrize(
    ("returned", "typed"),
    [
        ('cls("(")', True),
        ('cls("#", ")")  # built', True),
        ("cls(\n            1,\n        )", True),
        ('cls("(") if flag else None', False),
        ('cls("#") if flag else None', False),
        ("cls(\n            1,\n        ) if flag else None", False),
        ("cls(1).copy()", False),
    ],
)
def test_a_return_types_the_call_only_when_cls_call_is_all_of_it(
    tmp_path: Path, returned: str, typed: bool
) -> None:
    calls = _pkg_calls(
        tmp_path,
        {
            "pkg/shapes.py": (
                "class Shape:\n"
                "    @classmethod\n"
                f"    def make(cls, flag):\n        return {returned}\n\n"
                "    def draw(self):\n        return 1\n"
            ),
            "pkg/use.py": (
                "from pkg.shapes import Shape\n\n"
                "def go():\n    made = Shape.make(1)\n    made.draw()\n"
            ),
        },
    )
    assert (("pkg/use.py::go", "pkg/shapes.py::Shape::draw") in calls) is typed
