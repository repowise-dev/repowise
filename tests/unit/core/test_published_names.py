"""Every way a package hands a name on keeps it published."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from repowise.core.changes import published_npm
from repowise.core.changes import published_python as python

_MAIN = {"name": "p", "main": "dist/index.js"}


class _Source:
    """One commit's files, held in memory."""

    def __init__(self, files):
        self.files = {p: t if isinstance(t, str) else json.dumps(t) for p, t in files.items()}

    def read(self, _sha, paths):
        return {p: self.files[p].encode() for p in paths if p in self.files}


@pytest.fixture
def npm(monkeypatch):
    """The names published from *path*: ``None`` is every one, ``"open"`` a package not read."""
    monkeypatch.setattr(published_npm, "_tree", lambda source, _sha: set(source.files))

    def published(files, path="src/a.ts", manifest=None):
        manifest = manifest or _MAIN
        text = "export function foo() {}\nexport function keep() {}\n"
        source = _Source({path: text, **files})
        got = published_npm.read_npm_published(source, "sha", {path: ""}, {"": manifest})
        return got.get(path, "open")

    return published


@pytest.mark.parametrize(
    "index",
    [
        'export * as util from "./a";\n',
        'import * as util from "./a";\nexport { util };\n',
        'import a = require("./a");\nexport = a;\n',
        'export import util = require("./a");\n',
        'export const load = () => import("./a");\n',
        'module.exports = { ...require("./a") };\n',
        'Object.assign(module.exports, require("./a"));\n',
    ],
)
def test_a_module_handed_on_whole_publishes_every_name(npm, index):
    assert npm({"src/index.ts": index}) is None


@pytest.mark.parametrize(
    "index",
    [
        'import { foo } from "./a";\nexport default { foo };\n',
        'import { foo } from "./a";\nexport const bar = foo;\n',
        'export {\n  // the one, } not all\n  foo,\n} from "./a";\n',
        'import {\n  foo, // yes\n} from "./a";\nexport { /* a */ foo as bar };\n',
    ],
)
def test_an_imported_name_used_as_a_value_or_beside_a_comment_is_published(npm, index):
    assert npm({"src/index.ts": index}) == {"foo"}


@pytest.mark.parametrize(
    "index",
    [
        'export * from "@/a";\n',
        'export * from "#a";\n',
        'export * from "p/a";\n',
        'export * from "./generated";\n',
        "module.exports = require(name);\n",
    ],
)
def test_an_import_that_leads_nowhere_leaves_the_package_open(npm, index):
    assert npm({"src/index.ts": index}) == "open"


def test_another_package_or_a_stylesheet_is_no_doubt(npm):
    index = 'export * from "react";\nexport { join } from "node:path";\nimport "./a.css";\n'
    manifest = {**_MAIN, "peerDependencies": {"react": "*"}}
    assert npm({"src/index.ts": index}, manifest=manifest) == frozenset()


@pytest.mark.parametrize(
    ("manifest", "files", "path"),
    [
        ({"main": "./lib"}, {"lib/index.js": 'exports.a = require("./a");\n'}, "lib/a.ts"),
        ({"main": "index"}, {"index.ts": 'export * from "./a";\n'}, "a.ts"),
        ({"main": "dist/index"}, {"src/index.ts": 'export * from "./a";\n'}, "src/a.ts"),
        # No ``exports`` and a script as written: ``p/lib/a`` can be imported too.
        ({"main": "index.js"}, {"index.js": "exports.z = 1;\n"}, "lib/a.js"),
        ({}, {"index.js": "exports.z = 1;\n"}, "lib/a.js"),
        ({"types": "index.d.ts"}, {"index.d.ts": "export declare const z: number;\n"}, "a.js"),
        (
            {"exports": {".": "./src/index.ts", "./x/": "./src/"}},
            {"src/index.ts": "export const z = 1;\n"},
            "src/a.ts",
        ),
        (
            {"main": "dist/index.js", "publishConfig": {"exports": {"./a": "./dist/a.js"}}},
            {"src/index.ts": "export const z = 1;\n"},
            "src/a.ts",
        ),
        (
            {"main": "dist/index.js"},
            {"src/index.ts": "export const z = 1;\n", "extra/package.json": '{"main": "../src/a"}'},
            "src/a.ts",
        ),
    ],
)
def test_an_entry_is_found_the_way_node_finds_it_or_leaves_the_package_open(
    npm, manifest, files, path
):
    assert npm(files, path=path, manifest={"name": "p", **manifest}) in (None, "open")


