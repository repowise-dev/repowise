"""Manifest-declared entry points (tier 0), end to end.

Each fixture is a small repo on disk driven through the real traverser, parser,
GraphBuilder (whose warmups stamp the TS manifest entries) and KG curation, so
the three places the answer lands are checked together: ``FileInfo`` (what the
entry-point list ranks), the graph node (what dead code reads) and
``project.entry_points`` (what the overview shows).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.analysis.dead_code.file_reachability import is_file_reachable
from repowise.core.analysis.kg_curation import curate_knowledge_graph
from repowise.core.analysis.knowledge_graph import build_knowledge_graph_skeleton
from repowise.core.entry_candidacy import is_reachability_root
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.resolvers.ts_workspace import (
    checked_in_builds,
    manifest_entry_paths,
)
from repowise.core.ingestion.traverser import FileTraverser

_PARSER = ASTParser()


def _write(repo: Path, files: dict[str, str]) -> Path:
    for rel, body in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return repo


def _index(repo: Path) -> SimpleNamespace:
    traverser = FileTraverser(repo)
    infos = list(traverser.traverse())
    parser = _PARSER
    builder = GraphBuilder(repo)
    parsed = []
    for fi in infos:
        pf = parser.parse_file(fi, Path(fi.abs_path).read_bytes())
        builder.add_file(pf)
        parsed.append(pf)
    graph = builder.build()
    structure = traverser.get_repo_structure(infos)
    skeleton = build_knowledge_graph_skeleton(
        parsed_files=parsed,
        graph_builder=builder,
        repo_structure=structure,
        tech_stack=[],
        external_systems=[],
    )
    kg = curate_knowledge_graph(
        skeleton,
        parsed_files=parsed,
        graph_builder=builder,
        repo_structure=structure,
        community_info=builder.community_info(),
        enabled=True,
    )
    return SimpleNamespace(
        info={pf.file_info.path: pf.file_info for pf in parsed},
        graph=graph,
        project=kg.project,
        tags={n["filePath"]: n["tags"] for n in kg.nodes if n["id"].startswith("file:")},
    )


def _declared(idx: SimpleNamespace) -> set[str]:
    return {p for p, fi in idx.info.items() if fi.is_manifest_entry}


@pytest.fixture
def pnpm_bin_dist_to_src(tmp_path: Path) -> Path:
    """A pnpm package publishing a built CLI; only its sources are checked in."""
    return _write(
        tmp_path,
        {
            "pnpm-workspace.yaml": "packages:\n  - 'packages/**'\n",
            "package.json": json.dumps({"name": "root", "private": True}),
            "packages/tools/cli/package.json": json.dumps(
                {
                    "name": "@acme/cli",
                    "bin": {"acme": "./dist/cli.js", "acme-dev": "./dist/dev.mjs"},
                    "main": "./dist/index.js",
                }
            ),
            "packages/tools/cli/src/cli.ts": "import { run } from './index';\nrun();\n",
            "packages/tools/cli/src/dev.ts": "import { run } from './index';\nrun();\n",
            "packages/tools/cli/src/index.ts": "export function run() {}\n",
            "packages/keyring/src/entry.ts": "export class Entry {}\n",
            "harness/run.mjs": "console.log('bench');\n",
        },
    )


def test_pnpm_bin_dist_to_src(pnpm_bin_dist_to_src: Path) -> None:
    idx = _index(pnpm_bin_dist_to_src)
    declared = {
        "packages/tools/cli/src/cli.ts",
        "packages/tools/cli/src/dev.ts",
        "packages/tools/cli/src/index.ts",
    }
    assert _declared(idx) == declared
    for path in declared:
        assert idx.info[path].is_entry_point
        assert idx.graph.nodes[path]["is_entry_point"]
    # The CLI's service and the root each show their best file first; then the
    # rest of what the package declares, its deep glue ``index.ts`` included.
    shown = idx.project["entry_points"]
    assert shown[0] == "packages/tools/cli/src/cli.ts"
    root = {"harness/run.mjs", "packages/keyring/src/entry.ts"}
    assert shown[1] in root
    assert set(shown) == declared | root
    assert shown[-1] == "packages/tools/cli/src/index.ts"


def test_npm_exports_only_dist(tmp_path: Path) -> None:
    """``exports["."]`` pointing at build output only; ``types`` is skipped."""
    repo = _write(
        tmp_path,
        {
            "package.json": json.dumps(
                {
                    "name": "lib",
                    "exports": {
                        ".": {
                            "types": "./dist/index.d.ts",
                            "import": "./dist/index.mjs",
                            "require": "./dist/index.cjs",
                        },
                        "./utils": "./dist/utils.mjs",
                    },
                }
            ),
            "src/index.ts": "export * from './utils';\n",
            "src/utils.ts": "export const u = 1;\n",
        },
    )
    idx = _index(repo)
    # Only "." is where the package starts; a subpath export is not.
    assert _declared(idx) == {"src/index.ts"}
    assert idx.project["entry_points"][0] == "src/index.ts"


def test_exports_conditions_object_is_the_root_export() -> None:
    data = {"exports": {"import": "./build/main.mjs", "types": "./build/main.d.ts"}}
    assert manifest_entry_paths(".", data, {"src/main.ts"}) == {"src/main.ts"}


def test_declaration_main_is_not_an_entry() -> None:
    data = {"main": "./dist/index.d.ts", "bin": "./dist/cli.d.mts"}
    assert manifest_entry_paths(".", data, {"src/index.ts", "src/cli.ts"}) == set()


def test_pyproject_scripts_and_dist_init(tmp_path: Path) -> None:
    repo = _write(
        tmp_path,
        {
            "pyproject.toml": (
                '[project]\nname = "my-tool"\n[project.scripts]\nmytool = "my_tool.cli:main"\n'
            ),
            "src/my_tool/__init__.py": "from .core import thing\n",
            "src/my_tool/cli.py": "from .core import thing\n\ndef main():\n    thing()\n",
            "src/my_tool/core.py": "def thing():\n    pass\n",
            "run.py": "print('x')\n",
        },
    )
    idx = _index(repo)
    assert _declared(idx) == {"src/my_tool/cli.py", "src/my_tool/__init__.py"}
    assert idx.graph.nodes["src/my_tool/__init__.py"]["is_entry_point"]
    assert idx.project["entry_points"][:2] == ["src/my_tool/cli.py", "src/my_tool/__init__.py"]
    # ``run.py`` keeps its flag (dead-code exemption) but ranks after both.
    assert idx.info["run.py"].is_entry_point
    assert idx.project["entry_points"].index("run.py") == 2


def test_committed_dist_no_remap(tmp_path: Path) -> None:
    """A checked-in build is the entry itself, so the source is not named."""
    repo = _write(
        tmp_path,
        {
            "package.json": json.dumps({"name": "shipped", "main": "./dist/index.js"}),
            "dist/index.js": "module.exports = {};\n",
            "src/index.ts": "export {};\n",
        },
    )
    idx = _index(repo)
    assert _declared(idx) == set()


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_gitignored_build_is_remapped(tmp_path: Path) -> None:
    """A local, gitignored build is not the checkout: map it to its source.

    One batched check answers for every package: the sibling package's
    committed ``lib`` build still counts as checked in.
    """
    repo = _write(
        tmp_path,
        {
            ".gitignore": "dist/\n",
            "a/package.json": "{}",
            "a/dist/index.js": "module.exports = {};\n",
            "a/src/index.ts": "export {};\n",
            "b/lib/main.js": "module.exports = {};\n",
            "b/src/main.ts": "export {};\n",
        },
    )
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    manifests = [("a", {"main": "./dist/index.js"}), ("b", {"main": "./lib/main.js"})]
    path_set = {"a/src/index.ts", "b/src/main.ts"}
    checked_in = checked_in_builds(repo, manifests, path_set)
    assert checked_in == {"b/lib/main.js"}
    assert manifest_entry_paths("a", manifests[0][1], path_set, checked_in) == {"a/src/index.ts"}
    assert manifest_entry_paths("b", manifests[1][1], path_set, checked_in) == set()


def test_build_target_escaping_the_repo_is_ignored(tmp_path: Path) -> None:
    (tmp_path / "outside.js").write_text("x", encoding="utf-8")
    repo = _write(tmp_path / "repo", {"src/x.ts": "export {};\n"})
    manifests = [(".", {"main": "dist/../../outside.js"})]
    assert checked_in_builds(repo, manifests, {"src/x.ts"}) == frozenset()
    assert manifest_entry_paths(".", manifests[0][1], {"src/x.ts"}) == set()


def test_fixture_pkg_under_tests(tmp_path: Path) -> None:
    """Test and example packages' bins stay dead-code exempt but are never surfaced.

    A test fixture's bin is a reachability root, not an entry point.
    """
    repo = _write(
        tmp_path,
        {
            "tests/e2e/pkg/package.json": json.dumps({"name": "fx", "bin": "./tool.js"}),
            "tests/e2e/pkg/tool.js": "console.log(1);\n",
            "examples/demo/package.json": json.dumps({"name": "demo", "main": "./start.js"}),
            "examples/demo/start.js": "console.log(1);\n",
            "src/main.py": "print('x')\n",
        },
    )
    idx = _index(repo)
    for hidden in ("tests/e2e/pkg/tool.js", "examples/demo/start.js"):
        assert idx.info[hidden].is_manifest_entry
        assert is_reachability_root(idx.graph.nodes[hidden])
        assert hidden not in idx.project["entry_points"]
    assert not idx.info["tests/e2e/pkg/tool.js"].is_entry_point
    assert not idx.graph.nodes["tests/e2e/pkg/tool.js"].get("is_entry_point")
    assert idx.graph.nodes["examples/demo/start.js"]["is_entry_point"]
    assert idx.project["entry_points"] == ["src/main.py"]


def test_committed_declaration_target_is_not_an_entry() -> None:
    data = {"main": "./types/index.d.ts", "bin": "./types/cli.d.cts"}
    path_set = {"types/index.d.ts", "types/cli.d.cts"}
    assert manifest_entry_paths(".", data, path_set) == set()


def test_bin_source_is_reachable_for_dead_code(tmp_path: Path) -> None:
    """A ``bin`` built from source keeps that source alive; a stray file does not."""
    repo = _write(
        tmp_path,
        {
            "package.json": json.dumps({"name": "tool", "bin": {"tool": "./dist/cli.js"}}),
            "src/cli.ts": "console.log('hi');\n",
            "src/old.ts": "export const unused = 1;\n",
        },
    )
    idx = _index(repo)
    assert is_file_reachable("src/cli.ts", idx.graph)
    assert not is_file_reachable("src/old.ts", idx.graph)


def test_exports_subpath_is_a_root_not_an_entry(tmp_path: Path) -> None:
    """Only ``exports["."]`` is a front door; other subpaths just keep code alive."""
    repo = _write(
        tmp_path,
        {
            "package.json": json.dumps({"workspaces": ["packages/*"]}),
            "packages/lib/package.json": json.dumps(
                {"name": "lib", "exports": {".": "./src/index.ts", "./util": "./src/util.ts"}}
            ),
            "packages/lib/src/index.ts": "export const a = 1;\n",
            "packages/lib/src/util.ts": "export const b = 2;\n",
        },
    )
    idx = _index(repo)
    assert idx.graph.nodes["packages/lib/src/index.ts"]["is_entry_point"]
    util = idx.graph.nodes["packages/lib/src/util.ts"]
    assert util.get("is_reachability_root") and not util.get("is_entry_point")


def test_grafana_plugin_module_is_reachable_root(tmp_path: Path) -> None:
    """Grafana plugin entry module beside plugin.json is stamped as reachability root."""
    repo = _write(
        tmp_path,
        {
            "package.json": json.dumps({"name": "demo", "main": "./public/app/index.ts"}),
            "public/app/index.ts": "export const boot = () => {};\n",
            "plugins/test-ds/plugin.json": json.dumps(
                {"type": "datasource", "name": "Test DS", "id": "test-ds"}
            ),
            "plugins/test-ds/module.ts": "import './datasource';\nexport const plugin = {};\n",
            "plugins/test-ds/datasource.ts": "export class DS {}\n",
            "plugins/sandbox-panel/plugin.json": json.dumps(
                {"type": "panel", "name": "Sandbox Panel"}
            ),
            "plugins/sandbox-panel/src/module.tsx": "export const plugin = {};\n",
        },
    )
    idx = _index(repo)
    assert is_file_reachable("plugins/test-ds/module.ts", idx.graph)
    assert is_file_reachable("plugins/test-ds/datasource.ts", idx.graph)
    assert is_file_reachable("plugins/sandbox-panel/src/module.tsx", idx.graph)
    assert idx.graph.nodes["plugins/test-ds/module.ts"].get("is_reachability_root")
    assert idx.graph.nodes["plugins/sandbox-panel/src/module.tsx"].get("is_reachability_root")


def test_spring_boot_main_is_a_declared_entry(tmp_path: Path) -> None:
    """A file that boots Spring leads the list whatever its name; a sample's
    ``Main.java`` and a test-scoped ``@SpringBootApplication`` do not."""
    repo = _write(
        tmp_path,
        {
            "provider/src/main/java/org/acme/ServerApplication.java": (
                "package org.acme;\n"
                "public class ServerApplication {\n"
                "    public static void main(String[] args) {\n"
                "        new SpringApplicationBuilder(ServerApplication.class).run(args);\n"
                "    }\n}\n"
            ),
            "generator/misc/Main.java": (
                "package demo;\npublic class Main {\n"
                "    public static void main(String[] args) {}\n}\n"
            ),
            "provider/src/test/java/org/acme/TestApp.java": (
                "package org.acme;\n@SpringBootApplication\npublic class TestApp {}\n"
            ),
        },
    )
    main = "provider/src/main/java/org/acme/ServerApplication.java"
    traverser = FileTraverser(repo)
    infos = {fi.path: fi for fi in traverser.traverse()}
    assert infos[main].is_application_main and infos[main].is_entry_point
    assert not infos[main].is_manifest_entry  # not a public API the way a manifest's is
    assert not infos["provider/src/test/java/org/acme/TestApp.java"].is_application_main
    structure = traverser.get_repo_structure(list(infos.values()))
    assert structure.application_mains == [main]

    idx = _index(repo)
    assert idx.project["entry_points"][0] == main


_LAUNCHER_MANIFEST = """<manifest xmlns:android="http://schemas.android.com/apk/res/android">
  <application android:name=".FlashApp">
    <activity android:name=".Settings" />
    <activity android:name=".ui.Launch" android:exported="true">
      <intent-filter>
        <action android:name="android.intent.action.MAIN" />
        <category android:name="android.intent.category.LAUNCHER" />
      </intent-filter>
    </activity>
  </application>
