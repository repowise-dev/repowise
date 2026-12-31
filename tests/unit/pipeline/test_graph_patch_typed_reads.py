"""An edit reaches the files whose typed calls rest on what it changed, and only those.

In a chain of calls the file at the end spells no name of the edit: the saved reads of
the last build are the only way to them (``ingestion/type_engine/stored_reads.py``).
"""

from __future__ import annotations

import pickle
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from repowise.core.ingestion.type_engine import engine, facts
from repowise.core.ingestion.type_engine.facts import Header, TypeDecl, unpack_header
from repowise.core.ingestion.type_engine.reads import ReadLog
from repowise.core.ingestion.type_engine.stored_reads import (
    READS_KEPT,
    changed_keys,
    pack_rows,
    unpack_rows,
)
from repowise.core.pipeline.incremental.resolution_cache import load_cache
from repowise.core.pipeline.incremental.surface import (
    SURFACE_PATCH_LANGUAGES,
    _changed_declarations,
)
from tests.unit._graph_edits import _files
from tests.unit._graph_parity import PatchedRepo, parse_in_process

_CHAIN = _files("""
=== app/__init__.py
=== app/types.py
class Foo:
    def run(self):
        return 1

class Bar:
    def run(self):
        return 2
=== app/types2.py
class Foo:
    def run(self):
        return 3
=== app/deep.py
from app.types import Bar
from app.types import Foo

LIMIT = Foo()

class Holder:
    def fill(self):
        self.item = Foo()

def deepest():
    made = Foo()
    return made
=== app/middle.py
from app import deep

def middle():
    return deep.deepest()

def limit():
    return deep.LIMIT

def held():
    return deep.Holder().item
=== app/near.py
from app import middle

def near():
    return middle.middle()

def nearest_limit():
    return middle.limit()

def nearest_held():
    return middle.held()
=== app/use.py
from app.near import near, nearest_held, nearest_limit

def use():
    near().run()

def use_limit():
    nearest_limit().run()

def use_held():
    nearest_held().run()
=== app/apart.py
def apart(text):
    return text
""")

_MISSES = _files("""
=== app/__init__.py
=== app/base.py
class Base:
    def save(self):
        return 1
=== app/mixin.py
class Mixin:
    pass
=== app/child.py
from app.base import Base
from app.mixin import Mixin

class Child(Mixin, Base):
    pass
=== app/first.py
def ping():
    return 1
=== app/second.py
def pong():
    return 2
=== app/both.py
from app.first import *
from app.second import *
=== app/pkg/__init__.py
=== app/use.py
from app import pkg
from app.both import ping
from app.child import Child

def use_child():
    Child().save()

def use_star():
    ping()

def use_package():
    pkg.extra.shout()

def use_missing():
    pkg.late()
""")


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _check(
    tmp_path: Path, files: dict[str, str], edits: dict[str, str], moves: str = "app/use.py"
) -> set[str]:
    """The files the update redid, once it equals the full build and patched."""
    repo = PatchedRepo(tmp_path, files)
    plan, wrong, moved = repo.update({**files, **edits})
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    assert moves in moved, "the edit must move a file it does not touch"
    return set(plan.scope)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param("made = Foo()", "made = Bar()", id="what a function returns"),
        pytest.param("LIMIT = Foo()", "LIMIT = Bar()", id="what a module name holds"),
        pytest.param("self.item = Foo()", "self.item = Bar()", id="what a method assigns"),
        pytest.param("types import Foo", "types2 import Foo", id="where a name is imported from"),
    ],
)
def test_an_edit_reaches_a_caller_three_files_away(tmp_path: Path, old: str, new: str) -> None:
    edited = {"app/deep.py": _CHAIN["app/deep.py"].replace(old, new)}
    assert "app/apart.py" not in _check(tmp_path, _CHAIN, edited)