def test_an_entry_is_read_through_its_build_folder_and_the_packages_own_name(npm):
    manifest = {
        "name": "p",
        "exports": {
            ".": {"types": "./esm/index.d.mts", "import": "./esm/index.mjs"},
            "./react/x": "./react/x.js",
            "./*": "./*",
        },
        "typesVersions": {"<4.0": {"*": ["ts3.4/*"]}},
    }
    files = {
        "src/index.ts": 'export * from "p/react/x";\n',
        "src/react/x.ts": 'export { foo } from "../a";\n',
    }
    assert npm({**files}, manifest=manifest) == {"foo"}


def test_a_published_class_publishes_its_bases_and_the_types_it_names(npm):
    files = {
        "src/index.ts": 'export { Client } from "./client";\n',
        "src/client.ts": (
            'import { Base } from "./base";\nimport { Reply } from "./reply";\n'
            'import { clean } from "./a";\n'
            "export class Client extends Base {\n"
            "  send(text: string): Reply {\n    return clean(text);\n  }\n}\n"
        ),
        "src/base.ts": "export class Base {}\nexport function inner() {}\n",
        "src/reply.ts": "export class Reply {}\n",
    }
    # A helper only its body calls stays inside.
    assert npm(files) == frozenset()
    source = _Source({"src/a.ts": "export const clean = 1;\n", **files})
    paths = {"src/base.ts": "", "src/reply.ts": ""}
    assert published_npm.read_npm_published(source, "sha", paths, {"": _MAIN}) == {
        "src/base.ts": {"Base"},
        "src/reply.ts": {"Reply"},
    }


def test_a_tree_or_a_barrel_that_cannot_be_read_leaves_the_package_open(npm, monkeypatch):
    # A file that parses only in part publishes all of each module it names.
    broken = 'export const = {{{\nexport { keep } from "./a";\n'
    assert npm({"src/index.ts": 'export * from "./b";\n', "src/b.ts": broken}) is None
    monkeypatch.setattr(published_npm, "MAX_READ", 1)
    assert npm({"src/index.ts": 'export * from "./b";\n', "src/b.ts": ""}) == "open"
    monkeypatch.setattr(published_npm, "_tree", lambda *_args: None)
    assert npm({"src/index.ts": ""}) == "open"


@pytest.mark.parametrize(
    "between",
    [
        'import { foo } from "./a";\nexport { foo, foo as bar };\n',
        'import { foo } from "./a";\nexport class C {\n  static get = foo;\n}\n',
        'import * as a from "./a";\nexport class C {\n  get = a.foo;\n}\n',
        'import type { foo } from "./a";\nexport interface C {\n  get: typeof foo;\n}\n',
        'import { foo } from "./a";\nconst g = /[/*]/;\nexport { foo };\n/** doc */\n',
        'import { foo } from "./a";\nconst g = /[^\\]/*]+/;\nexport { foo };\n/** doc */\n',
        'import { foo } from "./a";\nconst g = `x/*`;\nexport { foo };\n/** doc */\n',
    ],
)
def test_every_way_a_file_hands_a_name_on_publishes_it(npm, between):
    published = npm({"src/index.ts": 'export * from "./b";\n', "src/b.ts": between})
    assert published is None or "foo" in published


