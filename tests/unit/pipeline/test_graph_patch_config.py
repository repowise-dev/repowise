"""Config, manifest, data and unindexed file changes: patch only when the graph cannot see them.

Each case edits a small TypeScript, Python and Go tree with the manifests,
data files and lockfiles a real commit touches, patches the graph from the
persisted snapshot, and compares nodes and edges, with every attribute,
against a from-scratch build of the same tree. Edits that change something a
graph step reads must fall back to the full build, with the reason recorded.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from repowise.core.ingestion.cpp_active_arms import database_reads
from repowise.core.pipeline.incremental import build_repo_graph
from repowise.core.pipeline.incremental.config_inputs import (
    _digest,
    _presence_inert,
    _unread_unindexed,
    presence_read,
)
from repowise.core.pipeline.incremental.resolution_cache import (
    load_config_inputs,
    load_resolutions,
    save_resolutions,
)
from tests.unit._graph_parity import graph_of as _graph
from tests.unit._graph_parity import snapshot as _snapshot
from tests.unit._graph_parity import write_files as _write

_PACKAGE = {
    "name": "web",
    "version": "1.0.0",
    "main": "./src/index.ts",
    "exports": {".": "./src/index.ts"},
    "dependencies": {"left-pad": "^1.0.0"},
}
_PYPROJECT = """[project]
name = "tool"
version = "1.0.0"
dependencies = ["httpx>=0.1"]

[project.scripts]
tool = "tool.cli:main"

