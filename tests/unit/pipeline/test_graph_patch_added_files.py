"""Data, page, query and unindexed files that come and go patch the graph, or rebuild it.

Each case adds files to a small tree and then takes them away again, and compares every
node and edge with a full build after both. A case either patches both ways, or belongs
to a step that decides from the file's name, text or folder, and rebuilds.
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from repowise.core.ingestion.build_reads import paths_inside, recording_opens
from repowise.core.pipeline.incremental import resolution_cache
from tests.unit._graph_parity import PatchedRepo, parse_in_process

# One file of each kind stays, so none of these languages appears or leaves.
_KEPT = {
    "data/kept.json": "{}\n",
    "data/kept.yaml": "a: 1\n",
    "data/kept.toml": "a = 1\n",
    "data/kept.sql": "SELECT 1;\n",
    "data/kept.html": "<p>kept</p>\n",
}
_TS = {
    "tsconfig.json": '{"compilerOptions": {"baseUrl": "."}}\n',
    "src/use.ts": "import rows from './rows.json';\nexport const first = rows[0];\n",
    "src/widget.ts": "export interface Widget { id: number }\n",
    "src/other.ts": "export const other = 1;\n",
}
_FLASK = {
    "web/app.py": (
        "from flask import Flask, render_template\n\napp = Flask(__name__)\n\n\n"
        "@app.route('/')\ndef home():\n    return render_template('home.html')\n"
    ),
    "web/static/site.js": "export const ready = 1;\n",
}
_JAVA = {
    "src/main/java/a/Totals.java": "package a;\npublic class Totals { public int recalc() { return 1; } }\n",
    "src/main/java/a/Use.java": (
        "package a;\npublic class Use { int go(Totals t) { return t.recalc(); } }\n"
    ),
}
_DBT = {
    "dbt_project.yml": "name: shop\nmodel-paths: [models]\n",
    "models/orders.sql": "select * from {{ ref('customers') }}\n",
}
_C = {
    "lib/ops.c": '#include <ops.def>\n#include "ops.h"\nint run(void) { return op(); }\n',
    "lib/ops.h": "int op(void);\n",
    "lib/op.c": '#include "ops.h"\nint op(void) { return 1; }\n',
}

# Two headers of one name: only a compile database says the second one is meant.
_TWO_FARS = {
    **_C,
    "inc/a/far.h": "int far(void);\n",
    "inc/b/far.h": "int far(void);\n",
    "lib/far.c": "#include <far.h>\nint x(void) { return far(); }\n",
}


def _database(flags: str) -> str:
    command = f"cc {flags} -c lib/far.c"
    return json.dumps([{"directory": ".", "file": "lib/far.c", "command": command}])


_PATCHED = {
    "json-a-module-imports": (_TS, {"src/rows.json": "[1]\n"}),
    "json-named-like-a-type's-file": (_TS, {"fixtures/widget.json": "{}\n"}),
    "yaml-named-like-a-type's-file": (_TS, {"fixtures/widget.yaml": "id: 1\n"}),
    "json-and-toml-nobody-names": (_TS, {"data/more.json": "{}\n", "data/more.toml": "b = 2\n"}),
    "json-in-a-new-folder": (_TS, {"fresh/deep/more.json": "{}\n"}),
    "template-a-view-renders": (_FLASK, {"web/templates/home.html": "<p>hi</p>\n"}),
    "page-with-a-script": (_FLASK, {"web/static/index.html": '<script src="site.js"></script>\n'}),
    "sql-migration": (_FLASK, {"migrations/001_users.sql": "CREATE TABLE users (id INT);\n"}),
    "sql-function-named-like-a-method": (
        {**_JAVA, "db/a.sql": "SELECT 1;\n"},
        {"db/recalc.sql": "CREATE FUNCTION recalc() RETURNS INT AS $$ SELECT 1 $$ LANGUAGE sql;\n"},
    ),
    "dbt-model-another-selects-from": (_DBT, {"models/customers.sql": "select 1 as id\n"}),
    "unindexed-file-an-include-names": (_C, {"lib/ops.def": "OP(add)\n"}),
    "header-an-angle-include-names": (
        {**_C, "lib/late.c": "#include <late.h>\nint go(void) { return late(); }\n"},
        {"lib/late.h": "int late(void);\n"},
    ),
    "header-beside-the-file-that-quotes-its-library-name": (
        {
            **_C,
            "inc/threads.h": "int count(void);\n",
            "lib/use.c": '#include "threads.h"\nint go(void) { return count(); }\n',
        },
        {"lib/threads.h": "static inline int count(void) { return 4; }\n"},
    ),
    "stylesheet-in-a-new-folder": (_TS, {"site/theme/site.css": "p { color: red }\n"}),
    "image-in-a-new-folder": (_TS, {"site/img/a.png": "PNG\n"}),
    "excluded-source-a-module-imports": (
        {**_TS, "src/api.ts": "import { get } from '../gen/client';\nexport const x = get();\n"},
        {"gen/client.ts": "export function get() { return 1; }\n", "gen/data.json": "{}\n"},
    ),
}

_REBUILT = {
    "tsconfig": (
        {k: v for k, v in _TS.items() if k != "tsconfig.json"},
        {"tsconfig.json": '{"compilerOptions": {"paths": {"@w": ["./src/widget.ts"]}}}\n'},
    ),
    "config-a-tsconfig-extends": (
        {
            **_TS,
            "tsconfig.json": '{"extends": "./conf/paths.json"}\n',
            "conf/note.json": "{}\n",
            "src/alias.ts": "import { Widget } from '@w';\nexport let w: Widget;\n",
        },
        {"conf/paths.json": '{"compilerOptions": {"baseUrl": "..", "paths": {"@w": ["src/widget.ts"]}}}\n'},
    ),
    "config-a-tsconfig-extends-in-other-case": (
        {
            **_TS,
            "tsconfig.json": '{"extends": "./Conf/paths.json"}\n',
            "conf/note.json": "{}\n",
            "src/alias.ts": "import { Widget } from '@w';\nexport let w: Widget;\n",
        },
        {"conf/paths.json": '{"compilerOptions": {"baseUrl": "..", "paths": {"@w": ["src/widget.ts"]}}}\n'},
    ),
    "compile-database": (_TWO_FARS, {"compile_commands.json": _database("-Iinc/b")}),
    "compile-database-under-its-own-name": (
        {
            **_TWO_FARS,
            ".repowise/config.yaml": "compile_commands: conf/db.json\n",
            "conf/note.json": "{}\n",
        },
        {"conf/db.json": _database("-Iinc/b")},
    ),
    "response-file-of-a-compile-database": (
        {
            **_TWO_FARS,
            ".gitignore": "/build/\n",
            "build/keep.txt": "\n",
            "compile_commands.json": _database("@build/flags.txt"),
        },
        {"build/flags.txt": "-Iinc/b\n"},
    ),
    "page-that-is-a-response-file": (
        {
            **_TWO_FARS,
            "docs/a.html": "<p>a</p>\n",
            "compile_commands.json": _database("@docs/flags.html"),
        },
        {"docs/flags.html": "-Iinc/b\n"},
    ),
    "stylesheet-that-makes-a-rails-overlay": (
        {
            "config/application.rb": "module Shop\n  class Application < Rails::Application\n  end\nend\n",
            "app/models/order.rb": "class Order\n  def go\n    BillingSync.run\n  end\nend\n",
            "portal/lib/billing_sync.rb": "class BillingSync\n  def self.run\n  end\nend\n",
        },
        {"portal/app/assets/site.css": "p {}\n"},
    ),
    "data-that-makes-a-nuxt-source-folder": (
        {
            "package.json": '{"name": "site", "dependencies": {"nuxt": "^4.0.0"}}\n',
            "nuxt.config.ts": "export default defineNuxtConfig({});\n",
            "components/Card.vue": "<template><p/></template>\n",
            "layouts/main.vue": "<template><Card /></template>\n",
        },
        {"app/data.json": "{}\n"},
    ),
    "data-that-makes-a-kotlin-source-set": (
        {
            "lib/build.gradle.kts": 'plugins { kotlin("multiplatform") }\nkotlin { jvm() }\n',
            "settings.gradle.kts": 'include(":lib")\n',
            "lib/src/commonMain/kotlin/a/A.kt": "package a\nexpect fun now(): Long\n",
        },
        {"lib/src/jvmMain/kotlin/config.json": "{}\n"},
    ),
    "first-file-of-a-language": ({"src/a.py": "x = 1\n"}, {"db/first.sql": "SELECT 1;\n"}),
}


_REASONS = {
    "tsconfig": "a graph step reads this json file as config",
    "config-a-tsconfig-extends": "a graph step reads this json file as config",
    "config-a-tsconfig-extends-in-other-case": "a graph step reads this json file as config",
    "compile-database": "a compile database reads this file",
    "compile-database-under-its-own-name": "a compile database reads this file",
    "response-file-of-a-compile-database": "a compile database reads this file",
    "page-that-is-a-response-file": "a compile database reads this file",
    "stylesheet-that-makes-a-rails-overlay": "an unindexed file was added or removed",
    "data-that-makes-a-nuxt-source-folder": "the source folder of a Nuxt app may have moved",
    "data-that-makes-a-kotlin-source-set": "a resolver may look for its folder",
    "first-file-of-a-language": "a language appeared in or left the repository",
}


@pytest.fixture(autouse=True)
def _in_process(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _step(repo: PatchedRepo, edits: dict[str, str | None]) -> tuple[Any, list[str], set[str]]:
    """Update *repo* by *edits*; ``None`` removes the file."""
    files = {**repo.files, **edits}
    return repo.update({path: text for path, text in files.items() if text is not None})


def _tree(base: dict[str, str], *, kept: bool = True) -> dict[str, str]:
    return {**(_KEPT if kept else {}), ".gitignore": "gen/\n", **base}


@pytest.mark.parametrize("name", _PATCHED)
def test_files_that_come_and_go_are_patched(name: str, tmp_path: Path) -> None:
    base, files = _PATCHED[name]
    repo = PatchedRepo(tmp_path, _tree(base))
    for step in (files, dict.fromkeys(files)):
        plan, wrong, _moved = _step(repo, step)
        assert plan.eligible, plan.reason
        assert not wrong


@pytest.mark.parametrize("name", _REBUILT)
def test_files_a_step_decides_from_rebuild(name: str, tmp_path: Path) -> None:
    base, files = _REBUILT[name]
    repo = PatchedRepo(tmp_path, _tree(base, kept=name != "first-file-of-a-language"))
    for step in (files, dict.fromkeys(files)):
        plan, wrong, _moved = _step(repo, step)
        assert not plan.eligible
        assert plan.reason.endswith(_REASONS[name])
        assert not wrong


@pytest.mark.parametrize(
    ("base", "step", "first"),
    [
        pytest.param(_TS, {"fixtures/widget.json": "{}\n"}, "src/widget.ts", id="json-beside-the-type's-file"),
        pytest.param(
            {"db/schema.sql": "CREATE TABLE orders (id INT);\n", "db/v.sql": "CREATE VIEW v AS SELECT * FROM orders;\n"},
            {"old/schema.sql": "CREATE TABLE orders (id INT);\n"},
            "db/schema.sql",
            id="second-table-of-one-name",
        ),
        pytest.param(
            {"lib/a/ops.h": "int op(void);\n", "main.c": "#include <ops.h>\nint main(void) { return op(); }\n"},
            {"lib/b/ops.h": "int op(void);\n"},
            "lib/a/ops.h",
            id="second-header-of-one-name",
        ),
    ],
)
def test_a_second_candidate_comes_and_goes(
    base: dict[str, str], step: dict[str, str], first: str, tmp_path: Path
) -> None:
    """An added file makes a name ambiguous; removing either leaves a single candidate."""
    repo = PatchedRepo(tmp_path, _tree(base))
    for edit in (step, {next(iter(step)): None}, step, {first: None}):
        plan, wrong, _moved = _step(repo, edit)
        assert plan.eligible, plan.reason
        assert not wrong


@pytest.mark.parametrize(
    ("base", "old", "new"),
    [
        (_TS, {"src/rows.json": "[1]\n"}, "src/rows2.json"),
        (_FLASK, {"web/templates/home.html": "<p>hi</p>\n"}, "web/templates/start.html"),
        (_DBT, {"models/customers.sql": "select 1 as id\n"}, "models/clients.sql"),
        (_TS, {"site/a.css": "p {}\n"}, "site/b.css"),
    ],
    ids=["json", "html", "sql", "css"],
)
def test_renamed_files_are_patched(base: dict[str, str], old: dict[str, str], new: str, tmp_path: Path) -> None:
    repo = PatchedRepo(tmp_path, _tree({**base, **old}))
    path, text = next(iter(old.items()))
    plan, wrong, _moved = _step(repo, {path: None, new: text})
    assert plan.eligible, plan.reason
    assert not wrong


def test_an_index_with_no_record_of_its_reads_rebuilds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One written by an older version never patches around a file its build may have read."""
    with monkeypatch.context() as older:
        older.setattr(resolution_cache, "_VERSION", resolution_cache._VERSION - 1)
        repo = PatchedRepo(tmp_path, _tree(_TS))
    plan, wrong, _moved = _step(repo, {"data/more.json": "{}\n"})
    assert not plan.eligible
    assert not wrong
    plan, wrong, _moved = _step(repo, {"data/again.json": "{}\n"})
    assert plan.eligible, plan.reason
    assert not wrong