</manifest>
"""
_LIBRARY_MANIFEST = """<manifest xmlns:android="http://schemas.android.com/apk/res/android">
  <application>
    <provider android:name=".Files" />
    <activity android:name=".Picker" />
  </application>
</manifest>
"""


def _android_repo(tmp_path: Path, app_manifest: str | None, app_module: str = "app") -> Path:
    files = {
        "settings.gradle.kts": 'include(":app", ":core")\n',
        "core/build.gradle.kts": 'plugins { id("com.android.library") }\n'
        'android { namespace = "com.acme.core" }\n',
        "core/src/main/AndroidManifest.xml": _LIBRARY_MANIFEST,
        "core/src/main/java/com/acme/core/Files.kt": "package com.acme.core\nclass Files\n",
        "core/src/main/java/com/acme/core/Picker.kt": "package com.acme.core\nclass Picker\n",
    }
    if app_manifest is not None:
        files |= {
            f"{app_module}/build.gradle.kts": 'plugins { id("com.android.application") }\n'
            'android { namespace = "com.acme.flash" }\n',
            f"{app_module}/src/main/AndroidManifest.xml": app_manifest,
            f"{app_module}/src/main/java/com/acme/flash/FlashApp.kt": "package com.acme.flash\nclass FlashApp\n",
            f"{app_module}/src/main/java/com/acme/flash/Settings.kt": "package com.acme.flash\nclass Settings\n",
            f"{app_module}/src/main/java/com/acme/flash/ui/Launch.kt": "package com.acme.flash.ui\nclass Launch\n",
        }
    return _write(tmp_path, files)


def _structure(repo: Path):
    traverser = FileTraverser(repo)
    return traverser.get_repo_structure(list(traverser.traverse()))


def _archetype(structure) -> str:
    from repowise.core.generation.onboarding.subkinds.how_it_works import _classify_archetype

    signals = SimpleNamespace(
        external_systems=(), parsed_files=(), repo_structure=structure, surfaces=None, flow_plans=()
    )
    return _classify_archetype(signals)[0]


def test_android_launcher_activity_is_an_application_main(tmp_path: Path) -> None:
    """The activity the launcher starts is where an Android app begins: the
    index lists it as an application main, so the repo reads as an app."""
    structure = _structure(_android_repo(tmp_path, _LAUNCHER_MANIFEST))
    launch = "app/src/main/java/com/acme/flash/ui/Launch.kt"
    assert structure.application_mains == [launch]
    assert launch in structure.entry_points
    assert _archetype(structure) == "application"


def test_flutter_host_activity_is_not_an_application_main(tmp_path: Path) -> None:
    """A Flutter app's launcher activity only hosts the Dart engine; the app
    starts in ``lib/main.dart``, so the activity is not listed as its start."""
    repo = _android_repo(tmp_path, _LAUNCHER_MANIFEST)
    (repo / "app/src/main/java/com/acme/flash/ui/Launch.kt").write_text(
        "package com.acme.flash.ui\nimport io.flutter.embedding.android.FlutterActivity\n"
        "class Launch : FlutterActivity()\n"
    )
    assert _structure(repo).application_mains == []


def test_android_launcher_is_stamped_on_the_file(tmp_path: Path) -> None:
    """The graph and the curated list read the file, so they see the launcher too."""
    traverser = FileTraverser(_android_repo(tmp_path, _LAUNCHER_MANIFEST))
    files = list(traverser.traverse())
    traverser.get_repo_structure(files)
    launch = next(f for f in files if f.path.endswith("ui/Launch.kt"))
    assert launch.is_application_main and launch.is_entry_point and launch.is_reachability_root


def test_android_library_only_has_no_application_main(tmp_path: Path) -> None:
    structure = _structure(_android_repo(tmp_path, None))
    assert structure.application_mains == []
    assert _archetype(structure) not in ("application", "service")


def test_commented_out_launcher_is_not_an_application_main(tmp_path: Path) -> None:
    off = _LAUNCHER_MANIFEST.replace("<intent-filter>", "<!-- <intent-filter>").replace(
        "</intent-filter>", "</intent-filter> -->"
    )
    assert _structure(_android_repo(tmp_path, off)).application_mains == []


def test_sample_module_launcher_is_not_an_application_main(tmp_path: Path) -> None:
    """A launcher in a sample beside a library demonstrates the library."""
    structure = _structure(_android_repo(tmp_path, _LAUNCHER_MANIFEST, app_module="sample"))
    assert structure.application_mains == []
    assert _archetype(structure) != "service"


@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        # A TV launcher, and an alias that launches its target activity.
        (
            _LAUNCHER_MANIFEST.replace("category.LAUNCHER", "category.LEANBACK_LAUNCHER"),
            [".ui.Launch"],
        ),
        (
            _LIBRARY_MANIFEST.replace(
                "</application>",
                '<activity-alias android:name=".Alias" android:targetActivity=".Picker">'
                '<intent-filter><action android:name="android.intent.action.MAIN"/>'
                '<category android:name="android.intent.category.LAUNCHER"/></intent-filter>'
                "</activity-alias></application>",
            ),
            [".Picker"],
        ),
        # MAIN without a launcher category, and the two split across filters.
        (_LAUNCHER_MANIFEST.replace("category.LAUNCHER", "category.DEFAULT"), []),
        (
            _LAUNCHER_MANIFEST.replace("<category", "</intent-filter><intent-filter><category"),
            [],
        ),
    ],
    ids=["leanback", "activity-alias", "no-launcher-category", "split-filters"],
)
def test_launcher_activity_names(manifest: str, expected: list[str]) -> None:
    from repowise.core.ingestion.framework_edges.android_manifest import launcher_activity_names

    assert launcher_activity_names(manifest) == expected


_PLUGIN_CLASS = "package com.acme.{pkg}\nimport org.bukkit.plugin.java.JavaPlugin\npublic class {cls} extends JavaPlugin {{}}\n"


def _plugin_repo(tmp_path: Path, extra: dict[str, str] | None = None) -> Path:
    files = {
        "settings.gradle.kts": 'include(":shop", ":hub", ":tools")\n',
        "shop/src/main/resources/plugin.yml": "name: Shop\nversion: 1.0\nmain: com.acme.shop.ShopPlugin\napi-version: '1.21'\n",
        "shop/src/main/java/com/acme/shop/ShopPlugin.java": _PLUGIN_CLASS.format(
            pkg="shop", cls="ShopPlugin"
        ),
        "shop/src/main/java/com/acme/shop/Prices.java": "package com.acme.shop;\nclass Prices {}\n",
        "hub/src/main/resources/paper-plugin.yml": 'name: Hub\nversion: "2"\nmain: "com.acme.hub.HubPlugin"\n',
        "hub/src/main/java/com/acme/hub/HubPlugin.java": _PLUGIN_CLASS.format(
            pkg="hub", cls="HubPlugin"
        ),
        "tools/src/main/java/com/acme/tools/Migrate.java": "package com.acme.tools;\n"
        "public class Migrate {\n  public static void main(String[] args) {}\n}\n",
    }
    return _write(tmp_path, files | (extra or {}))


def test_plugin_yml_main_class_is_an_application_main(tmp_path: Path) -> None:
    """A Bukkit, Spigot or Paper plugin has no main method: the server starts the
    class ``main:`` names in ``plugin.yml`` or ``paper-plugin.yml``."""
    structure = _structure(_plugin_repo(tmp_path))
    shop = "shop/src/main/java/com/acme/shop/ShopPlugin.java"
    hub = "hub/src/main/java/com/acme/hub/HubPlugin.java"
    migrate = "tools/src/main/java/com/acme/tools/Migrate.java"
    assert {shop, hub} <= set(structure.application_mains)
    assert {shop, hub, migrate} <= set(structure.entry_points)
    assert "shop/src/main/java/com/acme/shop/Prices.java" not in structure.entry_points


def test_plugin_yml_main_is_stamped_on_the_file(tmp_path: Path) -> None:
    traverser = FileTraverser(_plugin_repo(tmp_path))
    files = list(traverser.traverse())
    traverser.get_repo_structure(files)
    shop = next(f for f in files if f.path.endswith("shop/ShopPlugin.java"))
    assert shop.is_application_main and shop.is_entry_point and shop.is_reachability_root


def test_test_resource_plugin_yml_adds_no_entry_point(tmp_path: Path) -> None:
    """A ``plugin.yml`` under ``src/test/resources`` describes a test plugin."""
    repo = _plugin_repo(
        tmp_path,
        {
            "shop/src/test/resources/plugin.yml": "name: ShopTest\nmain: com.acme.shop.Prices\n",
        },
    )
    assert "shop/src/main/java/com/acme/shop/Prices.java" not in _structure(repo).entry_points


@pytest.mark.parametrize(
    "main",
    [
        # Names a class no module has.
        "com.acme.shop.Missing",
        # Names a class by a short name that two files in the module share.
        "Twin",
    ],
)
def test_plugin_yml_main_that_resolves_to_no_file_or_two_is_skipped(
    tmp_path: Path, main: str
) -> None:
    repo = _plugin_repo(
        tmp_path,
        {
            "shop/src/main/resources/plugin.yml": f"name: Shop\nmain: {main}\n",
            "shop/src/main/java/com/acme/shop/a/Twin.java": "package com.acme.shop.a;\nclass Twin {}\n",
            "shop/src/main/java/com/acme/shop/b/Twin.java": "package com.acme.shop.b;\nclass Twin {}\n",
        },
    )
    mains = _structure(repo).application_mains
    assert not any(p.startswith("shop/") for p in mains)


def test_nested_main_key_is_not_the_plugin_main(tmp_path: Path) -> None:
    """Only the top-level ``main:`` names the plugin class, not a key with the
    same name under ``commands:`` or another section."""
    repo = _plugin_repo(
        tmp_path,
        {
            "shop/src/main/resources/plugin.yml": "name: Shop\ncommands:\n"
            "  shop:\n    main: com.acme.shop.Prices\n",
        },
    )
    assert not any(p.startswith("shop/") for p in _structure(repo).application_mains)


def _service(name: str, *more: str) -> dict[str, str]:
    guard = "\n\nif __name__ == '__main__':\n    run()\n"
    files = {f"{name}/Dockerfile": 'FROM python:3\nCMD ["python", "server.py"]\n'}
    for stem in ("server", *more):
        files[f"{name}/{stem}.py"] = f"def run():\n    print('{name}'){guard}"
    return files


def test_each_service_shows_its_best_program_first(tmp_path: Path) -> None:
    files = _service("services/s0", "seed", "worker")
    for i in range(1, 9):
        files |= _service(f"services/s{i}")
    shown = _index(_write(tmp_path, files)).project["entry_points"]
    # Nine services, nine places to start: no service takes a second before.
    assert sorted(shown) == [f"services/s{i}/server.py" for i in range(9)]


def test_a_repo_of_one_service_shows_its_other_programs(tmp_path: Path) -> None:
    shown = _index(_write(tmp_path, _service("app", "seed", "worker"))).project["entry_points"]
    assert shown[0] == "app/server.py"
    assert sorted(shown) == ["app/seed.py", "app/server.py", "app/worker.py"]


def test_a_java_application_in_a_package_named_samples_is_shown(tmp_path: Path) -> None:
    root = "src/main/java/org/acme/samples/shop"
    text = """package org.acme.samples.shop;

