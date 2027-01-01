"""Python calls through a dotted annotation, a package re-export, a classmethod.

Three shapes left a real call without a ``calls`` edge: a parameter annotated
``ops.DropIndexOp`` (quoted or not), ``util.warn()`` after ``from . import
util`` where ``util/__init__.py`` re-exports ``warn``, and a local holding
``ScriptDirectory.from_config(config)`` where the classmethod returns ``cls()``
with no return annotation. These pin the shapes end to end through the type
engine: an annotation naming no repo class stays untyped, and a shadowed
``cls`` types as the class it was rebound to — zero wrong edges is the bar.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_FILES = {
    "pyproject.toml": "[project]\nname = 'pkg'\n",
    "pkg/__init__.py": "",
    "pkg/ops.py": "class DropIndexOp:\n    def to_index(self):\n        return 1\n",
    "pkg/util/__init__.py": "from .messaging import warn\n",
    "pkg/util/messaging.py": "def warn(message):\n    return message\n",
    "pkg/script.py": (
        "class ScriptDirectory:\n"
        "    @classmethod\n"
        "    def from_config(cls, config):\n"
        "        return cls()\n"
        "\n"
        "    def run_env(self):\n"
        "        return 1\n"
    ),
}

_CALLER = "pkg/command.py::current"
_TO_INDEX = "pkg/ops.py::DropIndexOp::to_index"
_WARN = "pkg/util/messaging.py::warn"
_RUN_ENV = "pkg/script.py::ScriptDirectory::run_env"


def _calls(
    repo: Path, caller_source: str, overrides: dict[str, str] | None = None
) -> dict[tuple[str, str], tuple[str, float]]:
    files = {**_FILES, **(overrides or {}), "pkg/command.py": caller_source}
    for name, text in files.items():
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


@pytest.mark.parametrize(
    "annotation",
    ["ops.DropIndexOp", '"ops.DropIndexOp"', "'ops.DropIndexOp'"],
)
def test_a_dotted_annotation_types_a_parameter(tmp_path: Path, annotation: str) -> None:
    calls = _calls(
        tmp_path,
        f"from . import ops\n\n\ndef current(operation: {annotation}):\n"
        "    return operation.to_index()\n",
    )
    assert calls[(_CALLER, _TO_INDEX)] == ("type_engine", 0.93)


def test_a_capitalised_module_alias_annotation_types_a_parameter(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        "import pkg.ops as Ops\n\n\ndef current(operation: Ops.DropIndexOp):\n"
        "    return operation.to_index()\n",
    )
    assert (_CALLER, _TO_INDEX) in calls


def test_a_nested_class_annotation_types_a_parameter(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        "class Outer:\n    class Inner:\n        def to_index(self):\n            return 1\n"
        "\n\ndef current(operation: Outer.Inner):\n    return operation.to_index()\n",
    )
    assert (_CALLER, "pkg/command.py::Inner::to_index") in calls


def test_an_annotation_naming_no_repo_class_stays_untyped(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        "from . import ops\n\n\ndef current(operation: ops.MissingOp):\n"
        "    return operation.to_index()\n",
    )
    assert (_CALLER, _TO_INDEX) not in calls


def test_a_rebound_annotation_head_stays_untyped(tmp_path: Path) -> None:
    """``ops`` rebound at module scope is no longer the imported module."""
    calls = _calls(
        tmp_path,
        "from . import ops\n\nops = object()\n\n\n"
        "def current(operation: ops.DropIndexOp):\n    return operation.to_index()\n",
    )
    assert (_CALLER, _TO_INDEX) not in calls


@pytest.mark.parametrize(
    "caller_source",
    [
        "from . import util\n\n\ndef current():\n    return util.warn('x')\n",
        "from pkg import util\n\n\ndef current():\n    return util.warn('x')\n",
        "from pkg import util as helpers\n\n\ndef current():\n    return helpers.warn('x')\n",
        "import pkg.util as util\n\n\ndef current():\n    return util.warn('x')\n",
        "import pkg.util\n\n\ndef current():\n    return pkg.util.warn('x')\n",
    ],
)
def test_a_module_call_follows_an_init_reexport(tmp_path: Path, caller_source: str) -> None:
    calls = _calls(tmp_path, caller_source)
    assert (_CALLER, _WARN) in calls


def test_a_parameter_named_like_the_module_shadows_the_reexport(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        "from . import util\n\n\ndef current(util):\n    return util.warn('x')\n",
    )
    assert (_CALLER, _WARN) not in calls


def test_a_classmethod_returning_cls_types_its_result(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        "from .script import ScriptDirectory\n\n\ndef current(config):\n"
        "    script = ScriptDirectory.from_config(config)\n    return script.run_env()\n",
    )
    assert calls[(_CALLER, _RUN_ENV)] == ("type_engine", 0.93)


def test_a_classmethod_returning_only_cls_under_another_name(tmp_path: Path) -> None:
    script = (
        _FILES["pkg/script.py"]
        .replace("(cls, config)", "(klass, config)")
        .replace("return cls()", "return klass()")
    )
    calls = _calls(
        tmp_path,
        "from .script import ScriptDirectory\n\n\ndef current(config):\n"
        "    script = ScriptDirectory.from_config(config)\n    return script.run_env()\n",
        {"pkg/script.py": script},
    )
    assert (_CALLER, _RUN_ENV) in calls


def test_a_shadowed_renamed_cls_types_as_the_shadowing_class(tmp_path: Path) -> None:
    script = (
        "class Other:\n"
        "    def run_env(self):\n"
        "        return 2\n"
        "\n"
        "\n"
        "class ScriptDirectory:\n"
        "    @classmethod\n"
        "    def from_config(klass, config):\n"
        "        klass = Other\n"
        "        return klass()\n"
        "\n"
        "    def run_env(self):\n"
        "        return 1\n"
    )
    calls = _calls(
        tmp_path,
        "from .script import ScriptDirectory\n\n\ndef current(config):\n"
        "    script = ScriptDirectory.from_config(config)\n    return script.run_env()\n",
        {"pkg/script.py": script},
    )
    # The receiver is rebound to ``Other`` before the return, so the result
    # is an ``Other``: the edge must name it, not the declaring class.
    assert (_CALLER, _RUN_ENV) not in calls
    assert (_CALLER, "pkg/script.py::Other::run_env") in calls


def test_a_classmethod_with_mixed_returns_still_types_its_result(tmp_path: Path) -> None:
    script = (
        "class ScriptDirectory:\n"
        "    @classmethod\n"
        "    def from_config(cls, config):\n"
        "        if config:\n"
        "            return cls()\n"
        "        return None\n"
        "\n"
        "    def run_env(self):\n"
        "        return 1\n"
    )
    calls = _calls(
        tmp_path,
        "from .script import ScriptDirectory\n\n\ndef current(config):\n"
        "    script = ScriptDirectory.from_config(config)\n    return script.run_env()\n",
        {"pkg/script.py": script},
    )
    # One path returns ``cls()``, the other ``None``: a ``run_env`` call can
    # only land on the class, so the edge is real.
    assert (_CALLER, _RUN_ENV) in calls


def test_a_shadowed_cls_types_as_the_shadowing_class(tmp_path: Path) -> None:
    script = (
        "class Other:\n"
        "    def run_env(self):\n"
        "        return 2\n"
        "\n"
        "\n"
        "class ScriptDirectory:\n"
        "    @classmethod\n"
        "    def from_config(cls, config):\n"
        "        cls = Other\n"
        "        return cls()\n"
        "\n"
        "    def run_env(self):\n"
        "        return 1\n"
    )
    calls = _calls(
        tmp_path,
        "from .script import ScriptDirectory\n\n\ndef current(config):\n"
        "    script = ScriptDirectory.from_config(config)\n    return script.run_env()\n",
        {"pkg/script.py": script},
    )
    # The receiver is rebound to ``Other`` before the return, so the result
    # is an ``Other``: the edge must name it, not the declaring class.
    assert (_CALLER, _RUN_ENV) not in calls
    assert (_CALLER, "pkg/script.py::Other::run_env") in calls
