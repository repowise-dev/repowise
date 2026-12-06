"""``Class.method()`` on a class imported through package re-exports.

``from pkg import Ref`` where ``pkg/__init__.py`` re-exports ``Ref`` from a
submodule: the bare ``Ref(...)`` followed the import to the declaring file at
0.90, but ``Ref.keyword(...)`` fell to the repo-wide ``(class, method)`` match
at 0.75, since the merged-import view holds only the imported file's own
methods. The method call now takes the class the import binds.
"""

from __future__ import annotations

from pathlib import Path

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
        "from sq.core.parser import Ref\n\n\n"
        "def build(Ref):\n    return Ref.keyword('select')\n",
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