def test_a_module_named_like_an_asset_or_a_node_module_is_no_dead_end(npm):
    index = {"src/index.ts": 'export * from "./to.json";\n'}
    assert npm(index, path="src/to.json.ts") is None
    # A path of the project's own, which only its compiler options explain.
    assert npm({"src/index.ts": 'export * from "util/a";\n'}, path="src/util/a.ts") == "open"
    assert npm({"src/index.ts": 'import "fs/promises";\nimport "./x.css";\n'}) == frozenset()


@pytest.mark.parametrize(
    ("manifest", "files"),
    [
        ({"peerDependencies": {"@angular/core": "19"}}, {}),
        ({}, {"ng-package.json": "{}"}),
        ({"workspaces": ["packages/*"]}, {}),
    ],
)
def test_a_library_that_names_no_entry_is_no_app(npm, manifest, files):
    assert npm({}, manifest={"name": "web"}) == frozenset()
    assert npm(files, manifest={"name": "web", **manifest}) == "open"


@pytest.mark.parametrize(
    "odd",
    [
        {"dependencies": True},
        {"dependencies": [{}]},
        {"name": ["x"]},
        {"typesVersions": {"*": {"a": None, "b": 5}}},
    ],
)
def test_a_manifest_of_odd_values_is_read_all_the_same(npm, odd):
    index = {"src/index.ts": 'export { foo } from "./a";\n'}
    assert npm(index, manifest={**_MAIN, **odd}) in ({"foo"}, "open")


def test_barrels_that_meet_again_are_read_once(offered):
    pairs = {
        f"src/{side}{i}.ts": f'export * from "./a{i + 1}";\nexport * from "./b{i + 1}";\n'
        for i in range(40)
        for side in "ab"
    }
    last = {"src/a40.ts": "", "src/b40.ts": 'export * from "./a";\n'}
    tree = {"src/index.ts": 'export * from "./a0";\n', **pairs, **last}
    tree["src/a.ts"] = "export function foo() {}\n"
    after = {**tree, "src/a.ts": 'export * from "./c";\n', "src/c.ts": tree["src/a.ts"]}
    assert offered(tree, after, {"name": "p", "main": "src/index.ts"}) == {("src/a.ts", "foo")}


def test_a_long_barrel_is_read_a_round_at_a_time(npm, monkeypatch):
    reads = []
    read = _Source.read
    monkeypatch.setattr(_Source, "read", lambda *args: reads.append(1) or read(*args))
    files = {f"src/m{i}.ts": f"export const m{i} = 1;\n" for i in range(50)}
    files["src/index.ts"] = "".join(f'export * from "./m{i}";\n' for i in range(50))
    assert npm(files) == frozenset()
    assert len(reads) == 2


@pytest.fixture
def offered(monkeypatch):
    """Which of ``foo`` in ``src/a.ts`` every entry that had it still exports."""
    trees = {}
    monkeypatch.setattr(published_npm, "_tree", lambda _source, sha: set(trees[sha]))

    def still(before, after, manifest):
        trees.update(before=before, after=after)
        source = SimpleNamespace(read=lambda sha, paths: _Source(trees[sha]).read(sha, paths))
        gone = {"src/a.ts": {"foo"}}
        both = (manifest, manifest)
        return published_npm.npm_still_offered(source, ("before", "after"), gone, "", both)

    return still


