"""The overview's system map: structure picks it, code compiles it."""

from __future__ import annotations

import re

import pytest

from repowise.core.build_units.services import RepoServices
from repowise.core.generation.architecture_map import MAX_NODES, _units, build_system_map
from repowise.core.generation.architecture_mermaid import (
    HEADING,
    apply_names,
    compile_mermaid,
    embed_system_map,
    split_names,
    system_map_section,
)
from tests.unit._build_units import services_at


def _monorepo(extra_packages: int = 0):
    """A generic web app: a frontend and a CLI in front of an API over a core library."""
    files = {
        "apps/web/src/page.ts": "typescript",
        "apps/web/src/client.ts": "typescript",
        "apps/cli/src/tool/main.py": "python",
        "services/api/src/api/app.py": "python",
        "services/api/src/api/routes.py": "python",
        "libs/core/src/core/engine.py": "python",
        "libs/core/src/core/store.py": "python",
        "libs/core/src/core/model.py": "python",
        "libs/shared/src/index.ts": "typescript",
    }
    manifests = [
        "apps/web/package.json",
        "apps/cli/pyproject.toml",
        "services/api/pyproject.toml",
        "libs/core/pyproject.toml",
        "libs/shared/package.json",
    ]
    edges = [
        ("apps/web/src/page.ts", "libs/shared/src/index.ts", "imports"),
        ("apps/web/src/page.ts", "apps/web/src/client.ts", "imports"),
        ("apps/cli/src/tool/main.py", "libs/core/src/core/engine.py", "imports"),
        ("services/api/src/api/routes.py", "libs/core/src/core/engine.py", "imports"),
        ("services/api/src/api/routes.py", "libs/core/src/core/model.py", "calls"),
        ("libs/core/src/core/store.py", "external:dbdriver", "imports"),
    ]
    for i in range(extra_packages):
        files[f"libs/extra{i}/src/mod.py"] = "python"
        manifests.append(f"libs/extra{i}/pyproject.toml")
        edges.append((f"libs/extra{i}/src/mod.py", "libs/core/src/core/model.py", "imports"))
    return build_system_map(
        files,
        edges,
        repo_name="demo",
        services=services_at(manifests),
        package_names={"libs/core": "demo-core"},
        entry_points=["apps/cli/src/tool/main.py", "services/api/src/api/app.py"],
        route_files=["services/api/src/api/routes.py"],
        stores={"external:dbdriver": "dbdriver"},
        http_links=[("apps/web/src/client.ts", "services/api/src/api/routes.py")],
        pages=[
            (
                "libs/core/src/core",
                {
                    "libs/core/src/core/engine.py",
                    "libs/core/src/core/store.py",
                    "libs/core/src/core/model.py",
                },
            ),
            ("apps/web", set()),
        ],
    )


_NODE_DEF = re.compile(r"^([A-Za-z_]\w*)[\[(]")
_EDGE = re.compile(r'^([A-Za-z_]\w*) (?:-->|==>)\|"[^"|]*"\| ([A-Za-z_]\w*)$')


def _compiler_problems(body: str) -> list[str]:
    """What a compiler bug would break: every edge, click and class names something defined."""
    lines = [line.strip() for line in body.split("\n")[1:] if line.strip()]
    nodes, classes, refs, used, depth = set(), set(), [], set(), 0
    problems = []
    for text in lines:
        if text.count('"') % 2:
            problems.append(f"unbalanced quote: {text}")
        used.update(re.findall(r":::(\w+)$", text))
        if text.startswith("subgraph "):
            depth += 1
        elif text == "end":
            depth -= 1
        elif text.startswith("classDef "):
            classes.add(text.split()[1])
        elif text.startswith("click "):
            refs.append(text.split()[1])
        elif text.startswith("direction "):
            continue
        elif m := _EDGE.match(text):
            refs += [m.group(1), m.group(2)]
        elif m := _NODE_DEF.match(text):
            nodes.add(m.group(1))
        else:
            problems.append(f"unrecognised line: {text}")
    if depth:
        problems.append("unclosed subgraph")
    problems += [f"undefined node: {r}" for r in refs if r not in nodes]
    problems += [f"undefined class: {c}" for c in sorted(used - classes)]
    return problems