@pytest.mark.parametrize(
    "edits",
    [
        pytest.param(
            {"app/mixin.py": "class Mixin:\n    def save(self):\n        return 3\n"},
            id="a nearer class declares the method",
        ),
        pytest.param(
            {"app/second.py": _MISSES["app/second.py"] + "\ndef ping():\n    return 3\n"},
            id="a later star import binds the name",
        ),
        pytest.param({"app/pkg/extra.py": "def shout():\n    return 1\n"}, id="a package gains a module"),
        pytest.param(
            {"app/pkg/__init__.py": "def late():\n    return 1\n"}, id="a package declares the name"
        ),
    ],
)
def test_what_was_looked_for_in_vain_is_found_once_it_is_there(
    tmp_path: Path, edits: dict[str, str]
) -> None:
    _check(tmp_path, _MISSES, edits)


_BEHIND_A_LIBRARY = _files("""
=== app/__init__.py
=== app/base.py
class TestCase:
    def make(self):
        return 1
=== app/mixin.py
class Mixin:
    def make(self):
        return 1

    def setUp(self):
        return 1

class Second:
    def other(self):
        return 2
=== app/case.py
from django.test import TestCase
from app.mixin import Mixin, Second

class Case(TestCase, Mixin, Second):
    pass
=== app/use.py
from app.case import Case

class UseTest(Case):
    def test_make(self):
        self.make()

    def test_later(self):
        self.later()

    def test_known(self):
        self.setUp()
""")


@pytest.mark.parametrize(
    ("edited", "old", "new"),
    [
        pytest.param("app/mixin.py", "def make", "def build", id="the mixin loses the name"),
        pytest.param("app/mixin.py", "def other", "def later", id="a mixin gains a name"),
        pytest.param("app/mixin.py", "def other", "def make", id="a second mixin gains the name"),
        pytest.param("app/case.py", "TestCase, Mixin", "Mixin, TestCase", id="the order changes"),
        pytest.param("app/case.py", "(TestCase, Mixin, ", "(TestCase, ", id="the mixin is no base any more"),
        pytest.param("app/case.py", "django.test", "app.base", id="the library base is one of the repo"),
        pytest.param("app/case.py", "django.test", "shelf", id="a library class that is not known to have it"),
        pytest.param("app/case.py", "app.mixin import Mixin", "vendor import Mixin", id="the mixin's import"),
    ],
)
def test_an_edit_reaches_a_call_behind_a_library_class(
    tmp_path: Path, edited: str, old: str, new: str
) -> None:
    text = _BEHIND_A_LIBRARY[edited]
    assert old in text
    _check(tmp_path, _BEHIND_A_LIBRARY, {edited: text.replace(old, new)})


_ITEM = "class Item:\n    def run(self):\n        return 1\n"
_SWITCHED = {
    "pkg/__init__.py": "from .v1 import Item\n",
    "pkg/v1/__init__.py": "from .util import *\n",
    "pkg/v1/util.py": _ITEM,
    "pkg/v1/near.py": "from .util import Item\n\nclass Near:\n    def __init__(self):\n        self.pt = Item()\n",
    "pkg/v2/__init__.py": "",
    "pkg/v2/util.py": _ITEM,
    "app/hold.py": "from pkg import Item as It\n\nclass Holder:\n    pt: It\n",
    "app/use.py": (
        "from app.hold import Holder\nfrom pkg.v1.near import Near\n\n"
        "def use(h: Holder, n: Near):\n    h.pt.run()\n    n.pt.run()\n"
    ),
}


@pytest.mark.parametrize(
    ("edited", "old", "new"),
    [
        pytest.param("app/hold.py", "from pkg import", "from pkg.v2.util import", id="behind an alias"),
        pytest.param("pkg/v1/near.py", "from .util", "from ..v2.util", id="relative"),
        pytest.param("pkg/v1/__init__.py", ".util", "..v2.util", id="a star two packages away"),
    ],
)
def test_a_switched_import_reaches_what_is_typed_through_it(
    tmp_path: Path, edited: str, old: str, new: str
) -> None:
    _check(tmp_path, _SWITCHED, {edited: _SWITCHED[edited].replace(old, new)})


