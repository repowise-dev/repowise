"""Chained member calls: ``h.f1…fn.m()`` typed hop by hop.

The head is typed from the calling body, the enclosing class (``this`` /
``self``) or module scope; each field from the declaring class's own fields.
An edge is emitted only when every hop names exactly one class and the last
one declares the method, so each negative below removes one of those proofs.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.models import CallReceiver, FileInfo, ParsedFile
from repowise.core.ingestion.parser import parse_file


def _parse_all(tmp_path: Path, files: dict[str, tuple[str, str]]) -> dict[str, ParsedFile]:
    out: dict[str, ParsedFile] = {}
    for rel, (lang, content) in files.items():
        abs_ = tmp_path / rel
        abs_.parent.mkdir(parents=True, exist_ok=True)
        abs_.write_text(content, encoding="utf-8", newline="\n")
        info = FileInfo(
            path=rel,
            abs_path=str(abs_),
            language=lang,  # type: ignore[arg-type]
            size_bytes=abs_.stat().st_size,
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        out[rel] = parse_file(info, content.encode("utf-8"))
    return out


def _edges(
    tmp_path: Path,
    files: dict[str, tuple[str, str]],
    links: dict[str, dict[str, str]] | None = None,
) -> list[tuple[str, str, float, str]]:
    """Resolve *files*, with *links* standing in for import resolution."""
    parsed = _parse_all(tmp_path, files)
    for path, module_to_file in (links or {}).items():
        for imp in parsed[path].imports:
            target = module_to_file.get(imp.module_path)
            if target is not None:
                imp.resolved_file = target
    resolver = CallResolver(parsed, {p: set() for p in parsed}, repo_path=str(tmp_path))
    return [
        (rc.caller_id, rc.callee_id, rc.confidence, rc.origin)
        for path, pf in parsed.items()
        for rc in resolver.resolve_file(path, pf.calls)
    ]


def _chained(edges: list[tuple[str, str, float, str]]) -> list[tuple[str, str, float, str]]:
    return [e for e in edges if e[3].startswith("receiver_chain_")]


def _ts_methods(edges: list[tuple[str, str, float, str]]) -> list[tuple[str, str, float, str]]:
    """The edges the type engine draws to a method."""
    return [e for e in edges if e[3] == "type_engine" and e[1].count("::") == 2]


class TestJavaChainedFieldCalls:
    @pytest.mark.parametrize(
        ("field", "parameter", "local", "receiver"),
        [
            ("", "El el", "", "el.attributes"),
            ("", "", "El el = new El();", "el.attributes"),
            ("El el;", "", "", "el.attributes"),
            ("El el;", "", "", "this.el.attributes"),
            ("", "El el", "", "el . attributes"),
        ],
    )
    def test_a_declared_head_and_each_field_type_the_receiver(
        self, tmp_path: Path, field: str, parameter: str, local: str, receiver: str
    ) -> None:
        source = (
            "class Attrs {\n  String get(String k) { return k; }\n}\n"
            "class El {\n  Attrs attributes;\n}\n"
            "class Other {\n  String get(String k) { return k; }\n}\n"
            f"class U {{\n  {field}\n  String u({parameter}) {{\n"
            f'    {local}\n    return {receiver}.get("x");\n  }}\n}}\n'
        )
        parsed = _parse_all(tmp_path, {"A.java": ("java", source)})
        call = next(
            c for c in parsed["A.java"].calls
            if c.caller_symbol_id == "A.java::U::u" and c.target_name == "get"
        )
        assert call.receiver_name == "".join(receiver.split())
        edges = _edges(tmp_path, {"A.java": ("java", source)})
        assert [e for e in edges if e[0] == "A.java::U::u" and e[1].endswith("::get")] == [
            ("A.java::U::u", "A.java::Attrs::get", 0.93, "type_engine")
        ]

    def test_each_hop_reads_the_imports_of_its_declaring_file(self, tmp_path: Path) -> None:
        files = {
            "use/U.java": (
                "java",
                "package use;\nimport model.El;\nclass U {\n"
                '  String u(El el) { return el.attributes.get("x"); }\n}\n',
            ),
            "model/El.java": (
                "java",
                "package model;\nimport attrs.Attrs;\npublic class El {\n"
                "  public Attrs attributes;\n}\n",
            ),
            "attrs/Attrs.java": (
                "java",
                "package attrs;\npublic class Attrs {\n"
                "  public String get(String k) { return k; }\n}\n",
            ),
        }
        links = {
            "use/U.java": {"model.El": "model/El.java"},
            "model/El.java": {"attrs.Attrs": "attrs/Attrs.java"},
        }
        edges = _edges(tmp_path, files, links)
        assert [e for e in edges if e[0] == "use/U.java::U::u"] == [
            ("use/U.java::U::u", "attrs/Attrs.java::Attrs::get", 0.93, "type_engine")
        ]

    def test_same_package_hops_resolve_without_imports(self, tmp_path: Path) -> None:
        files = {
            "p/U.java": (
                "java",
                'package p;\nclass U {\n  String u(El el) { return el.attributes.get("x"); }\n}\n',
            ),
            "p/El.java": (
                "java",
                "package p;\nclass El {\n  Attrs attributes;\n}\n",
            ),
            "p/Attrs.java": (
                "java",
                "package p;\nclass Attrs {\n  String get(String k) { return k; }\n}\n",
            ),
        }
        edges = _edges(tmp_path, files)
        assert [e for e in edges if e[0] == "p/U.java::U::u"] == [
            ("p/U.java::U::u", "p/Attrs.java::Attrs::get", 0.93, "type_engine")
        ]

    def test_an_unresolved_qualified_type_does_not_fall_back_to_a_bare_class(
        self, tmp_path: Path
    ) -> None:
        source = (
            "class Attrs {\n  String get(String k) { return k; }\n}\n"
            "class Outer {}\n"
            "class El {\n  Outer.Attrs attributes;\n}\n"
            "class U {\n"
            '  String u(El el) { return el.attributes.get("x"); }\n}\n'
        )
        assert not _edges(tmp_path, {"A.java": ("java", source)})

    @pytest.mark.parametrize("type_name", ["External", "T"])
    def test_an_unknown_or_type_parameter_hop_does_not_bind_by_name(
        self, tmp_path: Path, type_name: str
    ) -> None:
        source = (
            "class Other {\n  String get(String k) { return k; }\n}\n"
            f"class El<T> {{\n  {type_name} attributes;\n}}\n"
            "class U {\n"
            '  String u(El el) { return el.attributes.get("x"); }\n}\n'
        )
        edges = _edges(tmp_path, {"A.java": ("java", source)})
        assert not [e for e in edges if e[0] == "A.java::U::u"]

    def test_a_local_does_not_use_the_shadowed_field_type(self, tmp_path: Path) -> None:
        source = (
            "class Attrs {\n  String get(String k) { return k; }\n}\n"
            "class El {\n  Attrs attributes;\n}\n"
            "class U {\n  El el;\n  String u(External el) {\n"
            '    return el.attributes.get("x");\n  }\n}\n'
        )
        assert not _edges(tmp_path, {"A.java": ("java", source)})

    @pytest.mark.parametrize(
        "owner",
        [
            "class U<T> {\n  String u(T el) { return el.attributes.get(\"x\"); }\n}\n",
            "class El<T> {\n  T attributes;\n}\n"
            "class U {\n  String u(El el) { return el.attributes.attributes.get(\"x\"); }\n}\n",
            "class U<Item> {\n  String u(Item el) { return el.attributes.get(\"x\"); }\n}\n",
            "class El<Attrs> {\n  Attrs attributes;\n}\n"
            "class U {\n  String u(El el) { return el.attributes.get(\"x\"); }\n}\n",
        ],
        ids=["head", "field", "multi-letter-head", "multi-letter-field"],
    )
    def test_a_type_parameter_does_not_mean_a_same_named_class(
        self, tmp_path: Path, owner: str
    ) -> None:
        source = (
            "class Attrs {\n  String get(String k) { return k; }\n}\n"
            "class T {\n  Attrs attributes;\n}\n"
            "class Item {\n  Attrs attributes;\n}\n" + owner
        )
        assert not _edges(tmp_path, {"A.java": ("java", source)})

    @pytest.mark.parametrize(
        "receiver", ["make().el.attributes", "els[0].attributes", "((El) obj).attributes"]
    )
    def test_non_path_receivers_stay_bare(self, tmp_path: Path, receiver: str) -> None:
        source = f'class U {{\n  String u() {{ return {receiver}.get("x"); }}\n}}\n'
        parsed = _parse_all(tmp_path, {"A.java": ("java", source)})
        calls = [c for c in parsed["A.java"].calls if c.target_name == "get"]
        assert len(calls) == 1
        assert calls[0].receiver_name is None
        assert calls[0].receiver_call is None

    def test_single_own_field_and_member_type_receivers_keep_their_shape(self, tmp_path: Path) -> None:
        source = (
            "class Attrs {\n  String get(String k) { return k; }\n}\n"
            "class Outer {\n  static class Inner {\n"
            "    static String get(String k) { return k; }\n  }\n}\n"
            "class U {\n  Attrs attributes;\n  String u() {\n"
            '    this.attributes.get("x");\n    return Outer.Inner.get("x");\n  }\n}\n'
        )
        parsed = _parse_all(tmp_path, {"A.java": ("java", source)})
        assert [c.receiver_name for c in parsed["A.java"].calls] == ["attributes", "Outer.Inner"]
        edges = _edges(tmp_path, {"A.java": ("java", source)})
        assert {e[1] for e in edges} == {"A.java::Attrs::get", "A.java::Inner::get"}
        assert not _chained(edges)


# --- ts_chained_field_calls --------------------------------------------------

_TS_USERS = (
    "typescript",
    "export class Users {\n  get(slug: string): number { return 1; }\n}\n",
)


def _ts_chained_field_calls(app: str) -> dict[str, tuple[str, str]]:
    return {
        "src/users.ts": _TS_USERS,
        "src/store.ts": (
            "typescript",
            "import { Users } from './users';\n"
            "export class Store {\n"
            "  users: Users;\n"
            "  constructor() { this.users = new Users(); }\n"
            "}\n",
        ),
        "src/app.ts": ("typescript", app),
    }


_TS_LINKS = {
    "src/store.ts": {"./users": "src/users.ts"},
    "src/app.ts": {"./store": "src/store.ts"},
}


class TestTsChainedFieldCalls:
    def test_a_parameter_property_and_a_field_type_the_chain(self, tmp_path: Path) -> None:
        app = (
            "import { Store } from './store';\n"
            "export class App {\n"
            "  constructor(private readonly store: Store) {}\n"
            "  run() { return this.store.users.get('x'); }\n"
            "}\n"
        )
        edges = _edges(tmp_path, _ts_chained_field_calls(app), _TS_LINKS)
        assert (
            "src/app.ts::App::run",
            "src/users.ts::Users::get",
            0.93,
            "type_engine",
        ) in edges

    def test_a_typed_parameter_heads_the_chain(self, tmp_path: Path) -> None:
        app = (
            "import { Store } from './store';\n"
            "export function run(store: Store) {\n"
            "  return store.users.get('x');\n"
            "}\n"
        )
        edges = _edges(tmp_path, _ts_chained_field_calls(app), _TS_LINKS)
        assert ("src/app.ts::run", "src/users.ts::Users::get") in {e[:2] for e in edges}

    def test_a_same_file_chain_is_same_file(self, tmp_path: Path) -> None:
        source = (
            "class Engine { start(): void {} }\n"
            "class Car { engine = new Engine(); }\n"
            "class Garage {\n"
            "  car: Car;\n"
            "  open() { this.car.engine.start(); }\n"
            "}\n"
        )
        edges = _edges(tmp_path, {"garage.ts": ("typescript", source)})
        assert (
            "garage.ts::Garage::open",
            "garage.ts::Engine::start",
            0.93,
            "type_engine",
        ) in edges

    def test_an_untyped_field_yields_no_edge(self, tmp_path: Path) -> None:
        source = (
            "class Engine { start(): void {} }\n"
            "class Car { engine = makeEngine(); }\n"
            "class Garage {\n"
            "  car: Car;\n"
            "  open() { this.car.engine.start(); }\n"
            "}\n"
        )
        assert not _ts_methods(_edges(tmp_path, {"garage.ts": ("typescript", source)}))

    def test_a_nullable_field_is_its_type(self, tmp_path: Path) -> None:
        source = (
            "class Engine { start(): void {} }\n"
            "class Car { engine: Engine | null; }\n"
            "class Garage {\n"
            "  car: Car;\n"
            "  open() { this.car.engine.start(); }\n"
            "}\n"
        )
        edges = _ts_methods(_edges(tmp_path, {"garage.ts": ("typescript", source)}))
        assert [e[:2] for e in edges] == [("garage.ts::Garage::open", "garage.ts::Engine::start")]

    def test_self_is_not_this(self, tmp_path: Path) -> None:
        source = (
            "class Engine {\n  start(): void {}\n}\n"
            "class Car {\n  engine: Engine;\n}\n"
            "class Garage {\n  car: Car;\n"
            "  open() {\n    self.car.engine.start();\n  }\n}\n"
        )
        assert not _ts_methods(_edges(tmp_path, {"garage.ts": ("typescript", source)}))

    def test_a_type_parameter_is_what_it_is_given(self, tmp_path: Path) -> None:
        source = (
            "class Engine {\n  start(): void {}\n}\n"
            "class Car<T> {\n  engine: T;\n}\n"
            "class Garage {\n  car: Car<Engine>;\n"
            "  open() {\n    this.car.engine.start();\n  }\n}\n"
        )
        edges = _ts_methods(_edges(tmp_path, {"garage.ts": ("typescript", source)}))
        assert [e[:2] for e in edges] == [("garage.ts::Garage::open", "garage.ts::Engine::start")]

    def test_a_method_missing_on_the_final_type_yields_no_edge(self, tmp_path: Path) -> None:
        source = (
            "class Engine { start(): void {} }\n"
            "class Wheel { start(): void {} }\n"
            "class Car { engine: Engine; }\n"
            "class Garage {\n"
            "  car: Car;\n"
            "  open() { this.car.engine.stop(); }\n"
            "}\n"
        )
        edges = _edges(tmp_path, {"garage.ts": ("typescript", source)})
        assert not [e for e in edges if e[0] == "garage.ts::Garage::open"]

    def test_a_chain_of_any_depth_is_walked(self, tmp_path: Path) -> None:
        source = (
            "class Leaf { go(): void {} }\n"
            "class Twig { leaf: Leaf; }\n"
            "class Branch { twig: Twig; }\n"
            "class Bough { branch: Branch; }\n"
            "class Tree {\n"
            "  bough: Bough;\n"
            "  run() { this.bough.branch.twig.leaf.go(); }\n"
            "}\n"
        )
        edges = _ts_methods(_edges(tmp_path, {"deep.ts": ("typescript", source)}))
        assert [e[:2] for e in edges] == [("deep.ts::Tree::run", "deep.ts::Leaf::go")]


# --- ts_module_scope_receiver ------------------------------------------------


class TestTsModuleScopeReceiver:
    def _files(self, app: str) -> dict[str, tuple[str, str]]:
        return _ts_chained_field_calls(app)

    def test_a_module_scope_instance_heads_the_chain(self, tmp_path: Path) -> None:
        app = (
            "import { Store } from './store';\n"
            "const store = new Store();\n"
            "export async function main() {\n"
            "  return store.users.get('x');\n"
            "}\n"
        )
        edges = _edges(tmp_path, self._files(app), _TS_LINKS)
        assert (
            "src/app.ts::main",
            "src/users.ts::Users::get",
            0.93,
            "type_engine",
        ) in edges

    def test_a_call_at_module_scope_reads_module_scope(self, tmp_path: Path) -> None:
        app = (
            "import { Store } from './store';\n"
            "const store: Store = make();\n"
            "store.users.get('x');\n"
        )
        edges = _edges(tmp_path, self._files(app), _TS_LINKS)
        assert ("src/app.ts::__module__", "src/users.ts::Users::get") in {e[:2] for e in edges}

    def test_a_shadowing_local_yields_no_edge(self, tmp_path: Path) -> None:
        app = (
            "import { Store } from './store';\n"
            "const store = new Store();\n"
            "export function main() {\n"
            "  const store = other();\n"
            "  return store.users.get('x');\n"
            "}\n"
        )
        assert not _ts_methods(_edges(tmp_path, self._files(app), _TS_LINKS))

    def test_a_shadowing_parameter_yields_no_edge(self, tmp_path: Path) -> None:
        app = (
            "import { Store } from './store';\n"
            "const store = new Store();\n"
            "export function main(store) {\n"
            "  return store.users.get('x');\n"
            "}\n"
        )
        assert not _ts_methods(_edges(tmp_path, self._files(app), _TS_LINKS))

    def test_a_module_name_keeps_the_type_it_starts_with(self, tmp_path: Path) -> None:
        app = (
            "import { Store } from './store';\n"
            "let store = new Store();\n"
            "store = other();\n"
            "export function main() {\n"
            "  return store.users.get('x');\n"
            "}\n"
        )
        edges = _ts_methods(_edges(tmp_path, self._files(app), _TS_LINKS))
        assert [e[:2] for e in edges] == [("src/app.ts::main", "src/users.ts::Users::get")]

    def test_an_object_literal_key_declares_nothing(self, tmp_path: Path) -> None:
        app = (
            "import { Store } from './store';\n"
            "export function main() {\n"
            "  const opts = { store: Store, };\n"
            "  return store.users.get('x');\n"
            "}\n"
        )
        assert not _ts_methods(_edges(tmp_path, self._files(app), _TS_LINKS))


# --- py_chained_field_calls --------------------------------------------------


def _py_chained_field_calls(app: str) -> dict[str, tuple[str, str]]:
    return {
        "pkg/users.py": (
            "python",
            "class Users:\n    def get(self, slug):\n        return slug\n",
        ),
        "pkg/store.py": (
            "python",
            "from pkg.users import Users\n\n"
            "class Store:\n"
            "    def __init__(self):\n"
            "        self.users = Users()\n",
        ),
        "pkg/app.py": ("python", app),
    }


_PY_LINKS = {
    "pkg/store.py": {"pkg.users": "pkg/users.py"},
    "pkg/app.py": {"pkg.store": "pkg/store.py"},
}


class TestPyChainedFieldCalls:
    def test_self_fields_type_the_chain(self, tmp_path: Path) -> None:
        app = (
            "from pkg.store import Store\n\n"
            "class App:\n"
            "    def __init__(self):\n"
            "        self.store = Store()\n\n"
            "    def run(self):\n"
            "        return self.store.users.get('x')\n"
        )
        edges = _edges(tmp_path, _py_chained_field_calls(app), _PY_LINKS)
        assert (
            "pkg/app.py::App::run",
            "pkg/users.py::Users::get",
            0.93,
            "type_engine",
        ) in edges

    def test_a_class_level_annotation_is_a_field(self, tmp_path: Path) -> None:
        app = (
            "from pkg.store import Store\n\n"
            "class App:\n"
            "    store: Store\n\n"
            "    def run(self):\n"
            "        return self.store.users.get('x')\n"
        )
        edges = _edges(tmp_path, _py_chained_field_calls(app), _PY_LINKS)
        assert ("pkg/app.py::App::run", "pkg/users.py::Users::get") in {e[:2] for e in edges}

    def test_a_module_scope_instance_heads_the_chain(self, tmp_path: Path) -> None:
        app = (
            "from pkg.store import Store\n\n"
            "store = Store()\n\n"
            "def main():\n"
            "    return store.users.get('x')\n"
        )
        edges = _edges(tmp_path, _py_chained_field_calls(app), _PY_LINKS)
        assert ("pkg/app.py::main", "pkg/users.py::Users::get") in {e[:2] for e in edges}

    def test_a_shadowing_parameter_yields_no_edge(self, tmp_path: Path) -> None:
        app = (
            "from pkg.store import Store\n\n"
            "store = Store()\n\n"
            "def main(verbose, store):\n"
            "    return store.users.get('x')\n"
        )
        assert not _chained(_edges(tmp_path, _py_chained_field_calls(app), _PY_LINKS))

    def test_an_untyped_field_yields_no_edge(self, tmp_path: Path) -> None:
        app = (
            "class App:\n"
            "    def __init__(self, store):\n"
            "        self.store = store\n\n"
            "    def run(self):\n"
            "        return self.store.users.get('x')\n"
        )
        assert not _chained(_edges(tmp_path, _py_chained_field_calls(app), _PY_LINKS))

    def test_an_optional_field_yields_no_edge(self, tmp_path: Path) -> None:
        app = (
            "from typing import Optional\n"
            "from pkg.store import Store\n\n"
            "class App:\n"
            "    def __init__(self):\n"
            "        self.store: Optional[Store] = None\n\n"
            "    def run(self):\n"
            "        return self.store.users.get('x')\n"
        )
        assert not _chained(_edges(tmp_path, _py_chained_field_calls(app), _PY_LINKS))

    def test_a_field_typed_twice_yields_no_edge(self, tmp_path: Path) -> None:
        app = (
            "from pkg.store import Store\n"
            "from pkg.users import Users\n\n"
            "class App:\n"
            "    def __init__(self):\n"
            "        self.store = Store()\n\n"
            "    def reset(self):\n"
            "        self.store = Users()\n\n"
            "    def run(self):\n"
            "        return self.store.users.get('x')\n"
        )
        links = {
            **_PY_LINKS,
            "pkg/app.py": {"pkg.store": "pkg/store.py", "pkg.users": "pkg/users.py"},
        }
        assert not _chained(_edges(tmp_path, _py_chained_field_calls(app), links))

    def test_a_method_missing_on_the_final_type_yields_no_edge(self, tmp_path: Path) -> None:
        app = (
            "from pkg.store import Store\n\n"
            "class App:\n"
            "    def __init__(self):\n"
            "        self.store = Store()\n\n"
            "    def run(self):\n"
            "        return self.store.users.post('x')\n"
        )
        assert not _chained(_edges(tmp_path, _py_chained_field_calls(app), _PY_LINKS))

    def test_a_non_path_receiver_mints_no_site(self, tmp_path: Path) -> None:
        """``a[0].b.m()`` and ``f().b.m()`` stay off every tier, bare ones included."""
        parsed = _parse_all(
            tmp_path,
            {
                "m.py": (
                    "python",
                    "def run(items):\n    items[0].users.get(1)\n    make().users.get(2)\n",
                )
            },
        )
        assert [(c.receiver_name, c.target_name) for c in parsed["m.py"].calls] == [(None, "make")]


# --- py_property_and_returned_receivers ---------------------------------------


def _py_returned(store: str, app: str) -> dict[str, tuple[str, str]]:
    return {
        "pkg/users.py": (
            "python",
            "class Users:\n    def get(self, slug):\n        return slug\n",
        ),
        "pkg/store.py": ("python", "from pkg.users import Users\n\n" + store),
        "pkg/app.py": ("python", "from pkg.store import Store\n\n" + app),
    }


_PY_GET = ("pkg/app.py::run", "pkg/users.py::Users::get")


def _typed(edges: list[tuple[str, str, float, str]]) -> set[tuple[str, str, str]]:
    """Edges into ``Users.get`` a receiver type proved, bare-name guesses left out."""
    return {
        (e[0], e[1], e[3]) for e in edges if e[1] == _PY_GET[1] and e[3] == "type_engine"
    }


class TestPyPropertyAndReturnedReceivers:
    def test_a_property_getter_annotation_types_the_hop(self, tmp_path: Path) -> None:
        store = (
            "class Store:\n"
            "    @property\n"
            "    def users(self) -> Users:\n"
            "        return Users()\n\n"
            "    @users.setter\n"
            "    def users(self, value):\n"
            "        pass\n"
        )
        app = "def run(store: Store):\n    return store.users.get('x')\n"
        edges = _edges(tmp_path, _py_returned(store, app), _PY_LINKS)
        assert (*_PY_GET, "type_engine") in _typed(edges)

    def test_a_cached_property_types_the_hop(self, tmp_path: Path) -> None:
        store = (
            "import functools\n\n"
            "class Store:\n"
            "    @functools.cached_property\n"
            "    def users(self) -> 'Users':\n"
            "        return Users()\n"
        )
        app = "def run(store: Store):\n    return store.users.get('x')\n"
        links = {**_PY_LINKS, "pkg/store.py": {**_PY_LINKS["pkg/store.py"], "functools": "external:functools"}}
        edges = _edges(tmp_path, _py_returned(store, app), links)
        assert (*_PY_GET, "type_engine") in _typed(edges)

    def test_an_unannotated_or_optional_property_types_the_hop(self, tmp_path: Path) -> None:
        for annotation in ("", " -> Users | None"):
            store = (
                "class Store:\n"
                "    @property\n"
                f"    def users(self){annotation}:\n"
                "        return Users()\n"
            )
            app = "def run(store: Store):\n    return store.users.get('x')\n"
            assert (*_PY_GET, "type_engine") in _typed(
                _edges(tmp_path, _py_returned(store, app), _PY_LINKS)
            ), annotation

    def test_a_plain_method_is_not_a_property(self, tmp_path: Path) -> None:
        store = "class Store:\n    def users(self) -> Users:\n        return Users()\n"
        app = "def run(store: Store):\n    return store.users.get('x')\n"
        assert not _typed(_edges(tmp_path, _py_returned(store, app), _PY_LINKS))

    def test_an_assigned_call_types_the_local(self, tmp_path: Path) -> None:
        store = "class Store:\n    def lookup(self) -> Users:\n        return Users()\n"
        app = "def run(store: Store):\n    u = store.lookup()\n    return u.get('x')\n"
        edges = _edges(tmp_path, _py_returned(store, app), _PY_LINKS)
        assert (*_PY_GET, "type_engine") in _typed(edges)

    def test_a_chained_call_types_the_outer_receiver(self, tmp_path: Path) -> None:
        store = "class Store:\n    def lookup(self) -> Users:\n        return Users()\n"
        app = "def run(store: Store):\n    return store.lookup().get('x')\n"
        edges = _edges(tmp_path, _py_returned(store, app), _PY_LINKS)
        assert (*_PY_GET, "type_engine") in _typed(edges)

    def test_an_unannotated_return_is_read_from_the_body(self, tmp_path: Path) -> None:
        store = "class Store:\n    def lookup(self):\n        return Users()\n"
        app = (
            "def run(store: Store):\n"
            "    u = store.lookup()\n"
            "    u.get('x')\n"
            "    return store.lookup().get('y')\n"
        )
        edges = _edges(tmp_path, _py_returned(store, app), _PY_LINKS)
        assert [e[:2] for e in edges].count(_PY_GET) == 2

    def test_a_rebound_local_types_nothing(self, tmp_path: Path) -> None:
        store = (
            "class Store:\n"
            "    def lookup(self) -> Users:\n"
            "        return Users()\n\n"
            "    def other(self):\n"
            "        return None\n"
        )
        for rebind in ("u = None", "u = store.other()", "for u in []: pass"):
            app = (
                "def run(store: Store):\n"
                "    u = store.lookup()\n"
                f"    {rebind}\n"
                "    return u.get('x')\n"
            )
            assert not _typed(_edges(tmp_path, _py_returned(store, app), _PY_LINKS))
        same_line = "def run(store: Store):\n    u = store.lookup(); u = 3\n    return u.get('x')\n"
        assert not _typed(_edges(tmp_path, _py_returned(store, same_line), _PY_LINKS))

    def test_an_async_def_types_only_an_awaited_call(self, tmp_path: Path) -> None:
        store = "class Store:\n    async def lookup(self) -> Users:\n        return Users()\n"
        awaited = "async def run(store: Store):\n    u = await store.lookup()\n    u.get('x')\n"
        edges = _edges(tmp_path, _py_returned(store, awaited), _PY_LINKS)
        assert (*_PY_GET, "type_engine") in _typed(edges)
        for app in (
            "async def run(store: Store):\n    u = store.lookup()\n    u.get('x')\n",
            "async def run(store: Store):\n    store.lookup().get('x')\n",
        ):
            assert not _typed(_edges(tmp_path, _py_returned(store, app), _PY_LINKS))

    def test_a_property_called_as_a_method_types_nothing(self, tmp_path: Path) -> None:
        store = (
            "class Store:\n    @property\n    def users(self) -> Users:\n        return Users()\n"
        )
        for app in (
            "def run(store: Store):\n    return store.users().get('x')\n",
            "def run(store: Store):\n    u = store.users()\n    return u.get('x')\n",
        ):
            assert not _typed(_edges(tmp_path, _py_returned(store, app), _PY_LINKS))

    def test_an_inner_call_keeps_only_a_dotted_receiver(self, tmp_path: Path) -> None:
        source = "def run(items):\n    self.client.get(1).close()\n    items[0].get(2).close()\n"
        parsed = _parse_all(tmp_path, {"m.py": ("python", source)})
        receivers = {c.line: c.receiver_call for c in parsed["m.py"].calls if c.target_name == "close"}
        assert receivers[2] == CallReceiver("get", "self.client", 1)
        assert receivers[3] is None


# --- go_chained_field_calls --------------------------------------------------

_GO_COMMAND = (
    "package cmd\n\n"
    "type GitCmd struct{}\n\n"
    "func (g *GitCmd) DiffFilesCh() {}\n\n"
    "type Base struct{}\n\n"
    "func (b *Base) Close() {}\n\n"
    "type Command struct {\n"
    "\t*Base\n"
    "\tCmd      *GitCmd `json:\"cmd\"`\n"
    "\tcommands []*GitCmd\n"
    "}\n\n"
)


class TestGoChainedFieldCalls:
    """Go names its receiver, so the head is a parameter; each hop a struct field."""

    def _edges(self, tmp_path: Path, body: str) -> list[tuple[str, str, float, str]]:
        return _chained(_edges(tmp_path, {"cmd/command.go": ("go", _GO_COMMAND + body)}))

    def test_a_field_types_the_chain(self, tmp_path: Path) -> None:
        body = "func (c *Command) Run() {\n\tc.Cmd.DiffFilesCh()\n}\n"
        assert self._edges(tmp_path, body) == [
            (
                "cmd/command.go::Command::Run",
                "cmd/command.go::GitCmd::DiffFilesCh",
                0.93,
                "receiver_chain_same_file",
            )
        ]

    def test_an_embedded_field_is_read_by_its_type_name(self, tmp_path: Path) -> None:
        body = "func (c *Command) Run() {\n\tc.Base.Close()\n}\n"
        assert [e[:2] for e in self._edges(tmp_path, body)] == [
            ("cmd/command.go::Command::Run", "cmd/command.go::Base::Close")
        ]

    def test_a_slice_field_yields_no_edge(self, tmp_path: Path) -> None:
        body = "func (c *Command) Run() {\n\tc.commands.DiffFilesCh()\n}\n"
        assert self._edges(tmp_path, body) == []

    def test_a_method_missing_on_the_field_type_yields_no_edge(self, tmp_path: Path) -> None:
        body = "func (c *Command) Run() {\n\tc.Cmd.Close()\n}\n"
        assert self._edges(tmp_path, body) == []

    def test_a_package_qualified_head_yields_no_edge(self, tmp_path: Path) -> None:
        """``pkg.Var.M()`` has the same shape as ``c.field.M()``, but ``pkg`` types nothing."""
        body = "func run() {\n\tconfig.Cmd.DiffFilesCh()\n}\n"
        assert self._edges(tmp_path, body) == []

    def test_a_field_type_declared_in_another_file_of_the_package(self, tmp_path: Path) -> None:
        """Go's package is its directory: ``GitCmd`` in a sibling file still types the hop."""
        files = {
            "cmd/git.go": (
                "go",
                "package cmd\n\ntype GitCmd struct{}\n\nfunc (g *GitCmd) DiffFilesCh() {}\n",
            ),
            "cmd/command.go": (
                "go",
                "package cmd\n\ntype Command struct {\n\tCmd *GitCmd\n}\n\n"
                "func (c *Command) Run() {\n\tc.Cmd.DiffFilesCh()\n}\n",
            ),
        }
        assert [(e[0], e[1], e[3]) for e in _chained(_edges(tmp_path, files))] == [
            (
                "cmd/command.go::Command::Run",
                "cmd/git.go::GitCmd::DiffFilesCh",
                "receiver_chain_import",
            )
        ]

    @pytest.mark.parametrize(
        "elsewhere",
        [
            # Another package's type of the name is not this one's.
            ["other/git.go"],
            # Two files of the package declaring it (build tags) refuse it.
            ["cmd/git_a.go", "cmd/git_b.go"],
        ],
    )
    def test_a_field_type_no_single_package_file_declares_yields_no_edge(
        self, tmp_path: Path, elsewhere: list[str]
    ) -> None:
        files = {
            path: (
                "go",
                f"package {path.split('/')[0]}\n\ntype GitCmd struct{{}}\n\n"
                "func (g *GitCmd) DiffFilesCh() {}\n",
            )
            for path in elsewhere
        }
        files["cmd/command.go"] = (
            "go",
            "package cmd\n\ntype Command struct {\n\tCmd *GitCmd\n}\n\n"
            "func (c *Command) Run() {\n\tc.Cmd.DiffFilesCh()\n}\n",
        )
        assert _chained(_edges(tmp_path, files)) == []

    def test_a_package_qualified_field_type_is_not_the_local_type(self, tmp_path: Path) -> None:
        """``fd *sftp.File`` wraps a foreign ``File``; its ``Write`` is not this file's."""
        source = (
            "package sftpfs\n\n"
            "type File struct {\n\tfd *sftp.File\n}\n\n"
            "func (f *File) Write(b []byte) {}\n\n"
            "func (f *File) WriteString(s string) {\n\tf.fd.Write([]byte(s))\n}\n"
        )
        assert _chained(_edges(tmp_path, {"sftpfs/file.go": ("go", source)})) == []