def _tier_of(system_map):
    return {n.path or n.id: n.tier for n in system_map.nodes}


def test_mermaid_escapes_hash_for_csharp_and_fsharp_labels():
    """``#`` becomes Mermaid's ``#35;`` entity while ``C++`` and entity-like strings stay safe."""
    from repowise.core.generation.architecture_map import MapNode, SystemMap

    smap = SystemMap(
        nodes=(
            MapNode(id="n_cs", tier="surface", name="Web", path="src/Web", role="2 C# files"),
            MapNode(id="n_fs", tier="engine", name="Core", path="src/Core", role="1 F# file"),
            MapNode(id="n_cpp", tier="engine", name="Native", path="src/Native", role="3 C++ files"),
            MapNode(id="n_ent", tier="shared", name="a#35;b", path="src/Ent", role="1 Python file"),
        ),
        edges=(),
    )
    body = compile_mermaid(smap)
    assert "2 C#35; files" in body
    assert "1 F#35; file" in body
    assert "3 C++ files" in body
    assert "a#35;35b" in body
    assert _compiler_problems(body) == []


class TestStructure:
    def test_tiers_follow_how_each_part_is_entered(self):
        tiers = _tier_of(_monorepo())
        assert tiers["services/api"] == "service"  # api entry point, HTTP route
        assert tiers["apps/web"] == "surface"  # HTTP caller, nothing imports it
        assert tiers["apps/cli"] == "surface"  # CLI entry point
        assert tiers["libs/core"] == "engine"
        assert tiers["n_store"] == "store"
        # One person for every human way in, one box per calling program.
        assert {"n_actor_user", "n_actor_api"} <= set(tiers)
        assert "n_actor_cli" not in tiers

    def test_runtime_and_store_edges_are_drawn(self):
        verbs = {(e.source, e.target): e.verb for e in _monorepo().edges}
        assert verbs[("n_apps_web", "n_services_api")] == "calls over HTTP"
        assert verbs[("n_libs_core", "n_store")] == "reads and writes"
        assert verbs[("n_actor_user", "n_apps_cli")] == "runs"
        assert verbs[("n_actor_user", "n_apps_web")] == "uses"
        assert verbs[("n_services_api", "n_libs_core")] == "calls"

    def test_node_cap_counts_omitted_parts(self):
        sm = _monorepo(extra_packages=12)
        assert len(sm.nodes) <= MAX_NODES
        assert sm.omitted
        assert all(name for name in sm.omitted)

    def test_production_only_map_keeps_its_boxes(self):
        """No part holds a large share here: the ways in and largest parts rank as before."""
        sm = _monorepo(extra_packages=12)
        assert [n.id for n in sm.nodes] == [
            "n_actor_user",
            "n_actor_api",
            "n_apps_web",
            "n_apps_cli",
            "n_libs_extra0",
            "n_libs_extra1",
            "n_libs_extra10",
            "n_libs_extra11",
            "n_services_api",
            "n_libs_core",
            "n_store",
        ]

    def test_many_small_routed_apps_never_crowd_out_the_main_package(self):
        """A large JS monorepo ships one big package beside dozens of small routed apps.

        Every app is entered through its pages, so each ranked as a way in ahead
        of the main package, and the map drew a dozen fixture apps and no product.
        """
        files = {f"packages/next/src/server/m{i}.ts": "typescript" for i in range(40)}
        files["packages/create-app/index.ts"] = "typescript"
        manifests = ["packages/next/package.json", "packages/create-app/package.json"]
        for i in range(12):
            for name in ("page", "layout"):
                files[f"evals/evals/agent-{i:03}/app/{name}.tsx"] = "typescript"
            manifests.append(f"evals/evals/agent-{i:03}/package.json")
        edges = [("packages/create-app/index.ts", "packages/next/src/server/m0.ts", "imports")]
        sm = build_system_map(
            files,
            edges,
            repo_name="next.js",
            services=services_at(manifests),
            entry_points=["packages/create-app/index.ts"],
        )
        paths = {n.path for n in sm.nodes if n.path}
        assert "packages/next" in paths
        assert len(sm.nodes) <= MAX_NODES

    def test_heavy_edge_is_drawn_thick_and_the_rest_are_capped(self):
        files = {f"p{i}/m.py": "python" for i in range(8)}
        files.update({f"p0/x{k}.py": "python" for k in range(60)})
        manifests = [f"p{i}/pyproject.toml" for i in range(8)]
        edges = [
            (f"p{i}/m.py", f"p{j}/m.py", "imports")
            for i in range(8)
            for j in range(i + 1, 8)
        ]
        edges += [(f"p0/x{k}.py", "p1/m.py", "imports") for k in range(60)]
        sm = build_system_map(files, edges, repo_name="demo", services=services_at(manifests))
        assert [(e.source, e.target) for e in sm.edges if e.heavy] == [("n_p0", "n_p1")]
        dependency_edges = [e for e in sm.edges if not e.source.startswith("n_actor_")]
        assert len(dependency_edges) <= 10

    def test_single_package_is_opened_up(self):
        files = {f"src/pkg/{n}.py": "python" for n in ("app", "cli", "helpers", "models")}
        files["src/pkg/sub/a.py"] = "python"
        edges = [
            ("src/pkg/cli.py", "src/pkg/app.py", "imports"),
            ("src/pkg/app.py", "src/pkg/helpers.py", "imports"),
            ("src/pkg/app.py", "src/pkg/sub/a.py", "imports"),
            ("src/pkg/models.py", "src/pkg/helpers.py", "imports"),
        ]
        sm = build_system_map(
            files,
            edges,
            repo_name="pkg",
            services=services_at(["pyproject.toml"]),
            entry_points=["src/pkg/cli.py"],
        )
        paths = {n.path for n in sm.nodes if n.path}
        assert paths == {"src/pkg", "src/pkg/sub"}
        assert _tier_of(sm)["src/pkg"] == "surface"

    def test_loose_files_stay_one_part_and_never_name_the_product(self):
        """A box per loose file drew single scripts as parts of the system."""
        files = {f"src/demo/{n}.py": "python" for n in ("app", "cli", "helpers")}
        files.update({f"src/demo/{d}/x.py": "python" for d in ("json", "web")})
        edges = [
            ("src/demo/cli.py", "src/demo/app.py", "imports"),
            ("src/demo/app.py", "src/demo/json/x.py", "imports"),
            ("src/demo/web/x.py", "src/demo/app.py", "imports"),
        ]
        sm = build_system_map(files, edges, repo_name="demo", services=services_at(["pyproject.toml"]))
        assert not any(n.path.endswith(".py") for n in sm.nodes)
        assert {n.name for n in sm.nodes if n.path == "src/demo"} == {"Main package"}

    def test_files_no_manifest_claims_are_not_dropped(self):
        """A Go module's go.mod is not a parsed file; its code still makes the map."""
        files = {f"{d}/f{i}.go": "go" for d in ("cmd", "core", "store") for i in range(3)}
        files["tools/js/a.js"] = "javascript"
        edges = [("cmd/f0.go", "core/f0.go", "imports"), ("core/f0.go", "store/f0.go", "imports")]
        sm = build_system_map(files, edges, repo_name="demo", services=services_at(["tools/js/package.json"]))
        assert {"cmd", "core", "store"} <= {n.path for n in sm.nodes}

    def test_a_subproject_with_only_a_setup_py_is_a_box(self):
        files = dict.fromkeys(
            [
                "libs/foo/setup.py",
                "libs/foo/foo/__init__.py",
                "libs/foo/foo/core.py",
                "server/routers/__init__.py",
                "server/routers/setup.py",
                "server/routers/repos.py",
                "apps/a/main.py",
                "apps/b/main.py",
                "apps/c/main.py",
            ],
            "python",
        )
        # Five roots, so no box is opened up a level.
        manifests = [
            "libs/foo/setup.py",
            "server/pyproject.toml",
            "apps/a/pyproject.toml",
            "apps/b/pyproject.toml",
            "apps/c/pyproject.toml",
        ]
        edges = [
            (src, "libs/foo/foo/core.py", "imports")
            for src in ("server/routers/repos.py", "apps/a/main.py", "apps/b/main.py")
        ]
        sm = build_system_map(files, edges, repo_name="demo", services=services_at(manifests))
        paths = {n.path for n in sm.nodes if n.path}
        assert {"libs/foo", "server"} <= paths
        assert "server/routers" not in paths

    def test_nothing_to_draw_returns_none(self):
        assert build_system_map({"a.py": "python"}, [], repo_name="x") is None

    def test_keyless_names_come_from_packages_and_paths(self):
        nodes = {n.path: n for n in _monorepo().nodes if n.path}
        assert nodes["libs/core"].name == "demo-core"
        assert nodes["apps/web"].name == "web"
        # The library only the web app imports is part of the web app's box.
        assert "libs/shared" not in nodes
        assert nodes["apps/web"].role == "3 TypeScript files"

    def test_a_route_file_is_flow_and_makes_its_box_the_server(self):
        """A route file defines no named symbol, yet it is the server, not a re-export."""
        files = {
            "app/server.js": "javascript",
            "app/routes/users.js": "javascript",
            "app/routes/posts.js": "javascript",
            "app/lib/db.js": "javascript",
            "app/lib/auth.js": "javascript",
            "app/cli/run.js": "javascript",
        }
        edges = [
            ("app/server.js", "app/routes/users.js", "imports"),
            ("app/server.js", "app/routes/posts.js", "imports"),
            ("app/routes/users.js", "app/lib/db.js", "imports"),
            ("app/routes/posts.js", "app/lib/auth.js", "imports"),
            ("app/cli/run.js", "app/lib/db.js", "imports"),
        ]
        sm = build_system_map(
            files,
            edges,
            repo_name="app",
            services=services_at(["app/package.json"]),
            barrels={"app/routes/users.js", "app/routes/posts.js", "app/server.js"},
            route_files={"app/routes/users.js", "app/routes/posts.js"},
        )
        tiers = _tier_of(sm)
        assert tiers["app/routes"] == "service"
        drawn = {(e.source, e.target) for e in sm.edges}
        assert ("n_app_routes", "n_app_lib") in drawn

    def test_a_stray_route_does_not_make_a_large_library_the_server(self):
        files = {f"lib/m{i}.py": "python" for i in range(40)}
        files.update({f"{d}/main.py": "python" for d in ("cli", "a", "b", "c", "d")})
        edges = [("cli/main.py", f"lib/m{i}.py", "imports") for i in range(40)]
        edges += [(f"{d}/main.py", "lib/m0.py", "imports") for d in "abcd"]
        manifests = [f"{d}/pyproject.toml" for d in ("lib", "cli", "a", "b", "c", "d")]
        sm = build_system_map(
            files, edges, repo_name="demo", services=services_at(manifests), route_files={"lib/m7.py"}
        )
        assert _tier_of(sm)["lib"] == "engine"
        routes_only = build_system_map(
            files, edges, repo_name="demo", services=services_at(manifests),
            route_files={f"lib/m{i}.py" for i in range(10)},
        )
        assert _tier_of(routes_only)["lib"] == "service"

    def test_a_store_nobody_drawn_uses_takes_no_slot(self):
        files = {f"p{i}/m.py": "python" for i in range(12)}
        manifests = [f"p{i}/pyproject.toml" for i in range(12)]
        edges = [(f"p{i}/m.py", "p0/m.py", "imports") for i in range(1, 12)]
        files.update({f"p0/x{k}.py": "python" for k in range(5)})
        edges.append(("p9/m.py", "external:db", "imports"))
        sm = build_system_map(
            files, edges, repo_name="demo", services=services_at(manifests), stores={"external:db": "db"}
        )
        assert "n_store" not in {n.id for n in sm.nodes}
        assert len(sm.nodes) == MAX_NODES

    def test_libraries_several_ways_in_share_become_one_box(self):
        files = {
            "web/a.ts": "typescript",
            "desk/a.ts": "typescript",
            "ui/a.ts": "typescript",
            "kit/a.ts": "typescript",
            "cli/a.py": "python",
            "core/a.py": "python",
        }
        edges = [
            ("web/a.ts", "ui/a.ts", "imports"),
            ("desk/a.ts", "ui/a.ts", "imports"),
            ("ui/a.ts", "kit/a.ts", "imports"),
            ("cli/a.py", "core/a.py", "imports"),
            ("core/a.py", "external:db", "imports"),
        ]
        sm = build_system_map(
            files,
            edges,
            repo_name="demo",
            services=services_at(
                f"{d}/package.json" for d in ("web", "desk", "ui", "kit", "cli", "core")
            ),
            stores={"external:db": "db"},
        )
        shared = [n for n in sm.nodes if n.tier == "shared"]
        assert [(n.name, n.role) for n in shared] == [("Shared libraries", "2 TypeScript files")]
        assert _tier_of(sm)["core"] == "engine"

    def test_a_shared_client_library_keeps_its_own_arrow_to_the_server(self):
        """A web app and an editor extension share a UI kit and the API client that calls out."""
        files = {
            **dict.fromkeys(["web/a.ts", "editor/a.ts", "client/a.ts"], "typescript"),
            **{f"ui/{n}.ts": "typescript" for n in "abc"},
            **dict.fromkeys(["icons/a.ts"], "typescript"),
            **dict.fromkeys(["api/routes.py", "core/a.py"], "python"),
        }
        edges = [(f"{app}/a.ts", f"{lib}/a.ts", "imports")
                 for app in ("web", "editor") for lib in ("ui", "client", "icons")]
        edges += [("ui/a.ts", "client/a.ts", "imports"), ("api/routes.py", "core/a.py", "imports")]
        sm = build_system_map(
            files,
            edges,
            repo_name="demo",
            services=services_at(
                f"{d}/package.json"
                for d in ("web", "editor", "client", "ui", "icons", "api", "core")
            ),
            route_files={"api/routes.py"},
            http_links=[("client/a.ts", "api/routes.py")],
        )
        calls = [(e.source, e.target) for e in sm.edges if e.verb == "calls over HTTP"]
        assert calls == [("n_client", "n_api")]
        shared = {n.path: (n.name, n.role) for n in sm.nodes if n.tier == "shared"}
        assert shared == {
            "ui": ("Shared libraries", "4 TypeScript files"),
            "client": ("client", "1 TypeScript file"),
        }

    def test_many_shared_clients_leave_room_for_the_server(self):
        clients = [f"client{i}" for i in range(8)]
        files = {
            **dict.fromkeys(["web/a.ts", "editor/a.ts"], "typescript"),
            **{f"{c}/{n}.ts": "typescript" for c in clients for n in "ab"},
            "api/routes.py": "python",
        }
        sm = build_system_map(
            files,
            [(f"{app}/a.ts", f"{c}/a.ts", "imports") for app in ("web", "editor") for c in clients],
            repo_name="demo",
            services=services_at(f"{d}/package.json" for d in ("web", "editor", "api", *clients)),
            route_files={"api/routes.py"},
            http_links=[(f"{c}/a.ts", "api/routes.py") for c in clients],
        )
        names = {n.id: n.name for n in sm.nodes}
        assert [
            (names[e.source], names[e.target]) for e in sm.edges if e.verb == "calls over HTTP"
        ] == [("Shared clients", "api")]

    @pytest.mark.timeout(30)
    def test_a_dense_library_graph_folds_in_linear_time(self):
        """Libraries that each import every later one, behind a single way in.

        Every import path from the last library back to the app is a subset of
        the others, so walking paths rather than libraries never returns.
        """
        libs = [f"lib{i}" for i in range(40)]
        files = dict.fromkeys(["web/a.ts", *(f"{lib}/a.ts" for lib in libs)], "typescript")
        files.update(dict.fromkeys(["cli/a.py", "core/a.py"], "python"))
        edges = [
            ("web/a.ts", "lib0/a.ts", "imports"),
            ("web/a.ts", "core/a.py", "imports"),
            ("cli/a.py", "core/a.py", "imports"),
            ("core/a.py", "external:db", "imports"),
        ]
        edges += [
            (f"{a}/a.ts", f"{b}/a.ts", "imports")
            for i, a in enumerate(libs)
            for b in libs[i + 1 :]
        ]
        sm = build_system_map(
            files,
            edges,
            repo_name="demo",
            services=services_at([f"{d}/package.json" for d in ("web", "cli", "core", *libs)]),
            stores={"external:db": "db"},
        )
        # The one app reaching them all takes every library in.
        web = next(n for n in sm.nodes if n.path == "web")
        assert (web.tier, web.role) == ("surface", "41 TypeScript files")

    @staticmethod
    def _tool_over_web(web: list[str], tool_files: int):
        """A dev tool importing a web app that calls an API over a core library.

        The web app imports a UI kit nothing else uses.
        """
        files = dict.fromkeys([f"web/{p}" for p in web], "typescript")
        files.update({f"tool/t{i}.ts": "typescript" for i in range(tool_files)})
        files["ui/button.ts"] = "typescript"
        files.update(dict.fromkeys(["api/routes.py", "core/x.py", "cli/main.py"], "python"))
        edges = [(f"tool/t{i}.ts", f"web/{web[0]}", "imports") for i in range(tool_files)]
        edges += [
            (f"web/{web[0]}", "ui/button.ts", "imports"),
            ("api/routes.py", "core/x.py", "imports"),
            ("cli/main.py", "core/x.py", "imports"),
        ]
        return build_system_map(
            files,
            edges,
            repo_name="demo",
            services=services_at(
                ["web/package.json", "tool/package.json", "ui/package.json"]
                + [f"{d}/pyproject.toml" for d in ("api", "core", "cli")]
            ),
            route_files={"api/routes.py"},
            http_links=[(f"web/{web[-1]}", "api/routes.py")],
        )

    def test_a_small_tool_does_not_absorb_the_larger_app_it_imports(self):
        sm = self._tool_over_web([f"src/m{i}.ts" for i in range(6)], tool_files=1)
        nodes = {n.path: n for n in sm.nodes if n.path}
        # The app keeps its box and takes in the UI kit only it imports.
        assert nodes["web"].role == "7 TypeScript files"
        assert nodes["web"].tier == "surface"
        assert "ui" not in nodes
        assert ("n_web", "n_api") in {(e.source, e.target) for e in sm.edges}

    def test_a_routed_web_page_makes_its_app_a_way_in(self):
        web = ["app/page.tsx", "app/api/items/route.ts", "src/client.ts"]
        sm = self._tool_over_web(web, tool_files=8)
        verbs = {(e.source, e.target): e.verb for e in sm.edges}
        assert verbs[("n_actor_user", "n_web")] == "uses"
        assert next(n for n in sm.nodes if n.path == "web").role == "4 TypeScript files"
        starts = next(f for n in sm.nodes if n.path == "web" for f in n.facts if "entry" in f)
        assert starts == "entry points: web/app/page.tsx"

    def test_other_files_in_an_app_folder_are_not_a_way_in(self):
        """An Express or Angular ``app/`` folder holds middleware and error files too."""
        web = ["app/middleware.js", "app/error.ts", "app/api/items/route.ts", "src/c.ts"]
        sm = self._tool_over_web(web, tool_files=8)
        assert ("n_actor_user", "n_web") not in {(e.source, e.target) for e in sm.edges}

    def test_re_exports_are_not_flow(self):
        files = {f"src/pkg/{n}/m.py": "python" for n in ("app", "cli", "a", "b", "c")}
        files["src/pkg/__init__.py"] = "python"
        edges = [("src/pkg/__init__.py", f"src/pkg/{n}/m.py", "imports") for n in "abc"]
        edges += [
            ("src/pkg/__main__.py", "src/pkg/cli/m.py", "imports"),
            ("src/pkg/cli/m.py", "src/pkg/app/m.py", "imports"),
            ("src/pkg/app/m.py", "src/pkg/a/m.py", "imports"),
            ("src/pkg/a/m.py", "src/pkg/b/m.py", "imports"),
            ("src/pkg/b/m.py", "src/pkg/c/m.py", "imports"),
        ]
        files["src/pkg/__main__.py"] = "python"
        sm = build_system_map(
            files,
            edges,
            repo_name="pkg",
            services=services_at(["pyproject.toml"]),
            entry_points=["src/pkg/__main__.py", "src/pkg/app/m.py"],
            barrels={"src/pkg/__init__.py", "src/pkg/__main__.py"},
        )
        paths = {n.path for n in sm.nodes if n.path}
        assert "src/pkg" not in paths
        assert not any(e.source == "n_src_pkg" for e in sm.edges)
        # The launcher hands its CLI role to the file it runs. app.py serves no
        # route and the CLI already calls it, so it is not a second way in.
        verbs = {(e.source, e.target): e.verb for e in sm.edges}
        assert verbs[("n_actor_user", "n_src_pkg_cli")] == "runs"
        assert _tier_of(sm)["src/pkg/app"] == "engine"
        assert len(sm.nodes) <= 7


