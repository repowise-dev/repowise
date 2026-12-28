"""JVM classes a build or a harness loads, and types used by bare name.

Shapes from elasticsearch, every one reported dead: a plugin class named only
in ``esplugin { classname '...' }``, a JMH benchmark whose ``@State`` sits
behind another class annotation, and a type used from its own package or
further down its own file with no import.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_FILES = {
    "settings.gradle": "rootProject.name = 'sample'\n",
    "build.gradle": "apply plugin: 'java'\n",
    "gradle/plugins/src/main/kotlin/java-library.sample.gradle.kts": "plugins { java }\n",
    "qa/system-indices/build.gradle": (
        "esplugin {\n"
        "  name = 'system-indices-qa'\n"
        "  classname = 'org.sample.indices.SystemIndicesQA'\n"
        "}\n"
    ),
    "qa/system-indices/src/main/java/org/sample/indices/SystemIndicesQA.java": (
        "package org.sample.indices;\n\npublic class SystemIndicesQA {\n}\n"
    ),
    "benchmarks/src/main/java/org/sample/bench/SortBench.java": (
        "package org.sample.bench;\n\n"
        "@Fork(1)\n@State(Scope.Thread)\npublic class SortBench {\n"
        "    @Benchmark\n    public void sort() {}\n}\n"
    ),
    # A production plugin module (``qa/`` trees are test code) whose build
    # names one class; its sibling no build script quotes stays a control,
    # as does a class whose only annotation is not a JMH root.
    "plugins/analysis/build.gradle": (
        "esplugin {\n  classname = 'org.sample.analysis.AnalysisPlugin'\n}\n"
    ),
    "plugins/analysis/src/main/java/org/sample/analysis/AnalysisPlugin.java": (
        "package org.sample.analysis;\n\npublic class AnalysisPlugin {\n}\n"
    ),
    "plugins/analysis/src/main/java/org/sample/analysis/Unlisted.java": (
        "package org.sample.analysis;\n\npublic class Unlisted {\n}\n"
    ),
    "benchmarks/src/main/java/org/sample/bench/ForkOnly.java": (
        "package org.sample.bench;\n\n@Fork(1)\npublic class ForkOnly {\n}\n"
    ),
    "server/src/main/java/org/sample/core/FilterType.java": (
        "package org.sample.core;\n\npublic enum FilterType { A, B }\n"
    ),
    "server/src/main/java/org/sample/core/FilterRef.java": (
        "package org.sample.core;\n\npublic class FilterRef {\n"
        "    public enum Mode { FAST, SLOW }\n\n"
        "    FilterType type;\n    Mode mode;\n"
        "    public static void main(String[] args) {}\n}\n"
    ),
    "server/src/main/java/org/sample/core/Orphan.java": (
        "package org.sample.core;\n\npublic class Orphan {\n}\n"
    ),
    # Signal-Server: an unused top-level record whose name is also a nested
    # record in another package and a protobuf message.
    "app/src/main/java/org/sample/entities/SetKeyRequest.java": (
        "package org.sample.entities;\n\npublic record SetKeyRequest(String key) {\n}\n"
    ),
    "app/src/main/java/org/sample/entities/Shared.java": (
        "package org.sample.entities;\n\npublic class Shared {\n}\n"
    ),
    "app/src/main/java/org/sample/entities/SharedUser.java": (
        "package org.sample.entities;\n\npublic class SharedUser {\n"
        "    Shared shared;\n    public static void main(String[] args) {}\n}\n"
    ),
    "app/src/main/java/org/sample/controllers/ArchiveController.java": (
        "package org.sample.controllers;\n\npublic class ArchiveController {\n"
        "    public record SetKeyRequest(String key) {}\n"
        "    public static class Shared {}\n"
        "    void set(SetKeyRequest request, Shared shared) {}\n"
        "    public static void main(String[] args) {}\n}\n"
    ),
    "app/src/main/java/org/sample/grpc/BackupsService.java": (
        "package org.sample.grpc;\n\nimport org.sample.backup.SetKeyRequest;\n\n"
        "public class BackupsService {\n    void set(SetKeyRequest request) {}\n"
        "    public static void main(String[] args) {}\n}\n"
    ),
    "app/src/main/proto/backups.proto": (
        'syntax = "proto3";\n\npackage org.sample.backup;\n\n'
        "message SetKeyRequest {\n  string key = 1;\n}\n"
    ),
}


def _report(root: Path):
    for rel, text in _FILES.items():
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
    analyzer = DeadCodeAnalyzer(graph, git_meta_map={}, source_map=source_map)
    return analyzer.analyze({"min_confidence": 0.0, "detect_zombie_packages": False})


def _named(report, kind: DeadCodeKind) -> set[str]:
    return {f.symbol_name or Path(f.file_path).name for f in report.findings if f.kind is kind}


def test_build_named_plugin_class_is_not_reported(tmp_path: Path):
    report = _report(tmp_path)
    assert "SystemIndicesQA" not in _named(report, DeadCodeKind.UNUSED_EXPORT)
    assert "SystemIndicesQA.java" not in _named(report, DeadCodeKind.UNREACHABLE_FILE)


def test_jmh_class_with_state_after_another_annotation_is_not_reported(tmp_path: Path):
    report = _report(tmp_path)
    assert "SortBench" not in _named(report, DeadCodeKind.UNUSED_EXPORT)
    assert "SortBench.java" not in _named(report, DeadCodeKind.UNREACHABLE_FILE)


def test_type_used_by_bare_name_is_not_reported(tmp_path: Path):
    exports = _named(_report(tmp_path), DeadCodeKind.UNUSED_EXPORT)
    assert "FilterType" not in exports  # from its package
    assert "Mode" not in exports  # further down its own file


def test_gradle_kotlin_script_is_not_reported(tmp_path: Path):
    unreachable = _named(_report(tmp_path), DeadCodeKind.UNREACHABLE_FILE)
    assert "java-library.sample.gradle.kts" not in unreachable


def test_class_nothing_names_is_still_reported(tmp_path: Path):
    assert "Orphan" in _named(_report(tmp_path), DeadCodeKind.UNUSED_EXPORT)


def test_unquoted_class_and_non_jmh_annotation_are_still_reported(tmp_path: Path):
    exports = _named(_report(tmp_path), DeadCodeKind.UNUSED_EXPORT)
    assert "AnalysisPlugin" not in exports
    assert "Unlisted" in exports
    assert "ForkOnly" in exports


def test_name_meaning_another_type_elsewhere_is_not_a_use(tmp_path: Path):
    # A same-named nested record in another package and a generated message
    # class imported from another package both mean other types.
    assert "SetKeyRequest" in _named(_report(tmp_path), DeadCodeKind.UNUSED_EXPORT)


def test_same_package_use_counts_despite_a_same_named_type_elsewhere(tmp_path: Path):
    assert "Shared" not in _named(_report(tmp_path), DeadCodeKind.UNUSED_EXPORT)


def test_class_annotations_reach_the_symbol():
    from repowise.core.ingestion.models import FileInfo

    source = b"package a;\n\n@Fork(1)\n@State(Scope.Thread)\npublic class C {\n}\n"
    info = FileInfo(
        path="C.java", abs_path="C.java", language="java", size_bytes=len(source),
        git_hash="", last_modified=None, is_test=False, is_config=False, is_api_contract=False,
        is_entry_point=False,
    )
    [cls] = [s for s in ASTParser().parse_file(info, source).symbols if s.name == "C"]
    assert "@State(Scope.Thread)" in cls.decorators[0]


def test_kotlin_expect_declaration_is_the_same_type():
    from repowise.core.analysis.dead_code.jvm_name_scope import JvmNameScope

    common = "common/src/org/sample/mp/Engine.kt"
    actual = "jvm/src/org/sample/mp/BridgeJvm.kt"
    source_map = {
        common: (
            b"package org.sample.mp\n\ninternal expect class Bridge(x: Int)\n\n"
            b"class Engine {\n    private val bridge = Bridge(1)\n}\n"
        ),
        actual: b"package org.sample.mp\n\ninternal actual class Bridge actual constructor(x: Int)\n",
    }
    assert JvmNameScope(source_map).can_refer("Bridge", actual, set(source_map), common)


_DECLARING = "a/src/org/sample/a/Foo.java"
_OTHER = "b/src/org/sample/b/Foo.java"


def _scope_refers(writer_text: bytes) -> bool:
    from repowise.core.analysis.dead_code.jvm_name_scope import JvmNameScope

    writer = "c/src/org/sample/c/User.java"
    source_map = {
        _DECLARING: b"package org.sample.a;\n\npublic class Foo {}\n",
        _OTHER: b"package org.sample.b;\n\npublic class Foo {}\n",
        writer: writer_text,
    }
    return JvmNameScope(source_map).can_refer("Foo", _DECLARING, set(source_map), writer)


def test_fqn_or_package_import_lets_a_name_refer_to_the_class():
    assert _scope_refers(b"package org.sample.c;\n\nimport org.sample.a.Foo;\n\nclass User { Foo f; }\n")
    assert _scope_refers(b"package org.sample.c;\n\nimport org.sample.a.*;\n\nclass User { Foo f; }\n")
    assert not _scope_refers(b"package org.sample.c;\n\nimport org.sample.b.*;\n\nclass User { Foo f; }\n")


def test_kotlin_typealias_shadows_the_name():
    assert not _scope_refers(
        b"package org.sample.c\n\nimport org.sample.a.*\n\ntypealias Foo = String\nval f: Foo = \"\"\n"
    )


_STATUS = "app/src/main/java/com/ex/utils/ViewModelUtils.kt"
_STATUS_TEXT = (
    b"package com.ex.utils\n\nsealed class InitStatus {\n"
    b"    data object Pending : InitStatus()\n}\n"
)
# Another parent's nested ``Pending``: the bare name is ambiguous.
_VOICES = "app/src/main/java/com/ex/tts/Voices.kt"
_VOICES_TEXT = b"package com.ex.tts\n\nsealed interface Load {\n    data object Pending : Load\n}\n"


def _nested_refers(writer_text: bytes) -> bool:
    from repowise.core.analysis.dead_code.jvm_name_scope import JvmNameScope

    writer = "app/src/main/java/com/ex/dialogs/Dialog.kt"
    source_map = {_STATUS: _STATUS_TEXT, _VOICES: _VOICES_TEXT, writer: writer_text}
    return JvmNameScope(source_map).can_refer("Pending", _STATUS, set(source_map), writer)


def test_a_nested_type_written_through_its_parent_refers_to_it():
    assert _nested_refers(
        b"package com.ex.dialogs\n\nimport com.ex.utils.InitStatus\n\n"
        b"val s: InitStatus = InitStatus.Pending\n"
    )
    assert _nested_refers(
        b"package com.ex.dialogs\n\nimport com.ex.utils.InitStatus.Pending\n\nval s = Pending\n"
    )


def test_a_kotlin_enum_class_parent_qualifies():
    from repowise.core.analysis.dead_code.jvm_name_scope import JvmNameScope

    declaring = "app/src/main/java/com/ex/utils/Mode.kt"
    writer = "app/src/main/java/com/ex/dialogs/Dialog.kt"
    source_map = {
        declaring: b"package com.ex.utils\n\nenum class Mode {\n    A;\n    object Pending\n}\n",
        _VOICES: _VOICES_TEXT,
        writer: b"package com.ex.dialogs\n\nimport com.ex.utils.Mode\n\nval s = Mode.Pending\n",
    }
    assert JvmNameScope(source_map).can_refer("Pending", declaring, set(source_map), writer)


def test_a_parent_the_writer_cannot_see_does_not_qualify():
    # No import of InitStatus: ``InitStatus.Pending`` cannot mean ours.
    assert not _nested_refers(b"package com.ex.dialogs\n\nval s = InitStatus.Pending\n")
    # Another parent's ``Pending`` stays another type.
    assert not _nested_refers(
        b"package com.ex.dialogs\n\nimport com.ex.tts.Load\n\nval s = Load.Pending\n"
    )


@pytest.mark.parametrize(
    ("body", "refers"),
    [
        ("import org.sample.a._\n\nval f = Foo()", True),
        ("import\nimport org.sample.a.*\n\nval f = Foo()", True),
        ("val f = org.sample.a.Foo()", True),
        ("val f = xorg.sample.a.Foo()", False),
        ("val f = org.sample.a.Foobar + Foo()", False),
        ("import org.sample.a.*\n\nenum class Foo { A }", False),
        ("import org.sample.a.*\n\nactual\nclass Foo", False),
        ("import org.sample.a.*\n\nactual class Foo", True),
        ("import org.sample.a.*\n\nactual class Foo\nclass Foo", False),
        ("import org.sample.a.Foo\nimport org.sample.b.Foo", False),
    ],
)
def test_what_a_writer_declares_and_imports(body: str, refers: bool):
    assert _scope_refers(f"package org.sample.c\n\n{body}\n".encode()) is refers


@pytest.mark.parametrize(
    ("body", "refers"),
    [("actual record\nrecord\nrecord", True), ("actual record\nrecord\nrecord record", False)],
)
def test_overlapping_declarations_of_a_keyword_name_count_once(body: str, refers: bool):
    from repowise.core.analysis.dead_code.jvm_name_scope import JvmNameScope

    source_map = {"a/A.kt": b"package a\n", "a/B.kt": f"package a\n{body}\n".encode()}
    scope = JvmNameScope(source_map)
    assert scope.can_refer("record", "a/A.kt", set(source_map), "a/B.kt") is refers


@pytest.mark.parametrize("name", ["$Gson", "Foo$Bar", "Größe", "\u0915\u093f"])
def test_a_name_the_scan_cannot_find_is_never_asked_about(name: str):
    """``JvmNameScope`` answers for ASCII identifiers; other names stop before it."""
    from repowise.core.analysis.dead_code.mentions import Mentions
    from repowise.core.analysis.dead_code.models import DeadCodeFindingData
    from repowise.core.analysis.dead_code.name_occurrences import drop_bare_name_uses

    source_map = {
        "a/A.kt": f"package a\nclass {name}\nclass Plain\n".encode(),
        "a/B.kt": f"package a\nval x = {name}()\nval y = Plain()\n".encode(),
    }
    odd, plain = (
        DeadCodeFindingData(
            kind=DeadCodeKind.UNUSED_EXPORT,
            file_path="a/A.kt",
            symbol_name=symbol,
            symbol_kind="class",
            confidence=1.0,
            reason="",
            last_commit_at=None,
            commit_count_90d=0,
            lines=1,
            evidence=[],
            safe_to_delete=True,
            primary_owner=None,
            age_days=None,
            start_line=line,
            end_line=line,
        )
        for line, symbol in ((2, name), (3, "Plain"))
    )
    # Asked about, the same-package use would drop it, as it drops ``Plain``.
    assert drop_bare_name_uses([odd, plain], Mentions(source_map)) == [odd]


def test_a_writers_names_are_read_once_for_all_questions(monkeypatch):
    from repowise.core.analysis.dead_code import jvm_name_scope

    read: list[str] = []
    real = jvm_name_scope._read_names
    monkeypatch.setattr(jvm_name_scope, "_read_names", lambda text: read.append(text) or real(text))
    names = ("Foo", "Bar", "Baz")
    body = "\n".join(f"class {name} {{}}" for name in names)
    source_map = {
        _OTHER: f"package org.sample.b;\n\n{body}\n".encode(),
        _DECLARING: f"package org.sample.a;\n\n{body}\n".encode(),
    }
    source_map.update(
        {
            f"x/X{i}.java": f"package org.sample.x{i};\n\nclass X{i} {{ Foo f; Bar b; Baz z; }}\n".encode()
            for i in range(50)
        }
    )
    scope = jvm_name_scope.JvmNameScope(source_map)
    writers = set(source_map)
    for name in names:
        assert not any(scope.can_refer(name, _DECLARING, writers, w) for w in writers - {_DECLARING})
    assert len(read) == len(writers)


_SERVLET_FILES = {
    "src/main/java/com/example/admin/AdminApplication.java": (
        "package com.example.admin;\n\n"
        "import org.springframework.boot.SpringApplication;\n"
        "import org.springframework.boot.autoconfigure.SpringBootApplication;\n\n"
        "@SpringBootApplication\npublic class AdminApplication {\n"
        "  public static void main(String[] args) {\n"
        "    SpringApplication.run(AdminApplication.class, args);\n  }\n}\n"
    ),
    "src/main/java/com/example/admin/ServletInitializer.java": (
        "package com.example.admin;\n\n"
        "import org.springframework.boot.builder.SpringApplicationBuilder;\n"
        "import org.springframework.boot.web.servlet.support.SpringBootServletInitializer;\n\n"
        "public class ServletInitializer extends SpringBootServletInitializer {\n"
        "  @Override\n"
        "  protected SpringApplicationBuilder configure(SpringApplicationBuilder application) {\n"
        "    return application.sources(AdminApplication.class);\n  }\n}\n"
    ),
    # Control: a class extending some other external base is still judged on
    # its own uses.
    "src/main/java/com/example/admin/Leftover.java": (
        "package com.example.admin;\n\n"
        "import org.springframework.boot.builder.SpringApplicationBuilder;\n\n"
        "public class Leftover extends SpringApplicationBuilder {\n}\n"
    ),
}


def _spring_report(root: Path):
    from repowise.core.pipeline.incremental import build_repo_graph

    for rel, text in _SERVLET_FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _, sources, builder, _, _ = build_repo_graph(
        root, [], collect_sources=True, log=lambda *a, **k: None, read_only=True
    )
    return DeadCodeAnalyzer(
        builder.graph(),
        {},
        parsed_files=builder._parsed_files,
        source_map=sources,
        repo_root=root,
    ).analyze({"min_confidence": 0.0})


def test_spring_boot_servlet_initializer_is_not_reported(tmp_path: Path):
    report = _spring_report(tmp_path)
    assert not [f for f in report.findings if "ServletInitializer" in f.file_path]
    assert "Leftover" in _named(report, DeadCodeKind.UNUSED_EXPORT)


_J = "src/main/java/com/example/legacy/"
_CONTAINER_FILES = {
    _J + "OrderRoutes.java": (
        "package com.example.legacy;\n\n"
        "import org.apache.camel.builder.RouteBuilder;\n\n"
        "public class OrderRoutes extends RouteBuilder {\n"
        "  @Override\n  public void configure() {\n"
        '    from("direct:orders").to("log:orders");\n  }\n}\n'
    ),
    _J + "EndpointRoutes.java": (
        "package com.example.legacy;\n\n"
        "import org.apache.camel.builder.endpoint.EndpointRouteBuilder;\n\n"
        "public class EndpointRoutes extends EndpointRouteBuilder {\n"
        "  @Override\n  public void configure() {}\n}\n"
    ),
    _J + "StockEndpoint.java": (
        "package com.example.legacy;\n\n"
        "import jakarta.jws.WebService;\n\n"
        "@WebService\npublic class StockEndpoint {\n"
        "  public int stock(String sku) {\n    return 0;\n  }\n}\n"
    ),
    _J + "LegacyServlet.java": (
        "package com.example.legacy;\n\n"
        "import jakarta.servlet.http.HttpServlet;\n\n"
        "public class LegacyServlet extends HttpServlet {\n}\n"
    ),
    _J + "AuditFilter.java": (
        "package com.example.legacy;\n\n"
        "import jakarta.servlet.Filter;\n\n"
        "public abstract class AuditFilter implements Filter {\n}\n"
    ),
    "src/main/webapp/WEB-INF/web.xml": (
        '<web-app xmlns="https://jakarta.ee/xml/ns/jakartaee" version="6.0">\n'
        "  <servlet>\n    <servlet-name>legacy</servlet-name>\n"
        "    <servlet-class>com.example.legacy.LegacyServlet</servlet-class>\n"
        "  </servlet>\n"
        "  <filter>\n    <filter-name>audit</filter-name>\n"
        "    <filter-class>com.example.legacy.AuditFilter</filter-class>\n"
        "  </filter>\n"
        "  <!-- <servlet-class>com.example.legacy.CommentedServlet</servlet-class> -->\n"
        "</web-app>\n"
    ),
    # Controls: a servlet named only by a test resource, one named only inside
    # a comment, and a class nothing names and nothing roots.
    _J + "TestOnlyServlet.java": (
        "package com.example.legacy;\n\n"
        "import jakarta.servlet.http.HttpServlet;\n\n"
        "public class TestOnlyServlet extends HttpServlet {\n}\n"
    ),
    "src/test/resources/WEB-INF/web.xml": (
        "<web-app>\n  <servlet>\n"
        "    <servlet-class>com.example.legacy.TestOnlyServlet</servlet-class>\n"
        "  </servlet>\n</web-app>\n"
    ),
    _J + "CommentedServlet.java": (
        "package com.example.legacy;\n\n"
        "import jakarta.servlet.http.HttpServlet;\n\n"
        "public class CommentedServlet extends HttpServlet {\n}\n"
    ),
    _J + "Plain.java": "package com.example.legacy;\n\npublic class Plain {\n}\n",
}


def _container_report(root: Path, files: dict[str, str]):
    from repowise.core.pipeline.incremental import build_repo_graph

    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _, sources, builder, _, _ = build_repo_graph(
        root, [], collect_sources=True, log=lambda *a, **k: None, read_only=True
    )
    return DeadCodeAnalyzer(
        builder.graph(),
        {},
        parsed_files=builder._parsed_files,
        source_map=sources,
        repo_root=root,
    ).analyze({"min_confidence": 0.0})


def test_container_loaded_jvm_classes_are_not_reported(tmp_path: Path):
    report = _container_report(tmp_path, _CONTAINER_FILES)
    reported = {Path(f.file_path).stem for f in report.findings}
    for root in ("OrderRoutes", "EndpointRoutes", "StockEndpoint", "LegacyServlet", "AuditFilter"):
        assert root not in reported, root
    unused = _named(report, DeadCodeKind.UNUSED_EXPORT)
    assert {"TestOnlyServlet", "CommentedServlet", "Plain"} <= unused


def test_web_xml_in_ant_layouts_names_live_classes(tmp_path: Path):
    servlet = (
        "package com.example.legacy;\n\n"
        "import jakarta.servlet.http.HttpServlet;\n\n"
        "public class {name} extends HttpServlet {{\n}}\n"
    )
    files = {
        "src/com/example/legacy/ContentServlet.java": servlet.format(name="ContentServlet"),
        "WebContent/WEB-INF/web.xml": (
            "<web-app><servlet>"
            "<servlet-class>com.example.legacy.ContentServlet</servlet-class>"
            "</servlet></web-app>\n"
        ),
        "src/com/example/legacy/AntServlet.java": servlet.format(name="AntServlet"),
        "web/WEB-INF/web.xml": (
            "<web-app><servlet>"
            "<servlet-class>com.example.legacy.AntServlet</servlet-class>"
            "</servlet></web-app>\n"
        ),
    }
    reported = {Path(f.file_path).stem for f in _container_report(tmp_path, files).findings}
    assert "ContentServlet" not in reported
    assert "AntServlet" not in reported


def test_a_route_builder_base_without_a_camel_import_is_not_a_root(tmp_path: Path):
    files = {
        _J + "RouteBuilder.java": (
            "package com.example.legacy;\n\npublic abstract class RouteBuilder {\n}\n"
        ),
        _J + "HomeGrown.java": (
            "package com.example.legacy;\n\npublic class HomeGrown extends RouteBuilder {\n}\n"
        ),
    }
    report = _container_report(tmp_path, files)
    assert "HomeGrown" in _named(report, DeadCodeKind.UNUSED_EXPORT)


@pytest.mark.parametrize("provider", ["org.reflections", "other.library"])
def test_reflections_registration_respects_type_identity(tmp_path: Path, provider: str):
    files = {
        "demo/AutoListener.java": "package demo;\npublic @interface AutoListener {}",
        "other/AutoListener.java": "package other;\npublic @interface AutoListener {}",
        "registered/JoinListener.java": (
            "package registered;\nimport demo.AutoListener;\n@AutoListener public class JoinListener {}"
        ),
        "unused/UnusedListener.java": (
            "package unused;\nimport other.AutoListener;\n@AutoListener public class UnusedListener {}"
        ),
        "demo/Command.java": "package demo;\npublic interface Command {}",
        "impl/Base.java": "package impl;\nimport demo.Command;\npublic class Base implements Command {}",
        "plugin/Teleport.java": "package plugin;\nimport impl.Base;\npublic class Teleport extends Base {}",
        "demo/Loader.java": (
            f"package demo;\nimport {provider}.Reflections;\npublic class Loader {{\n"
            "public static void main(String[] args) { Reflections r = new Reflections();\n"
            "r.getTypesAnnotatedWith(AutoListener.class); r.getSubTypesOf(Command.class); } }"
        ),
    }
    report = _container_report(tmp_path, files)
    unreachable = _named(report, DeadCodeKind.UNREACHABLE_FILE)
    assert "UnusedListener.java" in unreachable
    if provider == "other.library":
        assert {"JoinListener.java", "Teleport.java"} <= unreachable
    else:
        assert not {"JoinListener.java", "Teleport.java"} & unreachable
        assert not {"JoinListener", "Teleport"} & _named(report, DeadCodeKind.UNUSED_EXPORT)
