"""An edit reaches the files whose bases and type references it leads elsewhere
(``pipeline/incremental/moved_types.py``), each update against a full build."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_parity import PatchedRepo, parse_in_process


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _update(tmp_path: Path, files: dict[str, str], edits: dict[str, str | None]) -> tuple[set[str], set[str]]:
    """``(files redone, unedited files whose edges moved)`` of an update equal to a full build."""
    repo = PatchedRepo(tmp_path, files)
    after = {p: t for p, t in {**files, **edits}.items() if t is not None}
    plan, wrong, moved = repo.update(after)
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    return set(plan.scope), moved


_CLASS = "class {name}:\n    def run(self):\n        return 1\n"
_USE = "class Use(Shelf):\n    def go(self):\n        return self.run()\n"
_SHELF = _CLASS.format(name="Shelf")
_BIN = _CLASS.format(name="Bin")


@pytest.mark.parametrize(
    ("files", "edits"),
    [
        pytest.param(
            {"one.py": _SHELF, "two.py": _BIN}, {"two.py": _BIN + _SHELF}, id="a unique name gets a second type"
        ),
        pytest.param(
            {"one.py": _SHELF, "two.py": _SHELF}, {"two.py": _BIN}, id="a rename leaves one type of the name"
        ),
        pytest.param({"one.py": _SHELF, "two.py": _SHELF}, {"two.py": None}, id="a removed file leaves one"),
        pytest.param({"one.py": _SHELF, "two.py": _BIN}, {"one.py": _BIN, "two.py": _SHELF}, id="it moves"),
        pytest.param(
            {"one.py": _SHELF, "two.py": _BIN},
            {"one.py": None, "three.py": _SHELF},
            id="its file is renamed",
        ),
        pytest.param(
            {"one.py": _SHELF + _SHELF, "two.py": _BIN}, {"one.py": _SHELF}, id="declared twice in one file"
        ),
        pytest.param(
            {"one.py": "def make():\n    class Shelf:\n        pass\n    return Shelf\n", "two.py": _BIN},
            {"one.py": _SHELF},
            id="it leaves a function",
        ),
    ],
)
def test_the_only_type_of_a_name_reaches_who_extends_it(
    tmp_path: Path, files: dict[str, str], edits: dict[str, str | None]
) -> None:
    _, moved = _update(tmp_path, {**files, "app/use.py": _USE}, edits)
    assert "app/use.py" in moved


@pytest.mark.parametrize(
    "imports",
    [
        pytest.param({"app/use.py": "from lib.shelf import Shelf\n\n"}, id="named"),
        pytest.param({"app/use.py": "from lib.shelf import *\n\n"}, id="star"),
        pytest.param({"app/use.py": "import lib.shelf\n\n"}, id="module"),
        pytest.param(
            {"app/use.py": "from lib import Shelf\n\n", "lib/__init__.py": "from .shelf import Shelf\n"},
            id="re-exported",
        ),
        pytest.param(
            {
                "app/use.py": "from top import Shelf\n\n",
                "top/__init__.py": "from lib import *\n",
                "lib/__init__.py": "from .shelf import *\n",
            },
            id="two packages deep",
        ),
    ],
)
@pytest.mark.parametrize("second", [False, True], ids=["one of the name", "two of the name"])
@pytest.mark.parametrize(
    "shelf",
    [
        pytest.param("class Case:\n    pass\n", id="gone"),
        pytest.param("class Base:\n    def run(self):\n        return 2\n\nclass Shelf(Base):\n    pass\n", id="run inherited"),
        pytest.param("class Shelf:\n    pass\n", id="run gone"),
    ],
)
def test_a_changed_base_equals_a_full_build_however_it_is_imported(
    tmp_path: Path, imports: dict[str, str], second: bool, shelf: str
) -> None:
    files = {"lib/__init__.py": "", "lib/shelf.py": _SHELF, **imports}
    files["app/use.py"] += _USE
    if second:
        files["other.py"] = _SHELF
    _update(tmp_path, files, {"lib/shelf.py": shelf})


@pytest.mark.parametrize(
    ("old", "new"),
    [("class C:", "class C(D):"), ("    def run(self):", "    def walk(self):"), ("class C:", "class Cc:")],
)
def test_the_end_of_a_chain_of_bases_reaches_the_callers_of_its_start(
    tmp_path: Path, old: str, new: str
) -> None:
    c = _CLASS.format(name="C")
    files = {
        "d.py": "class D:\n    def stop(self):\n        return 1\n",
        "c.py": "from d import D\n\n" + c,
        "b.py": "from c import C\n\nclass B(C):\n    pass\n",
        "a.py": "from b import B\n\nclass A(B):\n    def go(self):\n        self.run()\n        self.stop()\n",
        "use.py": "from a import A\n\ndef use(b: A):\n    b.run()\n    A().stop()\n",
    }
    _, moved = _update(tmp_path, files, {"c.py": files["c.py"].replace(old, new)})
    assert {"a.py", "use.py"} <= moved


def test_a_changed_type_does_not_reach_who_extends_another_of_its_name(tmp_path: Path) -> None:
    """The base every file of a kind writes: Django's ``migrations.Migration``."""
    step = "from django.db import migrations\n\nclass Migration(migrations.Migration):\n    order = {}\n"
    files = {f"app/migrations/m{i}.py": step.format(i) for i in range(12)}
    scope, moved = _update(tmp_path, files, {"app/migrations/m12.py": step.format(12)})
    assert scope == {"app/migrations/m12.py"}
    assert not moved