@SpringBootApplication
public class ShopApplication {
    public static void main(String[] args) {
        SpringApplication.run(ShopApplication.class, args);
    }
}
"""
    repo = _write(tmp_path, {f"{root}/ShopApplication.java": text})
    assert _index(repo).project["entry_points"] == [f"{root}/ShopApplication.java"]


def test_a_helper_program_does_not_hide_the_front_of_a_library(tmp_path: Path) -> None:
    server = "const http = require('http');\nhttp.createServer().listen(80);\n"
    files = {
        "package.json": json.dumps({"name": "lib", "main": "src/index.js"}),
        "src/index.js": "export { add } from './add';\n",
        "src/add.js": "export function add(a, b) {\n  return a + b;\n}\n",
        "dev/server.js": server,
        "website/server.js": server,
    }
    shown = _index(_write(tmp_path, files)).project["entry_points"]
    assert shown == ["src/index.js", "dev/server.js"]


def test_a_service_whose_first_program_is_tooling_keeps_its_turn(tmp_path: Path) -> None:
    files = _service("services/s0", "scripts/main", "seed")
    for i in range(1, 8):
        files |= _service(f"services/s{i}", "seed")
    shown = _index(_write(tmp_path, files)).project["entry_points"]
    assert sorted(shown) == [f"services/s{i}/server.py" for i in range(8)]


def test_an_index_file_that_is_run_is_shown_and_is_no_barrel(tmp_path: Path) -> None:
    idx = _index(
        _write(
            tmp_path,
            {
                "public/index.php": "<?php\nrequire __DIR__ . '/../app/kernel.php';\n",
                "app/kernel.php": "<?php\nfunction boot() {\n    return 1;\n}\n",
            },
        )
    )
    assert idx.project["entry_points"] == ["public/index.php"]
    assert "barrel" not in idx.tags["public/index.php"]


def _node_package(name: str) -> dict[str, str]:
    return {
        f"{name}/package.json": json.dumps({"name": name.rpartition("/")[2], "main": "index.js"}),
        f"{name}/index.js": "export { add } from './add';\n",
        f"{name}/add.js": "export function add(a, b) {\n  return a + b;\n}\n",
    }


def test_programs_come_before_fronts_and_libraries(tmp_path: Path) -> None:
    server = "const http = require('http');\nhttp.createServer().listen(80);\n"
    files = _node_package("libs/shared")
    for i in range(9):
        files |= _node_package(f"services/s{i}") | {f"services/s{i}/server.js": server}
    shown = _index(_write(tmp_path, files)).project["entry_points"]
    assert sorted(shown) == [f"services/s{i}/server.js" for i in range(9)]


def test_at_most_fifteen_are_shown(tmp_path: Path) -> None:
    files: dict[str, str] = {}
    for i in range(20):
        files |= _service(f"services/s{i:02}")
    assert len(_index(_write(tmp_path, files)).project["entry_points"]) == 15
