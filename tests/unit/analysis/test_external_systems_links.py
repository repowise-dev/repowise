"""Building declaration-to-node links from plain records, with no database.

The folds took links as given; only the persistence layer knew how to build
one. These pin the matcher's precedence and its ambiguity refusal, and prove a
consumer holding nothing but declarations and graph nodes can reach the same
folds the server does.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

from repowise.core.analysis.external_systems import (
    ExternalSystemLink,
    build_declaration_index,
    build_declaration_links,
    build_importing_files,
    build_package_summary,
    build_relationship_graph,
    declaration_name_candidates,
    resolve_declaration,
)


@dataclass
class _Declaration:
    """Stub mirroring the ExternalSystem columns the matcher reads."""

    name: str
    ecosystem: str = "npm"
    declared_in: str = "package.json"


@dataclass
class _Node:
    """Stub mirroring the GraphNode columns the matcher reads."""

    node_id: str


def _links(declarations, nodes) -> list[tuple[str, str, str]]:
    built = build_declaration_links(declarations, nodes)
    return [(link.node_id, link.ecosystem, link.name) for link in built]


# --- candidate precedence -------------------------------------------------


def test_candidates_lead_with_the_whole_name() -> None:
    assert declaration_name_candidates("react")[0] == "react"


def test_scoped_npm_subpath_falls_back_to_the_package() -> None:
    assert declaration_name_candidates("@scope/pkg/sub") == (
        "@scope/pkg/sub",
        "@scope/pkg",
        "@scope",
    )


def test_rust_and_python_paths_fall_back_to_their_root() -> None:
    assert declaration_name_candidates("serde::de") == ("serde::de", "serde")
    assert declaration_name_candidates("pkg.sub.mod") == ("pkg.sub.mod", "pkg.sub", "pkg")


def test_candidates_are_deduplicated() -> None:
    # The scoped rule and the whole name both yield "@scope/pkg"; it appears once.
    assert declaration_name_candidates("@scope/pkg") == ("@scope/pkg", "@scope")


# --- resolution -----------------------------------------------------------


def test_exact_and_prefix_nodes_resolve_to_the_declaration() -> None:
    declarations = [_Declaration("react"), _Declaration("serde", ecosystem="cargo")]
    nodes = [
        _Node("external:react"),
        _Node("external:react/jsx-runtime"),
        _Node("external:serde::de"),
    ]

    assert _links(declarations, nodes) == [
        ("external:react", "npm", "react"),
        ("external:react/jsx-runtime", "npm", "react"),
        ("external:serde::de", "cargo", "serde"),
    ]


def test_a_name_two_ecosystems_declare_stays_unlinked() -> None:
    declarations = [_Declaration("dup", ecosystem="npm"), _Declaration("dup", ecosystem="pypi")]

    assert _links(declarations, [_Node("external:dup")]) == []


def test_an_ecosystem_qualified_node_resolves_through_the_ambiguity() -> None:
    declarations = [_Declaration("dup", ecosystem="npm"), _Declaration("dup", ecosystem="pypi")]

    assert _links(declarations, [_Node("external:npm:dup")]) == [("external:npm:dup", "npm", "dup")]


def test_an_ambiguous_candidate_refuses_rather_than_falling_through() -> None:
    # ``a/z`` has candidates itself and ``a``. ``a`` is ambiguous, and
    # matching it returns the refusal instead of resolving the collision.
    declarations = [
        _Declaration("a", ecosystem="npm"),
        _Declaration("a", ecosystem="pypi"),
        _Declaration("a/b/c", ecosystem="npm"),
    ]

    assert _links(declarations, [_Node("external:a/b/c")]) == [("external:a/b/c", "npm", "a/b/c")]
    assert _links(declarations, [_Node("external:a/z")]) == []


def test_only_a_scoped_npm_name_keeps_a_two_segment_fallback() -> None:
    declarations = [_Declaration("@scope/pkg")]

    assert _links(declarations, [_Node("external:@scope/pkg/sub")]) == [
        ("external:@scope/pkg/sub", "npm", "@scope/pkg")
    ]


def test_undeclared_and_non_external_nodes_are_omitted() -> None:
    declarations = [_Declaration("react")]
    nodes = [_Node("external:unknown"), _Node("file:src/index.ts"), _Node("")]

    assert _links(declarations, nodes) == []


def test_node_order_is_preserved() -> None:
    declarations = [_Declaration("react"), _Declaration("vue")]
    nodes = [_Node("external:vue"), _Node("external:react")]

    assert [node_id for node_id, _, _ in _links(declarations, nodes)] == [
        "external:vue",
        "external:react",
    ]


def test_a_declaration_without_a_name_is_skipped() -> None:
    assert build_declaration_index([_Declaration("")]) == {}


def test_resolve_declaration_reports_the_identity_not_a_link() -> None:
    index = build_declaration_index([_Declaration("react")])

    assert resolve_declaration("external:react", index) == ("npm", "react")
    assert resolve_declaration("file:x", index) is None


# --- record shapes --------------------------------------------------------


def test_plain_dicts_link_the_same_as_objects() -> None:
    declarations = [_Declaration("react"), _Declaration("serde", ecosystem="cargo")]
    nodes = [_Node("external:react/jsx-runtime"), _Node("external:serde::de")]
    as_dicts = [
        {"name": d.name, "ecosystem": d.ecosystem, "declared_in": d.declared_in}
        for d in declarations
    ]

    assert build_declaration_links(as_dicts, [{"node_id": n.node_id} for n in nodes]) == (
        build_declaration_links(declarations, nodes)
    )


def test_links_are_the_record_shape_the_folds_consume() -> None:
    link = ExternalSystemLink(node_id="external:react", ecosystem="npm", name="react")

    assert link.as_dict() == {"node_id": "external:react", "ecosystem": "npm", "name": "react"}


def test_a_consumer_folds_a_summary_from_declarations_and_nodes_alone() -> None:
    """The seam's point: no session, no link table, same fold the server runs."""
    declarations = [_Declaration("react"), _Declaration("jest")]
    nodes = [_Node("external:react"), _Node("external:react/jsx-runtime")]
    edges = [
        {"source_path": "src/app.tsx", "target_node_id": "external:react"},
        {"source_path": "src/ui.tsx", "target_node_id": "external:react/jsx-runtime"},
    ]

    links = build_declaration_links(declarations, nodes)
    summary = build_package_summary(declarations, links, edges)

    assert summary.total_packages == 2
    react = next(entry for entry in summary.items if entry.name == "react")
    assert react.importing_file_count == 2


