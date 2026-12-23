"""Edits that change which files ``import p.*`` links, against a full build.

The edge depends on the importer's whole text and on what the package declares,
so an edit of either side has to reach it without an import line changing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_parity import PatchedRepo, parse_in_process

_IDLE = "int n = 1;"
_USE = "Object o = Rates.of();"
_COMMENT = "int n = 1; // Rates.of()"


def _java(body: str) -> dict[str, str]:
    return {
        "src/main/java/com/shop/Order.java": "package com.shop;\npublic class Order {}\n",
        "src/main/java/com/shop/Rates.java": (
            "package com.shop;\npublic class Rates {\n  public static Object of() { return null; }\n}\n"
        ),
        "src/main/java/app/Main.java": (
            "package app;\nimport com.shop.*;\nclass Main {\n"
            f"  Order order;\n  void go() {{\n    {body}\n  }}\n}}\n"
        ),
    }


def _kotlin(body: str) -> dict[str, str]:
    body = body.replace("int n", "val n").replace("Object o", "val o").replace(";", "")
    return {
        "src/main/kotlin/com/shop/Order.kt": "package com.shop\nclass Order\n",
        "src/main/kotlin/com/shop/Rates.kt": "package com.shop\nobject Rates {\n  fun of(): Any? = null\n}\n",
        "src/main/kotlin/app/Main.kt": (
            "package app\nimport com.shop.*\nclass Main {\n"
            f"  val order: Order? = null\n  fun go() {{\n    {body}\n  }}\n}}\n"
        ),
    }


_LANGUAGES = pytest.mark.parametrize("files", [_java, _kotlin], ids=["java", "kotlin"])


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _imported(repo: PatchedRepo) -> set[str]:
    """The stems of the files ``Main`` imports in the full graph."""
    return {
        Path(target).stem
        for (source, target), data in repo.full[1].items()
        if Path(source).stem == "Main" and dict(data).get("edge_type") == "imports"
    }


@_LANGUAGES
@pytest.mark.parametrize("before", [_IDLE, _COMMENT], ids=["unnamed", "in a comment"])
def test_a_body_that_starts_and_stops_naming_a_class_is_patched(
    tmp_path: Path, files, before: str
) -> None:
    repo = PatchedRepo(tmp_path, files(before))
    assert _imported(repo) == {"Order"}
    for body, imported in ((_USE, {"Order", "Rates"}), (before, {"Order"})):
        plan, wrong, _moved = repo.update(files(body))
        assert not wrong
        assert plan.eligible, plan.reason
        assert _imported(repo) == imported


@_LANGUAGES
def test_a_class_the_package_gains_renames_or_loses_reaches_its_importer(
    tmp_path: Path, files
) -> None:
    whole = files(_USE)
    rates = next(path for path in whole if "Rates" in path)
    without = {path: text for path, text in whole.items() if path != rates}
    renamed = {**whole, rates: whole[rates].replace("Rates", "Prices")}
    repo = PatchedRepo(tmp_path, without)
    assert _imported(repo) == {"Order"}
    for step, imported in (
        (whole, {"Order", "Rates"}),
        (renamed, {"Order"}),
        (whole, {"Order", "Rates"}),
        (without, {"Order"}),
    ):
        _plan, wrong, _moved = repo.update(step)
        assert not wrong
        assert _imported(repo) == imported