[tool.ruff]
line-length = 100
"""
_GO_MOD = "module example.com/app\n\ngo 1.22\n\nrequire github.com/x/y v1.0.0\n"
_TREE = {
    "package.json": json.dumps(_PACKAGE, indent=2) + "\n",
    "tsconfig.json": '{"extends": "./configs/base.json", "compilerOptions": {"baseUrl": "."}}\n',
    "configs/base.json": '{"compilerOptions": {"strict": true}}\n',
    "src/index.ts": "import { fmt } from './fmt';\nimport en from './locales/en.json';\nexport const run = () => fmt(en.hi);\n",
    "src/fmt.ts": "export function fmt(s: string) { return s; }\n",
    "src/locales/en.json": '{"hi": "hello"}\n',
    "pyproject.toml": _PYPROJECT,
    "tool/__init__.py": "",
    "tool/cli.py": "from tool.util import helper\n\ndef main():\n    return helper()\n",
    "tool/util.py": "def helper():\n    return 1\n",
    "go.mod": _GO_MOD,
    "cmd/main.go": 'package main\n\nfunc main() { run() }\n\nfunc run() {}\n',
    ".github/workflows/ci.yml": "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n",
    "requirements.txt": "httpx==0.1\n",
    "yarn.lock": "left-pad@^1.0.0:\n  version 1.0.0\n",
    ".gitignore": "dist/\n",
    "jest.e2e.json": '{"setupFiles": ["./src/index.ts"]}\n',
    # Test data and parser grammar sources no graph step reads.
    "cmd/testdata/eval.test": "eval instant at 1m up\n  up 1\n",
    "cmd/parser/expr.y": "%token NUMBER\n%%\nexpr: NUMBER;\n",
    "src/syntax/query.grammar": "@top Query { Number }\n@tokens { Number { @digit+ } }\n",
    # ...though source, a workflow and a local action name them.
    "cmd/gen.go": (
        'package main\n\nimport _ "embed"\n\n//go:generate goyacc -o parser/expr.go parser/expr.y\n\n'
        "//go:embed testdata/eval.test\nvar evalTest string\n"
    ),
    "src/syntax/load.ts": "import grammar from './query.grammar';\nexport const parser = grammar;\n",
    ".github/actions/setup/action.yml": "runs:\n  using: composite\n  steps:\n    - run: ./scripts/test.sh\n      shell: bash\n",
    "scripts/test.sh": "#!/bin/sh\nyarn jest src/fmt.ts\n",
}


@pytest.fixture
def indexed(tmp_path: Path) -> tuple[Path, dict[str, list]]:
    tree = tmp_path / "repo"
    _write(tree, _TREE)
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    return tree, _snapshot(first)


def _update(
    tree: Path, seed: dict[str, list], edits: dict[str, str | None], *, statuses: bool = True
) -> Any:
    """Apply *edits* and patch, passing the diff the update detector would."""
    presence = {rel for rel, text in edits.items() if text is None or not (tree / rel).exists()}
    _write(tree, edits)
    return build_repo_graph(
        tree,
        [],
        collect_sources=True,
        seed_edges=seed,
        patch_requested=True,
        cache_resolutions=True,
        changed_paths=set(edits),
        presence_changed=presence if statuses else None,
    )[2]


def _assert_equals_full(tree: Path, patched: Any, dest: Path) -> None:
    shutil.copytree(tree, dest, ignore=shutil.ignore_patterns(".repowise"))
    if (config := tree / ".repowise" / "config.yaml").is_file():
        (dest / ".repowise").mkdir()
        shutil.copy2(config, dest / ".repowise")
    full = build_repo_graph(dest, [], collect_sources=True)[2]
    assert _graph(patched) == _graph(full)


def _package(**changes: Any) -> str:
    return json.dumps({**_PACKAGE, **changes}, indent=2) + "\n"


_REGISTRARS = {
    "tool/registry.py": "_HANDLERS = []\ndef register(fn):\n    _HANDLERS.append(fn)\n    return fn\n",
    "tool/handlers.py": "from tool.registry import register\n\n@register\ndef handle():\n    return 1\n",
}
_SPRING_BEAN = {
    "Config.java": "import org.springframework.context.annotation.*;\n"
    '@Configuration class Config {\n  @Bean @Qualifier("a") Client a() { return null; }\n}\n',
    "Use.java": "import org.springframework.context.annotation.*;\n"
    '@Component class Use {\n  Use(@Qualifier("a") Client client) {}\n}\n',
}


@pytest.mark.parametrize(
    ("files", "needed"),
    [
        pytest.param({}, False, id="no-registrar"),
        pytest.param(_REGISTRARS, True, id="registrar"),
        pytest.param(_SPRING_BEAN, True, id="spring-bean"),
    ],
)
def test_a_config_edit_builds_the_call_resolver_only_where_an_edge_needs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str], needed: bool
) -> None:
    """A cleared config edit re-resolves no file; only a registration or a bean edge needs
    the resolver then."""
    import repowise.core.ingestion.call_resolver as call_resolver

    tree = tmp_path / "repo"
    _write(tree, {**_TREE, **files})
    seed = _snapshot(build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2])
    built: list[bool] = []
    real = call_resolver.CallResolver
    monkeypatch.setattr(
        call_resolver, "CallResolver", lambda *a, **k: built.append(True) or real(*a, **k)
    )

    patched = _update(tree, seed, {"requirements.txt": "httpx==0.2\n"})

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == ()
    assert patched.patch_plan.refresh
    assert bool(built) is needed
    edges = patched.graph().edges(data=True)
    assert any(d.get("hint_source") == "spring_bean" for *_, d in edges) is (files == _SPRING_BEAN)
    _assert_equals_full(tree, patched, tmp_path / "full")


@pytest.mark.parametrize(
    "edits",
    [
        pytest.param({"package.json": _package(version="1.0.1")}, id="package-version-bump"),
        pytest.param(
            {"package.json": _package(dependencies={"left-pad": "^1.3.0"}), "yarn.lock": "left-pad@^1.3.0:\n"},
            id="dependency-bump-with-lockfile",
        ),
        pytest.param(
            {"package.json": _package(dependencies={"left-pad": "^1.0.0", "lodash": "4"})},
            id="dependency-no-step-looks-for",
        ),
        pytest.param({"pyproject.toml": _PYPROJECT.replace('"1.0.0"', '"1.1.0"')}, id="pyproject-version"),
        pytest.param({"pyproject.toml": _PYPROJECT.replace("100", "120")}, id="pyproject-tool-table"),
        pytest.param({"go.mod": _GO_MOD.replace("v1.0.0", "v1.2.0")}, id="go-require-bump"),
        pytest.param({"src/locales/en.json": '{"hi": "hi there"}\n'}, id="imported-data-json"),
        pytest.param({".github/workflows/ci.yml": "on: [push, pull_request]\n"}, id="ci-workflow"),
        pytest.param(
            {".github/workflows/ci.yml": None, ".github/workflows/test.yml": "on: push\n"},
            id="workflow-renamed",
        ),
        pytest.param({"requirements.txt": "httpx==0.2\n"}, id="requirements-txt"),
        pytest.param({"cmd/testdata/eval.test": "eval instant at 2m up\n  up 2\n"}, id="test-data"),
        pytest.param({"cmd/parser/expr.y": "%token NUMBER STRING\n%%\nexpr: NUMBER | STRING;\n"}, id="yacc-grammar"),
        pytest.param({"src/syntax/query.grammar": "@top Query { Number+ }\n"}, id="lezer-grammar"),
        pytest.param(
            {
                ".github/workflows/ci.yml": (
                    "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n"
                    "      - uses: ./.github/actions/setup\n      - run: ./scripts/test.sh src/fmt.ts\n"
                )
            },
            id="ci-workflow-steps",
        ),
        pytest.param(
            {".github/actions/setup/action.yml": "runs:\n  using: composite\n  steps: []\n"}, id="local-action"
        ),
        pytest.param(
            {
                "package.json": _package(version="2.0.0"),
                "yarn.lock": "left-pad@^1.0.0:\n  version 1.0.1\n",
                "src/fmt.ts": "export function fmt(s: string) { return s.trim(); }\n",
            },
            id="release-with-body-edit",
        ),
    ],
)
def test_edits_no_graph_step_reads_are_patched(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path, edits: dict[str, str]
) -> None:
    tree, seed = indexed

    patched = _update(tree, seed, edits)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    # Framework and dynamic-hint edges are re-derived, never trusted from the seed.
    assert patched.patch_plan.refresh
    _assert_equals_full(tree, patched, tmp_path / "full")


@pytest.mark.parametrize(
    ("edits", "reason"),
    [
        pytest.param({"package.json": _package(main="./src/fmt.ts")}, "package.json: a field", id="package-main"),
        pytest.param(
            {"package.json": _package(exports={".": "./src/fmt.ts"})}, "package.json: a field", id="package-exports"
        ),
        # A new dependency name can mark a framework that loads files by
        # convention, so the digest moves before the tech stack is compared.
        pytest.param(
            {"package.json": _package(dependencies={"express": "^4.0.0"})},
            "package.json: a field",
            id="framework-dependency",
        ),
        pytest.param(
            {"pyproject.toml": _PYPROJECT.replace("tool.cli:main", "tool.util:helper")},
            "pyproject.toml: a field",
            id="pyproject-scripts",
        ),
        pytest.param({"go.mod": _GO_MOD.replace("example.com/app", "example.com/other")}, "go.mod: a field", id="go-module"),
        pytest.param({"package.json": "{not json\n"}, "package.json: a field", id="package-unparsable"),
        # tsconfig extends it, whatever its name.
        pytest.param({"configs/base.json": '{"compilerOptions": {"baseUrl": "src"}}\n'}, "json edits", id="extended-config"),
        pytest.param({"tsconfig.json": '{"compilerOptions": {"baseUrl": "src"}}\n'}, "json edits", id="tsconfig"),
        # The walk now skips cmd/, so the indexed set moves.
        pytest.param(
            {".gitignore": "dist/\ncmd/\n"},
            ".gitignore: it changed which files the walk indexes",
            id="gitignore-moves-index",
        ),
        pytest.param({"requirements-dev.txt": "pytest\n"}, "added or removed", id="unindexed-added"),
        pytest.param({"requirements.txt": None}, "added or removed", id="unindexed-removed"),
        pytest.param({"web/package.json": '{"name": "w"}\n'}, "web/package.json", id="manifest-added"),
        pytest.param({"go.mod": None}, "go.mod: a field", id="go-mod-removed"),
        # The test-runner handler reads any jest./vitest./vite./playwright. json.
        pytest.param({"jest.e2e.json": '{"setupFiles": ["./src/fmt.ts"]}\n'}, "json edits", id="runner-json"),
    ],
)
def test_edits_a_graph_step_reads_fall_back(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path, edits: dict[str, str | None], reason: str
) -> None:
    tree, seed = indexed

    patched = _update(tree, seed, edits)

    assert not patched.patch_plan.eligible
    assert reason in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_unindexed_edit_without_diff_statuses_falls_back(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, seed = indexed

    patched = _update(tree, seed, {"requirements.txt": "httpx==0.2\n"}, statuses=False)

    assert not patched.patch_plan.eligible
    assert "added or removed" in (patched.patch_plan.reason or "")


def test_manifest_edit_without_a_record_falls_back(tmp_path: Path) -> None:
    tree = tmp_path / "repo"
    _write(tree, _TREE)
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    index_dir = tree / ".repowise"
    # A cache written with no record, as the init path writes it.
    save_resolutions(index_dir, first._parsed_files.values(), first.import_resolutions, first._source_map)
    assert load_resolutions(index_dir) and load_config_inputs(index_dir) is None

    patched = _update(tree, _snapshot(first), {"package.json": _package(version="9.9.9")})

    assert not patched.patch_plan.eligible
    assert "no record" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_chained_updates_keep_the_record_current(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    """Each update records what it read, so the next compares against it."""
    tree, seed = indexed
    first = _update(tree, seed, {"package.json": _package(main="./src/fmt.ts")})
    assert not first.patch_plan.eligible

    second = _update(tree, _snapshot(first), {"package.json": _package(main="./src/fmt.ts", version="3.0.0")})

    assert second.patch_plan.eligible, second.patch_plan.reason
    _assert_equals_full(tree, second, tmp_path / "full")


@pytest.mark.parametrize(
    ("path", "read"),
    [
        ("package.json", True),
        ("packages/a/tsconfig.build.json", True),
        ("app/src/main/resources/application.yml", True),
        ("force-app/main/default/flexipages/Home.flexipage", True),
        ("build.gradle.kts", True),
        ("pom.xml", True),
        ("docs/mkdocs.yml", True),
        ("native/CMakeLists.txt", True),
        ("app/Package.swift", True),
        ("src/Shop/Shop.CSPROJ", True),
        # Framework configs framework_facts reads (Nuxt srcDir, SvelteKit kit.files).
        ("web/nuxt.config.mjs", True),
        ("svelte.config.ts", True),
        (".github/workflows/ci.yml", False),
        ("src/locales/en.json", False),
        (".gitattributes", False),
        (".repowise/decisions.yaml", False),
        (".repowise/config.yaml", True),
        # The traverser flags an indexed API spec by reading it.
        ("docs/openapi.json", True),
        # The settings behind an Xcode project name the header a target shows to Swift.
        ("ios/Config/App.xcconfig", True),
        ("lib/module.modulemap", True),
        # The package-root scan looks for it; an edit in place still patches (test_unread_unindexed).
        ("requirements.txt", True),
        # The traverser reads pytest configs for the test roots.
        ("pkg/pytest.toml", True),
        (".pytest.toml", True),
        ("yarn.lock", False),
        ("docs/logo.png", False),
    ],
)
def test_presence_read(path: str, read: bool) -> None:
    assert presence_read(path) is read


@pytest.mark.parametrize(
    ("path", "unread"),
    [
        ("requirements.txt", True),
        ("package-lock.json", True),
        ("Gemfile.lock", True),
        ("docs/logo.png", True),
        ("promql/testdata/functions.test", True),
        ("promql/parser/generated_parser.y", True),
        ("lezer-promql/src/promql.grammar", True),
        # Live walks read unindexed source of these extensions.
        ("big/Generated.cs", False),
        ("app/models/user.rb", False),
        ("src/Generated.java", False),
        ("app/res/values/strings.xml", False),
        # ...and none of these (test_no_step_opens_unindexed_source).
        ("web/generated/http.ts", True),
        ("web/dist/bundle.js", True),
        ("db/queries.sql.go", True),
        ("schema.graphql", True),
        ("api/user.proto", True),
        # Tool configs are source a step opens by name.
        ("dist/vite.config.ts", False),
        ("e2e/playwright.config.js", False),
        ("site/nuxt.config.ts", False),
        ("site/svelte.config.js", False),
        ("src/main/resources/app.js", False),
        # Cleared only while the indexed set holds still (test_unindexed_edits_no_step_opens_are_patched).
        (".gitignore", False),
        (".repowiseIgnore", False),
        # Prose and data no step opens by extension; API specs are read only when indexed.
        ("data/blob.json", True),
        ("CHANGELOG.md", True),
        ("docs/guide.adoc", True),
        ("api/openapi.json", True),
        ("swagger-private.json", True),
        (".repowise/decisions.yaml", True),
        (".gitattributes", True),
        ("App/Resources/Localizable.xcstrings", True),
        # ...unless a step opens them by name or by directory.
        ("tsconfig.base.json", False),
        ("docs/intro.mdx", False),
        ("app/src/main/resources/application.yml", False),
        ("app/src/main/resources/META-INF/services/com.acme.Spi", False),
        (".repowise/config.yaml", False),
    ],
)
def test_unread_unindexed(path: str, unread: bool) -> None:
    assert _unread_unindexed(path) is unread


def test_digest_tracks_only_what_readers_read(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(_package())
    before = _digest(tmp_path, "package.json")
    (tmp_path / "package.json").write_text(_package(version="5.0.0", description="x"))
    assert _digest(tmp_path, "package.json") == before
    (tmp_path / "package.json").write_text(_package(scripts={"build": "tsc"}))
    assert _digest(tmp_path, "package.json") != before
    assert _digest(tmp_path, "missing/package.json") is None


def test_every_dependency_name_a_build_looks_for_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader that asks for a name outside ``NPM_READ_PACKAGES`` would leave a stale edge."""
    from repowise.core.ingestion.framework_facts import NPM_READ_PACKAGES, npm

    asked: set[object] = set()

    class Watched(frozenset):
        def __contains__(self, name: object) -> bool:
            asked.add(name)
            return super().__contains__(name)

        def __iter__(self) -> object:
            raise AssertionError("a build step reads every dependency name")

    names = npm.npm_dependency_names
    monkeypatch.setattr(npm, "npm_dependency_names", lambda data: Watched(names(data)))
    manifest = _package(dependencies=dict.fromkeys(sorted(NPM_READ_PACKAGES), "1"))
    _write(tmp_path, {"package.json": manifest, "app/package.json": manifest, "app/pages/index.vue": "<p />\n"})
    build_repo_graph(tmp_path, [], collect_sources=True)

    assert asked and asked <= NPM_READ_PACKAGES


