"""Unit tests for the JVM workspace index."""

from __future__ import annotations

from pathlib import Path

import networkx as nx

from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.resolvers.jvm_workspace import (
    _scan_jvm_text,
    build_jvm_workspace_index,
)


def _ctx(repo: Path, paths: list[str]) -> ResolverContext:
    path_set = set(paths)
    stem_map: dict[str, list[str]] = {}
    for p in paths:
        stem = p.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
        stem_map.setdefault(stem, []).append(p)
    return ResolverContext(
        path_set=path_set,
        stem_map=stem_map,
        graph=nx.DiGraph(),
        repo_path=repo,
    )


def _make_java(repo: Path, rel_path: str, package: str, class_name: str) -> str:
    full = repo / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(f"package {package};\n\npublic class {class_name} {{}}\n")
    return rel_path


def _make_kotlin(repo: Path, rel_path: str, package: str, class_name: str) -> str:
    full = repo / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(f"package {package}\n\nclass {class_name}\n")
    return rel_path


class TestJvmWorkspaceIndex:
    def test_groups_files_by_package(self, tmp_path: Path) -> None:
        a = _make_java(tmp_path, "src/main/java/com/foo/A.java", "com.foo", "A")
        b = _make_java(tmp_path, "src/main/java/com/foo/B.java", "com.foo", "B")
        c = _make_java(tmp_path, "src/main/java/com/bar/C.java", "com.bar", "C")

        ctx = _ctx(tmp_path, [a, b, c])
        index = build_jvm_workspace_index(ctx)

        assert "com.foo" in index.packages
        assert len(index.packages["com.foo"].files) == 2
        assert "com.bar" in index.packages
        assert len(index.packages["com.bar"].files) == 1

    def test_mixed_java_kotlin_same_package(self, tmp_path: Path) -> None:
        j = _make_java(tmp_path, "src/main/java/com/foo/Foo.java", "com.foo", "Foo")
        k = _make_kotlin(tmp_path, "src/main/java/com/foo/Bar.kt", "com.foo", "Bar")

        ctx = _ctx(tmp_path, [j, k])
        index = build_jvm_workspace_index(ctx)

        pkg = index.packages["com.foo"]
        assert j in pkg.files
        assert k in pkg.files

    def test_files_for_fqn(self, tmp_path: Path) -> None:
        a = _make_java(tmp_path, "src/main/java/com/foo/MyClass.java", "com.foo", "MyClass")

        ctx = _ctx(tmp_path, [a])
        index = build_jvm_workspace_index(ctx)

        assert index.files_for_fqn("com.foo.MyClass") == (a,)

    def test_wildcard_expand(self, tmp_path: Path) -> None:
        a = _make_java(tmp_path, "src/main/java/com/foo/A.java", "com.foo", "A")
        b = _make_java(tmp_path, "src/main/java/com/foo/B.java", "com.foo", "B")

        ctx = _ctx(tmp_path, [a, b])
        index = build_jvm_workspace_index(ctx)

        files = index.wildcard_expand("com.foo")
        assert len(files) == 2

    def test_same_package_files(self, tmp_path: Path) -> None:
        a = _make_java(tmp_path, "src/main/java/com/foo/A.java", "com.foo", "A")
        b = _make_java(tmp_path, "src/main/java/com/foo/B.java", "com.foo", "B")

        ctx = _ctx(tmp_path, [a, b])
        index = build_jvm_workspace_index(ctx)

        siblings = index.same_package_files(a)
        assert b in siblings
        assert a not in siblings

    def test_a_file_of_no_package_shares_its_directory(self, tmp_path: Path) -> None:
        a = _make_java(tmp_path, "src/main/java/com/foo/A.java", "com.foo", "A")
        index = build_jvm_workspace_index(_ctx(tmp_path, [a]))

        among = ("Main.java", "Util.java", "lib/Util.java", "src/main/java/com/foo/B.java")
        assert index.same_package_files("Main.java", among) == ("Util.java",)
        assert index.same_package_files(a, among) == ()

    def test_is_java_lang(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, [])
        index = build_jvm_workspace_index(ctx)

        assert index.is_java_lang("java.lang.String")
        assert index.is_java_lang("java.lang.Object")
        assert not index.is_java_lang("com.foo.Bar")
        assert not index.is_java_lang("java.util.List")

    def test_file_to_package(self, tmp_path: Path) -> None:
        a = _make_java(tmp_path, "src/main/java/com/foo/A.java", "com.foo", "A")

        ctx = _ctx(tmp_path, [a])
        index = build_jvm_workspace_index(ctx)

        assert index.package_for_file(a) == "com.foo"

    def test_exported_top_level_types(self, tmp_path: Path) -> None:
        a = _make_java(tmp_path, "src/main/java/com/foo/Foo.java", "com.foo", "Foo")
        b = _make_kotlin(tmp_path, "src/main/kotlin/com/foo/Bar.kt", "com.foo", "Bar")

        ctx = _ctx(tmp_path, [a, b])
        index = build_jvm_workspace_index(ctx)

        pkg = index.packages["com.foo"]
        assert "Foo" in pkg.exported_top_level
        assert "Bar" in pkg.exported_top_level

    def test_meta_inf_services(self, tmp_path: Path) -> None:
        services_dir = tmp_path / "src" / "main" / "resources" / "META-INF" / "services"
        services_dir.mkdir(parents=True)
        (services_dir / "com.example.Plugin").write_text(
            "com.example.impl.PluginA\n# comment\ncom.example.impl.PluginB\n"
        )
        a = _make_java(tmp_path, "src/main/java/com/example/impl/PluginA.java",
                       "com.example.impl", "PluginA")

        ctx = _ctx(tmp_path, [a])
        index = build_jvm_workspace_index(ctx)

        assert "com.example.Plugin" in index.services
        impls = index.services["com.example.Plugin"]
        assert "com.example.impl.PluginA" in impls
        assert "com.example.impl.PluginB" in impls

    def test_spring_autoconfig_imports(self, tmp_path: Path) -> None:
        imports_dir = tmp_path / "src" / "main" / "resources" / "META-INF" / "spring"
        imports_dir.mkdir(parents=True)
        (imports_dir / "org.springframework.boot.autoconfigure.AutoConfiguration.imports").write_text(
            "com.example.MyAutoConfig\n# another\ncom.example.OtherConfig\n"
        )
        a = _make_java(tmp_path, "src/main/java/com/example/MyAutoConfig.java",
                       "com.example", "MyAutoConfig")

        ctx = _ctx(tmp_path, [a])
        index = build_jvm_workspace_index(ctx)

        assert len(index.autoconfig_imports) == 1
        key = next(iter(index.autoconfig_imports.keys()))
        fqns = index.autoconfig_imports[key]
        assert "com.example.MyAutoConfig" in fqns
        assert "com.example.OtherConfig" in fqns

    def test_jpms_exports(self, tmp_path: Path) -> None:
        mi_caffeine = tmp_path / "caffeine" / "src" / "main" / "java" / "module-info.java"
        mi_caffeine.parent.mkdir(parents=True)
        mi_caffeine.write_text(
            "module caffeine {\n"
            "    // exports com.example.commented;\n"
            "    /* exports com.example.blockcomment; */\n"
            '    String s = "exports com.example.string";\n'
            "    exports com.github.benmanes.caffeine.cache;\n"
            "    exports com.github.benmanes.caffeine.cache.stats;\n"
            "}\n"
        )
        mi_javalin = tmp_path / "javalin" / "module-info.java"
        mi_javalin.parent.mkdir(parents=True)
        mi_javalin.write_text(
            "module io.javalin {\n"
            "    exports io.javalin;\n"
            "}\n"
        )
        ctx = _ctx(tmp_path, [])
        index = build_jvm_workspace_index(ctx)
        assert index.jpms_exports["caffeine"] == frozenset({
            "com.github.benmanes.caffeine.cache",
            "com.github.benmanes.caffeine.cache.stats",
        })
        assert "com.example.commented" not in index.jpms_exports["caffeine"]
        assert "com.example.blockcomment" not in index.jpms_exports["caffeine"]
        assert "com.example.string" not in index.jpms_exports["caffeine"]
        assert index.jpms_exports["javalin"] == frozenset({"io.javalin"})


