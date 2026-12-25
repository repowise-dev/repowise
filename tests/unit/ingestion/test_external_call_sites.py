"""Calls into packages: kept beside the graph for proven import bindings only."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.external_calls import ExternalCallSite, package_root
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import parse_file
from tests.unit._open_calls import open_calls

_LANG = {".py": "python", ".ts": "typescript", ".js": "javascript"}


def _build(tmp_path: Path, files: dict[str, str]) -> GraphBuilder:
    builder = GraphBuilder(repo_path=tmp_path)
    for rel, src in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        # Bytes, so the file on disk matches what was parsed on every platform.
        path.write_bytes(src.encode("utf-8"))
        info = FileInfo(
            path=rel,
            abs_path=str(path),
            language=_LANG[path.suffix],  # type: ignore[arg-type]
            size_bytes=path.stat().st_size,
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        builder.add_file(parse_file(info, src.encode("utf-8")))
    builder.build()
    return builder


def _sites(builder: GraphBuilder) -> list[tuple]:
    found = [s for sites in (builder.external_call_sites or {}).values() for s in sites]
    # Python and JS record calls only.
    assert {s.kind for s in found} <= {"call"}
    return sorted(
        (s.file_path, s.line, s.caller_symbol_id, s.module, s.symbol_path, s.binding)
        for s in found
    )


@pytest.mark.parametrize(
    ("rel", "src", "expected"),
    [
        (
            "a.py",
            "from yaml import safe_load as sl\n\ndef f(x):\n    sl(x)\n",
            ("a.py", 4, "a.py::f", "yaml", "safe_load", "named"),
        ),
        (
            "a.py",
            "import requests\n\ndef f(x):\n    requests.get(x)\n",
            ("a.py", 4, "a.py::f", "requests", "get", "module"),
        ),
        (
            "a.py",
            "import numpy as np\n\ndef f(x):\n    np.linalg.norm(x)\n",
            ("a.py", 4, "a.py::f", "numpy", "linalg.norm", "module"),
        ),
        (
            "a.py",
            "import os.path\n\ndef f(x):\n    os.path.join(x)\n",
            ("a.py", 4, "a.py::f", "os.path", "join", "module"),
        ),
        (
            "b.ts",
            "import { merge } from 'lodash';\nexport function g(x: any) {\n  merge(x);\n}\n",
            ("b.ts", 3, "b.ts::g", "lodash", "merge", "named"),
        ),
        (
            "b.ts",
            "import * as fs from 'fs';\nexport function g(x: any) {\n  fs.readFileSync(x);\n}\n",
            ("b.ts", 3, "b.ts::g", "fs", "readFileSync", "module"),
        ),
        (
            "b.ts",
            "import axios from 'axios';\nexport function g(x: any) {\n  axios.get(x);\n}\n",
            ("b.ts", 3, "b.ts::g", "axios", "default.get", "default"),
        ),
        (
            "c.js",
            "const cp = require('child_process');\nfunction g(x) {\n  cp.exec(x);\n}\n",
            ("c.js", 3, "c.js::g", "child_process", "exec", "module"),
        ),
        (
            "c.js",
            "const { spawn } = require('child_process');\nfunction g(x) {\n  spawn(x);\n}\n",
            ("c.js", 3, "c.js::g", "child_process", "spawn", "named"),
        ),
    ],
)
def test_each_proven_binding_form_is_recorded(
    tmp_path: Path, rel: str, src: str, expected: tuple
) -> None:
    assert _sites(_build(tmp_path, {rel: src})) == [expected]


def test_a_parameter_named_like_the_import_is_not_the_package(tmp_path: Path) -> None:
    src = "import requests\n\ndef f(requests):\n    requests.get(1)\n"
    assert _sites(_build(tmp_path, {"a.py": src})) == []


def test_a_function_local_import_binds_only_its_function(tmp_path: Path) -> None:
    src = (
        "def f(x):\n    import requests\n    requests.get(x)\n\n"
        "def g(requests_like):\n    requests.get(1)\n"
    )
    sites = _sites(_build(tmp_path, {"a.py": src}))
    assert [s[2] for s in sites] == ["a.py::f"]


def test_a_require_in_one_function_does_not_bind_another(tmp_path: Path) -> None:
    src = (
        "function f(x) {\n  const cp = require('child_process');\n  cp.exec(x);\n}\n"
        "function g(x) {\n  cp.exec(x);\n}\n"
    )
    sites = _sites(_build(tmp_path, {"c.js": src}))
    assert [s[2] for s in sites] == ["c.js::f"]


def test_a_repo_barrel_re_exporting_a_package_is_not_followed(tmp_path: Path) -> None:
    files = {
        "lib/index.ts": "export { merge } from 'lodash';\n",
        "app.ts": "import { merge } from './lib';\nexport function g(x: any) {\n  merge(x);\n}\n",
    }
    sites = _sites(_build(tmp_path, files))
    assert [s for s in sites if s[0] == "app.ts"] == []


@pytest.mark.parametrize(
    ("chain", "called"),
    [("requests.Session().get(x)", ["Session", "get"]), ("requests.get(x).json()", ["get"])],
)
def test_a_chained_call_is_recorded_only_on_a_value_of_a_known_type(
    tmp_path: Path, chain: str, called: list[str]
) -> None:
    src = f"import requests\n\ndef f(x):\n    {chain}\n"
    assert [s[4] for s in _sites(_build(tmp_path, {"a.py": src}))] == called


def test_a_call_into_repo_code_is_an_edge_not_a_package_call(tmp_path: Path) -> None:
    files = {
        "util.py": "def helper(x):\n    return x\n",
        "a.py": "from util import helper\n\ndef f(x):\n    helper(x)\n",
    }
    builder = _build(tmp_path, files)
    assert _sites(builder) == []
    assert builder.graph().has_edge("a.py::f", "util.py::helper")


def test_package_calls_add_no_graph_node_or_edge(tmp_path: Path) -> None:
    src = (
        "import requests\nfrom yaml import safe_load\n\n"
        "def f(x):\n    requests.get(x)\n    safe_load(x)\n"
    )
    builder = _build(tmp_path, {"a.py": src})
    graph = builder.graph()
    assert len(_sites(builder)) == 2
    assert not any(
        d.get("edge_type") in ("calls", "references")
        and (str(u).startswith("external:") or str(v).startswith("external:"))
        for u, v, d in graph.edges(data=True)
    )
    # Only the file's import edges reach the package nodes.
    assert {
        d["edge_type"] for _, v, d in graph.edges(data=True) if str(v).startswith("external:")
    } == {"imports"}


def test_a_full_build_has_no_scope(tmp_path: Path) -> None:
    builder = _build(tmp_path, {"a.py": "import requests\n\ndef f(x):\n    requests.get(x)\n"})
    assert builder.external_call_scope is None
    assert set(builder.external_call_sites or {}) == {"a.py"}


def test_record_round_trips_and_package_roots() -> None:
    site = ExternalCallSite(
        "a.py", 1, "a.py::f", "npm", "@s/p/sub", "@s/p", "external:@s/p/sub", "x", "y", "named"
    )
    assert ExternalCallSite.from_dict(site.as_dict()) == site
    assert package_root("npm", "@s/p/sub") == "@s/p"
    assert package_root("npm", "lodash/merge") == "lodash"
    assert package_root("pypi", "os.path") == "os"


def test_a_path_alias_is_never_a_package(tmp_path: Path) -> None:
    src = "import { cn } from '@/lib/utils';\nexport function g(x: any) {\n  cn(x);\n}\n"
    assert _sites(_build(tmp_path, {"b.ts": src})) == []


def test_an_unresolved_module_under_a_repo_directory_is_repo_code(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "a.py": "from app.missing import thing\n\ndef f(x):\n    thing(x)\n",
    }
    assert _sites(_build(tmp_path, files)) == []


def test_a_module_level_rebind_hides_the_import(tmp_path: Path) -> None:
    src = "import requests\nrequests = object()\n\ndef f(x):\n    requests.get(x)\n"
    assert _sites(_build(tmp_path, {"a.py": src})) == []


def test_two_imports_of_one_name_bind_neither_provably(tmp_path: Path) -> None:
    src = (
        "try:\n    import ujson as json\nexcept ImportError:\n    import json\n\n"
        "def f(x):\n    json.dumps(x)\n"
    )
    assert _sites(_build(tmp_path, {"a.py": src})) == []


def test_a_module_jest_mock_replaces_is_not_the_package(tmp_path: Path) -> None:
    src = (
        "const rimraf = require('rimraf');\nconst _ = require('lodash');\n"
        "jest.mock('rimraf');\n"
        "test('x', () => {\n  rimraf.mockResolvedValue(1);\n  _.merge({});\n});\n"
    )
    sites = _sites(_build(tmp_path, {"__tests__/a.test.js": src}))
    assert [s[3] for s in sites] == ["lodash"]


def test_a_mock_in_one_file_leaves_another_files_calls(tmp_path: Path) -> None:
    files = {
        "a.test.js": "const rimraf = require('rimraf');\njest.mock('rimraf');\nrimraf.sync('x');\n",
        "b.js": "const rimraf = require('rimraf');\nfunction g(x) {\n  rimraf.sync(x);\n}\n",
    }
    assert [s[0] for s in _sites(_build(tmp_path, files))] == ["b.js"]


@pytest.mark.parametrize(
    "mock",
    [
        "vi.mock('axios', () => ({ default: { get: vi.fn() } }));",
        'vi.doMock("axios");',
        "jest.unstable_mockModule('axios', () => ({ default: { get: jest.fn() } }));",
        # A factory that reads a hoisted double still swaps the module.
        "const { get } = vi.hoisted(() => ({ get: vi.fn() }));\n"
        "vi.mock('axios', () => ({ default: { get } }));",
    ],
)
def test_vitest_and_esm_mocks_replace_the_package(tmp_path: Path, mock: str) -> None:
    src = (
        "import { vi, test } from 'vitest';\nimport axios from 'axios';\n"
        f"{mock}\n"
        "test('x', () => {\n  axios.get('/u');\n});\n"
    )
    # ``vi.mock`` and ``test`` are real calls into vitest; ``axios.get`` runs the mock.
    assert {s[3] for s in _sites(_build(tmp_path, {"src/a.test.ts": src}))} == {"vitest"}


@pytest.mark.parametrize(
    "mock",
    [
        "jest.mock('axios', () => ({ ...jest.requireActual('axios'), post: jest.fn() }));",
        "vi.mock('axios', async (importOriginal) => ({ ...(await importOriginal()) }));",
        # A factory passed by name may keep the original; it is not read.
        "const factory = () => ({ ...jest.requireActual('axios') });\njest.mock('axios', factory);",
    ],
)
def test_a_partial_mock_keeps_the_package(tmp_path: Path, mock: str) -> None:
    src = f"const axios = require('axios');\n{mock}\naxios.get('/u');\n"
    assert {s[3] for s in _sites(_build(tmp_path, {"a.test.js": src}))} == {"axios"}


def test_a_full_mock_stays_a_mock_when_the_file_reads_the_original_elsewhere(
    tmp_path: Path,
) -> None:
    src = (
        "const axios = require('axios');\n"
        "jest.mock('axios', () => ({ get: jest.fn() }));\n"
        "const real = jest.requireActual('axios');\n"
        "axios.get('/u');\n"
    )
    assert _sites(_build(tmp_path, {"a.test.js": src})) == []


def test_a_manual_mock_directory_replaces_the_package_in_tests_only(tmp_path: Path) -> None:
    files = {
        "commands/__mocks__/@scope/output.js": "module.exports = jest.fn();\n",
        "commands/__tests__/run.test.js": (
            "const output = require('@scope/output');\ntest('x', () => {\n  output.logged();\n});\n"
        ),
        "commands/run.js": (
            "const output = require('@scope/output');\nfunction run(x) {\n  output(x);\n}\n"
        ),
    }
    assert [s[0] for s in _sites(_build(tmp_path, files))] == ["commands/run.js"]


def test_a_check_that_raises_marks_the_build_incomplete(tmp_path: Path, monkeypatch) -> None:
    from repowise.core.ingestion import call_external

    def boom(self, file_path, call):
        raise IndexError("short source")

    monkeypatch.setattr(call_external.ExternalCallsMixin, "_external_call_site", boom)
    builder = _build(tmp_path, {"a.py": "import requests\n\ndef f(x):\n    requests.get(x)\n"})
    assert builder.external_call_sites == {}
    assert builder.external_calls_complete is False


def _typed(builder: GraphBuilder) -> set[tuple]:
    """``(file, line, receiver, type, method, how the type is known)`` of the typed rows."""
    return {
        (s.file_path, s.line, s.local_name, s.module, s.symbol_path, s.binding)
        for sites in (builder.external_call_sites or {}).values()
        for s in sites
        if s.binding in ("declared", "constructed", "returned", "inherited")
    }


_PY_CLIENT = """\
import httpx
import requests