def test_a_dependency_between_workspace_members_rebuilds(tmp_path: Path) -> None:
    """Once ``b`` depends on ``a``, the Java code of ``a`` is not taken to see that of ``b``."""
    tree = tmp_path / "repo"
    member = {"name": "b", "version": "1.0.0"}
    _write(
        tree,
        {
            "package.json": json.dumps({"name": "root", "private": True, "workspaces": ["packages/*"]}),
            "packages/a/package.json": json.dumps({"name": "a", "version": "1.0.0"}),
            "packages/b/package.json": json.dumps(member),
            "packages/a/src/com/x/Alpha.java": "package com.x;\npublic class Alpha { void f() { Beta.run(); } }\n",
            "packages/b/src/com/x/Beta.java": "package com.x;\npublic class Beta { public static void run() {} }\n",
        },
    )
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    seen = ("packages/a/src/com/x/Alpha.java", "packages/b/src/com/x/Beta.java")
    assert first.graph().has_edge(*seen)

    edited = {"packages/b/package.json": json.dumps({**member, "dependencies": {"a": "workspace:*"}})}
    patched = _update(tree, _snapshot(first), edited)

    assert not patched.patch_plan.eligible
    assert "workspace packages" in (patched.patch_plan.reason or "")
    assert not patched.graph().has_edge(*seen)
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_a_manifest_that_becomes_too_deep_to_read_rebuilds(tmp_path: Path) -> None:
    """The build skips it, so the framework it declares maps no import any more."""
    tree = tmp_path / "repo"
    manifest = {"name": "demo", "devDependencies": {"@sveltejs/kit": "2"}}
    _write(
        tree,
        {
            "package.json": json.dumps(manifest),
            "src/routes/a.ts": "import { x } from '$lib/x';\nx();\n",
            "src/lib/x.ts": "export function x() {}\n",
        },
    )
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]

    imported = ("src/routes/a.ts", "src/lib/x.ts")
    assert first.graph().has_edge(*imported)

    deep = json.dumps(manifest)[:-1] + ', "overrides": ' + "[" * 101 + "0" + "]" * 101 + "}"
    patched = _update(tree, _snapshot(first), {"package.json": deep})

    assert not patched.graph().has_edge(*imported)
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_no_step_walks_the_dependencies_of_a_package_json_unseen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step that reads the names itself needs a place in the record: list it here with it.

    One that searches the raw text is not seen here.
    """
    import sys

    from repowise.core.ingestion.framework_facts import NPM_READ_PACKAGES

    walked: set[str] = set()
    asked: set[object] = set()

    def walk(name: str) -> Any:
        def method(self: dict, *args: Any) -> Any:
            walked.add(sys._getframe(1).f_code.co_qualname.split(".<")[0])
            return getattr(dict, name)(self, *args)

        return method

    def ask(name: str) -> Any:
        def method(self: dict, key: object, *args: Any) -> Any:
            asked.add(key)
            return getattr(dict, name)(self, key, *args)

        return method

    whole = {name: walk(name) for name in ("__iter__", "keys", "values", "items")}
    one = {name: ask(name) for name in ("__contains__", "__getitem__", "get")}
    Watched = type("Watched", (dict,), whole | one)

    loads = json.loads

    def watched_loads(*args: Any, **kwargs: Any) -> Any:
        data = loads(*args, **kwargs)
        if isinstance(data, dict):
            data.update({k: Watched(v) for k, v in data.items() if k.lower().endswith("dependencies")})
        return data

    _write(
        tmp_path,
        {
            "package.json": json.dumps({"name": "root", "workspaces": ["packages/*"], "devDependencies": {"nuxt": "4"}}),
            "packages/a/package.json": json.dumps({"name": "a", "main": "a.ts"}),
            "packages/a/a.ts": "export const a = 1;\n",
            "packages/b/package.json": json.dumps({"name": "b", "dependencies": {"a": "*", "@react-router/dev": "7"}}),
            "packages/b/b.ts": "import { a } from 'a';\nexport const b = a;\n",
        },
    )
    monkeypatch.setattr(json, "loads", watched_loads)
    build_repo_graph(tmp_path, [], collect_sources=True)

    # The last two: the tech stack, recorded by its result, and the loader's depth limit.
    assert walked == {"npm_dependency_names", "parse_npm_manifest", "units", "_node_items", "_too_deep"}
    assert asked <= NPM_READ_PACKAGES


def test_digest_tracks_the_dependency_names_a_step_looks_for(tmp_path: Path) -> None:
    """A dependency's name says which JS framework loads files by convention."""
    (tmp_path / "package.json").write_text(_package())
    before = _digest(tmp_path, "package.json")
    (tmp_path / "package.json").write_text(_package(dependencies={"left-pad": "^2.0.0"}))
    assert _digest(tmp_path, "package.json") == before
    (tmp_path / "package.json").write_text(_package(devDependencies={"react-email": "6.0.0"}))
    assert _digest(tmp_path, "package.json") != before


def test_a_comment_in_the_nuxt_config_that_moves_the_source_directory_rebuilds(tmp_path: Path) -> None:
    """The build reads ``srcDir`` from the text, so a commented one above the value wins."""
    config = "export default defineNuxtConfig({ srcDir: './web' });\n"
    tree = tmp_path / "repo"
    files = {f"{d}/composables/useA.ts": "export function useA() {}\n" for d in ("web", "alt")}
    files |= {f"{d}/plugins/p.ts": "useA();\n" for d in ("web", "alt")}
    _write(tree, {**files, "package.json": _package(devDependencies={"nuxt": "4"}), "nuxt.config.ts": config})
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    assert first.graph().has_edge("web/plugins/p.ts", "web/composables/useA.ts")

    patched = _update(tree, _snapshot(first), {"nuxt.config.ts": "// srcDir: './alt',\n" + config})

    assert patched.patch_plan.reason == "nuxt.config.ts: a field the graph build reads changed"
    assert not patched.graph().has_edge("web/plugins/p.ts", "web/composables/useA.ts")
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_a_nuxt_directory_no_step_reads_keeps_the_patch(tmp_path: Path) -> None:
    config = "export default defineNuxtConfig({ dir: { pages: 'views', public: 'static' } });\n"
    tree = tmp_path / "repo"
    files = {"views/index.vue": "<template><Bar /></template>\n", "components/Bar.vue": "<template><b /></template>\n"}
    _write(tree, {**files, "package.json": _package(devDependencies={"nuxt": "3"}), "nuxt.config.ts": config})
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]

    patched = _update(tree, _snapshot(first), {"nuxt.config.ts": config.replace("'static'", "'assets'")})

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    _assert_equals_full(tree, patched, tmp_path / "full")


