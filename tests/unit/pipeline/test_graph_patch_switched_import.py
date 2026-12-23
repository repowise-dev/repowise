"""An import that takes a name from elsewhere reaches the files typed through it.

``hold.py`` declares ``pt: Item`` and only its import of ``Item`` is edited, so
no letter of a declaration changes. ``use.py`` calls ``h.pt.run()`` and spells
neither the class nor the import, yet that call moves. Each switch is also undone.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.pipeline.incremental.written_imports import declared_through, imports_spelled
from tests.unit._graph_parity import PatchedRepo, parse_in_process

_ITEM = "class Item:\n    def run(self):\n        return 1\n\nclass Other:\n    def run(self):\n        return 2\n"
_USE = "from hold import Holder\n\ndef use(h: Holder):\n    h.pt.run()\n"
_REPO = {
    "pkg/__init__.py": "",
    "pkg/v1/__init__.py": "",
    "pkg/v2/__init__.py": "",
    "pkg/v1/util.py": _ITEM,
    "pkg/v2/util.py": _ITEM,
    "use.py": _USE,
    # The share of files a patch may reach is of the whole repository.
    **{
        f"pad{i}.py": f"def p{i}():\n    return q{i}()\n\ndef q{i}():\n    return 1\n"
        for i in range(30)
    },
}


def _hold(line: str, declares: str = "    pt: Item") -> str:
    return f"{line}\n\nclass Holder:\n{declares}\n"


_FIELD_SET = "    def __init__(self):\n        self.pt = Item()"

#: ``{case: (files beside the repository's, the edited file, its text after)}``
_CASES: dict[str, tuple[dict[str, str], str, str]] = {
    "plain": (
        {"hold.py": _hold("from pkg.v1.util import Item")},
        "hold.py",
        _hold("from pkg.v2.util import Item"),
    ),
    "alias": (
        {"hold.py": _hold("from pkg.v1.util import Item as It", "    pt: It")},
        "hold.py",
        _hold("from pkg.v2.util import Item as It", "    pt: It"),
    ),
    "another name under the same alias": (
        {"hold.py": _hold("from pkg.v1.util import Item as It", "    pt: It")},
        "hold.py",
        _hold("from pkg.v1.util import Other as It", "    pt: It"),
    ),
    "a field its constructor sets": (
        {"hold.py": _hold("from pkg.v1.util import Item", _FIELD_SET)},
        "hold.py",
        _hold("from pkg.v2.util import Item", _FIELD_SET),
    ),
    "relative": (
        {
            "pkg/v1/hold.py": _hold("from .util import Item"),
            "use.py": _USE.replace("from hold", "from pkg.v1.hold"),
        },
        "pkg/v1/hold.py",
        _hold("from ..v2.util import Item"),
    ),
    "star": (
        {
            "hold.py": "from pkg.v1.util import *\n\ninst = Item()\n",
            "use.py": "from hold import inst\n\ndef use():\n    inst.run()\n",
        },
        "hold.py",
        "from pkg.v2.util import *\n\ninst = Item()\n",
    ),
    "re-export": (
        {
            "pkg/v1/__init__.py": "from .util import Item\n",
            "hold.py": _hold("from pkg.v1 import Item"),
        },
        "pkg/v1/__init__.py",
        "from pkg.v2.util import Item\n",
    ),
    "re-export by star": (
        {
            "pkg/v1/__init__.py": "from .util import *\n",
            "hold.py": _hold("from pkg.v1 import Item"),
        },
        "pkg/v1/__init__.py",
        "from pkg.v2.util import *\n",
    ),
    "re-export through two packages": (
        {
            "pkg/__init__.py": "from .v1 import Item\n",
            "pkg/v1/__init__.py": "from .util import Item\n",
            "hold.py": _hold("from pkg import Item"),
        },
        "pkg/v1/__init__.py",
        "from pkg.v2.util import Item\n",
    ),
}

_TS_REPO = {
    "v1/util.ts": "export class Item { run() { return 1 } }\n",
    "v2/util.ts": "export class Item { run() { return 1 } }\n",
    "index.ts": "export { Item } from './v1/util'\n",
    "hold.ts": "import { Item } from './v1/util'\nexport class Holder {\n  pt: Item = new Item()\n}\n",
    "use.ts": "import { Holder } from './hold'\nexport function use(h: Holder) { h.pt.run() }\n",
    **{
        f"pad{i}.ts": f"export function p{i}() {{ return q{i}() }}\nfunction q{i}() {{ return 1 }}\n"
        for i in range(30)
    },
}


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


@pytest.mark.parametrize("case", _CASES)
def test_a_switched_import_patches_to_the_full_graph(case: str, tmp_path: Path) -> None:
    beside, edited, after = _CASES[case]
    before = {**_REPO, **beside}
    repo = PatchedRepo(tmp_path, before)
    for step, files in (("edit", {**before, edited: after}), ("undo", before)):
        plan, wrong, moved = repo.update(files)
        assert not wrong, (step, plan.reason, plan.scope, wrong)
        assert "use.py" in moved, step
        assert plan.eligible, (step, plan.reason)


@pytest.mark.parametrize("edited", ["hold.ts", "index.ts"])
def test_a_switched_typescript_import_patches_to_the_full_graph(
    edited: str, tmp_path: Path
) -> None:
    before = dict(_TS_REPO)
    if edited == "index.ts":
        before["hold.ts"] = before["hold.ts"].replace("./v1/util", "./index")
    repo = PatchedRepo(tmp_path, before)
    for files in ({**before, edited: before[edited].replace("v1/", "v2/")}, before):
        plan, wrong, moved = repo.update(files)
        assert not wrong, (plan.scope, wrong)
        assert "use.ts" in moved
        assert plan.eligible, plan.reason


@pytest.mark.parametrize("name", ["Item", "$Item", "$", "_"])
def test_a_name_is_read_whole_from_a_written_type(name: str) -> None:
    binding = SimpleNamespace(local_name=name, exported_name=name)
    imports = [SimpleNamespace(module_path="./util", bindings=[binding])]
    assert imports_spelled(f"pt: {name}.Kind", imports) == (f"./util:{name}",)
    assert imports_spelled(f"pt: a{name}", imports) == ()

    parsed = SimpleNamespace(symbols=[], heritage=[])
    recorded = {"Holder": {"pt": f"util.{name}"}}
    assert declared_through([], [name], parsed, recorded) == {"pt"}


def test_an_import_no_declaration_uses_reaches_no_other_file(tmp_path: Path) -> None:
    before = {**_REPO, "hold.py": _hold("from pkg.v1.util import Item")}
    repo = PatchedRepo(tmp_path, before)
    after = "import os\nfrom pkg.v2 import util\n" + before["hold.py"]
    plan, wrong, _ = repo.update({**before, "hold.py": after})
    assert not wrong
    assert plan.scope == ("hold.py",)


def test_a_switched_include_patches_to_the_full_graph(tmp_path: Path) -> None:
    item = "#pragma once\nstruct Item {\n  void run() {}\n};\n"
    hold = '#pragma once\n#include "v1/item.h"\nstruct Holder {\n  int n;\n};\n'
    before = {
        "v1/item.h": item,
        "v2/item.h": item,
        "hold.h": hold,
        "use.cpp": '#include "hold.h"\nvoid use(Holder& h) {\n  Item item;\n  item.run();\n}\n',
        **{
            f"pad{i}.cpp": f"static void q{i}() {{}}\nvoid p{i}() {{\n  q{i}();\n}}\n"
            for i in range(30)
        },
    }
    repo = PatchedRepo(tmp_path, before)
    for files in ({**before, "hold.h": hold.replace("v1/", "v2/")}, before):
        _, wrong, moved = repo.update(files)
        assert not wrong
        assert "use.cpp" in moved
