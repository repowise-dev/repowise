"""Package pages and their computed Public API.

A package root always heads a page covering the whole package, and that page's
prompt carries what the package publishes: read from the manifest's entries
and the re-exports behind them, never guessed. A class nothing in the repo
imports is still public when the package's front door re-exports it.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.core.analysis.public_api import (
    _Resolver,
    api_roots,
    compute_public_api,
)
from repowise.core.generation.context_assembler import ContextAssembler, FilePageContext
from repowise.core.generation.page_generator import PageGenerator
from repowise.core.generation.page_generator.levels import _children_of, _heads
from repowise.core.generation.selection.selector import _build_module_groups
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.package_roots import package_roots_from_paths
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.traverser import FileTraverser
from repowise.core.providers.llm.mock import MockProvider
from tests.unit.generation.test_concept_package_walls import _selection_inputs
from tests.unit.generation.test_selection_contract import FakeFileInfo, FakeParsedFile


def _index(repo: Path, files: dict[str, str]) -> dict:
    for rel, body in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(body, encoding="utf-8")
    parser = ASTParser()
    builder = GraphBuilder(repo)
    for fi in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    builder.build()
    return builder._parsed_files


_SDK = {
    "packages/sdk/package.json": json.dumps({"name": "sdk", "main": "./dist/index.js"}),
    "packages/sdk/src/index.ts": (
        "export * from './client';\nexport { Tool as SdkTool } from './tools';\n"
        "export { Client as LegacyClient } from './client';\n"
        "export * as tools from './tools';\n"
    ),
    "packages/sdk/src/client.ts": (
        "/** Talks to the service. */\nexport class Client {\n  send(): void {}\n}\n"
        "function helper(): number { return 1; }\n"
    ),
    "packages/sdk/src/tools.ts": "export class Tool {}\nexport class Hidden {}\n",
    "packages/sdk/src/internal.ts": "export function notPublished(): void {}\n",
    "packages/py/pyproject.toml": '[project]\nname = "pysdk"\n',
    "packages/py/pysdk/__init__.py": "from ._client import Client\nfrom .models import *\n",
    "packages/py/pysdk/_client.py": 'class Client:\n    """Python client."""\n',
    "packages/py/pysdk/models.py": "class Model:\n    pass\n\ndef _private():\n    pass\n",
}


def _api(parsed: dict, prefix: str) -> list[dict]:
    material = [p for p in parsed if p.startswith(prefix)]
    return compute_public_api(material, parsed, package_roots_from_paths(set(parsed)))


def test_manifest_entries_are_the_roots(tmp_path):
    parsed = _index(tmp_path, _SDK)
    roots = api_roots(list(parsed), parsed, package_roots_from_paths(set(parsed)))
    assert roots == ["packages/py/pysdk/__init__.py", "packages/sdk/src/index.ts"]


def test_reexported_class_with_no_importers_is_public(tmp_path):
    parsed = _index(tmp_path, _SDK)
    ts = {(e["name"], e["file"]) for e in _api(parsed, "packages/sdk/")}
    # ``Client`` has in-degree 0 in the repo; the barrel alone publishes it.
    assert ("Client", "packages/sdk/src/client.ts") in ts
    assert ("SdkTool", "packages/sdk/src/tools.ts") in ts
    names = {name for name, _ in ts}
    assert not names & {"Hidden", "notPublished", "helper", "send", "Tool"}
    by_name = {e["name"]: e for e in _api(parsed, "packages/sdk/")}
    # A second name for one symbol is listed, pointing at the first, with no excerpt.
    assert by_name["LegacyClient"]["alias_of"] == "Client"
    assert not by_name["LegacyClient"]["signature"]
    # ``export * as ns`` publishes the module itself, not its members.
    assert (by_name["tools"]["kind"], by_name["tools"]["file"]) == (
        "module",
        "packages/sdk/src/tools.ts",
    )

    py = {(e["name"], e["file"]) for e in _api(parsed, "packages/py/")}
    assert py == {
        ("Client", "packages/py/pysdk/_client.py"),
        ("Model", "packages/py/pysdk/models.py"),
    }


def test_barrel_is_the_root_when_no_manifest_names_one(tmp_path):
    parsed = _index(
        tmp_path,
        {
            "lib/__init__.py": "from .core import Engine\n",
            "lib/core.py": "class Engine:\n    pass\n",
            "lib/sub/__init__.py": "from .x import Deep\n",
            "lib/sub/x.py": "class Deep:\n    pass\n",
        },
    )
    assert [e["name"] for e in compute_public_api(list(parsed), parsed, set())] == ["Engine"]


class _RecordingProvider(MockProvider):
    async def generate(self, *args, **kwargs):
        response = await super().generate(*args, **kwargs)
        response.content = "# SDK\n\nThe SDK client.\n"
        return response


def _context(path: str) -> FilePageContext:
    return FilePageContext(
        file_path=path,
        language="typescript",
        docstring=None,
        symbols=[],
        imports=[],
        exports=[],
        pagerank_score=0.1,
        betweenness_score=0.0,
        community_id=0,
        dependents=[],
        dependencies=[],
        is_api_contract=False,
        is_entry_point=False,
        is_test=False,
        parse_errors=[],
        estimated_tokens=10,
    )


async def test_public_api_reaches_the_prompt_excerpts(tmp_path, sample_config):
    parsed = _index(tmp_path, _SDK)
    api = _api(parsed, "packages/sdk/")
    provider = _RecordingProvider()
    gen = PageGenerator(provider, ContextAssembler(sample_config), sample_config)
    await gen.generate_module_page(
        "SDK",
        "typescript",
        [_context("packages/sdk/src/index.ts")],
        nx.DiGraph(),
        target_path="packages/sdk",
        public_api=api,
    )
    prompt = provider._calls[-1]["user_prompt"]
    assert '"public_api": [' in prompt
    assert '"name": "Client"' in prompt
    assert '"signature": "class Client' in prompt
    assert "Talks to the service." in prompt


def test_public_api_past_the_budget_keeps_every_name(sample_config):
    api = [
        {"name": f"f{i}", "kind": "function", "file": "a.ts", "signature": "x" * 400, "doc": ""}
        for i in range(200)
    ]
    ctx = ContextAssembler(sample_config).assemble_module_page(
        "A", "typescript", [_context("a.ts")], nx.DiGraph(), public_api=api
    )
    assert [e["name"] for e in ctx.public_api] == [e["name"] for e in api]
    assert ctx.public_api[0]["signature"] and not ctx.public_api[-1]["signature"]


def test_a_package_split_across_groups_gets_its_own_whole_package_page():
    """``packages/kernel`` splits into leaves one level below its root, so no
    chapter would sit at the root itself; being a package puts one there."""
    inputs = _selection_inputs()
    groups = [mg for _, mg in _build_module_groups(inputs).scored]
    kernel = [mg for mg in groups if mg.key == "packages/kernel"]
    assert len(kernel) == 1 and kernel[0].is_rollup
    files = {p.file_info.path for p in inputs.parsed_files}
    assert set(kernel[0].context_paths) == {
        f for f in files if f.startswith("packages/kernel/") and f.endswith(".ts")
    }


def test_a_package_page_is_kept_even_when_it_is_most_of_the_repo():
    files = [f"packages/core/src/{d}/f{i}.py" for d in "abcdef" for i in range(10)]
    parsed = [FakeParsedFile(file_info=FakeFileInfo(path=p)) for p in files]
    parsed.append(FakeParsedFile(file_info=FakeFileInfo(path="packages/core/pyproject.toml")))
    inputs = _selection_inputs()
    inputs.parsed_files = parsed
    keys = {mg.key for _, mg in _build_module_groups(inputs).scored}
    assert "packages/core" in keys


def test_rollup_links_to_leaves_below_it_with_no_chapter_between():
    g = lambda key, rollup=False: SimpleNamespace(key=key, display=key, is_rollup=rollup)  # noqa: E731
    pkg, sub = g("pkgs/a", True), g("pkgs/a/src/x/deep", True)
    groups = [pkg, g("pkgs/a/src/io"), g("pkgs/a/src/model"), sub, g("pkgs/a/src/x/deep/y")]
    heads = _heads(groups)
    assert [c.key for c in _children_of(pkg.key, groups, heads)] == [
        "pkgs/a/src/io",
        "pkgs/a/src/model",
        "pkgs/a/src/x/deep",
    ]
    assert [c.key for c in _children_of(sub.key, groups, heads)] == ["pkgs/a/src/x/deep/y"]


def test_python_dunder_all_decides_what_is_published(tmp_path):
    parsed = _index(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "lib"\n',
            "lib/__init__.py": (
                "from .__version__ import __version__\nfrom ._models import *\n"
                "from ._util import helper\n\n__all__ = ['__version__', 'Request', 'helper']\n"
            ),
            "lib/__version__.py": '__version__ = "1.0"\n',
            "lib/_models.py": "__all__ = ['Request']\n\nclass Request:\n    pass\n\nclass Unlisted:\n    pass\n",
            "lib/_util.py": "__all__ = []\n\ndef helper():\n    pass\n",
        },
    )
    # A named import reaches past the source's ``__all__``; a wildcard does not.
    names = [e["name"] for e in compute_public_api(list(parsed), parsed, set())]
    assert sorted(names) == ["Request", "__version__", "helper"]


def test_python_lazy_getattr_map_publishes_literal_exports(tmp_path):
    parsed = _index(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "lazy-lib"\n',
            "lazy_lib/__init__.py": (
                "__all__ = ['extract', 'generate', 'missing']\n"
                "_LAZY: dict[str, str] = {\n"
                "    'extract': ('.extract', 'extract'),\n"
                "    'generate': ('.report', 'generate'),\n"
                "    'missing': '.missing',\n"
                "}\n\n"
                "def __getattr__(name):\n"
                "    if name in _LAZY:\n"
                "        module_name, attr = _LAZY[name]\n"
                "        return getattr(importlib.import_module(module_name, __name__), attr)\n"
                "    raise AttributeError(name)\n"
            ),
            "lazy_lib/extract.py": "def extract():\n    pass\n",
            "lazy_lib/report.py": "def generate():\n    pass\n",
        },
    )

    api = compute_public_api(list(parsed), parsed, set())

    assert {(entry["name"], entry["file"]) for entry in api} == {
        ("extract", "lazy_lib/extract.py"),
        ("generate", "lazy_lib/report.py"),
    }


def test_python_local_lazy_getattr_map_publishes_literal_exports(tmp_path):
    parsed = _index(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "lazy-lib"\n',
            "lazy_lib/__init__.py": (
                "def __getattr__(name):\n"
                "    lazy = {'extract': ('lazy_lib.extract', 'extract')}\n"
                "    if name in lazy:\n"
                "        module_name, attr = lazy[name]\n"
                "        return getattr(importlib.import_module(module_name, __name__), attr)\n"
                "    raise AttributeError(name)\n"
            ),
            "lazy_lib/extract.py": "def extract():\n    pass\n",
        },
    )

    api = compute_public_api(list(parsed), parsed, set())

    assert [(entry["name"], entry["file"]) for entry in api] == [
        ("extract", "lazy_lib/extract.py")
    ]


def test_python_computed_lazy_getattr_map_is_ignored(tmp_path):
    parsed = _index(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "lazy-lib"\n',
            "lazy_lib/__init__.py": (
                "__all__ = ['extract']\n"
                "_NAMES = ['extract']\n"
                "_LAZY = {name: ('.extract', name) for name in _NAMES}\n\n"
                "def __getattr__(name):\n"
                "    if name in _LAZY:\n"
                "        module_name, attr = _LAZY[name]\n"
                "        return getattr(importlib.import_module(module_name, __name__), attr)\n"
                "    raise AttributeError(name)\n"
            ),
            "lazy_lib/extract.py": "def extract():\n    pass\n",
        },
    )

    api = compute_public_api(list(parsed), parsed, set())

    assert api == []


def test_python_computed_rebinding_invalidates_an_earlier_lazy_map(tmp_path):
    parsed = _index(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "lazy-lib"\n',
            "lazy_lib/__init__.py": (
                "__all__ = ['extract']\n"
                "_LAZY = {'extract': '.extract'}\n"
                "_NAMES = ['extract']\n"
                "_LAZY = {name: '.extract' for name in _NAMES}\n\n"
                "def __getattr__(name):\n"
                "    if name in _LAZY:\n"
                "        return getattr(importlib.import_module(_LAZY[name], __name__), name)\n"
                "    raise AttributeError(name)\n"
            ),
            "lazy_lib/extract.py": "def extract():\n    pass\n",
        },
    )

    api = compute_public_api(list(parsed), parsed, set())

    assert api == []


def test_python_lazy_getattr_does_not_shadow_declared_names(tmp_path):
    parsed = _index(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "lazy-lib"\n',
            "lazy_lib/__init__.py": (
                "from .eager import Client\n"
                "__all__ = ['Client']\n"
                "_LAZY = {'Client': ('.lazy', 'Client')}\n\n"
                "def __getattr__(name):\n"
                "    if name in _LAZY:\n"
                "        module_name, attr = _LAZY[name]\n"
                "        return getattr(importlib.import_module(module_name, __name__), attr)\n"
                "    raise AttributeError(name)\n"
            ),
            "lazy_lib/eager.py": "class Client:\n    pass\n",
            "lazy_lib/lazy.py": "class Client:\n    pass\n",
        },
    )

    api = compute_public_api(list(parsed), parsed, set())

    assert [(entry["name"], entry["file"]) for entry in api] == [
        ("Client", "lazy_lib/eager.py")
    ]


def test_python_lazy_getattr_does_not_shadow_a_module_alias(tmp_path):
    parsed = _index(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "lazy-lib"\n',
            "lazy_lib/__init__.py": (
                "import lazy_lib.eager as Client\n"
                "__all__ = ['Client']\n"
                "_LAZY = {'Client': ('.lazy', 'Client')}\n\n"
                "def __getattr__(name):\n"
                "    if name in _LAZY:\n"
                "        module_name, attr = _LAZY[name]\n"
                "        return getattr(importlib.import_module(module_name, __name__), attr)\n"
                "    raise AttributeError(name)\n"
            ),
            "lazy_lib/eager.py": "class Client:\n    pass\n",
            "lazy_lib/lazy.py": "class Client:\n    pass\n",
        },
    )

    api = compute_public_api(list(parsed), parsed, set())

    assert api == []


def test_python_deferred_imports_do_not_shadow_lazy_exports(tmp_path):
    parsed = _index(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "lazy-lib"\n',
            "lazy_lib/__init__.py": (
                "__all__ = ['Client']\n"
                "_LAZY = {'Client': ('.lazy', 'Client')}\n\n"
                "def __getattr__(name):\n"
                "    from .eager import Client\n"
                "    if name in _LAZY:\n"
                "        module_name, attr = _LAZY[name]\n"
                "        return getattr(importlib.import_module(module_name, __name__), attr)\n"
                "    raise AttributeError(name)\n"
            ),
            "lazy_lib/eager.py": "class Client:\n    pass\n",
            "lazy_lib/lazy.py": "class Client:\n    pass\n",
        },
    )

    api = compute_public_api(list(parsed), parsed, set())

    assert [(entry["name"], entry["file"]) for entry in api] == [
        ("Client", "lazy_lib/lazy.py")
    ]


def test_python_lazy_getattr_uses_the_last_map_assignment(tmp_path):
    parsed = _index(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "lazy-lib"\n',
            "lazy_lib/__init__.py": (
                "__all__ = ['extract']\n"
                "_LAZY = {'extract': '.first'}\n"
                "_LAZY = {'extract': '.second'}\n\n"
                "def __getattr__(name):\n"
                "    if name in _LAZY:\n"
                "        return getattr(importlib.import_module(_LAZY[name], __name__), name)\n"
                "    raise AttributeError(name)\n"
            ),
            "lazy_lib/first.py": "def extract():\n    pass\n",
            "lazy_lib/second.py": "def extract():\n    pass\n",
        },
    )

    api = compute_public_api(list(parsed), parsed, set())

    assert [(entry["name"], entry["file"]) for entry in api] == [
        ("extract", "lazy_lib/second.py")
    ]


@pytest.mark.parametrize(
    "files",
    [
        {
            "one/index.ts": "export * from '../two';\nexport class One {}\n",
            "two/index.ts": "export * from '../one';\nexport class Two {}\n",
        },
        {
            "one/__init__.py": "from two import *\nclass One:\n    pass\n",
            "two/__init__.py": "from one import *\nclass Two:\n    pass\n",
        },
    ],
    ids=["TypeScript", "Python"],
)
def test_barrels_that_re_export_each_other_publish_everything_from_every_root(tmp_path, files):
    resolver = _Resolver(_index(tmp_path, files))
    for root in files:
        # The cycle cut short while walking the first root must not stick to the second.
        assert sorted(name for name, _, _ in resolver.exported(root)) == ["One", "Two"]


def test_a_shared_resolver_gives_every_page_what_a_fresh_one_does(tmp_path):
    """Module pages share one resolver; each page's API must not depend on that."""
    parsed = _index(
        tmp_path,
        {
            **_SDK,
            "one/index.ts": "export * from '../two';\nexport class One {}\n",
            "two/index.ts": "export * from '../one';\nexport class Two {}\n",
        },
    )
    roots = package_roots_from_paths(set(parsed))
    shared = _Resolver(parsed)
    for prefix in ("two/", "packages/py/", "one/", "packages/sdk/", ""):
        material = [p for p in parsed if p.startswith(prefix)]
        assert compute_public_api(material, parsed, roots, resolver=shared) == compute_public_api(
            material, parsed, roots
        ), prefix