@pytest.mark.parametrize("line", ["// pathPrefix: false\n", "/*\ncomponents: [],\n*/\n"])
def test_a_comment_in_the_nuxt_config_that_renames_a_component_rebuilds(tmp_path: Path, line: str) -> None:
    config = "export default defineNuxtConfig({});\n"
    tree = tmp_path / "repo"
    files = {
        "components/ui/Button.vue": "<template><b /></template>\n",
        "components/global/Bar.vue": "<template><b /></template>\n",
        "pages/index.vue": "<template><UiButton /><Bar /></template>\n",
    }
    _write(tree, {**files, "package.json": _package(devDependencies={"nuxt": "3"}), "nuxt.config.ts": config})
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    before = {t for _s, t in first.graph().out_edges("pages/index.vue") if t.startswith("components/")}
    assert before == {"components/ui/Button.vue", "components/global/Bar.vue"}

    patched = _update(tree, _snapshot(first), {"nuxt.config.ts": line + config})

    assert patched.patch_plan.reason == "nuxt.config.ts: a field the graph build reads changed"
    after = {t for _s, t in patched.graph().out_edges("pages/index.vue") if t.startswith("components/")}
    assert after < before
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_digest_tracks_the_nuxt_version(tmp_path: Path) -> None:
    """Nuxt's major version says whether its default source directory is ``app/``."""
    (tmp_path / "package.json").write_text(_package(devDependencies={"nuxt": "^3.12.0"}))
    before = _digest(tmp_path, "package.json")
    (tmp_path / "package.json").write_text(_package(devDependencies={"nuxt": "^4.1.0"}))
    assert _digest(tmp_path, "package.json") != before


def test_manifest_edit_the_diff_missed_falls_back(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    """A manifest edited outside the update's diff must not count as seen."""
    tree, seed = indexed
    (tree / "go.mod").write_text(_GO_MOD.replace("example.com/app", "example.com/other"))

    patched = _update(tree, seed, {"src/fmt.ts": "export function fmt(s: string) { return s + '!'; }\n"})

    assert not patched.patch_plan.eligible
    assert "go.mod: a field" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_package_json_raw_text_reader_is_part_of_the_view(tmp_path: Path) -> None:
    """The test-runner handler scans package.json text, dropped fields included."""
    web = {
        "name": "web",
        "jest": {"setupFiles": ["./setup.ts"]},
        "devDependencies": {"left-pad": "^1.0.0", "@acme/root": "file:../.."},
    }
    tree = tmp_path / "repo"
    _write(
        tree,
        {
            "package.json": json.dumps({"name": "mono", "private": True, "workspaces": ["packages/*"]}) + "\n",
            "packages/web/package.json": json.dumps(web, indent=2) + "\n",
            "packages/web/setup.ts": "export const ready = true;\n",
            "packages/web/a.test.ts": "import { ready } from './setup';\ntest('a', () => ready);\n",
            "other/b.test.ts": "test('b', () => 1);\n",
        },
    )
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    web["devDependencies"] = {"left-pad": "^1.0.0"}

    patched = _update(tree, _snapshot(first), {"packages/web/package.json": json.dumps(web, indent=2) + "\n"})

    assert not patched.patch_plan.eligible
    assert "a field" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_the_order_of_exports_is_part_of_the_view(tmp_path: Path) -> None:
    """Both patterns match ``lib/x.js`` with one prefix, and the first one answers."""
    tree = tmp_path / "repo"
    patterns = [("./*", "./a/*.ts"), ("./*.js", "./b/*.ts")]
    _write(
        tree,
        {
            "package.json": json.dumps({"private": True, "workspaces": ["packages/*"]}),
            "packages/lib/package.json": json.dumps({"name": "lib", "exports": dict(patterns)}),
            "packages/lib/a/x.js.ts": "export const x = 1;\n",
            "packages/lib/b/x.ts": "export const x = 2;\n",
            "app.ts": "import { x } from 'lib/x.js';\nconsole.log(x);\n",
        },
    )
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    assert first.graph().has_edge("app.ts", "packages/lib/a/x.js.ts")

    swapped = json.dumps({"name": "lib", "exports": dict(reversed(patterns))})
    patched = _update(tree, _snapshot(first), {"packages/lib/package.json": swapped})

    assert patched.graph().has_edge("app.ts", "packages/lib/b/x.ts")
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_a_failing_config_check_falls_back(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.pipeline.incremental import config_inputs

    def boom(**_kwargs: Any) -> Any:
        raise OSError("disk went away")

    monkeypatch.setattr(config_inputs, "plan_non_source_changes", boom)
    tree, seed = indexed

    patched = _update(tree, seed, {"package.json": _package(version="1.0.1")})

    assert not patched.patch_plan.eligible
    assert "config check failed" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_a_failed_save_leaves_no_older_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from repowise.core.pipeline.incremental import resolution_cache

    index_dir = tmp_path / ".repowise"
    index_dir.mkdir()
    save_resolutions(index_dir, [], {}, {}, config_inputs={"files": {}, "stack": []})
    assert load_config_inputs(index_dir) is not None

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("file in use")

    monkeypatch.setattr(resolution_cache, "dump_sealed_pickle", fail)
    save_resolutions(index_dir, [], {}, {}, config_inputs={"files": {}, "stack": ["Go"]})

    assert load_config_inputs(index_dir) is None


# --- files the walk does not index ---------------------------------------------

_CMAKE = "cmake_minimum_required(VERSION 3.20)\nproject(native C)\nadd_library(core core.c)\n"
# Over the traverser's 500 KB ceiling for files no parser reads.
_BIG_MARKDOWN = "# Changelog\n\n" + "- fixed a thing that was broken before\n" * 16_000
_BIG_SPEC = {"openapi": "3.0.0", "paths": {f"/r{i}": {"get": {}} for i in range(30_000)}}
_UNINDEXED_TREE = {
    **_TREE,
    ".gitattributes": "* text=auto\n",
    ".repowiseIgnore": "dist/\n",
    ".repowise/decisions.yaml": "decisions: []\n",
    ".repowise/config.yaml": "sql_dialect: postgres\n",
    # Gitignored (dist/) and oversized files.
    "dist/gen.py": "def made():\n    return 1\n",
    "dist/gen.rb": "def made\n  1\nend\n",
    "dist/notes.md": "# Notes\n",
    "dist/App/Resources/Localizable.xcstrings": '{"strings": {}}\n',
    "CHANGELOG.md": _BIG_MARKDOWN,
    "api/openapi.json": json.dumps(_BIG_SPEC) + "\n",
    # A C library its CMakeLists.txt builds.
    "native/CMakeLists.txt": _CMAKE,
    "native/core.h": "int core(void);\n",
    "native/core.c": '#include "core.h"\nint core(void) { return 1; }\n',
    "native/extra.c": '#include "core.h"\nint extra(void) { return core(); }\n',
}


@pytest.fixture
def unindexed(tmp_path: Path) -> tuple[Path, dict[str, list]]:
    tree = tmp_path / "repo"
    _write(tree, _UNINDEXED_TREE)
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    indexed = set(first._parsed_files)
    assert not {"CHANGELOG.md", "api/openapi.json", "dist/notes.md", "native/CMakeLists.txt"} & indexed
    return tree, _snapshot(first)


@pytest.mark.parametrize(
    "edits",
    [
        pytest.param({".gitattributes": "* text=auto eol=lf\n"}, id="gitattributes"),
        pytest.param({".repowise/decisions.yaml": "decisions:\n  - id: d1\n"}, id="repowise-decisions"),
        # Ignores a directory that holds nothing the walk indexed.
        pytest.param({".gitignore": "dist/\nbuild/\n"}, id="gitignore-same-index"),
        pytest.param({".repowiseIgnore": "dist/\nbuild/\n"}, id="repowiseignore-same-index"),
        pytest.param({"CHANGELOG.md": "# Changelog\n\n- one more\n" + _BIG_MARKDOWN}, id="oversized-markdown"),
        pytest.param(
            {"api/openapi.json": json.dumps({**_BIG_SPEC, "info": {"title": "x"}}) + "\n"}, id="oversized-openapi"
        ),
        pytest.param({"dist/notes.md": "# Notes\n\nMore.\n"}, id="gitignored-markdown"),
        pytest.param({"dist/gen.py": "def made():\n    return 2\n"}, id="gitignored-python"),
        pytest.param(
            {"dist/App/Resources/Localizable.xcstrings": '{"strings": {"hi": {}}}\n'}, id="strings-under-resources"
        ),
        # Comments and commands the CMake reader skips.
        pytest.param(
            {"native/CMakeLists.txt": "# build the core\n" + _CMAKE + 'message(STATUS "core")\n'}, id="cmake-comment"
        ),
        pytest.param(
            {
                ".gitattributes": "*.c text\n",
                "CHANGELOG.md": "# Changelog\n\n- release\n" + _BIG_MARKDOWN,
                "src/fmt.ts": "export function fmt(s: string) { return s.trim(); }\n",
            },
            id="release-with-body-edit",
        ),
    ],
)
def test_unindexed_edits_no_step_opens_are_patched(
    unindexed: tuple[Path, dict[str, list]], tmp_path: Path, edits: dict[str, str]
) -> None:
    tree, seed = unindexed

    patched = _update(tree, seed, edits)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.refresh
    _assert_equals_full(tree, patched, tmp_path / "full")


@pytest.mark.parametrize(
    ("edits", "reason"),
    [
        pytest.param(
            {".repowise/config.yaml": "sql_dialect: mysql\n"},
            ".repowise/config.yaml: the graph build reads",
            id="repowise-config",
        ),
        # Resolvers walk the disk for Ruby source.
        pytest.param(
            {"dist/gen.rb": "def made\n  2\nend\n"}, "dist/gen.rb: the graph build reads", id="unindexed-source"
        ),
        pytest.param(
            {"native/CMakeLists.txt": _CMAKE.replace("core.c)", "core.c extra.c)")},
            "native/CMakeLists.txt: a field",
            id="cmake-target-sources",
        ),
        pytest.param(
            {"native/CMakeLists.txt": _CMAKE + "target_include_directories(core PUBLIC include)\n"},
            "native/CMakeLists.txt: a field",
            id="cmake-include-dirs",
        ),
        pytest.param(
            {".gitignore": "dist/\nnative/\n"},
            ".gitignore: it changed which files the walk indexes",
            id="gitignore-drops-indexed-files",
        ),
        pytest.param(
            {".repowiseIgnore": "dist/\nnative/\n"},
            ".repowiseIgnore: it changed which files the walk indexes",
            id="repowiseignore-drops-indexed-files",
        ),
    ],
)
def test_unindexed_edits_a_step_opens_fall_back(
    unindexed: tuple[Path, dict[str, list]], tmp_path: Path, edits: dict[str, str], reason: str
) -> None:
    tree, seed = unindexed

    patched = _update(tree, seed, edits)

    assert not patched.patch_plan.eligible
    assert reason in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path / "full")


# Source the walk skips (``gen/`` is ignored), each file reached from indexed source
# or a manifest the way real repositories reach generated or excluded code.
_SKIPPED_SOURCE = {
    "gen/index.ts": "export * from './client';\n",
    "gen/client.ts": "export class Client { get() { return 1; } }\n",
    "gen/bundle.js": "exports.run = function () { return 1; };\n",
    "gen/schema.graphql": "type Query { user: User }\ntype User { id: ID }\n",
    "gen/user.proto": 'syntax = "proto3";\nmessage User { string id = 1; }\n',
    "gen/store/queries.go": "package store\n\nfunc Query() int { return 1 }\n",
    "gen/store/queries_linux.go": "//go:build linux\n\npackage store\n\nfunc Extra() int { return 1 }\n",
    "gen/api_pb2.py": "from tool.util import helper\n\ndef made():\n    return helper() + 1\n",
    # The walk never enters a folder of this name.
    "tests/fixtures/__init__.py": "from .orders import order\nCOUNT = 1\n",
    "tests/fixtures/orders.py": (
        "import pytest\nfrom tool.util import helper\n\n"
        "@pytest.fixture\ndef order():\n    return helper() + 1\n"
    ),
}
_SKIPPED_SOURCE_TREE = {
    **_TREE,
    ".gitignore": "gen/\n",
    "package.json": _package(main="./gen/bundle.js", exports={".": "./gen/bundle.js", "./c": "./gen/index.ts"}),
    "tsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@gen/*": ["gen/*"]}}}\n',
    "src/barrel.ts": "export * from '../gen';\nexport { Client } from '@gen/client';\n",
    "src/use.ts": "import { Client } from './barrel';\nexport const got = new Client().get();\n",
    "src/schema.ts": "import schema from '../gen/schema.graphql';\nexport default schema;\n",
    "codegen.ts": "export default { schema: 'gen/schema.graphql', generates: { 'gen/client.ts': {} } };\n",
    "buf.gen.yaml": "version: v1\nplugins:\n  - out: gen\n",
    "go.work": "go 1.22\n\nuse .\n",
    "cmd/store.go": (
        'package main\n\nimport "example.com/app/gen/store"\n\n'
        "//go:generate protoc --go_out=gen gen/user.proto\n"
        "func load() int { return store.Query() }\n"
    ),
    "tool/api.py": "from gen.api_pb2 import made\nfrom gen import api_pb2\n\ndef call():\n    return made() + api_pb2.made()\n",
    "tests/conftest.py": "pytest_plugins = ['tests.fixtures.orders']\nfrom tests.fixtures.orders import order\n",
    "tests/test_order.py": "from tests.fixtures import order\n\ndef test_order(order):\n    assert order\n",
}
_opened: list[str] | None = None