_LOADED = _files("""
=== app/__init__.py
=== app/loading.py
from importlib import import_module

def load(module, name):
    return getattr(import_module(module), name)

def other(module, name):
    return name
=== shop/cart.py
class Cart:
    def run(self):
        return 1
=== app/names.py
from app.loading import load

Cart = load("cart", "Cart")
Late = load("app.late", "Late")
=== app/use.py
from app.names import Cart, Late

def use():
    Cart().run()

def use_late():
    Late().walk()
""")


@pytest.mark.parametrize(
    "edits",
    [
        pytest.param(
            {"app/late.py": "class Late:\n    def walk(self):\n        return 1\n"},
            id="the module it names is added",
        ),
        pytest.param({"store/cart.py": _LOADED["shop/cart.py"]}, id="a second module of that name"),
        pytest.param(
            {"app/loading.py": _LOADED["app/loading.py"].replace("getattr(import_module(module), name)", "name")},
            id="the loader loads no more",
        ),
    ],
)
def test_an_edit_reaches_what_a_text_names(tmp_path: Path, edits: dict[str, str]) -> None:
    _check(tmp_path, _LOADED, edits)


@pytest.mark.parametrize(
    "spelled",
    [
        pytest.param("def deepest():\n    return 1\n\nprint(deepest())\n", id="its own function"),
        pytest.param("# deepest\nlabel = 'deepest'\n", id="in a text"),
        pytest.param("def apart(row):\n    return row.deepest()\n", id="a member of an unknown type"),
    ],
)
def test_a_file_that_only_spells_a_changed_name_is_not_reached(tmp_path: Path, spelled: str) -> None:
    files = {**_CHAIN, "app/apart.py": spelled}
    edited = {"app/deep.py": _CHAIN["app/deep.py"].replace("made = Foo()", "made = Bar()")}
    assert "app/apart.py" not in _check(tmp_path, files, edited)


@pytest.mark.parametrize(
    ("first", "second", "use", "added", "uses"),
    [
        # The second file has another name than the type, so only the type's name leads to its user.
        pytest.param(
            "one/shelf.py", "two/other.py", "app/use.py",
            "class Shelf:\n    pass\n", "class Use(Shelf):\n    pass\n",
            id="python base",
        ),
        # TypeScript looks an unbound type up by file name.
        pytest.param(
            "one/shelf.ts", "two/shelf.ts", "app/use.ts",
            "export class Shelf {}\n", "export class Use extends Shelf {}\n",
            id="base",
        ),
        pytest.param(
            "one/shelf.ts", "two/shelf.ts", "app/use.ts",
            "export class Shelf {}\n", "export function use(shelf: Shelf) { return shelf; }\n",
            id="type reference",
        ),
    ],
)
def test_a_second_type_of_a_name_reaches_who_writes_the_name(
    tmp_path: Path, first: str, second: str, use: str, added: str, uses: str
) -> None:
    """A type nothing binds is looked up by name over the repository, outside the saved reads."""
    _check(tmp_path, {first: added, use: uses}, {second: added}, moves=use)


@pytest.mark.parametrize(
    ("files", "edited", "old", "new"),
    [
        pytest.param(
            {
                "src/jwt.ts": "export const verify = (t: string) => t;\n",
                "src/index.ts": "import { verify } from './jwt';\nexport const Jwt = { verify };\n",
            },
            "src/jwt.ts",
            "export const",
            "const",
            id="typescript",
        ),
        pytest.param(
            {
                "app/jobs.py": "def work():\n    return 1\n",
                "app/table.py": "from app.jobs import work\n\nTABLE = {'work': work}\n",
            },
            "app/jobs.py",
            "work",
            "rest",
            id="python",
        ),
    ],
)
def test_an_edit_reaches_a_file_that_names_a_function_and_calls_nothing(
    tmp_path: Path, files: dict[str, str], edited: str, old: str, new: str
) -> None:
    (user,) = files.keys() - {edited}
    _check(tmp_path, files, {edited: files[edited].replace(old, new)}, moves=user)


