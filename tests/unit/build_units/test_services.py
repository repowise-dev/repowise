"""Which build units are services, and which one a file belongs to."""

from __future__ import annotations

from pathlib import Path

import networkx as nx
import pytest

from repowise.core.build_units import BuildUnit
from repowise.core.build_units.collect import collect_build_units
from repowise.core.build_units.services import (
    NO_SERVICES,
    RepoServices,
    services_from_units,
    services_of_index,
)
from repowise.core.ingestion.resolvers.context import ResolverContext


def _services(root: Path, files: dict[str, str]) -> RepoServices:
    """The services an index of *files* would store."""
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    index = collect_build_units(
        ResolverContext(path_set=set(files), stem_map={}, graph=nx.DiGraph(), repo_path=root)
    )
    return services_of_index(index, files)


def test_each_package_below_the_root_is_a_service(tmp_path):
    services = _services(tmp_path, {
        "package.json": '{"name": "root"}',
        "app.ts": "",
        "services/auth/package.json": '{"name": "@x/auth"}',
        "services/auth/index.ts": "",
        "services/billing/composer.json": '{"name": "acme/billing"}',
        "services/billing/Invoice.php": "<?php\n",
        "packages/cli/pyproject.toml": "[project]\nname='cli'\n",
        "packages/cli/src/tool/cmds/run.py": "",
        "README.md": "",
    })  # fmt: skip
    assert services.paths == ("packages/cli", "services/auth", "services/billing")
    assert services.name_of("services/auth") == "auth"
    assert services.service_of("packages/cli/src/tool/cmds/run.py") == "packages/cli"
    assert services.service_of("app.ts") is None  # the repo itself
    assert services.service_of("README.md") is None


@pytest.mark.parametrize(
    ("module", "folder", "name"),
    [
        ("github.com/acme/shop/cart/v2", "store", "cart"),
        ("github.com/acme/store", "store", "store/go.mod"),  # the folder has that name
    ],
)
def test_a_second_package_in_a_folder_has_a_short_name_of_its_own(tmp_path, module, folder, name):
    services = _services(tmp_path, {
        f"{folder}/composer.json": '{"name": "acme/store"}',
        f"{folder}/index.php": "<?php\n",
        f"{folder}/go.mod": f"module {module}\n",
        f"{folder}/main.go": "package main\n",
    })  # fmt: skip
    assert services.paths == (folder, f"{folder}/go.mod")
    assert services.name_of(folder) == folder
    assert services.name_of(f"{folder}/go.mod") == name
    assert services.name_of(f"{folder}/go.mod", repo=name) == f"{folder}/go.mod"


def test_the_deepest_folder_wins():
    services = RepoServices.from_paths(["services", "services/auth"])
    assert services.service_of("services/auth/handler.ts") == "services/auth"
    assert services.service_of("services\\auth\\handler.ts") == "services/auth"
    assert services.service_of("services/authz/handler.ts") == "services"


def test_a_dotnet_project_is_a_service(tmp_path):
    project = '<Project Sdk="Microsoft.NET.Sdk" />'
    services = _services(tmp_path, {
        "src/Ordering.API/Ordering.API.csproj": project,
        "src/Ordering.API/Program.cs": "",
        "src/WebApp/WebApp.csproj": project,
        "src/WebApp/Program.cs": "",
    })  # fmt: skip
    assert services.paths == ("src/Ordering.API", "src/WebApp")
    assert services.name_of("src/Ordering.API") == "Ordering.API"


def test_two_packages_on_one_root_split_by_language(tmp_path):
    """A Flask app and its npm client share the repo root."""
    services = _services(tmp_path, {
        "pyproject.toml": "[project]\nname = 'shop'\n",
        "package.json": '{"name": "shop-client"}',
        "pnpm-workspace.yaml": "packages:\n  - viz\n",
        "viz/package.json": '{"name": "viz"}',
        "shop/app.py": "",
        "client/a.ts": "",
        "client/b.ts": "",
    })  # fmt: skip
    # The first manifest by name keeps the root.
    assert services.paths == ("pyproject.toml", "viz")
    assert services.name_of("pyproject.toml") == "shop"
    assert services.service_of("shop/app.py") == "pyproject.toml"
    assert services.service_of("pyproject.toml") == "pyproject.toml"
    assert services.service_of("client/a.ts") is None
    assert services.service_of("README.md") is None


def test_two_packages_on_one_folder_below_the_root(tmp_path):
    services = _services(tmp_path, {
        "package.json": '{"name": "root", "workspaces": ["native"]}',
        "native/package.json": '{"name": "native-js"}',
        "native/Cargo.toml": '[package]\nname = "native"\n',
        "native/src/lib.rs": "",
        "native/src/io.rs": "",
        "native/index.js": "",
    })  # fmt: skip
    assert services.paths == ("native", "native/package.json")
    assert services.name_of("native/package.json") == "native-js"
    assert services.service_of("native/src/lib.rs") == "native"
    assert services.service_of("native/index.js") == "native/package.json"