class TestCsChainedFieldCalls:
    @pytest.mark.parametrize(
        ("parameter", "local", "receiver"),
        [
            ("", "", "this._s.Users"),
            ("", "", "_s.Users"),
            ("Store store", "", "store.Users"),
            ("", "var store = new Store();", "store.Users"),
        ],
    )
    @pytest.mark.parametrize("member", ["public U Users { get; }", "public U Users;", "public U Users => null;"])
    def test_fields_and_properties_type_each_hop(
        self, tmp_path: Path, parameter: str, local: str, receiver: str, member: str
    ) -> None:
        source = (
            "class U {\n  public void Get() {}\n}\n"
            f"class Store {{\n  {member}\n}}\n"
            "class Other {\n  public void Get() {}\n}\n"
            f"class C {{\n  Store _s;\n  void Run({parameter}) {{\n"
            f"    {local}\n    {receiver}.Get();\n  }}\n}}\n"
        )
        parsed = _parse_all(tmp_path, {"A.cs": ("csharp", source)})
        calls = [c for c in parsed["A.cs"].calls if c.target_name == "Get"]
        assert [c.receiver_name for c in calls] == [receiver]
        edges = _edges(tmp_path, {"A.cs": ("csharp", source)})
        assert [e for e in edges if e[0] == "A.cs::C::Run" and e[1].endswith("::Get")] == [
            ("A.cs::C::Run", "A.cs::U::Get", 0.93, "type_engine")
        ]

    @pytest.mark.parametrize("receiver", ["this._s.Users", "_s.Users"])
    def test_a_property_written_on_its_class_line_types_a_hop(
        self, tmp_path: Path, receiver: str
    ) -> None:
        source = (
            "class U {\n  public void Get() {}\n}\n"
            "class S { public U Users { get; } }\n"
            f"class C {{\n  S _s;\n  void Run() {{ {receiver}.Get(); }}\n}}\n"
        )
        edges = _edges(tmp_path, {"A.cs": ("csharp", source)})
        assert [e[:2] for e in edges] == [("A.cs::C::Run", "A.cs::U::Get")]

    def test_an_external_hop_does_not_use_another_types_method(self, tmp_path: Path) -> None:
        source = (
            "class U {\n  public void Get() {}\n}\n"
            "class S {\n  public External Users { get; }\n}\n"
            "class C {\n  S _s;\n  void Run() { this._s.Users.Get(); }\n}\n"
        )
        parsed = _parse_all(tmp_path, {"A.cs": ("csharp", source)})
        assert [c.receiver_name for c in parsed["A.cs"].calls] == ["this._s.Users"]
        assert not _edges(tmp_path, {"A.cs": ("csharp", source)})

    def test_a_type_parameter_is_not_a_same_named_nominal_type(self, tmp_path: Path) -> None:
        source = (
            "class T {\n  public void Get() {}\n}\n"
            "class C<T> {\n  public T Users { get; }\n"
            "  void Run() { this.Users.Get(); }\n}\n"
        )
        assert not _edges(tmp_path, {"A.cs": ("csharp", source)})

    def test_a_qualified_external_type_is_not_a_same_named_local_type(self, tmp_path: Path) -> None:
        source = (
            "class Users {\n  public void Get() {}\n}\n"
            "class Store {\n  public External.Users Users { get; }\n}\n"
            "class C {\n  Store _s;\n  void Run() { this._s.Users.Get(); }\n}\n"
        )
        assert not _edges(tmp_path, {"A.cs": ("csharp", source)})

    def test_a_qualified_head_field_is_not_a_same_named_local_type(self, tmp_path: Path) -> None:
        source = (
            "class U {\n  public void Get() {}\n}\n"
            "class Store {\n  public U Users { get; }\n}\n"
            "class C {\n  External.Store _s;\n  void Run() {\n    _s.Users.Get();\n  }\n}\n"
        )
        edges = _edges(tmp_path, {"A.cs": ("csharp", source)})
        assert not [e for e in edges if e[0] == "A.cs::C::Run"]

    @pytest.mark.parametrize(
        "receiver", ["items[0].Users", "Make().Users", "((S) obj).Users", "store?.Users"]
    )
    def test_a_receiver_that_is_no_path_is_not_named(self, tmp_path: Path, receiver: str) -> None:
        # The one ``Get`` of the repo, which a guess by name would take.
        source = (
            "class U {\n  public void Get() {}\n}\n"
            f"class C {{\n  void Run() {{ {receiver}.Get(); }}\n}}\n"
        )
        files = {"A.cs": ("csharp", source)}
        calls = [c for c in _parse_all(tmp_path, files)["A.cs"].calls if c.target_name == "Get"]
        assert [c.receiver_name for c in calls] == [None]
        assert not [e for e in _edges(tmp_path, files) if e[1] == "A.cs::U::Get"]

    @pytest.mark.parametrize("receiver", ["_root.A.B.Leaf", "this._root.A.B.Leaf"])
    def test_a_path_of_any_depth_is_typed(self, tmp_path: Path, receiver: str) -> None:
        source = (
            "class Leaf {\n  public void Get() {}\n}\n"
            "class B {\n  public Leaf Leaf { get; }\n}\n"
            "class A {\n  public B B { get; }\n}\n"
            "class Root {\n  public A A { get; }\n}\n"
            "class C {\n  Root _root;\n"
            f"  void Run() {{ {receiver}.Get(); }}\n}}\n"
        )
        edges = _edges(tmp_path, {"A.cs": ("csharp", source)})
        assert [e[:2] for e in edges] == [("A.cs::C::Run", "A.cs::Leaf::Get")]