_MOCKED = {
    "src/http.ts": "import axios from 'axios';\nexport const http = axios.create();\n",
    "src/app.test.ts": (
        "import axios from 'axios';\nimport { http } from './http';\n"
        "export function t() { axios.get('/x'); http.get('/y'); }\n"
    ),
    "src/app.ts": "import axios from 'axios';\nexport function go() { axios.get('/x'); }\n",
}


def test_a_manual_mock_reaches_the_tests_and_no_other_file(tmp_path: Path) -> None:
    repo = PatchedRepo(tmp_path, _MOCKED)
    mock = "__mocks__/axios.ts"
    for files in ({**_MOCKED, mock: "export default { get: () => 1 };\n"}, _MOCKED):
        plan, wrong, _ = repo.update(files)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert set(plan.scope) - {mock} == {"src/app.test.ts"}


_HANDED_OVER = _files("""
=== app/__init__.py
=== app/one.py
def handle():
    return 1
=== app/two.py
def handle():
    return 2
=== app/deep.py
from app.one import handle
=== app/hub.py
from app.deep import handle
=== app/use.py
from app.hub import handle

HANDLERS = {"a": handle}
""")


def test_an_edit_reaches_a_file_that_only_hands_a_function_over(tmp_path: Path) -> None:
    repo = PatchedRepo(tmp_path, _HANDED_OVER)
    rows = unpack_rows(load_cache(tmp_path / "patched" / ".repowise").engine_reads or b"")
    assert ("export", "app/deep.py", "handle") in rows["app/use.py"]
    edit = {"app/deep.py": "from app.two import handle\n"}
    plan, wrong, moved = repo.update({**_HANDED_OVER, **edit})
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    assert "app/use.py" in moved


def test_an_import_nothing_is_typed_through_reaches_no_other_file(tmp_path: Path) -> None:
    repo = PatchedRepo(tmp_path, _SWITCHED)
    text = "import os\nfrom json import loads\n" + _SWITCHED["app/hold.py"]
    plan, wrong, _ = repo.update({**_SWITCHED, "app/hold.py": text})
    assert not wrong
    assert plan.scope == ("app/hold.py",)


def test_a_row_follows_answers_that_need_each_other() -> None:
    log = ReadLog()
    for reader, asked in {
        "a.py": {("value", "a.py", "x")},
        "b.py": {("value", "a.py", "y")},
        ("value", "a.py", "x"): {("value", "a.py", "y"), ("export", "a.py", "x")},
        ("value", "a.py", "y"): {("value", "a.py", "x"), ("export", "a.py", "y"), ("scope", "~typing")},
    }.items():
        log.enter(reader)
        for key in asked:
            log.ask(key)
        log.leave()
    both = {("export", "a.py", "x"), ("export", "a.py", "y")}
    for path in ("a.py", "b.py"):
        assert sorted(log.leaves(path)) == sorted(both)


def test_a_new_base_or_impl_reaches_who_asked_for_the_types_of_a_head() -> None:
    order, base = ("n", "Order", (), None), ("n", "Base", (), None)
    plain = TypeDecl("Order", "class")
    before = Header((plain,))

    derived = changed_keys("a.py", before, Header((plain._replace(bases=(base,)),)))
    assert derived == {("type", "Order"), ("derived", "Base")}

    impl = TypeDecl("impl", "impl", target=order)
    assert ("impl", "Order") in changed_keys("a.rs", before, Header((plain, impl)))
    assert ("impl", "Order") in changed_keys("a.rs", Header((plain, impl)), before)


def test_rows_survive_packing() -> None:
    rows = {"a.py": (("type", "A"), ("member", "a.py|A", "x")), "b.py": ()}
    assert unpack_rows(pack_rows(rows)) == rows


