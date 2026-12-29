"""Generator output and build modules are not dead code.

Shapes from Apache Fineract, each reported dead before: a MapStruct
``XMapperImpl`` and a Lombok ``XBuilder`` (an annotation processor writes
them, no source declares them), a Gradle plugin build composed in with
``includeBuild``, a module only a test configuration depends on, and a
published SDK nothing in the repo imports.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.risk_factors import DOUBT_CONFIDENCE, Doubt
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_JAVA = "src/main/java/org/sample"

_FILES = {
    "settings.gradle": (
        "pluginManagement {\n    includeBuild('codegen-plugin')\n}\n"
        "rootProject.name = 'sample'\n"
        "include ':app', ':testkit', ':sdk', ':orphan'\n"
    ),
    "build.gradle": "plugins {\n    id 'org.sample.codegen' apply false\n}\n",
    "app/build.gradle": (
        "plugins {\n    id 'org.springframework.boot'\n}\n"
        "dependencies {\n    testImplementation project(':testkit')\n}\n"
    ),
    f"app/{_JAVA}/app/App.java": (
        "package org.sample.app;\n\n"
        "public class App {\n"
        "    private final OrderMapper mapper;\n"
        "    App(OrderMapper mapper) { this.mapper = mapper; }\n"
        '    Order make() { return Order.builder().id("1").build(); }\n'
        "    public static void main(String[] args) {}\n}\n"
    ),
    f"app/{_JAVA}/app/Order.java": (
        "package org.sample.app;\n\nimport lombok.Builder;\n\n"
        "@Builder\npublic class Order {\n    private String id;\n}\n"
    ),
    f"app/{_JAVA}/app/OrderMapper.java": (
        "package org.sample.app;\n\nimport org.mapstruct.Mapper;\n\n"
        '@Mapper(componentModel = "spring")\n'
        "public interface OrderMapper {\n    Order copy(Order order);\n}\n"
    ),
    f"app/{_JAVA}/app/Leftover.java": ("package org.sample.app;\n\npublic class Leftover {\n}\n"),
    "codegen-plugin/settings.gradle": "rootProject.name = 'codegen-plugin'\n",
    "codegen-plugin/build.gradle": (
        "plugins {\n    id 'java-gradle-plugin'\n}\n"
        "gradlePlugin {\n    plugins {\n        register('codegen') {\n"
        "            id = 'org.sample.codegen'\n"
        "            implementationClass = 'org.sample.codegen.CodegenPlugin'\n"
        "        }\n    }\n}\n"
    ),
    f"codegen-plugin/{_JAVA}/codegen/CodegenPlugin.java": (
        "package org.sample.codegen;\n\npublic class CodegenPlugin {\n}\n"
    ),
    "testkit/build.gradle": "plugins {\n    id 'java-library'\n}\n",
    f"testkit/{_JAVA}/testkit/Fixtures.java": (
        "package org.sample.testkit;\n\npublic class Fixtures {\n}\n"
    ),
    "sdk/build.gradle": "plugins {\n    id 'java-library'\n    id 'maven-publish'\n}\n",
    f"sdk/{_JAVA}/sdk/Client.java": "package org.sample.sdk;\n\npublic class Client {\n}\n",
    "orphan/build.gradle": "plugins {\n    id 'java-library'\n}\n",
    f"orphan/{_JAVA}/orphan/Unused.java": "package org.sample.orphan;\n\npublic class Unused {\n}\n",
}


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory):
    return _analyze(tmp_path_factory.mktemp("jvm_generated"), _FILES)


def _analyze(root: Path, files: dict[str, str]):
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
    analyzer = DeadCodeAnalyzer(
        graph,
        git_meta_map={},
        source_map=source_map,
        repo_root=root,
        build_units=builder.build_units,
    )
    return analyzer.analyze({"min_confidence": 0.0})


def _exports(report) -> set[str]:
    return {f.symbol_name for f in report.findings if f.kind is DeadCodeKind.UNUSED_EXPORT}


def _zombies(report) -> dict[str, float]:
    return {
        f.file_path: f.confidence for f in report.findings if f.kind is DeadCodeKind.ZOMBIE_PACKAGE
    }


def test_annotation_processor_output_is_never_reported(report) -> None:
    exports = _exports(report)
    assert "OrderMapperImpl" not in exports
    assert "OrderBuilder" not in exports
    assert "Leftover" in exports  # a class the source declares still is


def test_a_build_composed_in_with_include_build_is_no_zombie(report) -> None:
    assert "codegen-plugin" not in _zombies(report)


def test_a_module_only_a_test_configuration_depends_on_is_no_zombie(report) -> None:
    assert "testkit" not in _zombies(report)


def test_a_published_module_is_kept_below_the_floor(report) -> None:
    (finding,) = [f for f in report.findings if f.file_path == "sdk"]
    assert finding.confidence == DOUBT_CONFIDENCE[Doubt.PUBLISHED_API]
    assert not finding.safe_to_delete
    assert any("published package 'sdk'" in line for line in finding.evidence)


def test_a_module_nothing_uses_is_still_a_zombie(report) -> None:
    assert _zombies(report).get("orphan") == 0.5


_POM = "<project><modelVersion>4.0.0</modelVersion>{}</project>"
_CHILD = "<parent><groupId>org.sample</groupId><artifactId>root</artifactId><version>1</version></parent>"


def test_maven_plugin_modules_and_deployed_apps_are_no_zombies(tmp_path: Path) -> None:
    def module(name: str, extra: str = "") -> str:
        return _POM.format(f"{_CHILD}<artifactId>{name}</artifactId>{extra}")

    files = {
        "pom.xml": _POM.format(
            "<groupId>org.sample</groupId><artifactId>root</artifactId><version>1</version>"
            "<packaging>pom</packaging><modules><module>rules</module><module>web</module>"
            "<module>svc</module><module>unapplied</module><module>orphan</module></modules><build><pluginManagement><plugins><plugin>"
            "<groupId>org.sample</groupId><artifactId>unapplied</artifactId></plugin>"
            "</plugins></pluginManagement></build><profiles><profile><build><plugins><plugin>"
            "<artifactId>maven-checkstyle-plugin</artifactId><dependencies><dependency>"
            "<groupId>org.sample</groupId><artifactId>rules</artifactId></dependency>"
            "</dependencies></plugin></plugins></build></profile></profiles>"
        ),
        "rules/pom.xml": module("rules"),
        f"rules/{_JAVA}/rules/NoTabs.java": "package org.sample.rules;\npublic class NoTabs {}\n",
        "web/pom.xml": module("web", "<packaging>war</packaging>"),
        f"web/{_JAVA}/web/Login.java": "package org.sample.web;\npublic class Login {}\n",
        "svc/pom.xml": module(
            "svc",
            "<build><plugins><plugin><artifactId>quarkus-maven-plugin</artifactId></plugin>"
            "</plugins></build>",
        ),
        f"svc/{_JAVA}/svc/Orders.java": "package org.sample.svc;\npublic class Orders {}\n",
        # Only managed, so no module runs it, and its own managed plugin deploys nothing.
        "unapplied/pom.xml": module(
            "unapplied",
            "<build><pluginManagement><plugins><plugin>"
            "<artifactId>spring-boot-maven-plugin</artifactId></plugin></plugins>"
            "</pluginManagement></build>",
        ),
        f"unapplied/{_JAVA}/unapplied/Plug.java": (
            "package org.sample.unapplied;\npublic class Plug {}\n"
        ),
        "orphan/pom.xml": module("orphan"),
        # A fixture war inside a module does not make the module a deployed one.
        "orphan/src/test/fixtures/web/pom.xml": module("fixture", "<packaging>war</packaging>"),
        f"orphan/{_JAVA}/orphan/Old.java": "package org.sample.orphan;\npublic class Old {}\n",
    }
    assert set(_zombies(_analyze(tmp_path, files))) == {"orphan", "unapplied"}


def test_a_gradle_build_composed_from_a_subfolder_is_no_zombie(tmp_path: Path) -> None:
    files = {
        "settings.gradle": "includeBuild('tooling/conventions')\ninclude ':app'\n",
        "app/build.gradle": "plugins {\n    id 'java-library'\n}\n",
        f"app/{_JAVA}/app/App.java": "package org.sample.app;\npublic class App {}\n",
        "tooling/build.gradle": "plugins {\n    id 'java-library'\n}\n",
        "tooling/conventions/settings.gradle": "rootProject.name = 'conventions'\n",
        f"tooling/conventions/{_JAVA}/c/Rules.java": "package org.sample.c;\npublic class Rules {}\n",
    }
    assert set(_zombies(_analyze(tmp_path, files))) == {"app"}


def test_a_synthesized_private_symbol_is_not_judged_by_the_internal_pass() -> None:
    from types import SimpleNamespace

    from repowise.core.analysis.dead_code.passes.unused_internals import UnusedInternalPass

    ctx = SimpleNamespace(
        graph=None,
        _parsed_files={},
        _name_matches_dynamic=lambda *_: False,
        _apex=lambda: SimpleNamespace(reached_by_runtime=lambda _: False),
        _framework_meta_annotations=lambda _: set(),
    )
    unused = UnusedInternalPass(ctx)
    helper = {"name": "helper", "kind": "function", "language": "python"}
    assert unused._is_judgeable_internal(helper, ())
    assert not unused._is_judgeable_internal({**helper, "is_synthesized": True}, ())