def test_a_go_chain_that_starts_on_a_field_links_every_call(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "query/query.go": (
            "go",
            "package query\n\ntype Store struct{}\n\ntype Query struct{}\n\n"
            "func (s *Store) NewQuery() *Query { return nil }\n"
            "func (q *Query) Limit(n int) *Query { return q }\n"
            "func (q *Query) Run() {}\n",
        ),
        "api/api.go": (
            "go",
            'package api\n\nimport "m/query"\n\ntype handler struct{ store *query.Store }\n\n'
            "func (h *handler) list() {\n\th.store.NewQuery().Limit(1).Run()\n}\n",
        ),
    }, {"api/api.go": {"m/query": "query/query.go"}})  # fmt: skip
    assert {callee for caller, callee, *_ in edges if caller.endswith("list")} == {
        "query/query.go::Store::NewQuery",
        "query/query.go::Query::Limit",
        "query/query.go::Query::Run",
    }


def test_a_go_chain_through_an_interface_follows_the_written_result(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "store/store.go": (
            "go",
            'package store\n\nimport "database/sql"\n\ntype Job struct{}\n\nfunc (j *Job) Run() {}\n\n'
            "type Store interface {\n\tNew() *Job\n\tConn() *sql.DB\n}\n",
        ),
        "api/api.go": (
            "go",
            'package api\n\nimport "m/store"\n\ntype runner struct{}\n\n'
            "func (r *runner) Run() {}\nfunc (r *runner) Close() {}\n\n"
            "type handler struct{ store store.Store }\n\n"
            "func (h *handler) field() {\n\th.store.New().Run()\n\th.store.Conn().Close()\n}\n"
            "func given(s store.Store) {\n\ts.New().Run()\n\ts.Conn().Close()\n}\n",
        ),
    }, {"api/api.go": {"m/store": "store/store.go"}})  # fmt: skip
    called = {"store/store.go::Store::New", "store/store.go::Store::Conn", "store/store.go::Job::Run"}
    for name in ("field", "given"):
        assert {callee for caller, callee, *_ in edges if caller.endswith(name)} == called