_TS = {
    "src/shelf.ts": "export class Shelf { run() {} }\n",
    "src/use.ts": "import { Shelf } from './shelf';\nexport class Use extends Shelf { go() { this.run(); } }\n",
    "src/take.ts": "export function take(s: Shelf) { return s; }\n",
}


@pytest.mark.parametrize(
    ("files", "edits"),
    [
        pytest.param({}, {"src/shelf.ts": "export class Case {}\n"}, id="gone"),
        pytest.param({}, {"src/shelf.ts": "export default class Shelf { run() {} }\n"}, id="default export"),
        pytest.param({}, {"src/shelf.ts": None, "src/case.ts": _TS["src/shelf.ts"]}, id="file renamed"),
        pytest.param({}, {"src/more/shelf.ts": _TS["src/shelf.ts"]}, id="a second file of that name"),
        pytest.param({}, {"src/globals.d.ts": "interface Shelf { run(): void }\n"}, id="an ambient declaration"),
        pytest.param(
            {"src/globals.d.ts": "interface Shelf { run(): void }\n"},
            {"src/globals.d.ts": "export const x = 1;\ninterface Shelf { run(): void }\n"},
            id="an ambient declaration becomes a module's",
        ),
        pytest.param(
            {"src/index.ts": "export * from './shelf';\n", "src/top.ts": "export { Shelf as Rack } from './index';\n",
             "src/rack.ts": "import type { Rack } from './top';\nexport class R implements Rack { run() {} }\n"
             "export const go = (r: Rack) => r.run();\n"},
            {"src/shelf.ts": "export class Shelf { walk() {} }\n"},
            id="behind two barrels and an alias",
        ),
    ],
)  # fmt: skip
def test_a_typescript_type_equals_a_full_build_after_an_edit(
    tmp_path: Path, files: dict[str, str], edits: dict[str, str | None]
) -> None:
    _, moved = _update(tmp_path, {**_TS, **files}, edits)
    assert moved


def test_a_base_found_through_the_file_of_a_type_reference(tmp_path: Path) -> None:
    """No import leads to ``tag.ts``: the type reference does, and widens where a base is looked up."""
    base = "export class Base {}\n"
    files = {
        "a.ts": base,
        "b.ts": base,
        "tag.ts": "export interface Tag {}\n",
        "use.ts": "export class Use extends Base { take(x: Tag) {} }\n",
    }
    _, moved = _update(tmp_path, files, {"tag.ts": files["tag.ts"] + base})
    assert moved == {"use.ts"}


def test_who_only_writes_the_name_of_a_changed_type_is_not_redone(tmp_path: Path) -> None:
    files = {**_TS, "src/own.ts": "import { Shelf } from 'pkg';\nexport const own = (s: Shelf) => s;\n"}
    scope, _ = _update(tmp_path, files, {"src/shelf.ts": "export class Shelf { walk() {} }\n"})
    assert "src/own.ts" not in scope


@pytest.mark.parametrize(
    ("kind", "one", "use"),
    [
        ("java", "package p.{0}; public class Shelf {{ public void run() {{}} }}",
         "package app; import p.one.*; import p.two.*; class Use extends Shelf {{ void go(Shelf s) {{ s.run(); }} }}"),
        ("kt", "package p.{0}\nopen class Shelf {{ fun run() {{}} }}",
         "package app\nimport p.one.*\nimport p.two.*\nclass Use : Shelf() {{ fun go(s: Shelf) {{ s.run() }} }}"),
        ("cs", "namespace P.{0} {{ public partial class Shelf {{ public void Run() {{}} }} }}",
         "using P.one; using P.two; namespace App {{ class Use : Shelf {{ void Go(Shelf s) {{ s.Run(); }} }} }}"),
        ("rs", "pub struct Shelf {{}}\nimpl Shelf {{ pub fn run(&self) {{}} }}\n",
         "pub fn go(s: Shelf) {{ s.run(); }}\n"),
        ("go", "package {0}\n\ntype Shelf struct{{}}\n\nfunc (s Shelf) Run() {{}}\n",
         "package app\n\nimport \"example.com/x/one\"\n\ntype Use struct{{ one.Shelf }}\n\nfunc go(s one.Shelf) {{ s.Run() }}\n"),
        ("h", "class Shelf {{ public: void run{0}(); }};",
         "#include \"../one/shelf.h\"\nclass Use : public Shelf {{ void go(Shelf s) {{ s.runone(); }} }};"),
    ],
)  # fmt: skip
@pytest.mark.parametrize("gains", [True, False], ids=["gains a second", "loses the second"])
def test_a_second_type_of_a_name_in_another_language(
    tmp_path: Path, kind: str, one: str, use: str, gains: bool
) -> None:
    """These look types up in more ways and keep the wide rule: package, namespace, module, include."""
    both = {f"one/shelf.{kind}": one.format("one"), f"two/shelf.{kind}": one.format("two")}
    without = {**both, f"one/shelf.{kind}": one.format("one").replace("Shelf", "Box")}
    files = {"go.mod": "module example.com/x\n", f"app/use.{kind}": use.format()}
    start, end = (without, both) if gains else (both, without)
    repo = PatchedRepo(tmp_path, {**files, **start})
    _, wrong, moved = repo.update({**files, **end})
    assert not wrong, "\n".join(wrong)
    assert moved == {f"app/use.{kind}"}