def _exported(resolver: _Resolver, path: str) -> list[tuple[str, str]]:
    return [
        (name, f"{file}::{sym.name}" if sym else file) for name, sym, file in resolver.exported(path)
    ]


@pytest.mark.parametrize(
    ("star", "declare"),
    [
        ("export * from './{}';\n", "export function {}() {{}}\n"),
        ("Object.assign(module.exports, require('./{}'));\n", "exports.{0} = function {0}() {{}};\n"),
    ],
    ids=["export star", "require"],
)
def test_files_that_all_re_export_each_other_are_listed_once(tmp_path, star, declare):
    files = {
        f"f{i}.js": "".join(star.format(f"f{j}") for j in range(10)) + declare.format(f"run{i}")
        for i in range(10)
    }
    resolver = _Resolver(_index(tmp_path, files))
    assert _exported(resolver, "f0.js") == [(f"run{i}", f"f{i}.js::run{i}") for i in range(10)]


def test_a_long_line_of_files_that_re_export_their_neighbours_is_followed_to_its_end(tmp_path):
    files = {
        f"f{i}.ts": "".join(f"export * from './f{j}';\n" for j in (i + 1, i - 1) if 0 <= j < 1200)
        + f"export const v{i} = 1;\n"
        for i in range(1200)
    }
    files["f0.ts"] += "export { v1199 as last } from './f1';\n"
    resolver = _Resolver(_index(tmp_path, files))
    assert _exported(resolver, "f0.ts") == [
        *((f"v{i}", f"f{i}.ts::v{i}") for i in range(1200)),
        ("last", "f1199.ts::v1199"),
    ]