def test_a_patch_replaces_the_rows_of_what_it_redid(tmp_path: Path) -> None:
    repo = PatchedRepo(tmp_path, _CHAIN)
    before = unpack_rows(load_cache(tmp_path / "patched" / ".repowise").engine_reads or b"")
    text = _CHAIN["app/use.py"] + "\nfrom app.apart import apart\n\ndef more():\n    apart(1)\n"
    repo.update({**_CHAIN, "app/use.py": text})
    after = unpack_rows(load_cache(tmp_path / "patched" / ".repowise").engine_reads or b"")

    assert ("export", "app/apart.py", "apart") in set(after["app/use.py"]) - set(before["app/use.py"])
    assert {p: row for p, row in after.items() if p != "app/use.py"} == {
        p: row for p, row in before.items() if p != "app/use.py"
    }


def test_a_second_edit_rests_on_the_reads_of_the_first(tmp_path: Path) -> None:
    """The first edit is not committed, so the diff of the next updates reports it again.
    Only the reads the first update saved lead from ``Bar`` to the caller."""
    repo = PatchedRepo(tmp_path, _CHAIN)
    first = {**_CHAIN, "app/deep.py": _CHAIN["app/deep.py"].replace("made = Foo()", "made = Bar()")}
    assert "app/use.py" in repo.update(first)[2]

    types = _CHAIN["app/types.py"].replace("class Bar:", "class Bar(Foo):").replace(
        "    def run(self):\n        return 2", "    pass"
    )
    second = {**first, "app/types.py": types}
    plan, wrong, moved = repo.update(second, again=frozenset({"app/deep.py"}))
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    assert "app/use.py" in moved

    plan, wrong, _ = repo.update(second, again=frozenset({"app/deep.py", "app/types.py"}))
    assert plan.eligible, plan.reason
    assert plan.scope == ()
    assert not wrong


def test_no_record_of_the_reads_means_a_full_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = PatchedRepo(tmp_path, _CHAIN)
    cache = load_cache
    monkeypatch.setattr(
        "repowise.core.pipeline.incremental.resolution_cache.load_cache",
        lambda index_dir: cache(index_dir)._replace(engine_reads=None),
    )
    text = _CHAIN["app/deep.py"].replace("made = Foo()", "made = Bar()")
    plan, wrong, _ = repo.update({**_CHAIN, "app/deep.py": text})
    assert not plan.eligible
    assert "typed calls" in (plan.reason or "")
    assert not wrong


def test_rows_are_kept_where_changed_declarations_are_patched() -> None:
    from repowise.core.ingestion.call_language_strategies import _LANGUAGE_CALL_STRATEGIES

    engines = {name for name, held in _LANGUAGE_CALL_STRATEGIES.items() if held.engine}
    assert engines & SURFACE_PATCH_LANGUAGES == READS_KEPT


def test_an_attribute_set_in_another_file_reopens_what_was_the_librarys(tmp_path: Path) -> None:
    files = _files("""
=== app/__init__.py
=== app/cams.py
class Cams:
    def scan(self):
        return 1
=== app/start.py
def start(app):
    return app
=== app/use.py
from web import Request

def use(request: Request):
    request.scan()
""")
    setting = {
        "app/start.py": """
from app.cams import Cams

def start(app):
    app.scan = Cams().scan
    return app
"""
    }
    repo = PatchedRepo(tmp_path, files)
    before = repo.full
    plan, wrong, _ = repo.update({**files, **setting})
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    assert "app/use.py" in plan.scope
    assert before != repo.full


def test_a_file_that_could_not_be_lowered_is_one_the_engine_does_not_have() -> None:
    unread = SimpleNamespace(flow=None, file_info=SimpleNamespace(language="python"))
    assert ("file", "a.py") in _changed_declarations({"a.py": (unread, unread)})