class Api:
    shared: httpx.Client
    late: requests.Session | None = None

    def __init__(self, given: httpx.AsyncClient):
        self.c = httpx.Client()
        self.given = given
        self.s = requests.session()

    def run(self, url):
        self.c.get(url)
        self.shared.post(url)
        self.given.put(url)
        self.s.get(url)
        self.late.get(url)
        with httpx.Client() as local:
            local.head(url)
        httpx.Client().get(url)


class Own(requests.Session):
    def get(self, url):
        return self.request("GET", url)


def make():
    return httpx.Client()
"""


def test_a_python_call_on_a_library_value_names_its_type(tmp_path: Path) -> None:
    use = "from api import Api, Own, make\n\ndef f(api: Api):\n    api.c.get(1)\n    make().get(1)\n    Own().get(1)\n    Own().post(1)\n"
    assert _typed(_build(tmp_path, {"api.py": _PY_CLIENT, "use.py": use})) == {
        ("api.py", 15, "self.c", "httpx.Client", "get", "constructed"),
        ("api.py", 16, "self.shared", "httpx.Client", "post", "declared"),
        ("api.py", 17, "self.given", "httpx.AsyncClient", "put", "declared"),
        ("api.py", 18, "self.s", "requests.Session", "get", "returned"),
        ("api.py", 19, "self.late", "requests.Session", "get", "declared"),
        ("api.py", 21, "local", "httpx.Client", "head", "constructed"),
        ("api.py", 22, "Client()", "httpx.Client", "get", "constructed"),
        ("api.py", 27, "self", "requests.Session", "request", "inherited"),
        ("use.py", 4, "api.c", "httpx.Client", "get", "constructed"),
        ("use.py", 5, "make()", "httpx.Client", "get", "constructed"),
        # ``get`` is the repo's own.
        ("use.py", 7, "Own()", "requests.Session", "post", "inherited"),
    }


def test_a_typescript_call_on_a_library_value_names_its_type(tmp_path: Path) -> None:
    api = (
        "import axios, { AxiosInstance } from 'axios';\n"
        "import { Pool } from 'pg';\n"
        "export const api = axios.create({});\n"
        "export class Repo {\n"
        "  private pool = new Pool();\n"
        "  constructor(private http: AxiosInstance) {}\n"
        "  run() {\n"
        "    this.pool.query('x');\n"
        "    this.http.get('x');\n"
        "  }\n"
        "}\n"
    )
    use = "import { api } from './api';\nexport function f(o: any) {\n  api.get('x');\n  o.get('x');\n}\n"
    assert _typed(_build(tmp_path, {"api.ts": api, "use.ts": use})) == {
        ("api.ts", 8, "this.pool", "pg.Pool", "query", "constructed"),
        ("api.ts", 9, "this.http", "axios.AxiosInstance", "get", "declared"),
        ("use.ts", 3, "api", "axios.AxiosInstance", "get", "returned"),
    }


@pytest.mark.parametrize(
    "body",
    [
        # Two places give it different types.
        "    c = httpx.Client() if x else requests.Session()\n    c.get(x)\n",
        "    c = httpx.Client()\n    if x:\n        c = other(x)\n    c.get(x)\n",
        # What a function of the library gives is not known.
        "    c = httpx.build(x)\n    c.get(x)\n",
        "    x.get(x)\n",
        # A function, though it is written like a class.
        "    from multiprocessing import Event\n    Event().wait()\n",
        # The attribute of an object holds the column's value.
        "    from models import Row\n    Row().name.lower()\n    Row().other.save()\n",
    ],
)
def test_a_value_of_no_certain_library_type_gives_no_row(tmp_path: Path, body: str) -> None:
    src = f"import httpx\nimport requests\nfrom unknown import other\n\ndef f(x):\n{body}"
    row = (
        "from django.db import models\nfrom sqlalchemy.orm import Mapped\n\n"
        "class Row:\n    name: Mapped[str]\n    other: models.ForeignKey[int] = make()\n"
    )
    assert _typed(_build(tmp_path, {"a.py": src, "models.py": row})) == set()


def test_a_method_that_two_library_classes_may_have_gives_no_row(tmp_path: Path) -> None:
    src = (
        "import httpx\nimport requests\n\n"
        "class One(httpx.Client):\n    def a(self):\n        self.get(1)\n        super().get(1)\n\n"
        "class Two(One, requests.Session):\n    def b(self):\n        self.get(1)\n        super().get(1)\n\n"
        "def f(x):\n    One().get(x)\n    Two().get(x)\n"
    )
    assert _typed(_build(tmp_path, {"a.py": src})) == {
        ("a.py", 6, "self", "httpx.Client", "get", "inherited"),
        ("a.py", 7, "super()", "httpx.Client", "get", "inherited"),
        ("a.py", 15, "One()", "httpx.Client", "get", "inherited"),
    }


def test_what_an_import_binds_is_no_value_of_a_type(tmp_path: Path) -> None:
    src = (
        "import axios from 'axios';\nimport Redis from 'ioredis';\n"
        "export function f(r: Redis) {\n  axios.get<string>('x');\n  r.get('x');\n}\n"
    )
    assert _typed(_build(tmp_path, {"a.ts": src})) == {
        ("a.ts", 5, "r", "ioredis.default", "get", "declared")
    }


@pytest.mark.parametrize(
    "imported, body",
    [
        ("import tempfile", "    with tempfile.TemporaryDirectory() as d:\n        d.strip()\n"),
        ("import threading", "    with threading.Lock() as held:\n        held.real(x)\n"),
        ("from fastapi import Query", "    q = Query(None)\n    q.strip()\n"),
        ("from sqlmodel import Field", "    q = Field(None)\n    q.strip()\n"),
        ("from colors import Color", "    Color.Red.mix(x)\n    c = Color.Red\n    c.mix(x)\n"),
        ("from werkzeug.local import LocalProxy", "    p = LocalProxy(x)\n    p.log(x)\n"),
        ("import wrapt", "    p = wrapt.ObjectProxy(x)\n    p.log(x)\n"),
    ],
)
def test_a_library_name_that_gives_something_else_types_no_value(
    tmp_path: Path, imported: str, body: str
) -> None:
    src = f"{imported}\n\ndef f(x):\n{body}"
    assert _typed(_build(tmp_path, {"a.py": src})) == set()


def test_a_constant_of_a_library_class_is_no_value_of_a_type(tmp_path: Path) -> None:
    src = (
        "import * as vscode from 'vscode';\nimport { Mode } from 'modes';\n"
        "const MODE = vscode.ExtensionMode.Production;\n"
        "export function f(kept: vscode.Uri) {\n"
        "  const mode = vscode.ExtensionMode.Production;\n  mode.big();\n  MODE.big();\n"
        "  Mode.On.big();\n  const all = Mode;\n  all.big();\n  kept.fsPath();\n}\n"
    )
    assert _typed(_build(tmp_path, {"a.ts": src})) == {
        ("a.ts", 11, "kept", "vscode.Uri", "fsPath", "declared")
    }


def test_an_attribute_that_a_subclass_makes_again_has_no_certain_type(tmp_path: Path) -> None:
    one = (
        "import httpx\nimport requests\n\nclass A:\n    def __init__(self):\n"
        "        self.c = httpx.Client()\n\n    def go(self, x):\n        self.c.get(x)\n"
    )
    other = "\nclass B(A):\n    def __init__(self):\n        self.c = requests.Session()\n"
    assert [row[1] for row in _typed(_build(tmp_path / "alone", {"a.py": one}))] == [9]
    assert _typed(_build(tmp_path / "both", {"a.py": one + other})) == set()


_PY_MAKER = """import httpx
import requests