@pytest.mark.parametrize("beside", [{}, {"lib/zip.c": "int zip(void) { return 1; }\n"}], ids=["alone", "with-a-c-file"])
def test_an_unindexed_file_added_resolves_the_imports_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, beside: dict[str, str]
) -> None:
    """A resolver that finds a new file outside the index moves an unchanged file's import."""
    from repowise.core.ingestion.resolvers import typescript

    real = typescript.resolve_ts_js_import_all

    def finds_generated(module_path: str, importer_path: str, ctx: Any) -> list[str]:
        if module_path == "#client" and (Path(ctx.repo_path) / "gen/client.ts").exists():
            return ["src/other.ts"]
        return real(module_path, importer_path, ctx)

    monkeypatch.setattr(typescript, "resolve_ts_js_import_all", finds_generated)
    base = {**_TS, **_C, "src/api.ts": "import { other } from '#client';\nexport const x = other;\n"}
    repo = PatchedRepo(tmp_path, _tree(base))

    plan, wrong, _moved = _step(repo, {"gen/client.ts": "export const other = 1;\n", **beside})

    assert plan.eligible, plan.reason
    assert "src/api.ts" in plan.scope
    assert not wrong


@pytest.mark.parametrize("looks_first", [False, True], ids=["tries-to-open", "looks-first-and-caches"])
def test_a_file_only_the_record_names_rebuilds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, looks_first: bool
) -> None:
    """A step reads a data file no rule knows, and keeps what it read."""
    from repowise.core.ingestion.resolvers import typescript

    real = typescript.resolve_ts_js_import_all
    cached: dict[tuple[Path, int], list[str]] = {}

    def reads_a_table(module_path: str, importer_path: str, ctx: Any) -> list[str]:
        if module_path != "#table":
            return real(module_path, importer_path, ctx)
        table = Path(ctx.repo_path) / "data/table.json"
        if looks_first:
            if not table.exists():
                return []
            key = (table, table.stat().st_mtime_ns)
            if key not in cached:
                cached[key] = json.loads(table.read_text())
            return cached[key]
        try:
            return json.loads(table.read_text())
        except FileNotFoundError:
            return []

    monkeypatch.setattr(typescript, "resolve_ts_js_import_all", reads_a_table)
    base = {**_TS, "src/api.ts": "import { other } from '#table';\nexport const x = other;\n"}
    repo = PatchedRepo(tmp_path, _tree(base))
    # The unindexed file makes the planner resolve the imports before the build does.
    for step in (
        {"data/table.json": '["src/other.ts"]\n', "gen/note.txt": "x\n"},
        {"data/table.json": '["src/widget.ts"]\n'},
        {"data/table.json": None},
    ):
        plan, wrong, _moved = _step(repo, step)
        assert not wrong
        assert not plan.eligible
        assert "data/table.json" in plan.reason


