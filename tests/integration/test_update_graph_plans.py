"""A plan follows what it reads of other files: their calls, imports, subclasses and labels.

Each case has a file with a plan that nobody edits, and commits elsewhere that move it.
After each update the stored plans equal those of a fresh index.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from repowise.core.analysis.health import engine
from repowise.core.workspace.update.repo import update_single_repo_index
from repowise.core.workspace.update.state import get_head_commit
from tests.integration.test_update_moved_bars import (
    _UPDATE,
    _does_not_parse,
    _long,
    _Repo,
    _shown,
    _uses,
)
from tests.integration.test_update_plan_values import _WORKING_TREE, _of_plans, _updated


def _plans(store: Path, kind: str) -> dict[str, dict]:
    """The open plans of *kind*, by the file each is kept in."""
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        rows = db.execute(
            "SELECT file_path, plan_json, blast_radius_json, source_biomarker"
            " FROM refactoring_suggestions WHERE refactoring_type = ? AND status = 'open'",
            (kind,),
        )
        return {
            path: {"plan": json.loads(plan), "blast": json.loads(blast), "source": source}
            for path, plan, blast, source in rows
        }


def _different(store: Path, fresh: Path) -> list:
    """The plans that differ, and the brain methods: one says why its function has no plan."""

    def refusals(at: Path) -> list:
        with closing(sqlite3.connect(at / "wiki.db")) as db:
            return db.execute(
                "SELECT file_path, function_name, details_json FROM health_findings"
                " WHERE biomarker_type = 'brain_method' AND status = 'open' ORDER BY 1, 2"
            ).fetchall()

    assert refusals(store) == refusals(fresh)
    return _of_plans(store, fresh)


def _steps(repo: _Repo, steps: tuple[dict, ...], before_commit: bool):
    """The store after each commit of *steps*, equal to a fresh index."""
    for files in steps:
        if before_commit:
            repo.write(files)
            _updated(repo, _WORKING_TREE)
            repo.commit({})
        else:
            repo.commit(files)
        store = _updated(repo, _UPDATE)
        different = _different(store, repo.fresh())
        assert not different, _shown(different)
        yield store


_ORDERS = pytest.mark.parametrize(
    "before_commit", [False, True], ids=["commit", "working-tree-first"]
)


@_ORDERS
def test_a_cycle_plan_follows_the_imports_of_its_files(tmp_path, monkeypatch, before_commit):
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(
        {
            "app/__init__.py": "",
            "app/a.py": "from app.b import b\n\n\ndef a():\n    return b()\n",
            "app/b.py": "from app.c import c\n\n\ndef b():\n    return c()\n",
            "app/c.py": "def c():\n    return 1\n",
        }
    )
    assert not _plans(repo.init(), "break_cycle")
    back = "from app.a import a\n\n\ndef c():\n    return a\n"
    kept = [
        _plans(store, "break_cycle")
        for store in _steps(
            repo,
            (
                {"app/c.py": back},
                {"app/c.py": back.replace("import a\n", "import a, b\n")},
                {"app/c.py": "def c():\n    return 2\n"},
                {"app/c.py": back},
                {"app/c.py": None},
            ),
            before_commit,
        )
    ]
    assert [list(plans) for plans in kept] == [["app/a.py"], ["app/a.py"], [], ["app/a.py"], []]


def test_a_plan_stays_while_a_file_of_its_cycle_does_not_parse(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(
        {
            "app/__init__.py": "",
            "app/a.py": "from app.b import b\n\n\ndef a():\n    return b()\n",
            "app/b.py": "from app.c import c\n\n\ndef b():\n    return c()\n",
            "app/c.py": "from app.a import a\n\n\ndef c():\n    return a\n",
            "app/more.py": "A = 0\n",
        }
    )
    assert list(_plans(repo.init(), "break_cycle")) == ["app/a.py"]
    with monkeypatch.context() as patched:
        _does_not_parse(patched, "app/b.py")
        repo.commit({"app/more.py": "A = 1\n"})
        assert list(_plans(repo.run(repo.path, _UPDATE), "break_cycle")) == ["app/a.py"]
    (store,) = _steps(repo, ({"app/more.py": "A = 2\n"},), before_commit=False)
    assert list(_plans(store, "break_cycle")) == ["app/a.py"]


def test_a_cycle_that_ended_while_another_file_never_parses_goes_with_the_re_score(
    tmp_path, monkeypatch
) -> None:
    """No unchanged file is judged by a graph that lacks rows, and the weekly re-score ends that."""
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(
        {
            "app/__init__.py": "",
            "app/a.py": "from app.b import b\n\n\ndef a():\n    return b()\n",
            "app/b.py": "from app.c import c\n\n\ndef b():\n    return c()\n",
            "app/c.py": "from app.a import a\n\n\ndef c():\n    return a\n",
            "app/more.py": "def more():\n    return 1\n",
            "app/uses.py": "from app.more import more\n\n\ndef uses():\n    return more()\n",
        }
    )
    assert list(_plans(repo.init(), "break_cycle")) == ["app/a.py"]
    _does_not_parse(monkeypatch, "app/more.py")
    repo.commit({"app/c.py": "def c():\n    return 1\n"})
    assert list(_plans(repo.run(repo.path, _UPDATE), "break_cycle")) == ["app/a.py"]
    path = repo.path / ".repowise" / "state.json"
    state = json.loads(path.read_text("utf-8"))
    path.write_text(json.dumps({**state, "last_full_rescore_at": 0}), "utf-8")
    repo.commit({"app/c.py": "def c():\n    return 2\n"})
    assert not _plans(repo.run(repo.path, _UPDATE), "break_cycle")


def _part(name: str, other: str) -> str:
    """Six functions of one subject that call each other and one function elsewhere."""
    first = f"def {name}_0(row):\n    return {other}(row)\n\n\n"
    rest = "".join(
        f"def {name}_{i}(row):\n"
        + "".join(f"    row = row + {i * n}\n" for n in range(26))
        + f"    {other}(row)\n    return {name}_{i - 1}(row)\n\n\n"
        for i in range(1, 7)
    )
    return first + rest


_SPLIT = "shop/everything.py"


@_ORDERS
def test_a_split_plan_follows_its_users_and_the_modules_it_calls(
    tmp_path, monkeypatch, before_commit
):
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(
        {
            "shop/__init__.py": "",
            "tax/__init__.py": "",
            "mail/__init__.py": "",
            "tax/rate.py": "def rate(row):\n    return row\n",
            "mail/send.py": "def send(row):\n    return row\n",
            _SPLIT: "from mail.send import send\nfrom tax.rate import rate\n\n\n"
            + _part("ab", "rate")
            + _part("cd", "send"),
            **_uses("one", "ab_1", range(1)),
        }
    )
    assert list(_plans(repo.init(), "split_file")) == [_SPLIT]
    user = "from shop.everything import ab_2\n\n\ndef go(row):\n    return ab_2(row)\n"
    # A folder of new files that use the callee: its community and label change.
    folder = {
        f"tax/part_{i}.py": (
            "from tax.rate import rate\n"
            + (f"from tax.part_{i - 1} import part_{i - 1}\n" if i else "")
            + f"\n\ndef part_{i}(row):\n    return rate(row)\n"
        )
        for i in range(8)
    }
    users = [
        _plans(store, "split_file")[_SPLIT]["blast"]["dependent_files"]
        for store in _steps(
            repo,
            (
                {"uses/new.py": user},
                folder,
                {"uses/new.py": "READY = 1\n"},
                {"tax/rate.py": "def other(row):\n    return row\n"},
                dict.fromkeys(folder),
            ),
            before_commit,
        )
    ]
    assert users == [["uses/new.py"], ["uses/new.py"], [], [], []]


_METHODS = "".join(
    f"    def {part}_{i}(self, row):\n        self.{part}_a = row\n"
    + "".join(f"        self.{part}_b += self.{part}_a * {n}\n" for n in range(24))
    + f"        return self.{part}_b\n\n"
    for part in ("price", "letter")
    for i in range(4)
)
_WIDE = (
    "class Shop:\n    def __init__(self):\n"
    "        self.price_a = self.price_b = 0\n        self.letter_a = self.letter_b = 0\n\n"
    + _METHODS
)


@_ORDERS
def test_a_class_plan_follows_the_subclasses_and_users_of_the_class(
    tmp_path, monkeypatch, before_commit
):
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({"shop/__init__.py": "", "shop/shop.py": _WIDE, "shop/sub.py": "READY = 1\n"})
    assert list(_plans(repo.init(), "extract_class")) == ["shop/shop.py"]
    user = "from shop.shop import Shop\n\n\ndef open_shop():\n    return Shop()\n"
    subclass = "from shop.shop import Shop\n\n\nclass Small(Shop):\n    pass\n"
    seen = [
        [plan["blast"]["dependents_count"] for plan in _plans(store, "extract_class").values()]
        for store in _steps(
            repo,
            ({"shop/sub.py": user}, {"shop/sub.py": subclass}, {"shop/sub.py": user}),
            before_commit,
        )
    ]
    assert seen == [[1], [], [1]]


_ENVY = (
    "from shop.customer import Customer\n\n\nclass Report:\n"
    "    def show(self, customer: Customer) -> str:\n"
    "        first = customer.first_name()\n        last = customer.last_name()\n"
    "        city = customer.city()\n        return first + last + city\n"
)


def _customer(*names: str) -> str:
    return "class Customer:\n" + "\n".join(
        f"    def {name}(self) -> str:\n        return '{name}'\n" for name in names
    )


@_ORDERS
def test_a_move_plan_follows_the_class_it_names(tmp_path, monkeypatch, before_commit):
    repo = _Repo(tmp_path, monkeypatch)
    small = _customer("first_name", "last_name", "city")
    large = _customer("first_name", "last_name", "city", *(f"part_{i}" for i in range(20)))
    repo.commit(
        {"shop/__init__.py": "", "shop/customer.py": small, "shop/report.py": _ENVY}
    )
    assert list(_plans(repo.init(), "move_method")) == ["shop/report.py"]
    caller = (
        "from shop.report import Report\n\n\n"
        "def show(customer):\n    return Report().show(customer)\n"
    )
    kept = [
        [plan["blast"]["callers"] for plan in _plans(store, "move_method").values()]
        for store in _steps(
            repo,
            (
                {"shop/customer.py": large},
                {"shop/customer.py": small + "\n\nREADY = 1\n"},
                {"shop/page.py": caller},
            ),
            before_commit,
        )
    ]
    assert kept == [[], [0], [1]]


def _fills_a_record(name: str) -> str:
    """As long and branched as ``_long``, and only a list of fields: no part is worth a name."""
    args = [f"a{i}" for i in range(12)]
    body = "".join(
        f"    if {arg} > {i}:\n"
        + "".join(f"        row['{arg}_{n}'] = {arg} * {n}\n" for n in range(6))
        for i, arg in enumerate(args)
    )
    return f"def {name}({', '.join(args)}):\n    row = {{}}\n{body}    return row\n"


def test_a_method_plan_follows_the_users_that_make_its_function_central(tmp_path, monkeypatch):
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(
        {
            "rules/__init__.py": "",
            "uses/__init__.py": "",
            "rules/taxes.py": _long("tax"),
            "rules/record.py": _fills_a_record("fill"),
            **_uses("taxes", "tax", range(2)),
            **_uses("record", "fill", range(2)),
        }
    )
    assert list(_plans(repo.init(), "extract_method")) == ["rules/taxes.py"]
    more = _uses("taxes", "tax", range(2, 8)) | _uses("record", "fill", range(2, 8))
    for store in _steps(repo, (more, dict.fromkeys(more), more), False):
        central = store
    with closing(sqlite3.connect(central / "wiki.db")) as db:
        (details,) = db.execute(
            "SELECT details_json FROM health_findings WHERE file_path = 'rules/record.py'"
            " AND biomarker_type = 'brain_method' AND status = 'open'"
        ).fetchone()
    assert "extract_method_refused" in json.loads(details)


_SIDES = ("price", "letter")
_PART = (
    "namespace Shop;\n\npublic partial class Till\n{\n"
    + "".join(f"    private int {side}A;\n    private int {side}B;\n" for side in _SIDES)
    + "".join(
        f"\n    public int {side.title()}{i}(int row)\n    {{\n        {side}A = row;\n"
        + "".join(f"        {side}B += {side}A * {n};\n" for n in range(24))
        + f"        return {side}B;\n    }}\n"
        for side in _SIDES
        for i in range(4)
    )
    + "}\n"
)


@_ORDERS
def test_a_class_plan_goes_when_another_file_declares_a_part(tmp_path, monkeypatch, before_commit):
    repo = _Repo(tmp_path, monkeypatch)
    project = '<Project Sdk="Microsoft.NET.Sdk">\n</Project>\n'
    repo.commit({"Shop.csproj": project, "Till.cs": _PART})
    assert list(_plans(repo.init(), "extract_class")) == ["Till.cs"]
    other = "namespace Shop;\n\npublic partial class Till\n{\n    public int Extra() => 1;\n}\n"
    kept = [
        list(_plans(store, "extract_class"))
        for store in _steps(repo, ({"Till.More.cs": other}, {"Till.More.cs": None}), before_commit)
    ]
    assert kept == [[], ["Till.cs"]]


def test_a_class_plan_goes_when_a_generated_file_declares_a_part(tmp_path, monkeypatch) -> None:
    """The graph holds no generated file, so none of its nodes or edges moves."""
    repo = _Repo(tmp_path, monkeypatch)
    project = '<Project Sdk="Microsoft.NET.Sdk">\n</Project>\n'
    repo.commit({"Shop.csproj": project, "Till.cs": _PART, "use.py": "A = 1\n"})
    assert list(_plans(repo.init(), "extract_class")) == ["Till.cs"]
    part = "namespace Shop;\n\npublic partial class Till\n{\n    public int Extra() => 1;\n}\n"
    kept = [
        list(_plans(store, "extract_class"))
        for store in _steps(
            repo,
            (
                {"Till.Designer.cs": part, "use.py": "\nA = 1\n"},
                {"Till.Designer.cs": None, "use.py": "A = 1\n"},
            ),
            before_commit=False,
        )
    ]
    assert kept == [[], ["Till.cs"]]


def test_a_cycle_plan_moves_with_the_first_file_of_its_cycle(tmp_path, monkeypatch) -> None:
    """Neither the file that keeps the plan now nor the one that kept it is edited."""
    repo = _Repo(tmp_path, monkeypatch)
    two = "from app.b import b\n\n\ndef c():\n    return b\n"
    repo.commit(
        {
            "app/__init__.py": "",
            "app/a.py": "from app.b import b\n\n\ndef a():\n    return b()\n",
            "app/b.py": "from app.c import c\n\n\ndef b():\n    return c()\n",
            "app/c.py": two,
        }
    )
    assert list(_plans(repo.init(), "break_cycle")) == ["app/b.py"]
    three = "from app.a import a\n\n\ndef c():\n    return a\n"
    steps = _steps(repo, ({"app/c.py": three}, {"app/c.py": two}), before_commit=False)
    kept = [list(_plans(store, "break_cycle")) for store in steps]
    assert kept == [["app/a.py"], ["app/b.py"]]


_SUBCLASS = "from shop.shop import Shop\n\n\nclass Small(Shop):\n    pass\n"


def test_a_class_plan_comes_back_after_a_workspace_update_scored_every_file(
    tmp_path, monkeypatch
) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({"shop/__init__.py": "", "shop/shop.py": _WIDE, "shop/sub.py": "READY = 1\n"})
    store = repo.init()
    assert list(_plans(store, "extract_class")) == ["shop/shop.py"]
    repo.commit({"shop/sub.py": _SUBCLASS})
    updated = asyncio.run(update_single_repo_index(repo.path, rescore_health=True))
    assert updated.health_rescored
    assert not _plans(store, "extract_class")
    # What the workspace pass does after each repository.
    state = store / "state.json"
    head = get_head_commit(repo.path)
    state.write_text(
        json.dumps({**json.loads(state.read_text("utf-8")), "last_sync_commit": head}), "utf-8"
    )
    (store,) = _steps(repo, ({"shop/sub.py": "READY = 1\n"},), before_commit=False)
    assert list(_plans(store, "extract_class")) == ["shop/shop.py"]


def _cpp(word: str) -> str:
    methods = "".join(
        f"  int {name}{i}(int row) {{\n    this->{name}A = row;\n"
        + "".join(f"    this->{name}B += this->{name}A * {n};\n" for n in range(24))
        + f"    return this->{name}B;\n  }}\n"
        for name in ("price", "letter")
        for i in range(4)
    )
    fields = "  int priceA;\n  int priceB;\n  int letterA;\n  int letterB;\n"
    return f"#pragma once\n{word} Shop {{\n public:\n{methods}{fields}}};\n"


@pytest.mark.parametrize("word", ["class", "struct"])
def test_a_plan_of_a_cpp_type_goes_when_another_file_extends_it(tmp_path, monkeypatch, word) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({"shop.hpp": _cpp(word), "sub.hpp": "#pragma once\nint ready();\n"})
    assert list(_plans(repo.init(), "extract_class")) == ["shop.hpp"]
    small = f'#pragma once\n#include "shop.hpp"\n{word} Small : public Shop {{\n public:\n  int x;\n}};\n'
    (store,) = _steps(repo, ({"sub.hpp": small},), before_commit=False)
    assert not _plans(store, "extract_class")


def test_only_the_edited_file_is_read_again_when_no_link_moved(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({"shop/__init__.py": "", "shop/shop.py": _WIDE, "shop/sub.py": _SUBCLASS})
    repo.init()
    read: list[str] = []
    real = engine.graph_reads
    monkeypatch.setattr(
        engine, "graph_reads", lambda ctx, *args: read.append(ctx.file_path) or real(ctx, *args)
    )
    seen = []
    for files, plans in (
        ({"shop/sub.py": "\n\n" + _SUBCLASS}, []),
        ({"shop/sub.py": "READY = 1\n"}, ["shop/shop.py"]),
        ({"shop/sub.py": "\n\nREADY = 1\n"}, ["shop/shop.py"]),
    ):
        repo.commit(files)
        read.clear()
        store = _updated(repo, _UPDATE)
        seen.append(sorted(read))
        assert list(_plans(store, "extract_class")) == plans
        different = _different(store, repo.fresh())
        assert not different, _shown(different)
    every = ["shop/__init__.py", "shop/shop.py", "shop/sub.py"]
    assert seen == [["shop/sub.py"], every, ["shop/sub.py"]]
