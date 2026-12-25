"""An edit that moves a Java method between two nested classes of one name.

The method's id names only its own class, so it stays the same while the
classes that inherit the method change.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_parity import PatchedRepo, parse_in_process

_FOO = "      void foo() {}\n"


def _out(first: str, second: str, names: tuple[str, str] = ("Aa", "Bb")) -> str:
    bodies = "".join(
        f"  static class {name} {{\n    static class Builder {{\n{body}      int x;\n    }}\n  }}\n"
        for name, body in zip(names, (first, second), strict=True)
    )
    return f"package p;\nclass Out {{\n{bodies}}}\n"


def _heir(name: str) -> str:
    return (
        f"package p;\nclass {name}Kid extends Out.{name}.Builder {{\n  void go() {{ foo(); }}\n}}\n"
    )


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


@pytest.mark.parametrize(
    "edited", [_out("", _FOO), _out("", _FOO, ("Bb", "Aa"))], ids=["moved", "swapped"]
)
def test_a_method_that_changes_its_class_rebuilds(tmp_path: Path, edited: str) -> None:
    files = {
        "src/main/java/p/Out.java": _out(_FOO, ""),
        "src/main/java/p/AaKid.java": _heir("Aa"),
        "src/main/java/p/BbKid.java": _heir("Bb"),
    }
    repo = PatchedRepo(tmp_path, files)
    plan, wrong, _moved = repo.update({**files, "src/main/java/p/Out.java": edited})
    assert not wrong
    assert not plan.eligible


def test_a_body_edit_beside_two_such_classes_is_still_patched(tmp_path: Path) -> None:
    files = {
        "src/main/java/p/Out.java": _out(_FOO, ""),
        "src/main/java/p/AaKid.java": _heir("Aa"),
    }
    repo = PatchedRepo(tmp_path, files)
    longer = _out("      void foo() {\n        int y = 1;\n      }\n", "")
    plan, wrong, _moved = repo.update({**files, "src/main/java/p/Out.java": longer})
    assert not wrong
    assert plan.eligible, plan.reason
