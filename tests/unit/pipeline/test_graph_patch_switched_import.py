"""An import that takes a name from elsewhere reaches the files typed through it.

``hold.py`` declares ``pt: Item`` and only its import of ``Item`` is edited, so
no letter of a declaration changes. ``use.py`` calls ``h.pt.run()`` and spells
neither the class nor the import, yet that call moves. Each switch is also undone.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from repowise.core.pipeline.incremental import affected, resolution_cache
from repowise.core.pipeline.incremental.written_imports import declared_through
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
    "re-export through packages that import each other": (
        {
            "pkg/__init__.py": "from .v1 import Item\n",
            "pkg/v1/__init__.py": "import pkg\nfrom pkg import *\nfrom .util import Item\n",
            "hold.py": _hold("from pkg import Item"),
        },
        "pkg/v1/__init__.py",
        "import pkg\nfrom pkg import *\nfrom pkg.v2.util import Item\n",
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


def test_a_switched_import_of_a_file_nobody_imports_patches_to_the_full_graph(
    tmp_path: Path,
) -> None:
    alone = "from pkg.v1.util import Item\n\ndef use(a: Item):\n    a.run()\n"
    repo = PatchedRepo(tmp_path, {**_REPO, "use.py": "", "alone.py": alone})
    plan, wrong, _ = repo.update({**_REPO, "use.py": "", "alone.py": alone.replace("v1", "v2")})
    assert not wrong
    assert plan.scope == ("alone.py",)


class _Counted(list):
    walks = 0

    def __iter__(self) -> Iterator[Any]:
        type(self).walks += 1
        return super().__iter__()


def test_the_importers_of_a_plan_are_read_off_the_edges_once() -> None:
    imports, calls = {"edge_type": "imports"}, {"edge_type": "calls"}
    edges = [("a", "z", imports), ("b", "z", imports), ("b", "y", imports), ("c", "y", calls), ("d", "z", imports)]
    _Counted.walks = 0
    importers_of = affected._importer_lookup({"edges": _Counted(edges)}, {"a": "a", "b": "b", "c": "c"})
    assert importers_of([]) == set()
    assert _Counted.walks == 0
    importers_of(["z"]).clear()
    answers = [importers_of(["z"]), importers_of(["y"]), importers_of(["z", "y"]), importers_of(["nobody"])]
    assert answers == [{"a", "b"}, {"b"}, {"a", "b"}, set()]
    assert _Counted.walks == 1


def test_a_longer_chain_of_re_exports_walks_the_edges_no_more_often(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    expand = affected.expand_scope

    def counted(graph_builder: Any, plan: Any, *, seed: dict[str, Any], **rest: Any) -> Any:
        return expand(graph_builder, plan, seed={**seed, "edges": _Counted(seed["edges"])}, **rest)

    monkeypatch.setattr(affected, "expand_scope", counted)
    walks = []
    for length in (1, 8):
        chain = {f"step{i}.py": f"from step{i - 1} import Item\n" for i in range(1, length)}
        before = {
            **_REPO,
            "step0.py": "from pkg.v1.util import Item\n",
            **chain,
            "hold.py": _hold(f"from step{length - 1} import Item"),
        }
        repo = PatchedRepo(tmp_path / str(length), before)
        _Counted.walks = 0
        plan, wrong, moved = repo.update({**before, "step0.py": "from pkg.v2.util import Item\n"})
        assert not wrong
        assert "use.py" in moved
        assert plan.eligible, plan.reason
        walks.append(_Counted.walks)
    assert 0 < walks[0] == walks[1]


_PLAIN = _hold("from pkg.v1.util import Item")

#: ``{case: (hold.py before, hold.py after)}``, none of which moves a type.
_SAME_TYPES = {
    "an import no declaration uses": (_PLAIN, "import os\nfrom pkg.v2 import util\n" + _PLAIN),
    "a name added beside one in use": (_PLAIN, _PLAIN.replace("import Item", "import Item, Other")),
    "a package outside the repository": (
        _hold("from typing import Callable", "    cb: Callable"),
        _hold("from collections.abc import Callable", "    cb: Callable"),
    ),
    "a parameter named like the import": (
        _hold("import os", "    def run(self, util, *, Other=1):\n        return 1"),
        _hold(
            "import os\nfrom pkg.v1 import util\nfrom pkg.v1.util import Other",
            "    def run(self, util, *, Other=1):\n        return 1",
        ),
    ),
}


@pytest.mark.parametrize("case", _SAME_TYPES)
def test_an_import_that_moves_no_type_reaches_no_other_file(case: str, tmp_path: Path) -> None:
    before, after = _SAME_TYPES[case]
    repo = PatchedRepo(tmp_path, {**_REPO, "use.py": _USE + "    h.run()\n", "hold.py": before})
    plan, wrong, _ = repo.update({**_REPO, "use.py": _USE + "    h.run()\n", "hold.py": after})
    assert not wrong
    assert plan.eligible, plan.reason
    assert plan.scope == ("hold.py",)


def test_a_star_import_of_other_names_reaches_no_file_that_only_spells_them(tmp_path: Path) -> None:
    before = {**_REPO, "hold.py": _hold("import os", "    cb: os.PathLike")}
    repo = PatchedRepo(tmp_path, before)
    after = before["hold.py"].replace("import os\n", "import os\nfrom pkg.v1.util import *\n")
    plan, wrong, _ = repo.update({**before, "hold.py": after, "far.py": "cb = 1\n"})
    assert not wrong
    assert plan.eligible, plan.reason
    assert plan.scope == ("far.py", "hold.py")


def test_an_import_that_hides_a_repository_class_patches_to_the_full_graph(tmp_path: Path) -> None:
    before = {**_REPO, "hold.py": _PLAIN}
    repo = PatchedRepo(tmp_path, before)
    for files in ({**before, "hold.py": _PLAIN.replace("pkg.v1.util", "vendor")}, before):
        plan, wrong, moved = repo.update(files)
        assert not wrong, (plan.scope, wrong)
        assert "use.py" in moved
        assert plan.eligible, plan.reason


@pytest.mark.parametrize(
    ("language", "signature", "names", "members", "through"),
    [
        ("typescript", "run(pt: $Item): void", ["$Item"], [], True),
        ("typescript", "run(pt: $.Item): void", ["$"], [], True),
        ("typescript", "run(pt: a$): void", ["$"], [], False),
        ("typescript", "run(config, other?: string): void", ["config", "other"], [], False),
        ("typescript", "constructor(private config: Config)", ["config"], [], False),
        ("typescript", "constructor(private config: Config)", ["Config"], [], True),
        ("typescript", "const run = (config) => void", ["config"], [], False),
        ("typescript", "const run = wrap(config)", ["config"], [], True),
        ("typescript", "run<T extends (Item)>(a: T): void", ["Item"], [], True),
        (
            "python",
            "def run(self, config, *args, item: Item = None) -> Out",
            ["config", "item"],
            [],
            False,
        ),
        ("python", "def run(self, a: Callable[[Item], Out])", ["Item"], [], True),
        ("python", "def run(self, config) -> Out", ["Out"], [], True),
        ("python", "def run(self) -> mod.Item", [], ["Item"], True),
        ("rust", "fn run(config: Config)", ["config"], [], False),
        ("rust", "fn run(config: config::Config)", ["config"], [], True),
        ("java", "Item run(Item config)", ["Item"], [], True),
        ("java", "void run(Item)", ["Item"], [], True),
        ("go", "func run(util int) string", ["util"], [], False),
        ("go", "func run(a *util.Item) string", ["util"], [], True),
    ],
)
def test_only_a_written_type_goes_through_an_import(
    language: str, signature: str, names: list[str], members: list[str], through: bool
) -> None:
    parsed = SimpleNamespace(
        file_info=SimpleNamespace(language=language),
        symbols=[SimpleNamespace(name="run", kind="method", signature=signature)],
        heritage=[],
    )
    assert declared_through(names, members, parsed, {}) == ({"run"} if through else set())


def test_a_file_with_no_field_record_rebuilds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recorded = resolution_cache._text_record_for
    monkeypatch.setattr(
        resolution_cache,
        "_text_record_for",
        lambda parsed, *rest: (
            (None, None) if parsed.file_info.path == "hold.py" else recorded(parsed, *rest)
        ),
    )
    beside, edited, after = _CASES["re-export"]
    before = {**_REPO, **beside}
    plan, wrong, moved = PatchedRepo(tmp_path, before).update({**before, edited: after})
    assert not wrong
    assert "use.py" in moved
    assert not plan.eligible
    assert "no field record" in plan.reason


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


def test_a_switched_import_of_a_java_parent_moves_the_parent(tmp_path: Path) -> None:
    child = "package t;\nimport lib.Api;\nclass C implements Api {}\n"
    before = {
        "m/Api.java": "package m;\npublic interface Api {}\n",
        "t/C.java": child,
    }
    repo = PatchedRepo(tmp_path, before)
    for files, own in (({**before, "t/C.java": child.replace("lib", "m")}, True), (before, False)):
        _, wrong, _ = repo.update(files)
        assert not wrong
        assert (("t/C.java::C", "m/Api.java::Api") in repo.full[1]) is own