class TestMemberFqnResolution:
    def test_kotlin_companion_member_import_resolves_to_declaring_type(
        self, tmp_path: Path
    ) -> None:
        # okio regression: ``import okio.ByteString.Companion.encodeUtf8``
        # names a companion member — strip trailing segments until the
        # prefix is a local type.
        b = _make_kotlin(tmp_path, "src/main/java/okio/ByteString.kt", "okio", "ByteString")
        ctx = _ctx(tmp_path, [b])
        index = build_jvm_workspace_index(ctx)
        assert index.files_for_member_fqn("okio.ByteString.Companion.encodeUtf8") == (b,)
        assert index.files_for_member_fqn("okio.ByteString.Companion") == (b,)

    def test_java_static_member_import_resolves(self, tmp_path: Path) -> None:
        a = _make_java(tmp_path, "src/main/java/com/foo/Bar.java", "com.foo", "Bar")
        ctx = _ctx(tmp_path, [a])
        index = build_jvm_workspace_index(ctx)
        assert index.files_for_member_fqn("com.foo.Bar.CONSTANT") == (a,)

    def test_unknown_prefix_returns_empty(self, tmp_path: Path) -> None:
        a = _make_java(tmp_path, "src/main/java/com/foo/Bar.java", "com.foo", "Bar")
        ctx = _ctx(tmp_path, [a])
        index = build_jvm_workspace_index(ctx)
        assert index.files_for_member_fqn("org.junit.Assert.assertEquals") == ()

    def test_kotlin_resolver_emits_member_import_edge(self, tmp_path: Path) -> None:
        from repowise.core.ingestion.resolvers.kotlin import resolve_kotlin_import_all

        b = _make_kotlin(tmp_path, "src/main/java/okio/ByteString.kt", "okio", "ByteString")
        u = _make_kotlin(tmp_path, "src/main/java/okio/User.kt", "okio", "User")
        ctx = _ctx(tmp_path, [b, u])
        targets = resolve_kotlin_import_all(
            "okio.ByteString.Companion.encodeUtf8", u, ctx
        )
        assert targets == (b,)

    def test_kotlin_member_wildcard_import_resolves(self, tmp_path: Path) -> None:
        from repowise.core.ingestion.resolvers.kotlin import resolve_kotlin_import_all

        b = _make_kotlin(tmp_path, "src/main/java/okio/ByteString.kt", "okio", "ByteString")
        u = _make_kotlin(tmp_path, "src/main/java/okio/User.kt", "okio", "User")
        ctx = _ctx(tmp_path, [b, u])
        # ``import okio.ByteString.Companion.*`` — the prefix is a type, not
        # a package.
        targets = resolve_kotlin_import_all("okio.ByteString.Companion.*", u, ctx)
        assert targets == (b,)