class A:
    def make(self):
        return httpx.Client()

    def __init__(self):
        self.c = self.make()

    def go(self, x):
        self.make().get(x)
        self.c.get(x)
"""
_TS_MAKER = """import Redis from 'ioredis';
import { Pool } from 'pg';
export class A {
  c = new Redis();
  make() { return new Redis(); }
  get made() { return new Redis(); }
  go() { this.c.get(1); this.make().get(1); this.made.get(1); }
}
"""


@pytest.mark.parametrize(
    "rel, src, below, rows",
    [
        ("a.py", _PY_MAKER, "class B(A):\n    def make(self):\n        return requests.Session()\n", 2),
        ("a.py", _PY_MAKER, "class B(A):\n    make = requests.Session\n", 2),
        (
            "a.py",
            _PY_MAKER,
            "class B(A):\n    def __init__(self):\n        self.make = requests.Session\n",
            2,
        ),
        ("a.ts", _TS_MAKER, "class B extends A { make() { return new Pool() as any; } }\n", 3),
        ("a.ts", _TS_MAKER, "class B extends A { get made() { return new Pool() as any; } }\n", 3),
        ("a.ts", _TS_MAKER, "class B extends A { c = new Pool() as any; }\n", 3),
    ],
)
def test_what_a_subclass_makes_otherwise_has_no_certain_type(
    tmp_path: Path, rel: str, src: str, below: str, rows: int
) -> None:
    assert len(_typed(_build(tmp_path / "alone", {rel: src}))) == rows
    left = _typed(_build(tmp_path / "both", {rel: src + below}))
    assert len(left) == (0 if rel == "a.py" else rows - 1)


@pytest.mark.parametrize(
    "decorator, typed",
    [
        ("@contextmanager", False),
        ("@app.task(bind=True)", False),
        ("@lru_cache(maxsize=1)", True),
        ("@functools.cache", True),
    ],
)
def test_a_decorated_function_is_read_where_the_decorator_keeps_its_result(
    tmp_path: Path, decorator: str, typed: bool
) -> None:
    src = (
        "import functools\nfrom contextlib import contextmanager\nfrom functools import lru_cache\n"
        f"import httpx\nfrom tasks import app\n\n{decorator}\ndef make():\n    return httpx.Client()\n\n"
        "def f(x):\n    make().get(x)\n    c = make()\n    c.get(x)\n"
    )
    assert len(_typed(_build(tmp_path, {"a.py": src}))) == (2 if typed else 0)


@pytest.mark.parametrize("name", ["c", "c: ClassVar", "c: typing.Final"])
def test_a_class_body_value_has_no_certain_type_on_an_instance(tmp_path: Path, name: str) -> None:
    src = (
        "import typing\nfrom typing import ClassVar\nfrom colors import Color\n\n"
        f"class A:\n    {name} = Color.Red\n\n"
        "    def go(self, x):\n        self.c.mix(x)\n"
    )
    assert _typed(_build(tmp_path, {"a.py": src})) == set()


def test_a_typed_row_leaves_the_call_open(tmp_path: Path) -> None:
    src = (
        "import httpx\n\nclass One:\n    def get(self): ...\n\nclass Two:\n    def get(self): ...\n\n"
        "def f(x):\n    c = httpx.Client()\n    c.get(x)\n"
    )
    built = _build(tmp_path, {"a.py": src})
    assert [row[1] for row in _typed(built)] == [11]
    assert "get" in {call.name for call in open_calls(built.graph())}


def test_a_typed_call_in_a_test_file_gives_no_row(tmp_path: Path) -> None:
    src = "import httpx\n\ndef f(x):\n    c = httpx.Client()\n    c.get(x)\n"
    built = _build(tmp_path, {"a.py": src, "tests/test_a.py": src})
    assert _typed(built) == {("a.py", 5, "c", "httpx.Client", "get", "constructed")}
    # The call on the import itself is kept there as before.
    assert ("tests/test_a.py", 4, "tests/test_a.py::f", "httpx", "Client", "module") in _sites(built)


def test_a_value_of_a_type_under_a_repo_directory_is_repo_code(tmp_path: Path) -> None:
    src = "from httpx.gen import Client\n\ndef f(x):\n    c = Client()\n    c.get(x)\n"
    assert _typed(_build(tmp_path, {"a.py": src, "httpx/other.py": "x = 1\n"})) == set()