def test_one_package_declared_twice_in_one_ecosystem_stays_resolvable() -> None:
    """The ambiguity rule must not fire on a monorepo's repeated manifest."""
    declarations = [
        _Declaration("react", declared_in="a/package.json"),
        _Declaration("react", declared_in="b/package.json"),
    ]

    assert _links(declarations, [_Node("external:react")]) == [("external:react", "npm", "react")]


def test_a_declaration_without_an_ecosystem_still_collides() -> None:
    declarations = [_Declaration("http", ecosystem=""), _Declaration("http", ecosystem="pub")]

    assert _links(declarations, [_Node("external:http")]) == []


def test_attribute_rows_link_the_same_as_dataclasses() -> None:
    """The third record shape the fold adapter claims: a plain attribute row."""
    declarations = [_Declaration("react")]
    nodes = [_Node("external:react")]
    rows = [SimpleNamespace(name="react", ecosystem="npm", declared_in="package.json")]

    assert build_declaration_links(rows, [SimpleNamespace(node_id="external:react")]) == (
        build_declaration_links(declarations, nodes)
    )


def test_the_relationship_folds_run_on_links_built_without_a_database() -> None:
    declarations = [_Declaration("react")]
    nodes = [_Node("external:react")]
    edges = [
        {"source_path": "src/app.tsx", "target_node_id": "external:react", "community_id": 1},
        {"source_path": "src/ui.tsx", "target_node_id": "external:react", "community_id": 1},
    ]
    links = build_declaration_links(declarations, nodes)

    graph = build_relationship_graph(declarations, links, edges, "npm:react")
    assert graph is not None
    assert graph.nodes

    files = build_importing_files(declarations, links, edges, "npm:react", "community:1")
    assert files is not None
    assert files.total == 2