_STRING_UTILS_KT = """package com.acme.util

fun String.shout(): String = uppercase() + "!"

fun twice(s: String): String = s + s
"""


class TestKotlinTopLevelCallables:
    def test_scan_records_plain_and_extension_functions(self) -> None:
        package, names = _scan_jvm_text("StringUtils.kt", _STRING_UTILS_KT)
        assert package == "com.acme.util"
        assert "shout" in names
        assert "twice" in names

    def test_scan_records_generic_extension_function(self) -> None:
        text = (
            "package com.orbitalhq.connectors.metrics\n\n"
            "fun <T : Any> Mono<T>.captureMetrics(tags: List<Tag>, "
            "meterRegistry: MeterRegistry): Mono<T> = this\n"
        )
        _, names = _scan_jvm_text("MetricsUtils.kt", text)
        assert "captureMetrics" in names
        assert "Mono" not in names

    def test_scan_records_nested_generic_receiver_and_properties(self) -> None:
        text = (
            "package p\n\n"
            "fun Map<String, List<Int>>.flat(): List<Int> = emptyList()\n"
            "val String.lastChar: Char get() = last()\n"
            "const val LIMIT = 10\n"
            "var counter: Int = 0\n"
            "inline fun <reified T> parse(s: String): T = TODO()\n"
            "internal fun helper() {}\n"
            "@JvmName(\"other\") fun renamed() {}\n"
        )
        _, names = _scan_jvm_text("Misc.kt", text)
        assert {"flat", "lastChar", "LIMIT", "counter", "parse", "helper", "renamed"} <= set(
            names
        )

    def test_scan_skips_private_and_nested_declarations(self) -> None:
        text = (
            "package p\n\n"
            "private fun hidden() {}\n"
            "private val secret = 1\n"
            "class Box {\n"
            "    fun member() {}\n"
            "    val field = 1\n"
            "}\n"
            "fun outer() {\n"
            "    fun local() {}\n"
            "}\n"
        )
        _, names = _scan_jvm_text("Box.kt", text)
        assert "outer" in names
        assert "Box" in names
        for absent in ("hidden", "secret", "member", "field", "local"):
            assert absent not in names

    def test_fun_interface_is_not_read_as_a_function(self) -> None:
        text = "package p\n\nfun interface Handler : Base {\n    fun handle()\n}\n"
        _, names = _scan_jvm_text("Handler.kt", text)
        assert "Base" not in names
        assert "interface" not in names
        assert "handle" not in names

    def test_function_beside_same_named_type_is_not_duplicated(self) -> None:
        text = "package p\n\nclass Foo\n\nfun Foo(x: Int): Foo = Foo()\n"
        _, names = _scan_jvm_text("Foo.kt", text)
        assert names.count("Foo") == 1

    def test_java_files_are_unchanged(self) -> None:
        text = "package p;\n\npublic class A {\n}\nfun notJava() {}\n"
        _, names = _scan_jvm_text("A.java", text)
        assert names == ("A",)

    def test_files_for_fqn_resolves_top_level_function(self, tmp_path: Path) -> None:
        rel = "core/src/main/kotlin/com/acme/util/StringUtils.kt"
        full = tmp_path / rel
        full.parent.mkdir(parents=True)
        full.write_text(_STRING_UTILS_KT)

        index = build_jvm_workspace_index(_ctx(tmp_path, [rel]))

        assert index.files_for_fqn("com.acme.util.shout") == (rel,)
        assert index.files_for_fqn("com.acme.util.twice") == (rel,)
        assert "shout" in index.packages["com.acme.util"].exported_top_level

    def test_overloads_across_files_fan_out(self, tmp_path: Path) -> None:
        a = "src/com/acme/util/A.kt"
        b = "src/com/acme/util/B.kt"
        for rel, body in ((a, "fun render(x: Int) {}\n"), (b, "fun render(x: String) {}\n")):
            full = tmp_path / rel
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(f"package com.acme.util\n\n{body}")

        index = build_jvm_workspace_index(_ctx(tmp_path, [a, b]))

        assert sorted(index.files_for_fqn("com.acme.util.render")) == [a, b]

    def test_private_function_is_not_importable(self, tmp_path: Path) -> None:
        rel = "src/com/acme/util/Hidden.kt"
        full = tmp_path / rel
        full.parent.mkdir(parents=True)
        full.write_text("package com.acme.util\n\nprivate fun hidden() {}\n")

        index = build_jvm_workspace_index(_ctx(tmp_path, [rel]))

        assert index.files_for_fqn("com.acme.util.hidden") == ()