def test_a_name_counts_as_kept_only_where_each_entry_still_exports_it(offered):
    two = {"name": "p", "exports": {".": "./src/index.ts", "./b": "./src/b.ts"}}
    index = 'export * from "./a";\n'
    foo = "export function foo() {}\n"
    before = {"src/index.ts": index, "src/a.ts": foo, "src/b.ts": "export const z = 1;\n"}
    moved = {**before, "src/a.ts": 'export * from "./c";\n', "src/c.ts": foo}
    assert offered(before, moved, two) == {("src/a.ts", "foo")}
    # An export whose name is gone offers nothing.
    dangling = {**before, "src/index.ts": 'export { foo } from "./a";\n'}
    assert offered(dangling, {**dangling, "src/a.ts": "export const y = 1;\n"}, two) == set()
    assert offered(dangling, moved, two) == {("src/a.ts", "foo")}
    # Its second name was given two files up, and is gone.
    chain = {
        "src/index.ts": 'export * from "./b";\n',
        "src/b.ts": 'export { foo, foo as bar } from "./mid";\n',
        "src/mid.ts": 'export { foo } from "./a";\n',
        "src/a.ts": foo,
    }
    after = {**chain, "src/b.ts": 'export { foo } from "./mid";\n'}
    after |= {"src/a.ts": 'export { foo } from "./new";\n', "src/new.ts": foo}
    one = {"name": "p", "main": "src/index.ts"}
    assert offered(chain, after, one) == set()
    assert offered({**chain, "src/b.ts": after["src/b.ts"]}, after, one) == {("src/a.ts", "foo")}
    # The other entry's ``foo`` is another one.
    other = {**before, "src/a.ts": "export const y = 1;\n", "src/b.ts": foo}
    assert offered(before, other, two) == set()
    # It was exported under a second name too, which nothing here follows.
    named = {**before, "src/index.ts": index + 'export { foo as bar } from "./a";\n'}
    assert offered(named, moved, two) == set()


_FOO = "def foo():\n    return 1\n\n\ndef keep():\n    return 2\n"


@pytest.mark.parametrize(
    "face",
    [
        "import pkg._a as a\nfoo = a.foo\n",
        "import pkg._a\n",
        "from . import _a\nfoo = _a.foo\n",
        "import os, \\\n    pkg._a as a\nfoo = a.foo\n",
        'import importlib\ndef __getattr__(n):\n    return getattr(importlib.import_module("pkg._a"), n)\n',
        'import lazy_loader as lazy\nlazy.attach(__name__, submod_attrs={"_a": ["foo"]})\n',
    ],
)
def test_a_private_module_handed_on_whole_publishes_every_name(face):
    sources = {"pkg/__init__.py": face, "pkg/_a.py": _FOO}
    assert python.python_published(sources, ["pkg/_a.py"]) == {"pkg/_a.py": None}


@pytest.mark.parametrize(
    ("path", "face"),
    [
        ("pkg/__init__.py", "from ._a import (\n    keep,  # (main)\n    foo,\n)\n"),
        ("pkg/__init__.py", "try: from ._a import foo\nexcept ImportError: foo = None\n"),
        ("pkg/__init__.pyi", "from ._a import foo as foo\n"),
        ("pkg/__init__.py", '__all__ = ["foo"]\n'),
        ("pkg/__init__.py", "from ._a \\\n    import foo\n"),
        ("pkg/b.py", "class Client:\n    from ._a import foo\n"),
        ("pkg/b.py", "from ._a import foo as f\n\n\nclass Client:\n    get = staticmethod(f)\n"),
    ],
)
def test_a_name_a_public_module_imports_or_lists_is_published(path, face):
    published = python.python_published({path: face, "pkg/_a.py": _FOO}, ["pkg/_a.py"])
    assert "foo" in published["pkg/_a.py"]


@pytest.mark.parametrize(
    "listed",
    [
        '__all__ = ["*"]\n',
        '__all__ = ["keep"] + _more\n',
        "__all__ = [*_names]\n",
        '__all__ = ["keep"]\nglobals()["__all__"].append("foo")\n',
    ],
)
def test_a_list_that_is_not_plain_publishes_every_name(listed):
    sources = {"pkg/__init__.py": "from ._a import *\n", "pkg/_a.py": listed + _FOO}
    assert python.python_published(sources, ["pkg/_a.py"])["pkg/_a.py"] in (None, {"*"})