class TestCompile:
    def test_compiles_to_a_valid_flowchart(self):
        body = compile_mermaid(_monorepo())
        assert body.startswith("flowchart TB")
        assert _compiler_problems(body) == []
        assert 'subgraph tier_service["Server"]' in body
        assert "classDef engine" in body and "#" not in body  # no hardcoded colors

    def test_a_lone_box_named_like_its_tier_does_not_repeat_the_name(self):
        sm = _monorepo()
        lone = next(n for n in sm.nodes if n.tier == "service")
        renamed = apply_names(sm, {"nodes": [{"id": lone.id, "label": "Server", "role": "x"}]})
        body = compile_mermaid(renamed)
        assert 'subgraph tier_service[" "]' in body
        assert _compiler_problems(body) == []

    def test_click_goes_to_the_module_page(self):
        body = compile_mermaid(_monorepo())
        assert 'click n_libs_core "?page=module_page%3Alibs%2Fcore%2Fsrc%2Fcore"' in body
        assert 'click n_apps_web "?page=module_page%3Aapps%2Fweb"' in body

    def test_model_text_is_escaped(self):
        sm = apply_names(
            _monorepo(),
            {
                "nodes": [
                    {"id": "n_libs_core", "label": 'Core "engine" <b>|x|:::y', "role": "a;b#c"}
                ],
                "edges": [{"from": "n_services_api", "to": "n_libs_core", "verb": "calls (x)"}],
            },
        )
        body = compile_mermaid(sm)
        assert _compiler_problems(body) == []
        assert "<b>Core engine bxy</b><br/><small>ab#35;c</small>" in body
        assert 'n_services_api ==>|"calls (x)"| n_libs_core' in body or (
            'n_services_api -->|"calls (x)"| n_libs_core' in body
        )

    def test_caption_cannot_break_the_page(self):
        sm = apply_names(_monorepo(), {"caption": "# Parts ``` of <b>it</b>."})
        section = system_map_section(sm, "demo")
        assert section.count("```") == 2
        assert section.split("\n\n")[1].startswith("Parts of bit/b.")