@pytest.mark.parametrize("extra", [
    {},  # its package.json only pins a formatter
    {"tests/ui.spec.ts": ""},  # and its only code is a test
])  # fmt: skip
def test_a_second_manifest_with_no_code_of_its_own_splits_nothing(tmp_path, extra):
    services = _services(tmp_path, {
        "pyproject.toml": "[project]\nname = 'shop'\n",
        "package.json": '{"name": "tooling"}',
        "pnpm-workspace.yaml": "packages:\n  - .\n",
        "shop/app.py": "",
        **extra,
    })  # fmt: skip
    assert services == NO_SERVICES
    # The root is named by the package that holds the code, not the first by name.
    assert services.manifests[""] == "pyproject.toml"


def test_a_flat_layout_package_keeps_its_unit(tmp_path):
    services = _services(tmp_path, {
        "svc/__init__.py": "",
        "svc/setup.py": "from setuptools import setup\nsetup(name='svc')\n",
        "svc/a.py": "",
    })  # fmt: skip
    assert services.paths == ("svc",)


def test_two_builds_of_the_same_code_are_one_service(tmp_path):
    services = _services(tmp_path, {
        "orders/pom.xml": "<project><artifactId>orders</artifactId></project>",
        "orders/build.gradle": "plugins { id 'java' }",
        "orders/src/main/java/Orders.java": "class Orders {}",
    })  # fmt: skip
    assert services.paths == ("orders",)


def test_a_dockerfile_with_code_and_no_package_is_a_service(tmp_path):
    services = _services(tmp_path, {
        "web/package.json": '{"name": "web"}',
        "web/index.js": "",
        "web/docker/Dockerfile": "FROM node\n",  # inside a package
        "web/docker/start.js": "",
        "dispatch/Dockerfile": "FROM golang\n",
        "dispatch/cmd/main.go": "package main\n",
        "nginx/Dockerfile": "FROM nginx\n",  # no code
        "nginx/nginx.conf": "",
        "Dockerfile": "FROM scratch\n",
    })  # fmt: skip
    assert services.paths == ("dispatch", "web")
    assert services.service_of("dispatch/cmd/main.go") == "dispatch"


def test_tests_examples_vendored_and_tooling_folders_are_not_services(tmp_path):
    files = {"api/package.json": '{"name": "api"}', "api/index.js": ""}
    for folder in ("tests/fixtures/app", "examples/todo", "third_party/lib", "docs/samples/a"):
        files |= {f"{folder}/package.json": '{"name": "x"}', f"{folder}/index.js": ""}
        files |= {f"{folder}-img/Dockerfile": "FROM golang\n", f"{folder}-img/main.go": ""}
    services = _services(tmp_path, files)
    assert services.paths == ("api",)


def test_a_target_of_a_build_file_is_not_a_service():
    def unit(ecosystem: str, name: str, manifest: str) -> BuildUnit:
        return BuildUnit(
            id=f"{ecosystem}:{name}", ecosystem=ecosystem, name=name,
            root=manifest.rpartition("/")[0], manifest=manifest, source=ecosystem,
        )  # fmt: skip

    units = [
        unit("cmake", "core", "libs/core/CMakeLists.txt"),
        unit("bazel", "//srv", "srv/BUILD.bazel"),
        unit("npm", "ui", "ui/package.json"),
    ]
    assert services_from_units(units, {}, []).paths == ("ui",)


def test_a_module_named_setup_is_not_a_package_root(tmp_path):
    services = _services(tmp_path, {
        "pyproject.toml": "[project]\nname = 'redash'\n",
        "redash/handlers/__init__.py": "",
        "redash/handlers/setup.py": "",
        "plugins/x/setup.py": "from setuptools import setup\nsetup(name='x')\n",
        "plugins/x/x/__init__.py": "",
    })  # fmt: skip
    assert services.paths == ("plugins/x",)


def test_paths_alone_place_a_file_the_same_way():
    """A stored graph keeps only the nodes' paths."""
    services = RepoServices(("api", "api/package.json"), {"api/package.json": "client"})
    rebuilt = RepoServices.from_paths(services.paths)
    for path in ("api/main.py", "api/ui/a.ts", "api/package.json", "other.py"):
        assert rebuilt.service_of(path) == services.service_of(path)
    assert rebuilt.fingerprint() == services.fingerprint()
    assert rebuilt.fingerprint() != RepoServices(("api",)).fingerprint()


def test_an_xcode_target_is_not_a_service():
    app = BuildUnit(
        id="xcode:ios/App.xcodeproj:App", ecosystem="xcode", name="App", root="ios",
        manifest="ios/App.xcodeproj/project.pbxproj", source="xcodeproj",
    )
    package = BuildUnit(
        id="npm:ui", ecosystem="npm", name="ui", root="ui", manifest="ui/package.json", source="t"
    )
    assert services_from_units([app, package], {}, []).paths == ("ui",)