def test_the_sql_link_map_resolves_the_same_nodes_as_the_plain_record_path() -> None:
    """The two paths share the index; this pins that they still agree.

    The CRUD writer resolves a node to a row id and this module resolves it to
    an identity, so only equality of the *linked set* is comparable — which is
    exactly what would diverge if one copy of the rule drifted.
    """
    from repowise.core.persistence.crud.external_systems import build_external_system_link_map

    systems = [
        {"name": "react", "ecosystem": "npm", "declared_in": "package.json"},
        {"name": "serde", "ecosystem": "cargo", "declared_in": "Cargo.toml"},
        {"name": "dup", "ecosystem": "npm", "declared_in": "package.json"},
        {"name": "dup", "ecosystem": "pypi", "declared_in": "pyproject.toml"},
        {"name": "@scope/pkg", "ecosystem": "npm", "declared_in": "package.json"},
    ]
    id_map = {(s["name"], s["declared_in"]): index for index, s in enumerate(systems, start=1)}
    node_ids = [
        "external:react",
        "external:react/jsx-runtime",
        "external:serde::de",
        "external:dup",
        "external:npm:dup",
        "external:@scope/pkg/sub",
        "external:unknown",
    ]

    name_to_id = build_external_system_link_map(systems, id_map)
    sql_linked = {
        node_id
        for node_id in node_ids
        if next(
            (
                name_to_id[name]
                for name in declaration_name_candidates(node_id.removeprefix("external:"))
                if name in name_to_id
            ),
            None,
        )
        is not None
    }
    plain_linked = {
        link.node_id
        for link in build_declaration_links(systems, [{"node_id": node_id} for node_id in node_ids])
    }

    assert sql_linked == plain_linked


# --- JVM package -> group:artifact ------------------------------------------


def test_java_import_resolves_to_the_declared_maven_coordinate() -> None:
    declarations = [
        _Declaration("com.google.guava:guava", ecosystem="maven", declared_in="pom.xml")
    ]
    nodes = [_Node("external:com.google.common.collect"), _Node("external:com.google.common")]

    assert _links(declarations, nodes) == [
        ("external:com.google.common.collect", "maven", "com.google.guava:guava"),
        ("external:com.google.common", "maven", "com.google.guava:guava"),
    ]


def test_longest_package_prefix_wins() -> None:
    declarations = [
        _Declaration("junit:junit", ecosystem="maven", declared_in="pom.xml"),
        _Declaration(
            "org.junit.jupiter:junit-jupiter-api", ecosystem="maven", declared_in="pom.xml"
        ),
    ]
    nodes = [_Node("external:org.junit.Test"), _Node("external:org.junit.jupiter.api.Test")]

    assert _links(declarations, nodes) == [
        ("external:org.junit.Test", "maven", "junit:junit"),
        ("external:org.junit.jupiter.api.Test", "maven", "org.junit.jupiter:junit-jupiter-api"),
    ]


def test_prefix_match_is_on_whole_segments() -> None:
    declarations = [_Declaration("junit:junit", ecosystem="maven", declared_in="pom.xml")]

    assert _links(declarations, [_Node("external:org.junitx.Foo")]) == []


def test_unknown_java_import_stays_unlinked() -> None:
    declarations = [
        _Declaration("com.google.guava:guava", ecosystem="maven", declared_in="pom.xml")
    ]

    assert _links(declarations, [_Node("external:com.acme.internal.Widget")]) == []


def test_known_import_without_a_declaration_stays_unlinked() -> None:
    # No groupId-prefix guessing: the table only offers a name the manifest declares.
    declarations = [
        _Declaration("com.google.other:thing", ecosystem="maven", declared_in="pom.xml")
    ]

    assert _links(declarations, [_Node("external:com.google.common.collect")]) == []


def test_jvm_candidates_do_not_disturb_other_ecosystems() -> None:
    assert declaration_name_candidates("requests.adapters") == ("requests.adapters", "requests")
    declarations = [_Declaration("requests", ecosystem="pypi", declared_in="requirements.txt")]

    assert _links(declarations, [_Node("external:requests.adapters")]) == [
        ("external:requests.adapters", "pypi", "requests")
    ]


def test_guava_subpackages_shipped_in_other_artifacts_are_not_linked_to_guava() -> None:
    declarations = [
        _Declaration("com.google.guava:guava", ecosystem="maven", declared_in="pom.xml"),
        _Declaration("com.google.guava:guava-testlib", ecosystem="maven", declared_in="pom.xml"),
        _Declaration("com.google.truth:truth", ecosystem="maven", declared_in="pom.xml"),
    ]
    nodes = [
        _Node("external:com.google.common.base.Splitter"),
        _Node("external:com.google.common.truth.Truth.assertThat"),
        _Node("external:com.google.common.testing.EqualsTester"),
        _Node("external:com.google.common.collect.testing.features.Feature"),
    ]

    assert _links(declarations, nodes) == [
        ("external:com.google.common.base.Splitter", "maven", "com.google.guava:guava"),
        ("external:com.google.common.truth.Truth.assertThat", "maven", "com.google.truth:truth"),
        (
            "external:com.google.common.testing.EqualsTester",
            "maven",
            "com.google.guava:guava-testlib",
        ),
        (
            "external:com.google.common.collect.testing.features.Feature",
            "maven",
            "com.google.guava:guava-testlib",
        ),
    ]