def test_a_public_class_publishes_the_private_ones_it_builds_on():
    sources = {
        "pkg/__init__.py": "from ._client import Client\n",
        "pkg/_client.py": (
            "from ._base import Base, helper\n\n\nclass Local:\n    pass\n\n\n"
            "class Client(Base):\n    def send(self) -> 'Local':\n        return helper(1)\n"
        ),
        "pkg/_base.py": "class Base:\n    pass\n\n\ndef helper(n):\n    return n\n",
    }
    got = python.python_published(sources, ["pkg/_client.py", "pkg/_base.py"])
    assert got == {"pkg/_client.py": {"Client", "Local"}, "pkg/_base.py": {"Base"}}


def test_a_private_class_publishes_what_its_body_takes_and_its_own_package_holds():
    sources = {
        "pkg/__init__.py": "from ._core.client import Client\n",
        "pkg/_core/__init__.py": "class Base:\n    pass\n",
        "pkg/_core/client.py": (
            "from . import Base\nfrom .._a import foo, keep as k\n\n\nclass Client(Base):\n"
            "    from .._a import other\n    get = foo\n\n    def send(self):\n        return k()\n"
        ),
        "pkg/_a.py": _FOO,
    }
    got = python.python_published(sources, ["pkg/_core/__init__.py", "pkg/_a.py"])
    assert got == {"pkg/_core/__init__.py": {"Base"}, "pkg/_a.py": {"foo", "other"}}


def test_a_private_import_over_several_lines_is_found_in_git(tmp_path):
    from repowise.core.analysis.change_health.sources import GitRevisionSource
    from repowise.core.analysis.git_cli import run_git

    faces = {
        "a": "from pkg import (\r\n    b,\r\n    _a,\r\n)\r\nfoo = _a.foo\r\n",
        "b": "from pkg import \\\n    _b\n",
    }
    git = [
        "-C",
        str(tmp_path),
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "-c",
        "core.autocrlf=false",
    ]
    (tmp_path / "pkg").mkdir()
    for name, face in faces.items():
        (tmp_path / "pkg" / f"{name}.py").write_bytes(face.encode())
        (tmp_path / "pkg" / f"_{name}.py").write_text(_FOO)
    run_git([*git, "init", "-q"])
    run_git([*git, "add", "."])
    run_git([*git, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed"])
    source = GitRevisionSource(str(tmp_path), hunks=False)
    private = ["pkg/_a.py", "pkg/_b.py"]
    assert python.read_python_published(source, "HEAD", private) == dict.fromkeys(private)


def test_a_module_handed_on_itself_has_more_than_it_lists():
    module = '__all__ = ["keep"]\n' + _FOO
    for face, names in (
        ("from . import _a as api\n", None),
        ("from ._a import *\n", {"keep", "__all__"}),
    ):
        sources = {"pkg/__init__.py": face, "pkg/_a.py": module}
        assert python.python_published(sources, ["pkg/_a.py"]) == {"pkg/_a.py": names}


def test_only_modules_that_can_lead_to_an_asked_one_are_parsed(monkeypatch):
    from repowise.core.changes import structure

    parsed, parse = [], structure.parse_files
    monkeypatch.setattr(structure, "parse_files", lambda s: parsed.extend(s) or parse(s))
    sources = {
        "pkg/__init__.py": "from ._b import B\nfrom ._other import Other\n",
        "pkg/_b.py": "from ._a import Base\n\n\nclass B(Base):\n    pass\n",
        "pkg/_a.py": "class Base:\n    pass\n\n\nclass Alone:\n    pass\n",
        "pkg/_other.py": "class Other:\n    pass\n",
    }
    assert python.python_published(sources, ["pkg/_a.py"]) == {"pkg/_a.py": {"Base"}}
    assert sorted(parsed) == ["pkg/_a.py", "pkg/_b.py"]