def _note_open(event: str, args: tuple[Any, ...]) -> None:
    if event == "open" and _opened is not None and isinstance(args[0], (str, Path)) and "w" not in (args[1] or ""):
        _opened.append(str(args[0]))


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every path this process opens to read during the test. The hook outlives it, switched off."""
    sys.addaudithook(_note_open)
    paths: list[str] = []
    monkeypatch.setattr(sys.modules[__name__], "_opened", paths)
    return paths


def _skipped_source_read(tree: Path, opened: list[str]) -> set[str]:
    reads = {Path(p).resolve() for p in opened}
    assert (tree / "package.json").resolve() in reads  # the hook sees the build's reads
    return {rel for rel in _SKIPPED_SOURCE if (tree / rel).resolve() in reads}


def test_no_step_opens_unindexed_source(tmp_path: Path, opened: list[str]) -> None:
    """What lets an edit to these files patch: no step of a full build reads them."""
    tree = tmp_path / "repo"
    _write(tree, {**_SKIPPED_SOURCE_TREE, **_SKIPPED_SOURCE})
    opened.clear()

    built = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]

    assert not set(_SKIPPED_SOURCE) & set(built._parsed_files)
    assert not _skipped_source_read(tree, opened)


@pytest.mark.parametrize(
    "edits",
    [
        *({path: text + "\n" + text.replace("1", "2")} for path, text in _SKIPPED_SOURCE.items()),
        {path: "// emptied\n" for path in _SKIPPED_SOURCE},
        {"gen/index.ts": "export {};\n", "src/use.ts": "import { Client } from './barrel';\nnew Client();\n"},
    ],
    ids=[*_SKIPPED_SOURCE, "all-emptied", "with-a-source-edit"],
)
def test_unindexed_source_edits_are_patched(
    tmp_path: Path, edits: dict[str, str | None], opened: list[str]
) -> None:
    """The update opens none of them either, whichever resolvers and hints it runs again."""
    tree = tmp_path / "repo"
    _write(tree, {**_SKIPPED_SOURCE_TREE, **_SKIPPED_SOURCE})
    seed = _snapshot(build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2])
    opened.clear()

    patched = _update(tree, seed, edits)

    assert not _skipped_source_read(tree, opened)
    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.refresh
    _assert_equals_full(tree, patched, tmp_path / "full")


_GENERATED_MARK = "// Code generated by protoc-gen-go. DO NOT EDIT.\n\n"
_GO_ROWS = "package main\n\nfunc rows() int { return 1 }\n"


@pytest.mark.parametrize(
    ("before", "edits", "patches"),
    [
        # In or out of the index by its own text: planned as a Go file added or removed.
        pytest.param(
            {"cmd/rows.go": _GENERATED_MARK + _GO_ROWS}, {"cmd/rows.go": _GO_ROWS}, True, id="generated-marker-dropped"
        ),
        pytest.param(
            {"cmd/rows.go": _GO_ROWS}, {"cmd/rows.go": _GENERATED_MARK + _GO_ROWS}, True, id="generated-marker-added"
        ),
        pytest.param(
            {"gen/rows.ts": "export const rows = 1;\n", ".gitignore": "gen/\n"},
            {"gen/rows.ts": "export const rows = 2;\n", ".gitignore": "dist/\n"},
            False,
            id="no-longer-ignored",
        ),
        pytest.param(
            {"gen/rows.ts": "export const rows = 1;\n", ".gitignore": "dist/\n"},
            {"gen/rows.ts": "export const rows = 2;\n", ".gitignore": "gen/\n"},
            False,
            id="now-ignored",
        ),
    ],
)
def test_source_that_enters_or_leaves_the_index_by_an_edit(
    tmp_path: Path, before: dict[str, str | None], edits: dict[str, str | None], patches: bool
) -> None:
    """An edit that also changes whether the file is indexed is no edit in place."""
    tree = tmp_path / "repo"
    _write(tree, {**_TREE, **before})
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]

    patched = _update(tree, _snapshot(first), edits)

    path = next(iter(edits))
    assert (path in first._parsed_files) != (path in patched._parsed_files)
    assert patched.patch_plan.eligible is patches, patched.patch_plan.reason
    _assert_equals_full(tree, patched, tmp_path / "full")


# Each calls a method on a value, so the build asks for the file's text.
_LEAVING_SOURCE = {
    "cmd/rows.go": (
        "package main\n\ntype Store struct{}\n\nfunc (s *Store) Load() int { return 1 }\n\n"
        "func rows() int {\n\ts := Store{}\n\treturn s.Load()\n}\n"
    ),
    "src/rows.ts": (
        "class Store { load() { return 1; } }\n"
        "export function rows() { const s = new Store(); return s.load(); }\n"
    ),
}


def test_the_build_opens_no_indexed_go_or_ts_source(tmp_path: Path) -> None:
    """Their text is in memory; an open would record them as files the build reads as config."""
    tree = tmp_path / "repo"
    _write(tree, {**_TREE, **_LEAVING_SOURCE})

    built = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]

    assert set(_LEAVING_SOURCE) <= set(built._parsed_files)
    assert not [p for p in built.build_reads if p.endswith((".go", ".ts"))]


@pytest.mark.parametrize("path", _LEAVING_SOURCE)
def test_an_edit_to_a_file_that_left_the_index_is_patched(tmp_path: Path, path: str) -> None:
    """Indexed once, then generated: no later edit to it can reach the graph."""
    tree = tmp_path / "repo"
    _write(tree, {**_TREE, **_LEAVING_SOURCE})
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    generated = _GENERATED_MARK + _LEAVING_SOURCE[path]
    left = _update(tree, _snapshot(first), {path: generated})
    assert path in first._parsed_files and path not in left._parsed_files

    patched = _update(tree, _snapshot(left), {path: generated.replace("return 1", "return 2")})

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_an_unindexed_file_a_tsconfig_extends_falls_back(tmp_path: Path) -> None:
    """Unindexed data clears only while no tsconfig reads it, whatever its name."""
    tree = tmp_path / "repo"
    _write(
        tree,
        {
            ".gitignore": "gen/\n",
            "tsconfig.json": '{"extends": "./gen/paths.json"}\n',
            "gen/paths.json": '{"compilerOptions": {"baseUrl": "..", "paths": {"@x": ["src/a.ts"]}}}\n',
            "src/a.ts": "export const x = 1;\n",
            "src/b.ts": "export const x = 2;\n",
            "src/use.ts": "import { x } from '@x';\nexport const y = x;\n",
        },
    )
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    assert "gen/paths.json" not in first._parsed_files
    assert first.graph().has_edge("src/use.ts", "src/a.ts")

    patched = _update(
        tree,
        _snapshot(first),
        {"gen/paths.json": '{"compilerOptions": {"baseUrl": "..", "paths": {"@x": ["src/b.ts"]}}}\n'},
    )

    assert not patched.patch_plan.eligible
    assert patched.graph().has_edge("src/use.ts", "src/b.ts")
    _assert_equals_full(tree, patched, tmp_path / "full")


def _database(flags: str) -> str:
    entry = {"directory": ".", "file": "lib/far.c", "command": f"cc {flags} -c lib/far.c"}
    return json.dumps([entry])


# Two headers of one name: only the flags of a compile database say which is meant.
_TWO_HEADERS = {
    ".gitignore": "/out/\n",
    "inc/a/far.h": "int far(void);\n",
    "inc/b/far.h": "int far(void);\n",
    "lib/far.c": "#include <far.h>\nint x(void) { return far(); }\n",
    "out/keep.txt": "\n",
    "compile_commands.json": _database("@out/flags.txt"),
}
_OWN_NAME = {".repowise/config.yaml": "compile_commands: conf/db.json\n", "conf/note.json": "{}\n"}


@pytest.mark.parametrize(
    ("before", "edits"),
    [
        pytest.param({}, {"out/flags.txt": "-Iinc/b\n"}, id="response-file-added"),
        pytest.param({"out/flags.txt": "-Iinc/b\n"}, {"out/flags.txt": None}, id="response-file-removed"),
        pytest.param(
            {"out/flags.txt": "-Iinc/a\n"}, {"out/flags.txt": "-Iinc/b\n"}, id="response-file-edited"
        ),
        pytest.param(
            {"out/flags.txt": "@out/more.opt\n", "out/more.opt": "-Iinc/a\n"},
            {"out/more.opt": "-Iinc/b\n"},
            id="response-file-of-a-response-file",
        ),
        pytest.param(
            {
                "compile_commands.json": _database("@out/flags.txt").replace("@", "\\u0040"),
                "out/flags.txt": "-Iinc/a\n",
            },
            {"out/flags.txt": "-Iinc/b\n"},
            id="response-file-named-with-an-escape",
        ),
        pytest.param(
            {"compile_commands.json": _database("@out/flags.js"), "out/flags.js": "-Iinc/a\n"},
            {"out/flags.js": "-Iinc/b\n"},
            id="response-file-named-like-source",
        ),
        pytest.param(
            {"compile_commands.json": _database("@lib/flags.sh"), "lib/flags.sh": "-Iinc/a\n"},
            {"lib/flags.sh": "-Iinc/b\n"},
            id="response-file-the-index-holds",
        ),
        pytest.param(
            {"compile_commands.json": _database("@lib/flags.sh"), "lib/flags.sh": "-Iinc/b\n"},
            {"lib/flags.sh": None},
            id="response-file-the-index-held",
        ),
        pytest.param(
            {"compile_commands.json": None, **_OWN_NAME, "conf/db.json": _database("-Iinc/a")},
            {"conf/db.json": _database("-Iinc/b")},
            id="database-under-its-own-name",
        ),
    ],
)
def test_what_a_compile_database_reads_falls_back(
    tmp_path: Path, before: dict[str, str | None], edits: dict[str, str | None]
) -> None:
    """Its files carry include paths under any name, so no rule on names clears them."""
    tree = tmp_path / "repo"
    _write(tree, {k: v for k, v in {**_TWO_HEADERS, **before}.items() if v is not None})
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]

    patched = _update(tree, _snapshot(first), edits)

    assert not patched.patch_plan.eligible
    assert patched.patch_plan.reason == f"{next(iter(edits))}: a compile database reads this file"
    included = [
        [far for far in ("inc/a/far.h", "inc/b/far.h") if built.graph().has_edge("lib/far.c", far)]
        for built in (first, patched)
    ]
    assert included[0] != included[1]
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_a_linked_response_file_counts_under_both_names(tmp_path: Path) -> None:
    _write(tmp_path, {"compile_commands.json": _database("@out/flags.txt"), "out/a.opt": "", "b.opt": ""})
    try:
        (tmp_path / "out/flags.txt").symlink_to(tmp_path / "out/a.opt")
    except OSError:
        pytest.skip("this account cannot make symlinks")

    assert database_reads(tmp_path, ["out/flags.txt", "out/a.opt", "b.opt"]) == {"out/flags.txt", "out/a.opt"}


def test_files_no_compile_database_names_are_patched(tmp_path: Path) -> None:
    tree = tmp_path / "repo"
    _write(tree, {**_TWO_HEADERS, "out/flags.txt": "-Iinc/b\n", "docs/a.html": "<p>a</p>\n"})
    seed = _snapshot(build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2])

    patched = _update(tree, seed, {"out/keep.txt": "-Iinc/a\n", "docs/a.html": "<p>b</p>\n"})

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_cmake_target_edit_changes_the_graph(unindexed: tuple[Path, dict[str, list]], tmp_path: Path) -> None:
    """Why a target edit must not patch: the full build stamps the newly compiled file."""
    tree, seed = unindexed
    before = dict(seed["nodes"])["native/extra.c"].get("build_listed")

    patched = _update(tree, seed, {"native/CMakeLists.txt": _CMAKE.replace("core.c)", "core.c extra.c)")})

    assert not before
    assert patched.graph().nodes["native/extra.c"].get("build_listed")


def test_cmake_digest_ignores_the_checkout_path(tmp_path: Path) -> None:
    for name in ("a", "b"):
        _write(tmp_path / name, {"CMakeLists.txt": _CMAKE})
    assert _digest(tmp_path / "a", "CMakeLists.txt") == _digest(tmp_path / "b", "CMakeLists.txt")
    (tmp_path / "b" / "CMakeLists.txt").write_text(_CMAKE.replace("core.c)", "core.c extra.c)"))
    assert _digest(tmp_path / "a", "CMakeLists.txt") != _digest(tmp_path / "b", "CMakeLists.txt")


# --- build outputs a package.json names ---------------------------------------

# The TypeScript resolver reads a subpath export into gitignored build output
# as the source it was built from, and a checked-in build as itself.
_BUILDS_TREE = {
    "package.json": json.dumps({"name": "root", "private": True, "workspaces": ["packages/*"]}) + "\n",
    "packages/lib/package.json": json.dumps(
        {"name": "@acme/lib", "version": "1.0.0", "exports": {"./x": "./dist/impl/x.js"}}
    )
    + "\n",
    "packages/lib/src/impl/x.ts": "export function f() { return 1; }\n",
    "packages/lib/dist/impl/x.js": "exports.f = function () { return 1; };\n",
    "packages/app/package.json": json.dumps({"name": "app", "dependencies": {"@acme/lib": "*"}}) + "\n",
    "packages/app/src/main.ts": "import { f } from '@acme/lib/x';\nexport const x = f();\n",
    "packages/app/src/other.ts": "export const y = 1;\n",
    ".gitignore": "dist/\n",
}
_MAIN = "packages/app/src/main.ts"


@pytest.fixture
def builds(tmp_path: Path) -> tuple[Path, dict[str, list]]:
    import subprocess

    tree = tmp_path / "repo"
    _write(tree, _BUILDS_TREE)
    subprocess.run(["git", "init", "-q"], cwd=tree, check=True)
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    assert first.graph().has_edge(_MAIN, "packages/lib/src/impl/x.ts")
    return tree, _snapshot(first)


def test_gitignore_that_checks_a_build_in_falls_back(
    builds: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    """Un-ignoring dist/ leaves the indexed set alone but moves the import to the build."""
    tree, seed = builds

    patched = _update(tree, seed, {".gitignore": "# nothing ignored\n"})

    assert not patched.patch_plan.eligible
    assert "changed whether it is checked in" in (patched.patch_plan.reason or "")
    assert not patched.graph().has_edge(_MAIN, "packages/lib/src/impl/x.ts")
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_gitignore_that_leaves_builds_alone_is_patched(
    builds: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, seed = builds

    patched = _update(tree, seed, {".gitignore": "dist/\ncoverage/\n"})

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_a_local_build_the_diff_never_names_falls_back(
    builds: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    """With dist/ not ignored, a build that appears on disk is checked in from then on."""
    tree, seed = builds
    (tree / ".gitignore").write_text("# nothing ignored\n")
    (tree / "packages/lib/dist/impl/x.js").unlink()
    first = _update(tree, seed, {".gitignore": "# nothing ignored\n"})
    (tree / "packages/lib/dist/impl/x.js").write_text("exports.f = function () { return 2; };\n")

    patched = _update(tree, _snapshot(first), {"packages/app/src/other.ts": "export const y = 2;\n"})

    assert not patched.patch_plan.eligible
    assert "changed whether it is checked in" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_a_failed_record_with_checked_in_builds_falls_back(
    builds: tuple[Path, dict[str, list]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When this run cannot record its inputs, builds the last record holds still count."""
    from repowise.core.pipeline.incremental import config_inputs

    tree, seed = builds
    first = _update(tree, seed, {".gitignore": "# nothing ignored\n"})
    assert load_config_inputs(tree / ".repowise")["builds"] == ["packages/lib/dist/impl/x.js"]
    monkeypatch.setattr(config_inputs, "record_inputs", lambda *_a, **_k: None)

    patched = _update(tree, _snapshot(first), {"packages/app/src/other.ts": "export const y = 2;\n"})

    assert not patched.patch_plan.eligible
    assert "no record of which build outputs" in (patched.patch_plan.reason or "")