_OBJECTS = _files("""
=== src/table.ts
export const table = {
    first() { return 1; },
};
=== src/use.ts
import { table } from './table';

export function use() { return table.first(); }
=== src/hand.ts
import { table } from './table';

export function hand() { return table; }
=== src/chain.ts
import { hand } from './hand';

export function chain() { return hand().second(); }
=== src/apart.ts
export function apart(list: Set<number>) { list.add(1); return new Map().get('first'); }

export const second = 2;
""")


def test_a_function_of_an_object_reaches_its_callers_and_not_who_spells_its_name(
    tmp_path: Path,
) -> None:
    table = _OBJECTS["src/table.ts"].replace("};", "    second() { return 2; },\n    add() {},\n};")
    redone = _check(tmp_path, _OBJECTS, {"src/table.ts": table}, moves="src/chain.ts")
    assert "src/apart.ts" not in redone


@pytest.mark.parametrize("limit", [100, 1])
def test_only_a_patch_of_few_files_holds_headers_that_share_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    shared: list[bool] = []

    def unpack(packed: bytes, known: dict[Any, Any] | None = None) -> Header:
        shared.append(known is not None)
        return unpack_header(packed, known)

    monkeypatch.setattr(engine, "unpack_header", unpack)
    monkeypatch.setattr(facts, "_APART_FILES", limit)
    repo = PatchedRepo(tmp_path, _OBJECTS)
    assert shared and all(shared), "a whole build shares"
    shared.clear()
    _, wrong, _ = repo.update({**_OBJECTS, "src/chain.ts": _OBJECTS["src/chain.ts"] + "\nchain();\n"})
    assert not wrong, "\n".join(wrong)
    # The patch comes first, then the full build it is compared with.
    count = len(_OBJECTS)
    assert shared == [limit < count] * count + [True] * count


def test_saved_rows_are_no_larger_when_their_names_were_read_apart() -> None:
    def rows(name: Callable[[], str]) -> dict[str, tuple[Any, ...]]:
        return {"use.py": tuple(("member", f"T{n}", name()) for n in range(500))}

    one = "a_long_name_that_many_types_declare"
    apart = rows(lambda: "".join(one))
    assert len(pickle.dumps(apart)) > 2 * len(pickle.dumps(rows(lambda: one)))
    assert len(pack_rows(apart)) == len(pack_rows(rows(lambda: one)))


def test_an_added_file_does_not_move_the_other_imports_of_an_edited_one(tmp_path: Path) -> None:
    edits = {
        "src/extra.ts": "export function extra() { return 1; }\n",
        "src/hand.ts": "import { extra } from './extra';\n"
        + _OBJECTS["src/hand.ts"]
        + "\nfunction more() { return extra(); }\n",
    }
    plan, wrong, _ = PatchedRepo(tmp_path, _OBJECTS).update({**_OBJECTS, **edits})
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    assert "src/chain.ts" not in plan.scope


@pytest.mark.parametrize(
    ("use", "known"),
    [
        ("from app.near import make\n\ndef go():\n    return make().__probe__()\n", True),
        ("from app.near import Near\n\ndef go():\n    return Near().__probe__()\n", True),
        ("def go(x):\n    return x.__probe__()\n", False),
    ],
    ids=["what a function of another file gives", "an instance", "a receiver of no known type"],
)
def test_a_written_call_of_a_method_between_underscores_equals_a_full_build(
    tmp_path: Path, use: str, known: bool
) -> None:
    """The edit names the class, not the method: the reads lead to who calls it on that class.
    A call on a receiver of no known type has no edge in a full build either, so it stays."""
    near = "class Near:\n    pass\n\ndef make():\n    return Near()\n"
    files = {
        "app/__init__.py": "",
        "app/near.py": near,
        "app/one.py": "class One:\n    def __probe__(self):\n        return 1\n",
        "app/use.py": use,
    }
    method = near.replace("    pass\n", "    def __probe__(self):\n        return 2\n")
    repo = PatchedRepo(tmp_path, files)
    for step in ({**files, "app/near.py": method}, files):
        plan, wrong, moved = repo.update(step)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert ("app/use.py" in moved, "app/use.py" in plan.scope) == (known, known)
