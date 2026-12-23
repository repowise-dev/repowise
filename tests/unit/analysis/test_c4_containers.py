"""Container assignment from a repository's services."""

from __future__ import annotations

from repowise.core.analysis.c4.containers import assign_containers, container_name
from repowise.core.build_units.services import NO_SERVICES, RepoServices
from tests.unit._build_units import services_at


def test_a_root_package_holds_what_no_service_does():
    paths = ["pyproject.toml", "app.py", "lib/pyproject.toml", "lib/core.py"]
    assert assign_containers(services_at(paths), paths) == {
        "pyproject.toml": "",
        "app.py": "",
        "lib/pyproject.toml": "lib",
        "lib/core.py": "lib",
    }


def test_without_a_root_package_the_rest_is_in_no_container():
    owner = assign_containers(services_at(["lib/setup.py"]), ["lib/core.py", "tools/gen.py"])
    assert owner == {"lib/core.py": "lib"}


def test_a_deployed_folder_is_a_container():
    """Beside the top-level folders when the repository has no package (a CMake project)."""
    services = RepoServices.from_paths(["deploy/worker"])
    paths = ["deploy/worker/run.sh", "deploy/all.sh", "src/main.cpp", "tests/t.cpp"]
    assert assign_containers(services, paths) == {
        "deploy/worker/run.sh": "deploy/worker",
        "deploy/all.sh": "deploy",
        "src/main.cpp": "src",
    }


def test_top_level_folders_stand_in_when_there_is_no_package():
    paths = ["app/main.go", "app/x/y.go", "tests/app_test.go"]
    assert assign_containers(NO_SERVICES, paths) == {"app/main.go": "app", "app/x/y.go": "app"}
    with_root = assign_containers(NO_SERVICES, ["main.go", *paths])
    assert with_root["main.go"] == with_root["tests/app_test.go"] == ""


def test_a_package_that_shares_its_folder_has_a_name_without_a_checkout():
    services = RepoServices(
        ("pyproject.toml",), {"pyproject.toml": "shop"}, {"pyproject.toml": "pyproject.toml"}
    )
    assert container_name(None, services, "pyproject.toml", "store") == "shop"
    # The root box is called "shop" already.
    assert container_name(None, services, "pyproject.toml", "shop") == "pyproject.toml"