def test_a_fenced_prefix_stays_unlinked_even_when_a_shorter_prefix_is_declared() -> None:
    declarations = [
        _Declaration("com.google.code.gson:gson", ecosystem="maven", declared_in="pom.xml")
    ]
    nodes = [
        _Node("external:com.google.gson.Gson"),
        _Node("external:com.google.gson.protobuf.ProtoTypeAdapter"),
        _Node("external:com.google.gson.protobuf2.TestAllTypesProto2"),
    ]

    assert _links(declarations, nodes) == [
        ("external:com.google.gson.Gson", "maven", "com.google.code.gson:gson")
    ]


def test_protobuf_util_resolves_to_declared_util_artifact() -> None:
    declarations = [
        _Declaration(
            "com.google.protobuf:protobuf-java",
            ecosystem="maven",
            declared_in="pom.xml",
        ),
        _Declaration(
            "com.google.protobuf:protobuf-java-util",
            ecosystem="maven",
            declared_in="pom.xml",
        ),
    ]
    nodes = [_Node("external:com.google.protobuf.util.JsonFormat")]

    assert _links(declarations, nodes) == [
        (
            "external:com.google.protobuf.util.JsonFormat",
            "maven",
            "com.google.protobuf:protobuf-java-util",
        )
    ]


def test_junit_platform_is_not_linked_to_junit4() -> None:
    declarations = [
        _Declaration("junit:junit", ecosystem="maven", declared_in="pom.xml"),
    ]
    nodes = [
        _Node("external:org.junit.Test"),
        _Node("external:org.junit.platform.launcher.Launcher"),
        _Node("external:org.junit.platform.commons.util.ReflectionUtils"),
    ]

    assert _links(declarations, nodes) == [
        ("external:org.junit.Test", "maven", "junit:junit"),
    ]


# --- Go module paths ------------------------------------------------------


def test_go_package_resolves_to_its_module_longest_prefix_first() -> None:
    declarations = [
        _Declaration("google.golang.org/protobuf", ecosystem="go", declared_in="go.mod"),
        _Declaration("github.com/go-kratos/kratos/v2", ecosystem="go", declared_in="go.mod"),
        _Declaration("github.com/go-kratos/kratos", ecosystem="go", declared_in="go.mod"),
    ]
    nodes = [
        _Node("external:google.golang.org/protobuf/encoding/protojson"),
        _Node("external:github.com/go-kratos/kratos/v2/transport/http"),
        _Node("external:github.com/go-kratos/kratos/log"),
    ]

    assert _links(declarations, nodes) == [
        (
            "external:google.golang.org/protobuf/encoding/protojson",
            "go",
            "google.golang.org/protobuf",
        ),
        (
            "external:github.com/go-kratos/kratos/v2/transport/http",
            "go",
            "github.com/go-kratos/kratos/v2",
        ),
        ("external:github.com/go-kratos/kratos/log", "go", "github.com/go-kratos/kratos"),
    ]


def test_a_go_major_version_path_never_links_to_the_module_without_it() -> None:
    declarations = [_Declaration("github.com/go-redis/redis", ecosystem="go", declared_in="go.mod")]

    assert _links(declarations, [_Node("external:github.com/go-redis/redis/v8/internal")]) == []
    assert "github.com/go-redis/redis" not in declaration_name_candidates(
        "github.com/go-redis/redis/v8"
    )


def test_a_v1_or_api_version_directory_is_an_ordinary_package() -> None:
    declarations = [
        _Declaration("k8s.io/api", ecosystem="go", declared_in="go.mod"),
        _Declaration("google.golang.org/api", ecosystem="go", declared_in="go.mod"),
    ]
    nodes = [_Node("external:k8s.io/api/core/v1"), _Node("external:google.golang.org/api/drive/v3")]

    assert _links(declarations, nodes) == [
        ("external:k8s.io/api/core/v1", "go", "k8s.io/api"),
        ("external:google.golang.org/api/drive/v3", "go", "google.golang.org/api"),
    ]


# --- PyPI import names ----------------------------------------------------


def _pypi(name: str) -> _Declaration:
    return _Declaration(name, ecosystem="pypi", declared_in="requirements.txt")