def test_gitignore_edit_without_a_builds_record_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record written before builds were recorded cannot clear a .gitignore edit."""
    from repowise.core.pipeline.incremental import config_inputs

    real = config_inputs.record_inputs

    def without_builds(*args: Any, **kwargs: Any) -> Any:
        record = real(*args, **kwargs)
        record.pop("builds")
        return record

    tree = tmp_path / "repo"
    _write(tree, _TREE)
    monkeypatch.setattr(config_inputs, "record_inputs", without_builds)
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    monkeypatch.undo()
    assert "builds" not in (load_config_inputs(tree / ".repowise") or {"builds": 1})

    patched = _update(tree, _snapshot(first), {".gitignore": "dist/\ncoverage/\n"})

    assert not patched.patch_plan.eligible
    assert "no record of which build outputs" in (patched.patch_plan.reason or "")


_REINDEXED = "detected changes include unparsed files"
_INDEX_MOVED = ".repowiseIgnore: it changed which files the walk indexes"
_NOTHING = "coverage/\n"
_LIB_DIST = "packages/lib/dist/\n"
_LIB_SRC = "packages/lib/src/\n"
_META_DIR = "packages/meta/\n"
_META = {"name": "@acme/meta", "version": "1.0.0"}


@pytest.mark.parametrize(
    ("gitignore", "before", "after", "reason"),
    [
        # dist/ gitignored: the import reads the source the build came from.
        pytest.param("dist/\n", _NOTHING, _LIB_DIST, None, id="ignores-gitignored-build"),
        # dist/ checked in: the import reads the build, which the walk never indexes.
        pytest.param("", _NOTHING, _LIB_DIST, None, id="ignores-checked-in-build"),
        pytest.param("", _LIB_DIST, _NOTHING, None, id="unignores-checked-in-build"),
        # ...unless a negation hands the build to the walk.
        pytest.param("", _NOTHING, "!" + _LIB_DIST, _REINDEXED, id="reincludes-build"),
        # A package directory holding only its manifest.
        pytest.param("dist/\n", _NOTHING, _META_DIR, _INDEX_MOVED, id="ignores-manifest-only"),
        # The walk stops, or starts, indexing the package's source.
        pytest.param("dist/\n", _NOTHING, _LIB_SRC, _INDEX_MOVED, id="ignores-source"),
        pytest.param("dist/\n", _LIB_SRC, _NOTHING, _REINDEXED, id="unignores-source"),
    ],
)
def test_repowiseignore_edit_over_package_builds(
    tmp_path: Path, gitignore: str, before: str, after: str, reason: str | None
) -> None:
    """``.repowiseIgnore`` is read only by the walk; ``git check-ignore`` never sees it."""
    import subprocess

    tree = tmp_path / "repo"
    _write(
        tree,
        {
            **_BUILDS_TREE,
            "packages/meta/package.json": json.dumps(_META) + "\n",
            ".gitignore": gitignore or "# nothing ignored\n",
            ".repowiseIgnore": before,
        },
    )
    subprocess.run(["git", "init", "-q"], cwd=tree, check=True)
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]

    patched = _update(tree, _snapshot(first), {".repowiseIgnore": after})

    if reason is None:
        assert patched.patch_plan.eligible, patched.patch_plan.reason
    else:
        assert not patched.patch_plan.eligible
        assert reason in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path / "full")


# --- files parsed without their grammar ---------------------------------------


@pytest.fixture
def no_go_grammar(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Parse in process with the Go grammar unavailable, as after a failed download."""
    from repowise.core.ingestion import parser as parser_mod
    from repowise.core.pipeline.phases import ingestion

    real = parser_mod._get_language
    monkeypatch.setattr(parser_mod, "_get_language", lambda tag: None if tag == "go" else real(tag))

    def in_process(to_parse: list, **_kwargs: Any) -> list:
        parser = parser_mod.ASTParser()
        return [parser.parse_file(fi, source) for _idx, (fi, source), _hash in to_parse]

    monkeypatch.setattr(ingestion, "parse_guarded", in_process)
    return monkeypatch