def test_opens_are_recorded_found_or_not(tmp_path: Path) -> None:
    (tmp_path / "conf").mkdir()
    (tmp_path / "conf/here.txt").write_text("x")
    with recording_opens() as opened:
        (tmp_path / "conf/../conf/here.txt").read_text()
        with pytest.raises(FileNotFoundError):
            (tmp_path / "conf/gone.txt").read_bytes()
        Path(sys.executable).open("rb").close()
        with recording_opens() as inner:
            pass
    (tmp_path / "conf/here.txt").read_text()
    assert paths_inside(tmp_path, opened) == {"conf/here.txt", "conf/gone.txt"}
    assert not inner


def test_a_recording_sees_the_opens_of_other_threads(tmp_path: Path) -> None:
    """Resolvers read files on worker threads, while other recordings start and end."""
    files = [tmp_path / f"{n}.txt" for n in range(200)]
    for file in files:
        file.write_text("x")

    def read(file: Path) -> None:
        with recording_opens():
            file.read_text()

    with recording_opens() as opened, ThreadPoolExecutor(8) as pool:
        list(pool.map(read, files))
    assert paths_inside(tmp_path, opened) == {file.name for file in files}


def test_reads_of_earlier_builds_are_kept(tmp_path: Path) -> None:
    resolution_cache.save_resolutions(tmp_path, [], {}, build_reads={"a.json"})
    resolution_cache.save_resolutions(tmp_path, [], {}, build_reads={"b.json"})
    assert resolution_cache.load_cache(tmp_path).build_reads == {"a.json", "b.json"}


def test_a_file_only_the_patched_build_opens_rebuilds() -> None:
    from repowise.core.pipeline.incremental.graph import _opened_verdict

    parsed = {"a.py": SimpleNamespace(file_info=SimpleNamespace(language="python"))}
    builder = SimpleNamespace(build_reads=frozenset({"a.py", "conf/x.cfg"}), _parsed_files=parsed)
    assert _opened_verdict(builder, {"a.py"}) is None
    assert "conf/x.cfg" in _opened_verdict(builder, {"a.py", "conf/x.cfg"}).refusal
    assert "Conf/x.cfg" in _opened_verdict(builder, {"Conf/x.cfg"}).refusal


def test_a_script_without_an_extension_counts_under_its_name(tmp_path: Path) -> None:
    """A type is looked up by file name, and a second file of the name leaves it undecided."""
    tree = {
        **_TS,
        "src/show.ts": "export function show(w: Widget) { return w.id; }\n",
        "tool/main.py": "print(1)\n",
    }
    repo = PatchedRepo(tmp_path, tree)
    for step in ({**tree, "bin/widget": "#!/usr/bin/env python3\nprint(2)\n"}, tree):
        plan, wrong, moved = repo.update(step)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert "src/show.ts" in moved