def test_a_pypi_distribution_links_from_the_module_it_is_imported_under() -> None:
    declarations = [
        _pypi("Pillow"),
        _pypi("djangorestframework"),
        _pypi("Django"),
        _pypi("protobuf"),
    ]
    nodes = [
        _Node("external:PIL"),
        _Node("external:rest_framework.serializers"),
        _Node("external:django.db.models"),
        _Node("external:google.protobuf.json_format"),
    ]

    assert _links(declarations, nodes) == [
        ("external:PIL", "pypi", "Pillow"),
        ("external:rest_framework.serializers", "pypi", "djangorestframework"),
        ("external:django.db.models", "pypi", "Django"),
        ("external:google.protobuf.json_format", "pypi", "protobuf"),
    ]


def test_a_hyphenated_distribution_links_from_its_underscored_module() -> None:
    assert _links([_pypi("typing-extensions")], [_Node("external:typing_extensions")]) == [
        ("external:typing_extensions", "pypi", "typing-extensions")
    ]


def test_import_names_are_offered_only_for_pypi_declarations() -> None:
    assert _links([_Declaration("Pillow", ecosystem="npm")], [_Node("external:PIL")]) == []


def _cargo(name: str) -> _Declaration:
    return _Declaration(name, ecosystem="cargo", declared_in="Cargo.toml")


def test_a_hyphenated_crate_links_from_its_underscored_import_name() -> None:
    # Cargo imports ``async-trait`` as ``async_trait``.
    assert _links(
        [_cargo("async-trait"), _cargo("serde")],
        [_Node("external:async_trait::async_trait"), _Node("external:serde::Serialize")],
    ) == [
        ("external:async_trait::async_trait", "cargo", "async-trait"),
        ("external:serde::Serialize", "cargo", "serde"),
    ]


def test_a_declared_name_outranks_a_crates_import_name() -> None:
    # A crate that really is named ``foo_bar`` keeps the name, in either order.
    for declarations in (
        [_cargo("foo-bar"), _cargo("foo_bar")],
        [_cargo("foo_bar"), _cargo("foo-bar")],
    ):
        assert _links(declarations, [_Node("external:foo_bar::x")]) == [
            ("external:foo_bar::x", "cargo", "foo_bar")
        ]


def test_a_distributions_import_name_outranks_a_crates() -> None:
    # A pyo3 project can declare ``foo-bar`` in both Cargo.toml and requirements;
    # the PyPI link it had before crates got import names stays, in either order.
    for declarations in (
        [_cargo("foo-bar"), _pypi("foo-bar")],
        [_pypi("foo-bar"), _cargo("foo-bar")],
    ):
        assert _links(declarations, [_Node("external:foo_bar")]) == [
            ("external:foo_bar", "pypi", "foo-bar")
        ]


def test_a_declared_name_outranks_another_distributions_import_name() -> None:
    # An npm ``yaml`` keeps its link beside a PyPI ``PyYAML``, in either order.
    for declarations in (
        [_pypi("PyYAML"), _Declaration("yaml", ecosystem="npm")],
        [_Declaration("yaml", ecosystem="npm"), _pypi("PyYAML")],
    ):
        assert _links(declarations, [_Node("external:yaml")]) == [("external:yaml", "npm", "yaml")]
    assert _links(
        [_pypi("PyYAML"), _Declaration("yaml", ecosystem="npm")], [_Node("external:PyYAML")]
    ) == [("external:PyYAML", "pypi", "PyYAML")]


def test_a_scoped_npm_subpath_still_resolves_to_its_package() -> None:
    declarations = [_Declaration("@scope/pkg")]

    assert _links(declarations, [_Node("external:@scope/pkg/a/b")]) == [
        ("external:@scope/pkg/a/b", "npm", "@scope/pkg")
    ]


def test_spring_web_subpackages_link_to_the_artifact_that_ships_them() -> None:
    artifacts = ("spring-web", "spring-webflux", "spring-websocket")
    declarations = [
        _Declaration(f"org.springframework:{name}", ecosystem="maven", declared_in="pom.xml")
        for name in artifacts
    ]
    nodes = [
        _Node("external:org.springframework.web.client.RestTemplate"),
        _Node("external:org.springframework.web.reactive.function.client.WebClient"),
        _Node("external:org.springframework.web.socket.WebSocketHandler"),
    ]

    assert [name for _, _, name in _links(declarations, nodes)] == [
        f"org.springframework:{name}" for name in artifacts
    ]
