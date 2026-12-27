"""``import(`./langs/${code}.ts`)`` keeps every file its path can name reachable.

Which one loads is unknown, so the edges are read by reachability alone: they
close no import cycle and count as no dependent.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeKind
from repowise.core.analysis.dead_code.file_reachability import file_dependency_neighbors
from repowise.core.ingestion.cohesion import TEMPLATE_PATH_HINT
from repowise.core.ingestion.cycles import file_cycles
from tests.unit._graph_parity import PatchedRepo, parse_in_process
from tests.unit.ingestion.test_vite_glob_imports import _build, _imports_from, _unreachable

_TREE = {
    "tsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}),
    "src/fonts/serif/glyphs.ts": "export const glyphs = 1;\n",
    "src/fonts/mono/glyphs.ts": "export const glyphs = 2;\n",
    "src/fonts/mono/old/glyphs.ts": "export const glyphs = 3;\n",
    "src/fonts/index/index.ts": "export const all = 4;\n",
    "src/orphan.ts": "export const lone = 5;\n",
    "src/[id]/page.tsx": "export const page = 6;\n",
}
_SERIF, _MONO = "src/fonts/serif/glyphs.ts", "src/fonts/mono/glyphs.ts"
_ONE_LEVEL = {_SERIF, _MONO}


@pytest.mark.parametrize(
    ("argument", "loaded"),
    [
        ("`@/fonts/${name}`", {"src/fonts/index/index.ts"}),
        ("`../src/fonts/${name}/glyphs.ts`", _ONE_LEVEL),
        ("`../src/fonts/${name}/glyphs`", _ONE_LEVEL),
        ("`../src/fonts/${name}/glyphs.js`", _ONE_LEVEL),
        ("`../src/fonts/${name}/${file}.ts`", {*_ONE_LEVEL, "src/fonts/index/index.ts"}),
        ("`../src/fonts/${name}`", {"src/fonts/index/index.ts"}),
        ("`../src/fonts/m${rest}/glyphs.ts`", {_MONO}),
        ("`../src/fonts/${a}${b}/glyphs.ts`", _ONE_LEVEL),
        ("`../src/fonts/${`${a}`}/glyphs.ts`", _ONE_LEVEL),
        ("/* webpackChunkName: 'g' */ `../src/fonts/${name}/glyphs.ts?v=${stamp}`", _ONE_LEVEL),
        ("`@/fonts/${name}/glyphs`", _ONE_LEVEL),
        ("`../src/[id]/${name}.tsx`", {"src/[id]/page.tsx"}),
        # No written folder, a URL, or nothing there.
        ("`${name}`", set()),
        ("`${root}/fonts/mono/glyphs.ts`", set()),
        ("`/${name}`", set()),
        ("`https://cdn.example.com/${name}/glyphs.ts`", set()),
        ("`../src/icons/${name}.ts`", set()),
    ],
)
def test_a_template_path_loads_the_files_it_can_name(
    argument: str, loaded: set[str], tmp_path: Path
) -> None:
    loader = f"export const load = (name) => import({argument});\n"
    graph, report = _build(tmp_path, {**_TREE, "tools/load.ts": loader})
    edges = _imports_from(graph, "tools/load.ts")
    assert set(edges) == loaded
    assert all(graph["tools/load.ts"][f]["hint_source"] == TEMPLATE_PATH_HINT for f in loaded)
    judged = {f for f in _TREE if f.endswith("glyphs.ts")} | {"src/orphan.ts"}
    assert judged & _unreachable(report) == judged - loaded
    unused = {f.file_path for f in report.findings if f.kind == DeadCodeKind.UNUSED_EXPORT}
    assert not unused & loaded


@pytest.mark.parametrize("argument", ["`../src/orphan`", "`../src/orphan.ts?update=${Date.now()}`"])
def test_a_template_that_names_one_file_is_a_plain_import(argument: str, tmp_path: Path) -> None:
    loader = f"export const load = () => import({argument});\n"
    graph, _ = _build(tmp_path, {**_TREE, "tools/load.ts": loader})
    assert set(_imports_from(graph, "tools/load.ts")) == {"src/orphan.ts"}
    assert "hint_source" not in graph["tools/load.ts"]["src/orphan.ts"]


@pytest.mark.parametrize(
    ("argument", "loaded"),
    [
        ("`../src/langs/hello!${code}.ts`", {"src/langs/hello!en.ts"}),
        ("`@/langs/hello!${code}.ts`", {"src/langs/hello!en.ts"}),
        ("`../src/langs/${name}!en.ts`", {"src/langs/hello!en.ts"}),
        ("`../src/bang!/${code}.ts`", {"src/bang!/en.ts"}),
        ("`../src/fonts/${name}/glyphs.ts?filter=!active`", _ONE_LEVEL),
        ("`../src/langs/hello!en.ts?v=${stamp}`", {"src/langs/hello!en.ts"}),
        # A webpack loader, by name, by path and with a query of its own.
        ("`raw-loader!../src/fonts/${name}/glyphs.ts`", _ONE_LEVEL),
        ("`raw-loader!@/fonts/${name}/glyphs.ts`", _ONE_LEVEL),
        ("`./my-loader!../src/fonts/${name}/glyphs.ts`", _ONE_LEVEL),
        ("`!!a-loader!b-loader?x!../src/fonts/${name}/glyphs.ts`", _ONE_LEVEL),
    ],
)
def test_a_bang_in_a_template_path_is_a_loader_or_part_of_a_name(
    argument: str, loaded: set[str], tmp_path: Path
) -> None:
    loader = f"export const load = (name) => import({argument});\n"
    bangs = dict.fromkeys(("src/langs/hello!en.ts", "src/bang!/en.ts"), "export const hi = 1;\n")
    files = {**_TREE, **bangs, "tools/load.ts": loader}
    graph, _ = _build(tmp_path, files)
    assert set(_imports_from(graph, "tools/load.ts")) == loaded


def test_a_template_path_names_the_platform_files_a_written_one_does(tmp_path: Path) -> None:
    files = {
        "src/langs/en/glyphs.ios.ts": "export const g = 1;\n",
        "src/langs/en/glyphs.android.ts": "export const g = 2;\n",
        "src/langs/de/glyphs/index.native.tsx": "export const g = 3;\n",
        "src/langs/en/other.ios.ts": "export const g = 4;\n",
    }
    loader = "export const load = (code) => import(`./langs/${code}/glyphs`);\n"
    graph, report = _build(tmp_path, {**files, "src/load.ts": loader})
    loaded = {f for f in files if "glyphs" in f}
    assert set(_imports_from(graph, "src/load.ts")) == loaded
    assert not _unreachable(report) & loaded


def test_a_template_path_adds_no_dependent_and_no_cycle(tmp_path: Path) -> None:
    lang = "import { say } from '../say';\nexport const hi = say;\n"
    files = {
        "src/say.ts": "export const say = 1;\nexport const all = await import(`./langs/${say}.ts`);\n",
        "src/langs/en.ts": lang,
        "src/langs/de.ts": lang,
    }
    graph, _ = _build(tmp_path, files)
    assert len(_imports_from(graph, "src/say.ts")) == 2
    assert file_cycles(graph) == []
    assert not file_dependency_neighbors(graph, "src/langs/en.ts", incoming=True, uses_only=True)


def test_a_template_path_does_not_change_what_an_import_says(tmp_path: Path) -> None:
    # A type import of the same file never runs, so the pair is still no cycle.
    main = (
        "import type { Hi } from './langs/en';\n"
        "export const say: Hi = 1;\n"
        "export const all = await import(`./langs/${say}.ts`);\n"
    )
    lang = "import { say } from '../main';\nexport type Hi = number;\nexport const hi = say;\n"
    graph, report = _build(tmp_path, {"src/main.ts": main, "src/langs/en.ts": lang})
    edge = graph["src/main.ts"]["src/langs/en.ts"]
    assert edge["type_only"] and "hint_source" not in edge
    assert set(edge["imported_names"]) == {"Hi", "*"}
    assert file_cycles(graph) == []
    assert not [f for f in report.findings if f.symbol_name == "hi"]


def test_a_template_path_binds_no_name(tmp_path: Path) -> None:
    files = {
        "src/main.ts": "export const l = import(`./l/${x}.ts`);\nexport class Main extends Base {}\n",
        "src/l/de.ts": "export class Base {}\n",
        "src/other.ts": "export class Base {}\n",
    }
    graph, _ = _build(tmp_path, files)
    assert graph.has_edge("src/main.ts", "src/l/de.ts")
    assert not any(d["edge_type"] == "extends" for _, _, d in graph.edges(data=True))


@pytest.mark.parametrize("template_first", [True, False])
def test_an_import_of_the_same_file_stays_a_dependency(
    template_first: bool, tmp_path: Path
) -> None:
    lines = ["const a = import(`./langs/${x}.ts`);\n", "import { hi } from './langs/en';\n"]
    main = "".join(lines if template_first else reversed(lines))
    files = {
        "src/main.ts": main,
        "src/langs/en.ts": "export const hi = 1;\n",
        "src/langs/de.ts": "export const hi = 2;\n",
    }
    graph, _ = _build(tmp_path, files)
    assert "hint_source" not in graph["src/main.ts"]["src/langs/en.ts"]
    assert graph["src/main.ts"]["src/langs/de.ts"]["hint_source"] == TEMPLATE_PATH_HINT


def test_an_update_draws_the_edges_a_fresh_index_draws(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse_in_process(monkeypatch)
    load = "export const load = (n: string) => import(`{}/${n}/glyphs.ts`);\n"
    without = {**_TREE, "tools/load.ts": "export const load = 1;\n"}
    fonts = {**_TREE, "tools/load.ts": load.replace("{}", "../src/fonts")}
    moved = {**_TREE, "tools/load.ts": load.replace("{}", "../src/icons")}
    more = {**fonts, "src/fonts/slab/glyphs.ts": "export const glyphs = 7;\n"}
    repo = PatchedRepo(tmp_path, without)
    for step, files, loaded in (
        ("add", fonts, _ONE_LEVEL),
        ("a matching file appears", more, {*_ONE_LEVEL, "src/fonts/slab/glyphs.ts"}),
        ("it goes again", fonts, _ONE_LEVEL),
        ("change", moved, set()),
        ("remove", without, set()),
    ):
        plan, wrong, _ = repo.update(files)
        assert not wrong, (step, plan.reason, wrong)
        assert plan.eligible, (step, plan.reason)
        held = {target for source, target in repo.full[1] if source == "tools/load.ts" and "::" not in target}
        assert held == loaded, step


def test_a_wildcard_goes_when_the_template_path_stops_matching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse_in_process(monkeypatch)
    paths = {"@/*": ["src/*", "lib/*"]}
    before = {
        "tsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": paths}}),
        "app/main.ts": (
            "import { hi } from '../lib/langs/en';\n"
            "export const load = (x: string) => import(`@/langs/${x}.ts`);\nhi();\n"
        ),
        "lib/langs/en.ts": "export function hi() {}\nexport function lone() {}\n",
    }
    repo = PatchedRepo(tmp_path, before)
    pair = ("app/main.ts", "lib/langs/en.ts")
    assert "*" in str(repo.full[1][pair])
    # The new file takes the alias, so the path no longer names the one in lib.
    _, wrong, _ = repo.update({**before, "src/langs/en.ts": "export const hi = 1;\n"})
    assert not wrong
    assert "*" not in str(repo.full[1][pair])
    _, wrong, _ = repo.update(before)
    assert not wrong


@pytest.mark.parametrize("glob", ["import(`~x/${g}/${n}.ts`)", "import.meta.glob('~x/*/*.ts')"])
def test_an_alias_of_one_folder_matches_beside_its_namesakes(glob: str, tmp_path: Path) -> None:
    paths = {"~x/icons/*": ["src/icons/*"]}
    files = {
        "tsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": paths}}),
        "main.ts": f"export const load = (g, n) => {glob};\n",
        "src/icons/m.ts": "export const m = 1;\n",
        **{f"src/{d}/m.ts": "export const m = 2;\n" for d in ("a", "b", "other", "z")},
    }
    graph, _ = _build(tmp_path, files)
    assert set(_imports_from(graph, "main.ts")) == {"src/icons/m.ts"}