def test_unchanged_file_without_its_grammar_is_not_a_change(
    no_go_grammar: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """It re-parses every run, but the same bytes still without a grammar are the last parse."""
    tree = tmp_path / "repo"
    _write(tree, _TREE)
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    assert first._parsed_files["cmd/main.go"].grammar_missing

    patched = _update(tree, _snapshot(first), {"src/fmt.ts": "export function fmt(s: string) { return s + '!'; }\n"})

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert "cmd/main.go" not in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_grammar_that_loads_again_rebuilds(no_go_grammar: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A file that now parses with its grammar has a new parse: the graph is rebuilt."""
    tree = tmp_path / "repo"
    _write(tree, _TREE)
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    no_go_grammar.undo()

    patched = _update(tree, _snapshot(first), {"src/fmt.ts": "export function fmt(s: string) { return s + '!'; }\n"})

    assert not patched.patch_plan.eligible
    assert not patched._parsed_files["cmd/main.go"].grammar_missing
    _assert_equals_full(tree, patched, tmp_path / "full")


def test_edited_file_without_its_grammar_falls_back(
    no_go_grammar: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tree = tmp_path / "repo"
    _write(tree, _TREE)
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]

    patched = _update(tree, _snapshot(first), {"cmd/main.go": "package main\n\nfunc main() {}\n"})

    assert not patched.patch_plan.eligible
    assert "grammar unavailable" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path / "full")


# Files a commit adds or removes that no walk indexes: images, fonts, repo
# metadata, tool configs, gitignored files.
_ASSET_TREE = {
    **_TREE,
    "public/logo.png": "PNG\n",
    "public/fonts/a.woff2": "wOF2\n",
    ".editorconfig": "root = true\n",
    "dist/tool.toml": 'model = "x"\n',
    "app/res/drawable/a.png": "PNG\n",
    "dist/keep.txt": "kept\n",
}


@pytest.fixture
def assets(tmp_path: Path) -> tuple[Path, dict[str, list]]:
    tree = tmp_path / "repo"
    _write(tree, _ASSET_TREE)
    first = build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2]
    assert not {"public/logo.png", ".editorconfig", "dist/tool.toml"} & set(first._parsed_files)
    return tree, _snapshot(first)


@pytest.mark.parametrize(
    "edits",
    [
        pytest.param({"public/icon.webp": "RIFF\n"}, id="image-added"),
        pytest.param({"public/logo.png": None}, id="image-removed"),
        pytest.param({"public/fonts/a.woff2": None, "public/fonts/b.woff2": "wOF2\n"}, id="font-renamed"),
        pytest.param({".github/CODEOWNERS": "* @team\n"}, id="codeowners-added"),
        pytest.param({".editorconfig": None, ".env.example": "KEY=\n"}, id="repo-metadata"),
        pytest.param({"dist/agents.toml": "x = 1\n"}, id="unindexed-toml-added"),
        pytest.param({"dist/data.json": "{}\n"}, id="unindexed-json-added"),
        # No language of this tree has a resolver that looks at directories.
        pytest.param({"public/img/new.png": "PNG\n"}, id="creates-its-directory"),
        pytest.param({"public/fonts/a.woff2": None}, id="empties-its-directory"),
        pytest.param(
            {"cmd/testdata/eval.test": None, "cmd/testdata/eval2.test": "eval instant at 1m up\n"},
            id="test-data-renamed",
        ),
        pytest.param(
            {"public/banner.gif": "GIF\n", "src/fmt.ts": "export function fmt(s: string) { return s.trim(); }\n"},
            id="asset-with-body-edit",
        ),
    ],
)
def test_unindexed_files_no_step_looks_for_are_added_and_removed_by_patch(
    assets: tuple[Path, dict[str, list]], tmp_path: Path, edits: dict[str, str | None]
) -> None:
    tree, seed = assets

    patched = _update(tree, seed, edits)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.refresh
    _assert_equals_full(tree, patched, tmp_path / "full")


@pytest.mark.parametrize(
    ("edits", "path"),
    [
        # Android resource readers list res/ directories.
        pytest.param({"app/res/drawable/b.png": "PNG\n"}, "app/res/drawable/b.png", id="under-res"),
        pytest.param({"Cargo.lock": "# lock\n"}, "Cargo.lock", id="lockfile"),
        pytest.param({"dist/gen.py": "def made():\n    return 1\n"}, "dist/gen.py", id="unindexed-source"),
    ],
)
def test_unindexed_files_a_step_may_look_for_fall_back_when_added_or_removed(
    assets: tuple[Path, dict[str, list]], tmp_path: Path, edits: dict[str, str | None], path: str
) -> None:
    tree, seed = assets

    patched = _update(tree, seed, edits)

    assert not patched.patch_plan.eligible
    assert f"{path}: an unindexed file was added or removed" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path / "full")


@pytest.mark.parametrize(
    ("path", "inert"),
    [
        ("public/logo.png", True),
        ("CODEOWNERS", True),
        (".env.example", True),
        (".git-blame-ignore-revs", True),
        (".codex/config.toml", True),
        ("requirements-dev.txt", False),
        # The Pascal resolver globs Lazarus packages.
        ("pkg/core.lpk", False),
        ("yarn.lock", False),
        ("app/res/drawable/a.png", False),
        ("tsconfig.base.json", False),
        # A tsconfig may extend it: the record of what the last build read says so.
        ("configs/base.json", True),
        ("dist/gen.ts", True),
        ("dist/page.html", True),
        ("dist/gen.py", False),
        (".gitignore", False),
    ],
)
def test_presence_inert(path: str, inert: bool) -> None:
    assert _presence_inert(path) is inert


_ALIASES = '{"compilerOptions": {"baseUrl": "..", "paths": {"@lib/*": ["src/*"]}}}\n'


@pytest.mark.parametrize("present", [False, True], ids=["added", "removed"])
def test_a_tsconfig_parent_of_any_suffix_falls_back_when_added_or_removed(
    tmp_path: Path, present: bool
) -> None:
    """``extends`` takes an explicit suffix, so a ``.conf`` parent is config, not an asset."""
    tree = tmp_path / "repo"
    files = {**_ASSET_TREE, "tsconfig.json": '{"extends": "./configs/aliases.conf"}\n'}
    if present:
        files["configs/aliases.conf"] = _ALIASES
    _write(tree, files)
    seed = _snapshot(build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2])

    patched = _update(tree, seed, {"configs/aliases.conf": None if present else _ALIASES})

    assert not patched.patch_plan.eligible
    assert "configs/aliases.conf: an unindexed file was added or removed" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path / "full")


_EXTRA_BY = "kotlin { sourceSets { val extraMain by creating {}\n val jvmMain by getting { %s } } }\n"


@pytest.mark.parametrize(
    ("path", "before", "after"),
    [
        ("build.gradle.kts", _EXTRA_BY % "dependsOn(extraMain)", _EXTRA_BY % ""),
        ("build.gradle.kts", _EXTRA_BY % "", _EXTRA_BY % "dependsOn(extraMain)"),
        ("settings.gradle.kts", 'includeBuild("b")\n', ""),
    ],
)
def test_a_gradle_script_that_decides_what_a_file_sees_refuses_the_patch(
    tmp_path: Path, path: str, before: str, after: str
) -> None:
    tree = tmp_path / "repo"
    _write(
        tree,
        {
            path: before,
            "src/extraMain/kotlin/e.kt": "package p\nfun e() {}\n",
            "src/jvmMain/kotlin/j.kt": "package p\nfun j() { e() }\n",
        },
    )
    seed = _snapshot(build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)[2])
    same = _update(tree, seed, {path: before + "// a comment\n"})
    assert same.patch_plan.eligible
    moved = _update(tree, _snapshot(same), {path: after})
    assert "the graph build reads changed" in moved.patch_plan.reason
