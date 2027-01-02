"""A JavaScript export is not safe to delete when an importer uses its whole module."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.pipeline.incremental import build_repo_graph

LIBRARY = "export function start() {}\nexport function spare() {}\n"


def _spare(root: Path, use: str, at: str = "index.ts"):
    files = {
        "package.json": '{"name": "app", "main": "index.ts"}',
        "index.ts": "import { start } from './lib/lost';\nstart();\n",
        "lib/lost.ts": LIBRARY,
    }
    files[at] = files.get(at, "") + use
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    _parsed, sources, builder, _s, _c = build_repo_graph(
        root, [], collect_sources=True, read_only=True
    )
    report = DeadCodeAnalyzer(
        builder.graph(),
        parsed_files=builder._parsed_files,
        source_map=sources,
        repo_root=root,
    ).analyze()
    (finding,) = [f for f in report.findings if f.symbol_name == "spare"]
    return finding


@pytest.mark.parametrize(
    "use",
    [
        "require('./lib/lost')[process.argv[2]]();",
        "require(/* the actions */ './lib/lost')[process.argv[2]]();",
        "require(`./lib/lost`)[process.argv[2]]();",
        "(require('./lib/lost') as any)[name]();",
        "run(require('./lib/lost'));",
        "run({ ...require('./lib/lost') });",
        "function load() { return require('./lib/lost'); }",
        "const load = () => require('./lib/lost');",
        "app.parts = [require('./lib/lost')];",
        "app.lib = require('./lib/lost');",
        "const run = require('./lib/lost')[name];",
        "const { start: go, ...rest } = require('./lib/lost');",
        "const { [name]: run } = require('./lib/lost');",
        "const lib = require('./lib/lost') as any;",
        "const lib = require('./lib/lost'); lib[name]();",
        "const lib = require('./lib/lost'); run({ lib });",
        "const lib = require('./lib/lost'); const other = lib;",
        "export const lib = require('./lib/lost');",
        "const lib = require('./lib/lost'); run(ready && lib);",
        "const lib = require('./lib/lost'); run(lib || other);",
        "const lib = require('./lib/lost'); (ready && lib)[name]();",
        "const lib = require('./lib/lost'); lib['sp\\x61re']();",
        "const lib = require('./lib/lost'); if (name in lib) start();",
        "import * as lib from './lib/lost'; lib[name]();",
        "import * as lib from './lib/lost'; export { lib };",
    ],
)
def test_a_module_handed_on_keeps_its_exports_for_review(tmp_path: Path, use: str) -> None:
    finding = _spare(tmp_path, use + "\n")

    assert finding.safe_to_delete is False
    assert finding.confidence == 1.0
    assert finding.evidence[-1] == "`index.ts` may read any name of this module without writing it"


@pytest.mark.parametrize(
    "use",
    [
        "require('./lib/lost');",
        "require('./lib/lost')(app);",
        "require('./lib/lost').start();",
        "require('./lib/lost')['start']();",
        "const { start: go } = require('./lib/lost');",
        "export const { start: go } = require('./lib/lost');",
        "const go = require('./lib/lost').start;",
        "const lib = require('./lib/lost'); lib.start(); new lib.start(); lib(app);",
        "const lib = require('./lib/lost'); const { start: go } = lib;",
        "const lib = require('./lib/lost'); lib && lib.start(); if (lib) lib.start();",
        "const lib = require('./lib/lost'); if ('start' in lib) lib.start();",
        "const lib = require('./lib/lost'); if (ready && lib) lib.start();",
        "const lib = require('./lib/lost'); if (lib || ready) start();",
        "const lib = require('./lib/lost'); while (!done && (ready || lib)) start();",
        "const lib = require('./lib/lost'); while (lib) start();",
        "const lib = require('./lib/lost'); do start(); while (lib);",
        "ready && require('./lib/lost');",
        "const lib = require('./lib/lost'); const go = lib ? lib.start : typeof lib;",
        "import * as lib from './lib/lost'; lib.start(); let a: lib.Kind;",
        "import * as lib from './lib/lost'; lib.start(); function f(lib: string) {}",
        "const lib = require('./lib/lost'); lib.start(); // lib[name]",
        "const $lib = 1, lib = require('./lib/lost'); run($lib, app.lib, { lib: 1 });",
        "run(require('./lib/other'), require(name), require());",
    ],
)
def test_an_importer_that_writes_the_names_it_uses_withholds_nothing(
    tmp_path: Path, use: str
) -> None:
    assert _spare(tmp_path, use + "\n").safe_to_delete is True


@pytest.mark.parametrize(
    ("script", "markup", "is_safe"),
    [
        ("lib.start();", "<p>{{ lib.start() }}</p>", True),
        ("lib[name]();", "<p />", False),
        ("", "<p>{{ lib[name]() }}</p>", False),
        ("", '<Child :api="lib" />', False),
        ("", '<Child :api="ready && lib" />', False),
    ],
)
def test_a_component_is_read_with_its_markup(
    tmp_path: Path, script: str, markup: str, is_safe: bool
) -> None:
    source = (
        f"<template>{markup}</template>\n"
        f"<script setup>\nimport * as lib from './lib/lost';\n{script}\n</script>\n"
    )
    assert _spare(tmp_path, source, at="App.vue").safe_to_delete is is_safe
