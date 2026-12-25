"""Unit tests for JVM same-package implicit reference edges."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import networkx as nx

from repowise.core.build_units import BuildUnit, BuildUnitIndex
from repowise.core.ingestion.languages.jvm_same_package import (
    resolve_jvm_same_package_refs,
)
from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.resolvers.jvm_workspace import build_jvm_workspace_index


def _write(repo: Path, rel_path: str, text: str) -> str:
    full = repo / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(text)
    return rel_path


def _setup(repo: Path, files: dict[str, str]):
    """Write *files*, build index + graph with file nodes, return (graph, index, texts)."""
    paths = [_write(repo, rel, text) for rel, text in files.items()]
    ctx = ResolverContext(path_set=set(paths), stem_map={}, graph=nx.DiGraph(), repo_path=repo)
    index = build_jvm_workspace_index(ctx)
    graph = nx.DiGraph()
    for p in paths:
        graph.add_node(p, node_type="file")
    texts = {rel: (repo / rel).read_text() for rel in paths}
    return graph, index, texts


class TestJavaSamePackage:
    def test_sibling_type_reference_produces_edge(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/com/shop/Order.java": "package com.shop;\npublic class Order {}\n",
            "src/com/shop/OrderService.java": (
                "package com.shop;\npublic class OrderService {\n"
                "  Order pending;\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 1
        edge = graph["src/com/shop/OrderService.java"]["src/com/shop/Order.java"]
        assert edge["edge_type"] == "imports"
        assert edge["hint_source"] == "same_package"
        assert edge["imported_names"] == ["Order"]

    def test_self_reference_produces_no_edge(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/com/shop/Order.java": (
                "package com.shop;\npublic class Order {\n"
                "  Order next;\n}\n"
            ),
            "src/com/shop/Other.java": "package com.shop;\npublic class Other {}\n",
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 0

    def test_stdlib_name_produces_no_edge(self, tmp_path: Path) -> None:
        # A sibling declaring a java.lang name must not attract edges:
        # bare ``String`` references are overwhelmingly stdlib.
        graph, index, texts = _setup(tmp_path, {
            "src/com/shop/String.java": "package com.shop;\npublic class String {}\n",
            "src/com/shop/User.java": (
                "package com.shop;\npublic class User {\n"
                "  String name;\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 0

    def test_ambiguous_type_produces_no_edge(self, tmp_path: Path) -> None:
        # Two package files declare ``Config`` — edge to neither.
        graph, index, texts = _setup(tmp_path, {
            "src/com/shop/A.java": "package com.shop;\npublic class A {}\nclass Config {}\n",
            "src/com/shop/B.java": "package com.shop;\npublic class B {}\nclass Config {}\n",
            "src/com/shop/C.java": (
                "package com.shop;\npublic class C {\n  Config cfg;\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 0

    def test_cross_package_name_produces_no_edge(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/com/shop/Order.java": "package com.shop;\npublic class Order {}\n",
            "src/com/billing/Invoice.java": (
                "package com.billing;\npublic class Invoice {\n  Order o;\n}\n"
            ),
            "src/com/billing/Other.java": "package com.billing;\npublic class Other {}\n",
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 0

    def test_explicit_import_shadows_same_package(self, tmp_path: Path) -> None:
        # A imports com.other.Helper explicitly — JVM semantics say the
        # import wins over the same-package Helper, so no sibling edge.
        graph, index, texts = _setup(tmp_path, {
            "src/com/shop/Helper.java": "package com.shop;\npublic class Helper {}\n",
            "src/com/shop/User.java": (
                "package com.shop;\nimport com.other.Helper;\n"
                "public class User {\n  Helper h;\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 0

    def test_existing_import_edge_wins(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/com/shop/Order.java": "package com.shop;\npublic class Order {}\n",
            "src/com/shop/OrderService.java": (
                "package com.shop;\npublic class OrderService {\n  Order o;\n}\n"
            ),
        })
        graph.add_edge(
            "src/com/shop/OrderService.java",
            "src/com/shop/Order.java",
            edge_type="imports",
            imported_names=["Order"],
        )
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 0
        edge = graph["src/com/shop/OrderService.java"]["src/com/shop/Order.java"]
        assert "hint_source" not in edge

    def test_multiple_types_aggregate_on_one_edge(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/com/shop/Models.java": (
                "package com.shop;\npublic class Order {}\nclass Invoice {}\n"
            ),
            "src/com/shop/Service.java": (
                "package com.shop;\npublic class Service {\n"
                "  Order o;\n  Invoice i;\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 1
        edge = graph["src/com/shop/Service.java"]["src/com/shop/Models.java"]
        assert sorted(edge["imported_names"]) == ["Invoice", "Order"]


class TestKotlinSamePackage:
    def test_kotlin_class_and_object_references(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/com/app/Config.kt": "package com.app\n\nobject Config\n",
            "src/com/app/Model.kt": "package com.app\n\nclass Model\n",
            "src/com/app/Service.kt": (
                "package com.app\n\nclass Service {\n"
                "  val cfg = Config\n  val m = Model()\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 2
        assert graph.has_edge("src/com/app/Service.kt", "src/com/app/Config.kt")
        assert graph.has_edge("src/com/app/Service.kt", "src/com/app/Model.kt")

    def test_kotlin_enum_class_resolves(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/com/app/Status.kt": "package com.app\n\nenum class Status { OPEN, DONE }\n",
            "src/com/app/Ticket.kt": (
                "package com.app\n\nclass Ticket {\n  var status: Status = Status.OPEN\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 1
        assert graph.has_edge("src/com/app/Ticket.kt", "src/com/app/Status.kt")

    def test_kotlin_stdlib_names_skipped(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/com/app/Pair.kt": "package com.app\n\nclass Pair\n",
            "src/com/app/Use.kt": (
                "package com.app\n\nclass Use {\n  val p: Pair<Int, Int>? = null\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 0

    def test_kotlin_top_level_function_not_linked(self, tmp_path: Path) -> None:
        # Types only: lowercase top-level callables are out of scope.
        graph, index, texts = _setup(tmp_path, {
            "src/com/app/Helpers.kt": "package com.app\n\nfun formatName(n: String) = n\n",
            "src/com/app/Service.kt": (
                "package com.app\n\nclass Service {\n"
                "  fun run() = formatName(\"x\")\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 0

    def test_cross_language_java_to_kotlin_sibling(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/com/app/Repo.kt": "package com.app\n\nclass Repo\n",
            "src/com/app/Service.java": (
                "package com.app;\npublic class Service {\n  Repo repo;\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 1
        assert graph.has_edge("src/com/app/Service.java", "src/com/app/Repo.kt")


class TestScalaSamePackage:
    def test_scala_sibling_trait_reference(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/main/scala/com/app/Api.scala": "package com.app\n\ntrait Api\n",
            "src/main/scala/com/app/Service.scala": (
                "package com.app\n\nclass Service extends Api\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 1
        assert graph.has_edge(
            "src/main/scala/com/app/Service.scala", "src/main/scala/com/app/Api.scala"
        )

    def test_scala_predef_names_skipped(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/main/scala/com/app/Option.scala": "package com.app\n\nclass Option\n",
            "src/main/scala/com/app/Use.scala": (
                "package com.app\n\nclass Use {\n  val o: Option[Int] = None\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 0

    def test_scala_brace_import_shadows_same_package(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(tmp_path, {
            "src/main/scala/com/app/Helper.scala": "package com.app\n\nclass Helper\n",
            "src/main/scala/com/app/Use.scala": (
                "package com.app\n\nimport com.other.{Helper, Misc}\n\n"
                "class Use {\n  val h = new Helper()\n}\n"
            ),
        })
        added = resolve_jvm_same_package_refs(graph, index, texts)
        assert added == 0


class TestSamePackageComments:
    def test_a_type_named_only_in_a_comment_is_no_reference(self, tmp_path: Path) -> None:
        graph, index, texts = _setup(
            tmp_path,
            {
                "src/com/foo/Order.java": (
                    "package com.foo;\n/** See {@link Invoice}. */\n"
                    'class Order { String url = "http://x"; Money total; } // Invoice\n'
                ),
                "src/com/foo/Invoice.java": "package com.foo;\nclass Invoice {}\n",
                "src/com/foo/Money.java": "package com.foo;\nclass Money {}\n",
            },
        )
        assert resolve_jvm_same_package_refs(graph, index, texts) == 1
        assert graph.has_edge("src/com/foo/Order.java", "src/com/foo/Money.java")


class TestSamePackageBuildUnits:
    """The build-unit rule from issue #6198: a package split across modules
    is one scope to the package index, but the build tool's dependency
    directions still hold — an edge whose declaring module is built on the
    referencing module cannot be real."""

    APP = "app/src/main/kotlin/com/example/HomeScreen.kt"
    COMMON = "common/src/main/kotlin/com/example/BaseScreen.kt"
    FILES: ClassVar[dict[str, str]] = {
        COMMON: (
            "package com.example\n"
            "open class BaseScreen { val first = \"HomeScreen\" }\n"
        ),
        APP: (
            "package com.example\n"
            "class HomeScreen : BaseScreen()\n"
        ),
    }

    @staticmethod
    def _units(app_deps: tuple[str, ...]) -> BuildUnitIndex:
        common = BuildUnit(
            id="gradle::common", ecosystem="gradle", name="common",
            root="common", manifest="settings.gradle.kts", source="gradle",
        )
        app = BuildUnit(
            id="gradle::app", ecosystem="gradle", name="app",
            root="app", manifest="settings.gradle.kts", source="gradle",
            deps=app_deps,
        )
        return BuildUnitIndex(
            units={u.id: u for u in (app, common)},
            file_owners={
                TestSamePackageBuildUnits.APP: ("gradle::app",),
                TestSamePackageBuildUnits.COMMON: ("gradle::common",),
            },
        )

    def test_dependency_direction_drops_reverse_edge(self, tmp_path: Path) -> None:
        # app depends on common: app -> common stays, common -> app (the
        # name in a string) is dropped.
        graph, index, texts = _setup(tmp_path, self.FILES)
        added = resolve_jvm_same_package_refs(
            graph, index, texts, build_units=self._units(("gradle::common",))
        )
        assert added == 1
        assert graph.has_edge(self.APP, self.COMMON)
        assert not graph.has_edge(self.COMMON, self.APP)

    def test_independent_modules_keep_both_edges(self, tmp_path: Path) -> None:
        # Neither module depends on the other: the scope index decides.
        graph, index, texts = _setup(tmp_path, self.FILES)
        added = resolve_jvm_same_package_refs(
            graph, index, texts, build_units=self._units(())
        )
        assert added == 2
        assert graph.has_edge(self.APP, self.COMMON)
        assert graph.has_edge(self.COMMON, self.APP)

    def test_transitive_dependency_drops_reverse_edge(self, tmp_path: Path) -> None:
        # app -> mid -> common: common's file must not link into app's.
        mid = BuildUnit(
            id="gradle::mid", ecosystem="gradle", name="mid",
            root="mid", manifest="settings.gradle.kts", source="gradle",
            deps=("gradle::common",),
        )
        app = BuildUnit(
            id="gradle::app", ecosystem="gradle", name="app",
            root="app", manifest="settings.gradle.kts", source="gradle",
            deps=("gradle::mid",),
        )
        common = BuildUnit(
            id="gradle::common", ecosystem="gradle", name="common",
            root="common", manifest="settings.gradle.kts", source="gradle",
        )
        units = BuildUnitIndex(
            units={u.id: u for u in (app, mid, common)},
            file_owners={self.APP: ("gradle::app",), self.COMMON: ("gradle::common",)},
        )
        graph, index, texts = _setup(tmp_path, self.FILES)
        added = resolve_jvm_same_package_refs(graph, index, texts, build_units=units)
        assert added == 1
        assert graph.has_edge(self.APP, self.COMMON)
        assert not graph.has_edge(self.COMMON, self.APP)

    def test_mutual_dependency_keeps_both_edges(self, tmp_path: Path) -> None:
        # Two units that depend on each other (e.g. main vs test fixtures):
        # the dependency is not one-way, so neither direction is vetoed.
        common = BuildUnit(
            id="gradle::common", ecosystem="gradle", name="common",
            root="common", manifest="settings.gradle.kts", source="gradle",
            deps=("gradle::app",),
        )
        app = BuildUnit(
            id="gradle::app", ecosystem="gradle", name="app",
            root="app", manifest="settings.gradle.kts", source="gradle",
            deps=("gradle::common",),
        )
        units = BuildUnitIndex(
            units={u.id: u for u in (app, common)},
            file_owners={self.APP: ("gradle::app",), self.COMMON: ("gradle::common",)},
        )
        graph, index, texts = _setup(tmp_path, self.FILES)
        added = resolve_jvm_same_package_refs(graph, index, texts, build_units=units)
        assert added == 2
        assert graph.has_edge(self.APP, self.COMMON)
        assert graph.has_edge(self.COMMON, self.APP)

    def test_shared_declaring_file_keeps_edge(self, tmp_path: Path) -> None:
        # The declaring file is shared by common and app (e.g. overlapping
        # source roots) and app depends on common: the edge inside common
        # is real and must stay — the veto only applies to one-way deps.
        app = BuildUnit(
            id="gradle::app", ecosystem="gradle", name="app",
            root="app", manifest="settings.gradle.kts", source="gradle",
            deps=("gradle::common",),
        )
        common = BuildUnit(
            id="gradle::common", ecosystem="gradle", name="common",
            root="common", manifest="settings.gradle.kts", source="gradle",
        )
        units = BuildUnitIndex(
            units={u.id: u for u in (app, common)},
            file_owners={
                self.APP: ("gradle::common",),
                self.COMMON: ("gradle::common", "gradle::app"),
            },
        )
        graph, index, texts = _setup(tmp_path, self.FILES)
        added = resolve_jvm_same_package_refs(graph, index, texts, build_units=units)
        assert added == 2
        assert graph.has_edge(self.APP, self.COMMON)
        assert graph.has_edge(self.COMMON, self.APP)

    def test_referencing_unit_reaches_declaring_owner_keeps_edge(self, tmp_path: Path) -> None:
        # F is owned by a and b, G sits in x, x depends on a and b
        # depends on x: b can see x, so the edge from F to G stays even
        # though b (a declaring owner) is downstream of x.
        a = BuildUnit(
            id="gradle::a", ecosystem="gradle", name="a",
            root="a", manifest="settings.gradle.kts", source="gradle",
        )
        b = BuildUnit(
            id="gradle::b", ecosystem="gradle", name="b",
            root="b", manifest="settings.gradle.kts", source="gradle",
            deps=("gradle::x",),
        )
        x = BuildUnit(
            id="gradle::x", ecosystem="gradle", name="x",
            root="x", manifest="settings.gradle.kts", source="gradle",
            deps=("gradle::a",),
        )
        units = BuildUnitIndex(
            units={u.id: u for u in (a, b, x)},
            file_owners={
                self.APP: ("gradle::a", "gradle::b"),
                self.COMMON: ("gradle::x",),
            },
        )
        graph, index, texts = _setup(tmp_path, self.FILES)
        added = resolve_jvm_same_package_refs(graph, index, texts, build_units=units)
        assert added == 2
        assert graph.has_edge(self.COMMON, self.APP)
        assert graph.has_edge(self.APP, self.COMMON)

    def test_file_without_unit_keeps_edges(self, tmp_path: Path) -> None:
        # No file_owners rows: every candidate edge is kept, as before.
        units = BuildUnitIndex(
            units={"gradle::common": BuildUnit(
                id="gradle::common", ecosystem="gradle", name="common",
                root="common", manifest="settings.gradle.kts", source="gradle",
            )},
            file_owners={},
        )
        graph, index, texts = _setup(tmp_path, self.FILES)
        added = resolve_jvm_same_package_refs(graph, index, texts, build_units=units)
        assert added == 2


class TestTypeDeclaredInTwoSourceRoots:
    """One compilation holds one type of a name, so a twin is in another root."""

    _DOCS = "docs/src/main"

    def _twins(self, tmp_path: Path, extra: dict[str, str] | None = None):
        files = {
            f"{self._DOCS}/java/a/Repo.java": "package a;\npublic class Repo {}\n",
            f"{self._DOCS}/kotlin/a/Repo.kt": "package a\nclass Repo\n",
            f"{self._DOCS}/java/a/Tests.java": "package a;\nclass Tests {\n  Repo repo;\n}\n",
            f"{self._DOCS}/kotlin/a/Tests.kt": "package a\nclass Tests(val repo: Repo)\n",
            **(extra or {}),
        }
        graph, index, texts = _setup(tmp_path, files)
        resolve_jvm_same_package_refs(graph, index, texts)
        return graph

    def test_each_file_means_the_twin_in_its_own_source_root(self, tmp_path: Path) -> None:
        graph = self._twins(tmp_path)
        assert graph.has_edge(f"{self._DOCS}/java/a/Tests.java", f"{self._DOCS}/java/a/Repo.java")
        assert graph.has_edge(f"{self._DOCS}/kotlin/a/Tests.kt", f"{self._DOCS}/kotlin/a/Repo.kt")
        assert not graph.has_edge(f"{self._DOCS}/java/a/Tests.java", f"{self._DOCS}/kotlin/a/Repo.kt")

    def test_a_file_in_neither_root_of_its_module_links_to_neither(self, tmp_path: Path) -> None:
        user = "docs/src/test/java/a/UseTest.java"
        graph = self._twins(tmp_path, {user: "package a;\nclass UseTest {\n  Repo repo;\n}\n"})
        assert not any(graph.has_edge(user, t) for t in graph.nodes if str(t).endswith(("Repo.java", "Repo.kt")))

    def test_a_file_in_another_module_means_its_own_modules_twin(self, tmp_path: Path) -> None:
        files = {
            "app/src/main/java/a/Repo.java": "package a;\npublic class Repo {}\n",
            "lib/src/main/java/a/Repo.java": "package a;\npublic class Repo {}\n",
            "app/src/test/java/a/RepoTest.java": "package a;\nclass RepoTest {\n  Repo repo;\n}\n",
        }
        graph, index, texts = _setup(tmp_path, files)
        resolve_jvm_same_package_refs(graph, index, texts)
        assert graph.has_edge("app/src/test/java/a/RepoTest.java", "app/src/main/java/a/Repo.java")
        assert not graph.has_edge("app/src/test/java/a/RepoTest.java", "lib/src/main/java/a/Repo.java")

    def test_the_root_module_means_its_own_twin(self, tmp_path: Path) -> None:
        files = {
            "src/main/java/a/Repo.java": "package a;\npublic class Repo {}\n",
            "lib/src/main/java/a/Repo.java": "package a;\npublic class Repo {}\n",
            "src/test/java/a/RepoTest.java": "package a;\nclass RepoTest {\n  Repo repo;\n}\n",
        }
        graph, index, texts = _setup(tmp_path, files)
        resolve_jvm_same_package_refs(graph, index, texts)
        assert graph.has_edge("src/test/java/a/RepoTest.java", "src/main/java/a/Repo.java")
        assert not graph.has_edge("src/test/java/a/RepoTest.java", "lib/src/main/java/a/Repo.java")