_PY_BASE = {
    "other.py": "class Base:\n    def stop(self):\n        return 1\n",
    "lib/shelf.py": _SHELF,
    "app/use.py": "from lib.shelf import Shelf as Base\n\nclass Use(Base):\n    pass\n",
}
_TS_BASE = {
    "src/other.ts": "export class Base { stop() {} }\n",
    "src/shelf.ts": "export class Shelf { run() {} }\n",
    "src/use.ts": "import { Shelf as Base } from './shelf';\nexport class Use extends Base {}\n",
}

_JS_BASE = {
    "src/other.js": "export class Base { stop() {} }\n",
    "src/shelf.js": "export class Shelf { run() {} }\n",
    "src/use.js": "import { Shelf as Base } from './shelf.js';\nexport class Use extends Base {}\n",
}
_RS_BASE = {
    "Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\n',
    "src/lib.rs": "pub mod shelf;\npub mod used;\n",
    "src/shelf.rs": "pub trait Shelf { fn run(&self); }\n",
    "src/used.rs": "use crate::shelf::Shelf as Base;\npub trait Use: Base {}\n",
}


@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
@pytest.mark.parametrize(
    ("files", "edits"),
    [
        pytest.param(_PY_BASE, {"lib/shelf.py": _BIN}, id="python gone"),
        pytest.param(_PY_BASE, {"lib/shelf.py": _SHELF + _SHELF}, id="python twice"),
        pytest.param(
            {**_PY_BASE, "lib/real.py": _SHELF}, {"lib/shelf.py": "from lib.real import Shelf\n"}, id="python passed on"
        ),
        pytest.param(
            _PY_BASE, {"lib/shelf.py": "from lib.real import Shelf\n" + _SHELF}, id="python imported as well"
        ),
        pytest.param(_TS_BASE, {"src/shelf.ts": "export class Case {}\n"}, id="typescript gone"),
        pytest.param(_TS_BASE, {"src/shelf.ts": "export enum Shelf { run }\n"}, id="typescript kind"),
        pytest.param(
            _TS_BASE, {"src/shelf.ts": "class Shelf { run() {} }\nexport { Shelf as Case };\n"}, id="typescript export renamed"
        ),
        pytest.param(
            {**_TS_BASE, "src/shelf.ts": "class Shelf { run() {} }\nclass Case {}\nexport { Shelf };\n"},
            {"src/shelf.ts": "class Shelf { run() {} }\nclass Case {}\nexport { Case as Shelf };\n"},
            id="typescript export redirected",
        ),
        pytest.param(
            _TS_BASE,
            {"src/shelf.ts": "import { Shelf as S } from './x';\nexport class Shelf { run() {} }\n"},
            id="typescript other import",
        ),
        pytest.param(_JS_BASE, {"src/shelf.js": "export class Case {}\n"}, id="javascript gone"),
        pytest.param(
            _JS_BASE,
            {"src/shelf.js": "class Shelf { run() {} }\nexport { Shelf as Case };\n"},
            id="javascript export renamed",
        ),
        pytest.param(_RS_BASE, {"src/shelf.rs": "pub struct Shelf;\n"}, id="rust kind"),
        pytest.param(
            # A plain ``default`` names no trait: the Rust grammar reads it as a keyword.
            {**_RS_BASE, "src/used.rs": _RS_BASE["src/used.rs"].replace("Base", "r#default")},
            {"src/shelf.rs": "pub trait Case {}\n"},
            id="rust raw name gone",
        ),
    ],
)
def test_a_changed_base_imported_under_another_name_equals_a_full_build(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    files: dict[str, str],
    edits: dict[str, str | None],
    back: bool,
) -> None:
    """Each edit takes the base away, or leaves it alone where it declares it still."""
    linked = back or any(kept in request.node.name for kept in ("twice", "other import"))
    start, end = files, {**files, **edits}
    if back:
        start, end = end, files
    repo = PatchedRepo(tmp_path, start)
    plan, wrong, _ = repo.update({p: t for p, t in end.items() if t is not None})
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    edges = ((key, dict(data).get("edge_type")) for key, data in repo.full[1].items())
    bases = {v for (u, v), kind in edges if u.endswith("::Use") and kind in ("extends", "implements")}
    assert {base.split("::")[1] for base in bases} == ({"Shelf"} if linked else set())
