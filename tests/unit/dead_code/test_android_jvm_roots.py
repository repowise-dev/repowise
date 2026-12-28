"""Android and Gradle classes the build or the runtime starts, never an importer.

Shapes from nowinandroid and ktor-samples, every one reported dead: a
``build-logic`` convention plugin in the default package registered by
``implementationClass``, a ``com.android.test`` benchmark module, an app whose
launcher activity the manifest names relative to the Gradle ``namespace``, and
a sample module whose directory name makes all of it test code.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.framework_facts import ANDROID

_LAUNCHER = (
    "<intent-filter>\n"
    '  <action android:name="android.intent.action.MAIN" />\n'
    '  <category android:name="android.intent.category.LAUNCHER" />\n'
    "</intent-filter>\n"
)

_FILES = {
    "settings.gradle.kts": (
        'include(":catalog")\ninclude(":legacy")\ninclude(":benchmarks")\n'
        'include(":orphan")\ninclude(":jwt-auth-tests")\n'
    ),
    # Convention plugins: one registered by bare name, one nothing names.
    "build-logic/settings.gradle.kts": 'include(":convention")\n',
    "build-logic/convention/build.gradle.kts": (
        "plugins { `kotlin-dsl` }\n"
        "gradlePlugin {\n  plugins {\n"
        '    register("androidLibrary") {\n'
        '      id = "sample.android.library"\n'
        '      implementationClass = "AndroidLibraryConventionPlugin"\n'
        "    }\n  }\n}\n"
    ),
    "build-logic/convention/src/main/kotlin/AndroidLibraryConventionPlugin.kt": (
        "class AndroidLibraryConventionPlugin {\n    fun apply() {}\n}\n"
    ),
    "build-logic/legacy/src/main/kotlin/UnregisteredPlugin.kt": (
        "class UnregisteredPlugin {\n    fun apply() {}\n}\n"
    ),
    # App whose manifest has no ``package``: ``.CatalogActivity`` completes
    # against the Gradle ``namespace``.
    "catalog/build.gradle.kts": (
        'plugins { id("com.android.application") }\n'
        'android {\n    namespace = "org.sample.catalog"\n}\n'
    ),
    "catalog/src/main/AndroidManifest.xml": (
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n'
        "  <application>\n"
        f'    <activity android:name=".CatalogActivity" android:exported="true">\n{_LAUNCHER}'
        "    </activity>\n  </application>\n</manifest>\n"
    ),
    "catalog/src/main/kotlin/org/sample/catalog/CatalogActivity.kt": (
        "package org.sample.catalog\n\nclass CatalogActivity {\n    fun onCreate() {}\n}\n"
    ),
    # Older layout: the manifest ``package`` qualifies a bare service name.
    "legacy/build.gradle": "apply plugin: 'com.android.application'\n",
    "legacy/src/main/AndroidManifest.xml": (
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android"\n'
        '    package="org.sample.legacy">\n'
        '  <application>\n    <service android:name="SyncService" />\n'
        "  </application>\n</manifest>\n"
    ),
    "legacy/src/main/java/org/sample/legacy/SyncService.java": (
        "package org.sample.legacy;\n\npublic class SyncService {\n}\n"
    ),
    # A ``com.android.test`` module, applied through a convention plugin.
    "benchmarks/build.gradle.kts": (
        "plugins {\n    alias(libs.plugins.sample.android.test)\n}\n"
        'android {\n    namespace = "org.sample.benchmarks"\n'
        '    targetProjectPath = ":catalog"\n}\n'
    ),
    "benchmarks/src/main/kotlin/org/sample/benchmarks/StartupBenchmark.kt": (
        "package org.sample.benchmarks\n\nclass StartupBenchmark {\n    fun startup() {}\n}\n"
    ),
    # A library module with a manifest that registers nothing.
    "orphan/build.gradle.kts": (
        'plugins { id("com.android.library") }\n'
        'android {\n    namespace = "org.sample.orphan"\n}\n'
    ),
    "orphan/src/main/AndroidManifest.xml": "<manifest />\n",
    "orphan/src/main/kotlin/org/sample/orphan/Helper.kt": (
        "package org.sample.orphan\n\nclass Helper {\n    fun help() {}\n}\n"
    ),
    # Every file under ``*-tests`` is test code; its symbols must not keep
    # the module a package candidate.
    "jwt-auth-tests/build.gradle.kts": "plugins { application }\n",
    "jwt-auth-tests/src/main/kotlin/org/sample/jwt/Main.kt": (
        "package org.sample.jwt\n\n"
        "fun main(args: Array<String>) {}\n\n"
        "fun Application.main() {\n    main(1)\n}\n\n"
        "fun Application.main(x: Int) {}\n"
    ),
}


def _report(root: Path):
    return _analyzed(root, _FILES)[1]


def _analyzed(root: Path, files: dict[str, str]):
    """The graph with its framework edges, and the dead-code report over it."""
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    parser = ASTParser()
    builder = GraphBuilder(repo_path=root)
    source_map: dict[str, bytes] = {}
    for fi in FileTraverser(root).traverse():
        source = Path(fi.abs_path).read_bytes()
        source_map[fi.path] = source
        builder.add_file(parser.parse_file(fi, source))
    builder.set_source_map(source_map)
    graph = builder.build()
    builder.add_framework_edges([])
    analyzer = DeadCodeAnalyzer(graph, git_meta_map={}, source_map=source_map, repo_root=root)
    return graph, analyzer.analyze({"min_confidence": 0.0})


def _of(report, kind: DeadCodeKind) -> set[str]:
    return {f.symbol_name or Path(f.file_path).name for f in report.findings if f.kind is kind}


def test_convention_plugin_registered_by_bare_name_is_a_root(tmp_path: Path):
    unreachable = _of(_report(tmp_path), DeadCodeKind.UNREACHABLE_FILE)
    assert "AndroidLibraryConventionPlugin.kt" not in unreachable
    assert "UnregisteredPlugin.kt" in unreachable


def test_manifest_components_resolve_relative_names(tmp_path: Path):
    report = _report(tmp_path)
    unreachable = _of(report, DeadCodeKind.UNREACHABLE_FILE)
    assert unreachable.isdisjoint({"CatalogActivity.kt", "SyncService.java"})
    assert "CatalogActivity" not in _of(report, DeadCodeKind.UNUSED_EXPORT)


def test_android_test_module_is_run_not_imported(tmp_path: Path):
    report = _report(tmp_path)
    assert "StartupBenchmark.kt" not in _of(report, DeadCodeKind.UNREACHABLE_FILE)
    assert "StartupBenchmark" not in _of(report, DeadCodeKind.UNUSED_EXPORT)


def test_zombie_packages(tmp_path: Path):
    zombies = _of(_report(tmp_path), DeadCodeKind.ZOMBIE_PACKAGE)
    assert zombies.isdisjoint({"catalog", "legacy", "benchmarks", "jwt-auth-tests"})
    assert "orphan" in zombies


def test_android_layout_and_proguard_roots_rescued(tmp_path: Path) -> None:
    # Issue 3819: classes named only by layout XML or ProGuard exact keep rules are not dead code
    manifest = """<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="com.example.app">
        <application android:backupAgent=".MyBackupAgent">
            <activity android:name=".MainActivity" />
        </application>
    </manifest>"""
    (tmp_path / "AndroidManifest.xml").write_text(manifest)

    layout_dir = tmp_path / "res" / "layout"
    layout_dir.mkdir(parents=True, exist_ok=True)
    layout = """<LinearLayout xmlns:android="http://schemas.android.com/apk/res/android">
        <com.example.app.CustomView android:layout_width="match_parent" android:layout_height="match_parent" />
        <fragment android:name="com.example.app.MyFragment" />
        <fragment android:name=".RelativeFragment" />
    </LinearLayout>"""
    (layout_dir / "main_activity.xml").write_text(layout)

    # Unrelated XML outside res/ must not be scanned
    docs_dir = tmp_path / "docs" / "layout"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / "example.xml").write_text('<fragment android:name="com.example.app.DocsFragment" />')

    proguard = """
    -keep class com.example.app.KeepModel { *; }
    -keep class com.example.wildcard.** { *; }
    """
    (tmp_path / "proguard-rules.pro").write_text(proguard)

    from repowise.core.ingestion.framework_edges.android_manifest import (
        _resource_and_proguard_class_names,
    )
    from repowise.core.ingestion.resolvers import ResolverContext

    ctx = ResolverContext(path_set=set(), stem_map={}, graph=None, repo_path=tmp_path)
    discovered = set(_resource_and_proguard_class_names(tmp_path, ctx))
    assert "com.example.app.CustomView" in discovered
    assert "com.example.app.MyFragment" in discovered
    assert "com.example.app.RelativeFragment" in discovered
    assert "com.example.app.DocsFragment" not in discovered
    assert "com.example.app.KeepModel" in discovered
    assert "com.example.wildcard.**" not in discovered


def test_manifest_application_attributes_rescued(tmp_path: Path) -> None:
    manifest = """<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="de.danoeh.antennapod">
        <application
            android:backupAgent=".storage.importexport.OpmlBackupAgent"
            android:manageSpaceActivity="de.danoeh.antennapod.activity.PreferenceActivity"
            android:appComponentFactory=".core.AppComponentFactory" />
    </manifest>"""
    (tmp_path / "AndroidManifest.xml").write_text(manifest)

    from repowise.core.ingestion.framework_edges.android_manifest import _registered_class_names
    from repowise.core.ingestion.resolvers import ResolverContext

    ctx = ResolverContext(path_set=set(), stem_map={}, graph=None, repo_path=tmp_path)
    registered = set(_registered_class_names(tmp_path, ctx))
    assert "de.danoeh.antennapod.storage.importexport.OpmlBackupAgent" in registered
    assert "de.danoeh.antennapod.activity.PreferenceActivity" in registered
    assert "de.danoeh.antennapod.core.AppComponentFactory" in registered


# Google Cast loads the class the OPTIONS_PROVIDER_CLASS_NAME metadata names.
_CAST_SRC = "app/src/main/java/com/example/player"
_CAST_FILES = {
    "settings.gradle.kts": 'include(":app")\ninclude(":tv")\n',
    "app/build.gradle.kts": (
        'plugins { id("com.android.application") }\n'
        'android {\n    namespace = "com.example.player"\n}\n'
    ),
    "app/src/main/AndroidManifest.xml": (
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n'
        "  <application>\n"
        "    <meta-data\n"
        '        android:name="com.google.android.gms.cast.framework.OPTIONS_PROVIDER_CLASS_NAME"\n'
        '        android:value="com.example.player.playback.cast.CastOptionsProvider" />\n'
        '    <meta-data android:name="com.example.player.APP_ID" android:value="@string/app_id" />\n'
        f'    <activity android:name=".MainActivity" android:exported="true">\n{_LAUNCHER}'
        "    </activity>\n"
        '    <service android:name=".playback.PlaybackService">\n'
        '      <meta-data android:name="com.example.player.FLAVOR_PROVIDER"\n'
        '          android:value="com.example.player.flavor.FlavorProvider" />\n'
        "    </service>\n"
        "  </application>\n</manifest>\n"
    ),
    f"{_CAST_SRC}/MainActivity.kt": (
        "package com.example.player\n\nclass MainActivity {\n    fun onCreate() {}\n}\n"
    ),
    f"{_CAST_SRC}/playback/PlaybackService.kt": (
        "package com.example.player.playback\n\nclass PlaybackService {\n    fun onBind() {}\n}\n"
    ),
    f"{_CAST_SRC}/playback/cast/CastOptionsProvider.kt": (
        "package com.example.player.playback.cast\n\n"
        'class CastOptionsProvider {\n    fun getCastOptions(): String = "app"\n}\n'
    ),
    # Named only by the metadata of a test source set's manifest.
    "app/src/androidTest/AndroidManifest.xml": (
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n'
        "  <application>\n"
        '    <meta-data android:name="com.google.android.gms.cast.framework.OPTIONS_PROVIDER_CLASS_NAME"\n'
        '        android:value="com.example.player.testing.TestOptionsProvider" />\n'
        "  </application>\n</manifest>\n"
    ),
    f"{_CAST_SRC}/testing/TestOptionsProvider.kt": (
        "package com.example.player.testing\n\n"
        'class TestOptionsProvider {\n    fun getCastOptions(): String = "test"\n}\n'
    ),
    # A second app defines the same class: the name resolves to two files.
    f"{_CAST_SRC}/flavor/FlavorProvider.kt": (
        "package com.example.player.flavor\n\nclass FlavorProvider {\n    fun tier() = 0\n}\n"
    ),
    "tv/build.gradle.kts": (
        'plugins { id("com.android.application") }\n'
        'android {\n    namespace = "com.example.player.tv"\n}\n'
    ),
    "tv/src/main/java/com/example/player/flavor/FlavorProvider.kt": (
        "package com.example.player.flavor\n\nclass FlavorProvider {\n    fun tier() = 1\n}\n"
    ),
}


def _unreachable_paths(report) -> set[str]:
    return {f.file_path for f in report.findings if f.kind is DeadCodeKind.UNREACHABLE_FILE}


def test_manifest_meta_data_class_gets_a_reachability_edge(tmp_path: Path):
    graph, report = _analyzed(tmp_path, _CAST_FILES)
    provider = f"{_CAST_SRC}/playback/cast/CastOptionsProvider.kt"
    assert graph.has_edge(ANDROID.anchor, provider)
    assert not graph.nodes[provider].get("is_entry_point")
    assert provider not in _unreachable_paths(report)
    assert "CastOptionsProvider" not in _of(report, DeadCodeKind.UNUSED_EXPORT)


def test_manifest_meta_data_value_that_is_no_single_class_links_nothing(tmp_path: Path):
    graph, report = _analyzed(tmp_path, _CAST_FILES)
    assert set(graph.successors(ANDROID.anchor)) == {
        f"{_CAST_SRC}/MainActivity.kt",
        f"{_CAST_SRC}/playback/PlaybackService.kt",
        f"{_CAST_SRC}/playback/cast/CastOptionsProvider.kt",
    }
    assert {
        f"{_CAST_SRC}/testing/TestOptionsProvider.kt",
        f"{_CAST_SRC}/flavor/FlavorProvider.kt",
        "tv/src/main/java/com/example/player/flavor/FlavorProvider.kt",
    } <= _unreachable_paths(report)


def test_meta_data_classes_read_only_class_values_of_application_activity_and_service():
    from repowise.core.ingestion.framework_edges.android_manifest import _meta_data_classes

    manifest = """<manifest xmlns:android="http://schemas.android.com/apk/res/android">
        <application>
            <meta-data android:name="a" android:value="com.example.app.AppLevel" />
            <meta-data android:name="b" android:value="@string/app_id" />
            <meta-data android:name="c" android:value="12451000" />
            <meta-data android:name="d" android:value="true" />
            <meta-data android:name="e" android:value=".Relative" />
            <!-- <meta-data android:name="f" android:value="com.example.app.CommentedOut" /> -->
            <activity android:name=".MainActivity">
                <meta-data android:name="g" android:value="com.example.app.ActivityLevel" />
            </activity>
            <service android:name=".SyncService"><meta-data
                android:value="com.example.app.ServiceLevel" android:name="h"></meta-data></service>
            <receiver android:name=".BootReceiver">
                <meta-data android:name="i" android:value="com.example.app.ReceiverLevel" />
            </receiver>
            <meta-data android:name="j" android:value="com.example.app.AfterReceiver" />
        </application>
    </manifest>"""
    assert list(_meta_data_classes(manifest)) == [
        "com.example.app.AppLevel",
        "com.example.app.ActivityLevel",
        "com.example.app.ServiceLevel",
        "com.example.app.AfterReceiver",
    ]
