"""Compose previews and Dagger/Hilt modules are loaded by tooling, never imported.

Shapes from nowinandroid: previews under ``@Preview``, a preset, a qualified
``@Preview`` and the repo's own multipreview annotation (itself a misparse the
graph never holds, so it is read from source), and a Hilt ``@Module`` object
with ``@Provides``/``@Binds`` members. Every one was reported dead, the
previews as deletion-ready exports.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.analyzer import _is_framework_registered
from repowise.core.analysis.dead_code.meta_annotations import MetaAnnotations
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_UI = "ui/src/main/kotlin/org/sample/ui"

_FILES = {
    f"{_UI}/ThemePreviews.kt": (
        "package org.sample.ui\n\n"
        "import androidx.compose.ui.tooling.preview.Preview\n\n"
        '@Preview(name = "Light theme")\n'
        '@Preview(name = "Dark theme", uiMode = mode(1))\n'
        "annotation class ThemePreviews\n\n"
        "@ThemePreviews\n"
        "annotation class NestedPreviews\n\n"
        "annotation class NotAPreview\n"
    ),
    f"{_UI}/Button.kt": (
        "package org.sample.ui\n\n"
        "@ThemePreviews\n@Composable\nfun ButtonThemePreview() {}\n\n"
        "@NestedPreviews\n@Composable\nfun ButtonNestedPreview() {}\n\n"
        "@Preview\n@Composable\nfun ButtonPlainPreview() {}\n\n"
        "@PreviewLightDark\n@Composable\nfun ButtonPresetPreview() {}\n\n"
        "@androidx.compose.ui.tooling.preview.Preview\n@Composable\n"
        "fun ButtonQualifiedPreview() {}\n\n"
        "@NotAPreview\n@Composable\nfun ButtonUnusedComposable() {}\n\n"
        "class UnusedHelper {\n    fun help() {}\n}\n"
    ),
    "app/src/main/kotlin/org/sample/app/di/JankStatsModule.kt": (
        "package org.sample.app.di\n\n"
        "@Module\n@InstallIn(ActivityComponent::class)\n"
        "object JankStatsModule {\n"
        "    @Provides\n    fun providesListener(): String = \"\"\n\n"
        "    @Binds\n    fun bindsListener(x: Int): Int = x\n"
        "}\n"
    ),
    # Metro: the generated graph constructs a contributed binding and loads a
    # contributed binding container; consumers depend on the interface.
    "data/src/main/kotlin/org/sample/data/CategoryRepository.kt": (
        "package org.sample.data\n\n"
        "interface CategoryRepository {\n    fun all(): List<String>\n}\n"
    ),
    "data/src/main/kotlin/org/sample/data/CategoryRepositoryImpl.kt": (
        "package org.sample.data\n\n"
        "import dev.zacsweers.metro.AppScope\n"
        "import dev.zacsweers.metro.ContributesBinding\n"
        "import dev.zacsweers.metro.Inject\n\n"
        "@Inject\n@ContributesBinding(AppScope::class)\n"
        "class CategoryRepositoryImpl(private val db: String) : CategoryRepository {\n"
        "    override fun all(): List<String> = listOf(db)\n"
        "}\n"
    ),
    "data/src/main/kotlin/org/sample/data/DatabaseBindings.kt": (
        "package org.sample.data\n\n"
        "import dev.zacsweers.metro.AppScope\n"
        "import dev.zacsweers.metro.BindingContainer\n"
        "import dev.zacsweers.metro.ContributesTo\n"
        "import dev.zacsweers.metro.Provides\n\n"
        "@ContributesTo(AppScope::class)\n@BindingContainer\n"
        "object DatabaseBindings {\n"
        '    @Provides\n    fun provideDb(): String = "db"\n'
        "}\n"
    ),
    # A class-level ``@Inject`` alone only says how to construct the class;
    # something still has to ask for it.
    "data/src/main/kotlin/org/sample/data/GetCategoryByName.kt": (
        "package org.sample.data\n\n"
        "import dev.zacsweers.metro.Inject\n\n"
        "@Inject\nclass GetCategoryByName(private val repo: CategoryRepository)\n"
    ),
    "app/src/main/kotlin/org/sample/app/Screen.kt": (
        "package org.sample.app\n\n"
        "import org.sample.data.CategoryRepository\n\n"
        "class Screen(private val repo: CategoryRepository) {\n"
        "    fun render(): Int = repo.all().size\n"
        "}\n\n"
        "fun main() {\n    println(Screen::class)\n}\n"
    ),
}


def _report(root: Path, files: dict[str, str] | None = None):
    files = _FILES if files is None else files
    source_map = {rel: text.encode() for rel, text in files.items()}
    for rel, source in source_map.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source)
    parser = ASTParser()
    builder = GraphBuilder(repo_path=root)
    for fi in FileTraverser(root).traverse():
        builder.add_file(parser.parse_file(fi, source_map[fi.path]))
    builder.set_source_map(source_map)
    graph = builder.build()
    builder.add_framework_edges([])
    analyzer = DeadCodeAnalyzer(graph, git_meta_map={}, source_map=source_map, repo_root=root)
    return analyzer.analyze({"min_confidence": 0.0})


def _of(report, kind: DeadCodeKind) -> set[str]:
    return {f.symbol_name or Path(f.file_path).name for f in report.findings if f.kind is kind}


def test_previews_are_never_flagged(tmp_path: Path):
    unused = _of(_report(tmp_path), DeadCodeKind.UNUSED_EXPORT)
    assert unused.isdisjoint(
        {
            "ButtonThemePreview",
            "ButtonNestedPreview",
            "ButtonPlainPreview",
            "ButtonPresetPreview",
            "ButtonQualifiedPreview",
        }
    )
    # A repo annotation without a preview on it registers nothing.
    assert {"ButtonUnusedComposable", "UnusedHelper"} <= unused


def test_hilt_module_is_loaded_by_the_component(tmp_path: Path):
    report = _report(tmp_path)
    assert "JankStatsModule.kt" not in _of(report, DeadCodeKind.UNREACHABLE_FILE)
    flagged = _of(report, DeadCodeKind.UNUSED_EXPORT) | _of(report, DeadCodeKind.UNUSED_INTERNAL)
    assert flagged.isdisjoint({"JankStatsModule", "providesListener", "bindsListener"})


# Two annotation classes named ``ThemeShots``: only ``org.sample.ui``'s is a
# multipreview. A use counts only where that one is the class in scope.
_UI_SHOTS = "package org.sample.ui\n\n@Preview\nannotation class ThemeShots\n"
_UI_FQN = "org.sample.ui.ThemeShots"
_OTHER_SHOTS = "package org.sample.other\n\nannotation class ThemeShots\n"
_USERS = {
    "app/SamePackage.kt": "package org.sample.ui\n",
    "app/Imported.kt": "package org.sample.app\n\nimport org.sample.ui.ThemeShots\n",
    "app/Star.kt": "package org.sample.app\n\nimport org.sample.ui.*\n",
    "app/Aliased.kt": "package org.sample.app\n\nimport org.sample.ui.ThemeShots as UiShots\n",
    "app/OtherImport.kt": "package org.sample.app\n\nimport org.sample.other.ThemeShots\n",
    "app/OtherPackage.kt": "package org.sample.other\n",
    "app/Unrelated.kt": "package org.sample.app\n",
}


def test_same_named_annotation_counts_only_where_it_is_in_scope():
    sources = {
        "ui/ThemeShots.kt": _UI_SHOTS.encode(),
        "other/ThemeShots.kt": _OTHER_SHOTS.encode(),
        **{path: text.encode() for path, text in _USERS.items()},
    }
    meta = MetaAnnotations(sources, _is_framework_registered)
    assert meta.visible_in("app/SamePackage.kt") == {"ThemeShots", _UI_FQN}
    assert meta.visible_in("app/Imported.kt") == {"ThemeShots", _UI_FQN}
    assert meta.visible_in("app/Star.kt") == {"ThemeShots", _UI_FQN}
    assert meta.visible_in("app/Aliased.kt") == {"UiShots", _UI_FQN}
    for path in ("app/OtherImport.kt", "app/OtherPackage.kt", "app/Unrelated.kt"):
        assert meta.visible_in(path) == {_UI_FQN}, path
    # Unique repo-wide, the name counts wherever it is used.
    unique = MetaAnnotations({"ui/ThemeShots.kt": _UI_SHOTS.encode()}, _is_framework_registered)
    assert unique.visible_in("app/Unrelated.kt") == {"ThemeShots", _UI_FQN}


def test_qualified_use_matches_by_fully_qualified_name():
    sources = {
        "ui/ThemeShots.kt": _UI_SHOTS.encode(),
        "other/ThemeShots.kt": _OTHER_SHOTS.encode(),
        "app/Unrelated.kt": _USERS["app/Unrelated.kt"].encode(),
        "app/OtherPackage.kt": _USERS["app/OtherPackage.kt"].encode(),
    }
    meta = MetaAnnotations(sources, _is_framework_registered)
    for path in ("app/Unrelated.kt", "app/OtherPackage.kt"):
        visible = meta.visible_in(path)
        # Out of scope by simple name, the preview one still counts qualified.
        assert _is_framework_registered([f"@{_UI_FQN}"], visible), path
        assert not _is_framework_registered(["@org.sample.other.ThemeShots"], visible), path
    # In the other class's package, the bare name means the non-preview one.
    assert not _is_framework_registered(["@ThemeShots"], meta.visible_in("app/OtherPackage.kt"))


def test_metro_bindings_are_built_by_the_graph(tmp_path: Path):
    report = _report(tmp_path)
    unreachable = _of(report, DeadCodeKind.UNREACHABLE_FILE)
    assert unreachable.isdisjoint({"CategoryRepositoryImpl.kt", "DatabaseBindings.kt"})
    flagged = _of(report, DeadCodeKind.UNUSED_EXPORT) | _of(report, DeadCodeKind.UNUSED_INTERNAL)
    assert flagged.isdisjoint({"CategoryRepositoryImpl", "DatabaseBindings", "provideDb"})
    # ``@Inject`` alone is not a root: nothing asks for this class.
    assert "GetCategoryByName" in flagged


def test_metro_and_anvil_annotations_are_framework_registered():
    for annotation in (
        "@ContributesBinding(AppScope::class)",
        "@ContributesTo(AppScope::class)",
        "@ContributesIntoSet(AppScope::class)",
        "@ContributesIntoMap(AppScope::class)",
        "@ContributesMultibinding(AppScope::class)",
        "@BindingContainer",
    ):
        assert _is_framework_registered([annotation]), annotation
    assert not _is_framework_registered(["@Inject"])


# Glide's annotation processor generates ``GeneratedAppGlideModule``, which
# instantiates the annotated module class. Nothing in source names it, so both
# the file and the class were reported dead (AntennaPod's ``ApGlideModule``).
_GLIDE_ANNOTATED = "app/src/main/java/com/example/glide/annotated"
_GLIDE_BARE = "app/src/main/java/com/example/glide/bare"

_GLIDE_FILES = {
    f"{_GLIDE_ANNOTATED}/ApGlideModule.java": (
        "package com.example.glide.annotated;\n"

        "\n"

        "@GlideModule\n"

        "public class ApGlideModule extends AppGlideModule {\n"

        "    @Override\n"

        "    public void applyOptions(Context context, GlideBuilder builder) {\n"

        "        builder.setLogLevel(6);\n"

        "    }\n"

        "}\n"

    ),
    f"{_GLIDE_BARE}/BareGlideModule.java": (
        "package com.example.glide.bare;\n"

        "\n"

        "public class BareGlideModule extends AppGlideModule {\n"

        "    @Override\n"

        "    public void applyOptions(Context context, GlideBuilder builder) {\n"

        "        builder.setLogLevel(6);\n"

        "    }\n"

        "}\n"

    ),
}


def test_glide_module_is_instantiated_by_the_generated_component(tmp_path: Path):
    report = _report(tmp_path, _GLIDE_FILES)
    flagged = _of(report, DeadCodeKind.UNUSED_EXPORT) | _of(report, DeadCodeKind.UNUSED_INTERNAL)
    assert "ApGlideModule.java" not in _of(report, DeadCodeKind.UNREACHABLE_FILE)
    assert "ApGlideModule" not in flagged
    # Glide ignores a module class without the annotation, so it stays reported
    # as an unreachable file with the unreferenced class folded into its evidence.
    assert "BareGlideModule.java" in _of(report, DeadCodeKind.UNREACHABLE_FILE)
    assert "BareGlideModule" not in flagged
    [bare] = [
        f
        for f in report.findings
        if f.kind is DeadCodeKind.UNREACHABLE_FILE and f.file_path.endswith("BareGlideModule.java")
    ]
    assert any("BareGlideModule" in line for line in bare.evidence)


def test_framework_registration_accepts_the_glide_annotation():
    assert _is_framework_registered(["@GlideModule"])


_LOMBOK_FILES = {
    "src/main/java/com/x/App.java": (
        "package com.x;\n\n"
        "public class App {\n"
        '    public static void main(String[] a) { System.out.println("hi"); }\n'
        "}\n"
    ),
    "src/main/java/com/x/Order.java": (
        "package com.x;\n\n"
        "import lombok.Builder;\n\n"
        "@Builder\npublic class Order {\n    private String id;\n}\n"
    ),
}


def test_lombok_builder_class_with_no_users_is_still_reported(tmp_path: Path):
    # Lombok's ``@Builder`` generates a builder; it registers the class with
    # nothing, so an unused one stays a finding.
    assert "Order" in _of(_report(tmp_path, _LOMBOK_FILES), DeadCodeKind.UNUSED_EXPORT)


def test_generic_decorator_words_are_not_framework_registration():
    for annotation in ("@Builder", "@Entry", "@Monitor", "@Computed", "@Extend", "@Styles"):
        assert not _is_framework_registered([annotation]), annotation