class TestNaming:
    def test_split_names_strips_the_trailing_block(self):
        reply = '## Project Summary\n\nText.\n\n```json\n{"caption": "C.", "nodes": []}\n```\n'
        prose, names = split_names(reply)
        assert "```json" not in prose
        assert names == {"caption": "C.", "nodes": []}

    def test_split_names_keeps_prose_written_after_the_block(self):
        reply = '## A\n\nText.\n\n```json\n{"nodes": []}\n```\n\n## B\n\nMore.\n'
        prose, names = split_names(reply)
        assert "```json" not in prose and "## B\n\nMore." in prose
        assert names == {"nodes": []}

    def test_split_names_accepts_other_fence_shapes(self):
        for fence in ("```JSON", "```", "  ```json"):
            reply = f'## A\n\nText.\n\n{fence}\n  {{"nodes": []}}\n```\n'
            prose, names = split_names(reply)
            assert names == {"nodes": []} and "nodes" not in prose

    def test_split_names_leaves_other_json_alone(self):
        reply = '## A\n\nConfig:\n\n```json\n{"port": 8080}\n```\n'
        assert split_names(reply) == (reply, None)

    def test_split_names_drops_a_block_cut_off_mid_reply(self):
        reply = '## A\n\nText.\n\n```json\n{"caption": "Work flows", "nodes": [{"id"'
        prose, names = split_names(reply)
        assert names is None and prose == "## A\n\nText.\n"

    def test_unknown_ids_and_pairs_are_ignored(self):
        sm = _monorepo()
        named = apply_names(
            sm,
            {
                "caption": "Work flows from the ways in to the core. Extra. Dropped.",
                "nodes": [
                    {"id": "n_libs_core", "label": "Core engine", "role": "Does the work"},
                    {"id": "n_made_up", "label": "Ghost"},
                ],
                "edges": [
                    {"from": "n_services_api", "to": "n_libs_core", "verb": "runs"},
                    {"from": "n_libs_core", "to": "n_apps_web", "verb": "invented"},
                ],
            },
        )
        assert [n.id for n in named.nodes] == [n.id for n in sm.nodes]
        assert [(e.source, e.target) for e in named.edges] == [
            (e.source, e.target) for e in sm.edges
        ]
        verbs = {(e.source, e.target): e.verb for e in named.edges}
        assert verbs[("n_services_api", "n_libs_core")] == "runs"
        assert named.caption == "Work flows from the ways in to the core. Extra."