def test_a_type_only_re_export_is_published(tmp_path):
    files = {
        "index.ts": "export type { Shape } from './shape';\nexport type * from './kinds';\n",
        "shape.ts": "export interface Shape {}\n",
        "kinds.ts": "export type Kind = 'a';\n",
    }
    assert _exported(_Resolver(_index(tmp_path, files)), "index.ts") == [
        ("Shape", "shape.ts::Shape"),
        ("Kind", "kinds.ts::Kind"),
    ]


@pytest.mark.parametrize(
    ("files", "root", "expected"),
    [
        pytest.param(
            {
                "a.ts": "export * from './b';\nexport { y as x } from './c';\n",
                "b.ts": "export const x = 1;\n",
                "c.ts": "export const y = 1;\nexport { x as z } from './a';\n",
            },
            "c.ts",
            [("y", "c.ts::y"), ("z", "c.ts::y")],
            id="a re-export by name takes the source's own export before its stars",
        ),
        pytest.param(
            {
                "entry.js": "export { x as chosen } from './r.js';\n",
                "r.js": (
                    "export * from './b.js';\nexport { y } from './c.js';\n"
                    "export { x } from './d.js';\n"
                ),
                "b.js": "export { y as x } from './r.js';\n",
                "c.js": "export const y = 1;\n",
                "d.js": "export const x = 2;\n",
            },
            "entry.js",
            [("chosen", "d.js::x")],
            id="a file outside the cycle takes the name the cycle file exports itself",
        ),
        pytest.param(
            {"f.ts": "export const y = 1;\nexport * from './f';\nexport { y as z } from './f';\n"},
            "f.ts",
            [("y", "f.ts::y"), ("z", "f.ts::y")],
            id="a file that re-exports itself",
        ),
        pytest.param(
            {
                "a.ts": "export { z as y } from './b';\nexport * from './c';\n",
                "b.ts": "export * from './a';\n",
                "c.ts": "export { w as z } from './b';\nexport const w = 1;\n",
            },
            "a.ts",
            [("y", "c.ts::w"), ("w", "c.ts::w"), ("z", "c.ts::w")],
            id="a rename that comes back to a file already searched for the other name",
        ),
        pytest.param(
            {
                "a.js": "export { r } from './b.js';\n",
                "b.js": "export * from './a.js';\nexport * from './d.js';\n",
                "d.js": "export const r = 1;\n",
            },
            "a.js",
            [("r", "d.js::r")],
            id="a star that comes back empty leaves the name to the next star",
        ),
        pytest.param(
            {
                "a.ts": "export { q } from './b';\nexport * from './c';\nexport * from './d';\n",
                "b.ts": "export * from './a';\n",
                "c.ts": "export const q = 1;\n",
                "d.ts": "export { q as z } from './a';\n",
            },
            "d.ts",
            [],
            id="a re-export by name that finds nothing does not fall to the stars",
        ),
        pytest.param(
            {
                "a.ts": "export { q } from './b';\n",
                "b.ts": "import h from 'p';\nexport { h as q };\nexport * from './a';\nexport * from './d';\n",
                "d.ts": "export const q = 1;\n",
            },
            "a.ts",
            [],
            id="an export alias of an imported binding hides the stars",
        ),
        pytest.param(
            {
                "a.ts": "export { y as default } from './b';\n",
                "b.ts": "import y from 'p';\nexport { y as y };\nexport * from './f0';\nexport * from './a';\n",
                "f0.ts": "export const y = 1;\n",
            },
            "a.ts",
            [("default", "f0.ts::y")],
            id="an export clause that keeps the name of an import does not hide the stars",
        ),
        pytest.param(
            {
                "a.ts": (
                    "export * as ns from './c';\nexport * from './b';\n"
                    "export const q = 1;\nexport { q as w };\n"
                ),
                "b.ts": "export { ns as n2 } from './a';\n",
                "c.ts": "export const u = 1;\n",
            },
            "a.ts",
            [("q", "a.ts::q"), ("w", "a.ts::q"), ("ns", "c.ts"), ("n2", "c.ts")],
            id="a namespace and a local alias are names of their file",
        ),
        pytest.param(
            {
                "a.ts": (
                    "export * from './b';\nexport { y as x } from './c';\nexport * as me from './u';\n"
                ),
                "b.ts": "export const x = 1;\n",
                "c.ts": "export const y = 1;\n",
                "u.ts": "export { x as z } from './a';\n",
            },
            "u.ts",
            [("z", "b.ts::x")],
            id="a namespace makes no cycle",
        ),
        pytest.param(
            {
                "a.ts": "export { x as p, w } from './b';\nexport { x as q } from './c';\n",
                "b.ts": "export const x = 1;\nexport const w = 1;\nexport * from './a';\n",
                "c.ts": "export const x = 1;\n",
            },
            "a.ts",
            [("p", "b.ts::x"), ("w", "b.ts::w"), ("q", "c.ts::x")],
            id="one name re-exported from two files, and two names from one file",
        ),
        pytest.param(
            {
                "a.ts": "export * from 'react';\nexport * from './b';\nexport * from './c';\n",
                "b.ts": "export * from './a';\n",
                "c.ts": "export const u = 1;\n",
            },
            "a.ts",
            [("u", "c.ts::u")],
            id="a file outside the cycle is listed and a package is not",
        ),
        pytest.param(
            {
                "a/__init__.py": (
                    "from b import *\n__all__ = ['A']\nclass A:\n    pass\nclass Unlisted:\n    pass\n"
                ),
                "b/__init__.py": "from a import *\nclass B:\n    pass\n",
            },
            "b/__init__.py",
            [("B", "b/__init__.py::B"), ("A", "a/__init__.py::A")],
            id="Python packages keep __all__",
        ),
    ],
)
def test_a_cycle_of_re_exports(tmp_path, files, root, expected):
    assert _exported(_Resolver(_index(tmp_path, files)), root) == expected