class TestEmbed:
    def test_lands_under_the_first_section_and_is_idempotent(self):
        page = "# T\n\n## Project Summary\n\nWhat.\n\n## Architecture\n\nHow.\n"
        section = system_map_section(_monorepo(), "demo")
        once = embed_system_map(page, section)
        assert once.index("## Project Summary") < once.index(HEADING) < once.index("## Architecture")
        assert embed_system_map(once, section) == once

    def test_replaces_the_legacy_end_of_page_map(self):
        page = (
            "## Project Summary\n\nWhat.\n\n## Architecture map\n\n"
            "```mermaid\nflowchart LR\nA-->B\n```\n"
        )
        out = embed_system_map(page, system_map_section(_monorepo(), "demo"))
        assert "## Architecture map" not in out
        assert out.count("```mermaid") == 1

    def test_caption_names_what_was_cut(self):
        sm = _monorepo(extra_packages=12)
        section = system_map_section(sm, "demo")
        assert f"Not drawn here: {sm.omitted[0]}" in section
        assert "more parts are not shown" not in section

    def test_no_map_removes_a_stale_one(self):
        page = embed_system_map("## A\n\nx\n\n## B\n", system_map_section(_monorepo(), "demo"))
        assert HEADING not in embed_system_map(page, None)


def test_two_packages_in_one_folder_are_opened_by_directory() -> None:
    """The second is named by its manifest, which is not a directory to cut paths by."""
    files = {
        "client/app.ts": "typescript",
        "shared/a.ts": "typescript",
        "server/api.py": "python",
        "shared/b.py": "python",
        "manage.py": "python",
    }
    manifests = {"": "package.json", "pyproject.toml": "pyproject.toml"}
    units, opened = _units(files, RepoServices(("pyproject.toml",), {}, manifests), {}, set())
    assert opened
    assert units == {
        "client": ["client/app.ts"],
        "pyproject.toml": ["manage.py"],
        "server": ["server/api.py"],
        "shared": ["shared/a.ts", "shared/b.py"],
    }
