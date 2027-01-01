"""Safe impacted-test selection: every full-run rule, the subset, runner arguments.

:func:`select_tests` is pure, so each rule is pinned on a hand-written tiers
result (the shape ``impacted-tests`` builds) without an index or git.
"""

from __future__ import annotations

import pytest

from repowise.core.analysis.test_selection import (
    BUILD_CONFIG_REASON,
    MAX_INDEX_GAP,
    RUN_ALL,
    GapPlan,
    Selection,
    SelectionInput,
    TestSelectionConfig,
    doc_readers,
    format_args,
    full_run_reason,
    is_code_file,
    is_runnable_test,
    is_test_helper,
    left_out,
    plan_gap,
    plugin_loader,
    project_dirs,
    resolve_runner,
    runner_args,
    runner_notes,
    select_tests,
    split_rewired,
    with_rewired,
)
from repowise.core.phpunit_roots import read_phpunit_roots
from repowise.core.pytest_roots import read_pytest_roots

_NONE = TestSelectionConfig()


def _tiers(covered=None, inferred=(), unknown=()):
    return {"covered": covered or {}, "inferred": list(inferred), "unknown": list(unknown)}


def _inferred(source, test, via):
    return {"source_file": source, "test_file": test, "via": via}


def _select(changed, tiers=None, config=_NONE, **kwargs):
    kwargs.setdefault("index_available", True)
    deleted = kwargs.pop("deleted", ())
    return select_tests(
        SelectionInput(changed, deleted, tiers or _tiers(), config, **kwargs)
    )


# -- full-run rules -----------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "why"),
    [
        ("uv.lock", "uv.lock changed: dependencies can change any test."),
        ("web/package-lock.json", "dependencies can change any test"),
        ("requirements-dev.txt", "dependencies can change any test"),
        ("pyproject.toml", "build or test configuration can change any test"),
        ("web/tsconfig.base.json", "build or test configuration can change any test"),
        ("docker-compose.ci.yml", "build or test configuration can change any test"),
        ("pkg/testdata/input.json", "shared test data can change any test"),
        ("tests/fixtures/user.yaml", "shared test data can change any test"),
        (".github/workflows/ci.yml", "CI configuration changed"),
        (".gitlab-ci.yml", "CI configuration changed"),
        ("services/api/.gitlab-ci.yml", "CI configuration changed"),
        (".gitlab/ci/test.yml", "CI configuration changed"),
        (".circleci/config.yml", "CI configuration changed"),
        ("Jenkinsfile", "CI configuration changed"),
        ("Jenkinsfile.release", "CI configuration changed"),
        ("azure-pipelines.yml", "CI configuration changed"),
        ("azure-pipelines-pr.yaml", "CI configuration changed"),
        (".azure-pipelines/build.yml", "CI configuration changed"),
        (".buildkite/pipeline.yml", "CI configuration changed"),
        ("bitbucket-pipelines.yml", "CI configuration changed"),
        (".travis.yml", "CI configuration changed"),
        (".drone.yml", "CI configuration changed"),
        (".woodpecker/test.yml", "CI configuration changed"),
        (".woodpecker.yaml", "CI configuration changed"),
        ("appveyor.yml", "CI configuration changed"),
        (".teamcity/settings.kts", "CI configuration changed"),
        (".repowise/config.yaml", "Repowise's configuration changed"),
    ],
)
def test_a_file_that_can_change_any_test_runs_everything(path, why) -> None:
    sel = _select([path])
    assert sel.run_all
    assert any(why in r for r in sel.reasons)
    assert sel.basis[path] == "full-run"


def test_the_configured_globs_extend_the_defaults() -> None:
    config = TestSelectionConfig(full_run_on=("schema/**",))
    assert _select(["schema/user.sql"], config=config).run_all
    assert "matches tests.full_run_on" in _select(["schema/a.sql"], config=config).reasons[0]
    # The defaults still apply beside the configured globs.
    assert _select(["uv.lock"], config=config).run_all


def test_a_deleted_lockfile_runs_everything() -> None:
    assert _select([], deleted=["poetry.lock"]).run_all


def test_an_unknown_code_file_runs_everything() -> None:
    sel = _select(["src/new.py"], _tiers(unknown=["src/new.py"]))
    assert sel.run_all
    assert sel.reasons[0].startswith("src/new.py: no coverage")
    assert sel.basis["src/new.py"] == "unknown"


def test_only_a_filename_guess_runs_everything() -> None:
    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/test_a.py", "filename-pattern")])
    sel = _select(["src/a.py"], tiers)
    assert sel.run_all
    assert sel.reasons == ("src/a.py: only a filename guess names a test (tests/test_a.py).",)
    assert sel.basis["src/a.py"] == "filename-pattern"


def test_no_index_runs_everything_when_code_changed() -> None:
    sel = _select(["src/a.py"], index_available=False)
    assert sel.run_all
    assert sel.reasons[0].startswith("No index:")
    # One reason, not one per file on top of it.
    assert len(sel.reasons) == 1


@pytest.mark.parametrize(
    ("path", "skipped"),
    [
        ("LICENSE", True),
        ("LICENSE-APACHE", True),
        ("README.md", True),
        ("CHANGELOG.md", True),
        ("docs/guide.rst", True),
        ("docs/img/logo.png", True),
        # Outside docs/ a document or image may be package data a test reads.
        ("assets/logo.SVG", False),
        ("packages/web/public/logo.png", False),
        ("src/pkg/README.md", False),
        ("packages/core/templates/page.md", False),
        ("src/notice.py", False),
        ("data/users.json", False),
        # Code is a module whatever its name or place, and root data is data.
        ("docs/conf.py", False),
        ("docs/examples/snippet.py", False),
        ("history.py", False),
        ("security.go", False),
        ("changes.json", False),
    ],
)
def test_only_documentation_is_skipped(path, skipped) -> None:
    sel = _select([path], _tiers(unknown=[path]))
    assert (path in sel.skipped_files) is skipped
    assert sel.run_all is not skipped


def test_no_index_with_only_docs_changed_runs_nothing() -> None:
    sel = _select(["README.md", "docs/logo.png"], index_available=False)
    assert not sel.run_all
    assert sel.tests == ()
    assert sel.skipped_files == ("README.md", "docs/logo.png")


def test_a_deleted_code_file_with_no_known_test_runs_everything() -> None:
    sel = _select([], _tiers(unknown=["src/gone.py"]), deleted=["src/gone.py"])
    assert sel.run_all
    assert sel.reasons == ("src/gone.py was deleted and no test is known to have used it.",)


def test_a_deleted_code_file_runs_the_tests_that_imported_it() -> None:
    tiers = _tiers(inferred=[_inferred("src/gone.py", "tests/test_user.py", "import-graph")])
    sel = _select([], tiers, deleted=["src/gone.py"])
    assert not sel.run_all
    assert sel.tests == ("tests/test_user.py",)


def test_a_deleted_test_needs_no_run_of_its_own() -> None:
    tiers = _tiers(inferred=[_inferred("tests/test_old.py", "tests/test_old.py", "changed-test")])
    sel = _select([], tiers, deleted=["tests/test_old.py"], missing=["tests/test_old.py"])
    assert not sel.run_all
    assert sel.tests == ()
    assert sel.basis == {"tests/test_old.py": "deleted-test"}


def test_a_deleted_test_runs_the_tests_that_imported_it() -> None:
    tiers = _tiers(
        inferred=[
            _inferred("tests/test_base.py", "tests/test_base.py", "changed-test"),
            _inferred("tests/test_base.py", "tests/test_child.py", "import-graph"),
        ]
    )
    sel = _select([], tiers, deleted=["tests/test_base.py"], missing=["tests/test_base.py"])
    assert not sel.run_all
    assert sel.tests == ("tests/test_child.py",)


def test_an_empty_change_runs_everything() -> None:
    sel = _select([], label="origin/main...HEAD")
    assert sel.run_all
    assert sel.reasons == ("No change against origin/main...HEAD; nothing to select from.",)


def test_a_change_of_only_documentation_needs_no_tests() -> None:
    sel = _select(["docs/guide.md", "README.md"])
    assert not sel.run_all
    assert runner_args(sel, "pytest") == []


@pytest.mark.parametrize(
    "path",
    [
        "tests/helpers.py",
        "tests/utils.py",
        "tests/unit/persistence/helpers.py",
        "tests/data/users.json",
        "tests/__snapshots__/app.test.ts.snap",
        "tests/golden/report.txt",
        "tests/plugins/timing.py",
    ],
)
@pytest.mark.parametrize("deleted", [False, True])
def test_a_test_tree_file_that_is_not_a_test_runs_everything(path, deleted) -> None:
    changed, gone = ([], [path]) if deleted else ([path], [])
    sel = _select(changed, _tiers(), deleted=gone)
    assert sel.run_all
    assert any(r.startswith(f"{path} ") for r in sel.reasons), sel.reasons


@pytest.mark.parametrize("deleted", [False, True])
def test_a_production_package_init_runs_everything(deleted) -> None:
    path = "src/pkg/__init__.py"
    sel = _select([], deleted=[path]) if deleted else _select([path])
    assert sel.run_all
    assert sel.reasons[0] == (
        f"{path} changed: every import of the package runs it, and those are not all tracked."
    )


_KNOWN = (
    "tests/test_top.py",
    "tests/unit/test_a.py",
    "tests/unit/sub/test_b.py",
    "other/test_c.py",
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/__init__.py", _KNOWN[:3]),
        ("tests/unit/__init__.py", _KNOWN[1:3]),
    ],
)
@pytest.mark.parametrize("deleted", [False, True])
def test_a_changed_test_package_init_selects_every_test_under_it(path, expected, deleted) -> None:
    changed, gone = ([], [path]) if deleted else ([path], [])
    tiers = _tiers(inferred=[_inferred(path, path, "changed-test")])
    sel = _select(changed, tiers, deleted=gone, known_tests=_KNOWN)
    assert not sel.run_all, sel.reasons
    assert sel.tests == expected
    assert sel.basis[path] == "test-package"


def test_a_route_through_a_test_package_init_selects_the_tests_under_it() -> None:
    tiers = _tiers(
        inferred=[
            _inferred("src/a.py", "tests/unit/__init__.py", "import-graph"),
            _inferred("src/a.py", "other/test_c.py", "import-graph"),
        ]
    )
    sel = _select(["src/a.py"], tiers, known_tests=_KNOWN)
    assert not sel.run_all, sel.reasons
    assert sel.tests == ("other/test_c.py", "tests/unit/test_a.py", "tests/unit/sub/test_b.py")
    assert sel.known_tests == _KNOWN


def test_a_route_through_another_helper_still_runs_everything() -> None:
    tiers = _tiers(
        inferred=[
            _inferred("src/a.py", "tests/unit/__init__.py", "import-graph"),
            _inferred("src/a.py", "tests/unit/helpers.py", "import-graph"),
        ]
    )
    sel = _select(["src/a.py"], tiers, known_tests=_KNOWN)
    assert sel.run_all
    assert "reached through the test helper tests/unit/helpers.py" in sel.reasons[0]


def test_a_file_whose_only_test_this_change_deletes_runs_everything() -> None:
    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/test_a.py", "call-graph")])
    sel = _select(["src/a.py"], tiers, deleted=["tests/test_a.py"], missing=["tests/test_a.py"])
    assert sel.run_all
    assert "src/a.py: its only known tests are not in the checkout." in sel.reasons


def test_a_test_the_checkout_lacks_means_the_index_is_stale() -> None:
    tiers = _tiers(
        inferred=[
            _inferred("src/a.py", "tests/test_a.py", "call-graph"),
            _inferred("src/a.py", "tests/test_gone.py", "import-graph"),
        ]
    )
    sel = _select(["src/a.py"], tiers, missing=["tests/test_gone.py"])
    assert sel.run_all
    assert sel.reasons[0].startswith("tests/test_gone.py is a test the index names")


def test_a_file_reached_only_through_a_test_helper_runs_everything() -> None:
    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/factories/user.py", "import-graph")])
    sel = _select(["src/a.py"], tiers)
    assert sel.run_all
    assert sel.reasons[0].startswith(
        "src/a.py is reached through the test helper tests/factories/user.py, and no test "
    )


def test_any_route_through_a_test_helper_runs_everything() -> None:
    """A real test reaching the file does not vouch for the helper's other users."""
    tiers = _tiers(
        inferred=[
            _inferred("src/a.py", "tests/test_a.py", "call-graph"),
            _inferred("src/a.py", "tests/helpers.py", "import-graph"),
        ]
    )
    sel = _select(["src/a.py"], tiers)
    assert sel.run_all
    assert "src/a.py is reached through the test helper tests/helpers.py, and no test" in sel.reasons[0]


def test_an_unimported_helper_adds_nothing_when_every_known_test_runs() -> None:
    """Its unknown users are tests, and all of them are selected already."""
    changed = "src/env.ts"
    tiers = _tiers(
        inferred=[
            _inferred(changed, "test/setup.ts", "import-graph"),
            _inferred(changed, "src/a.test.ts", "import-graph"),
            _inferred(changed, "src/b.test.ts", "import-graph"),
            _inferred(changed, "extensions/tw/test/setup.ts", "import-graph"),
        ]
    )
    tiers["helper_importers"] = {"test/setup.ts": ["src/a.test.ts", "src/b.test.ts"]}
    known = ["src/a.test.ts", "src/b.test.ts"]
    sel = _select([changed], tiers, known_tests=known)
    assert not sel.run_all
    assert sel.test_files == ("src/a.test.ts", "src/b.test.ts")
    assert sel.reasons[0] == (
        f"{changed} is reached through the test helper extensions/tw/test/setup.ts, which "
        "no test imports, but every known test already runs for that change."
    )
    # --explain names the change behind a test a setup-file route added.
    assert sel.why["src/a.test.ts"] == f"{changed} changed (import-graph)"
    # A test in another language may start the helper by path: it must run too.
    sel = _select([changed], tiers, known_tests=[*known, "tests/test_launch.py"])
    assert sel.run_all
    assert "no test imports that helper" in sel.reasons[0]


def _helper_route(readers):
    tiers = _tiers(
        inferred=[
            _inferred("src/a.py", "tests/test_a.py", "call-graph"),
            _inferred("src/a.py", "tests/autobahn/client.py", "import-graph"),
        ]
    )
    if readers is not None:
        tiers["helper_readers"] = {"tests/autobahn/client.py": readers}
    known = ["tests/test_a.py", "tests/test_b.py", "tests/autobahn/test_autobahn.py"]
    return _select(["src/a.py"], tiers, known_tests=known)


def test_an_unimported_helper_only_tests_name_selects_those_tests() -> None:
    """A test starting the helper by path is its user; nothing else can be."""
    sel = _helper_route(["tests/autobahn/test_autobahn.py"])
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ("tests/test_a.py", "tests/autobahn/test_autobahn.py")
    assert sel.reasons == (
        "tests/autobahn/client.py is a test helper no test imports; the 1 test file(s) "
        "naming it run for it (e.g. tests/autobahn/test_autobahn.py).",
    )


def test_an_unimported_helper_no_test_names_runs_nothing_for_itself() -> None:
    """A type-check input or a script run by hand: no test can run it."""
    sel = _helper_route([])
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ("tests/test_a.py",)
    assert sel.reasons == (
        "tests/autobahn/client.py is a test helper no test imports or names, so no test runs it.",
    )


@pytest.mark.parametrize("readers", [None, ["tests/conftest.py"], ["tests/other_helper.py"]])
def test_an_unimported_helper_other_test_code_names_still_runs_everything(readers) -> None:
    """A conftest or helper naming it reaches tests unknown; one not read for is unknown."""
    sel = _helper_route(readers)
    assert sel.run_all
    assert "no test imports that helper" in sel.reasons[0]


def test_a_changed_helper_no_test_imports_or_names_needs_no_test() -> None:
    path = "tests/typing/typing_options.py"
    tiers = _tiers(inferred=[_inferred(path, path, "changed-test")])
    tiers["helper_readers"] = {path: []}
    sel = _select([path], tiers)
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ()
    tiers["helper_readers"] = {path: ["tests/test_typing.py"]}
    assert _select([path], tiers).test_files == ("tests/test_typing.py",)


def test_an_unimported_helper_still_runs_everything_when_a_peer_is_not_selected() -> None:
    tiers = _tiers(
        inferred=[
            _inferred("src/a.py", "tests/test_a.py", "import-graph"),
            _inferred("src/a.py", "tests/helpers.py", "import-graph"),
        ]
    )
    sel = _select(["src/a.py"], tiers, known_tests=["tests/test_a.py", "tests/test_b.py"])
    assert sel.run_all
    assert "reached through the test helper tests/helpers.py, and no test" in sel.reasons[0]
    # A test the graph cannot see into runs with every selection, so it counts.
    sel = _select(
        ["src/a.py"],
        tiers,
        known_tests=["tests/test_a.py", "tests/test_b.py"],
        unplaced_tests=["tests/test_b.py"],
    )
    assert not sel.run_all
    # So does a detected always-run test.
    sel = _select(
        ["src/a.py"],
        tiers,
        known_tests=["tests/test_a.py", "tests/test_b.py"],
        always_run_tests={"tests/test_b.py": "it runs the CLI in a subprocess"},
    )
    assert not sel.run_all


def test_coverage_does_not_hide_a_helper_route() -> None:
    tiers = _tiers(
        covered={
            "tests/test_a.py::t|run": {"test_file": "tests/test_a.py", "source_files": ["src/a.py"]}
        },
        inferred=[_inferred("src/a.py", "tests/helpers.py", "import-graph")],
    )
    assert _select(["src/a.py"], tiers).run_all


@pytest.mark.parametrize(
    ("kwargs", "start"),
    [
        ({"graph_error": "OperationalError: locked"}, "The graph could not be read"),
        ({"map_truncated": True}, "The per-test map is at its stored row cap"),
        ({"index_problem": "The index records two commits"}, "The index records two commits"),
        ({"index_gap": None}, "Cannot tell what changed since the index was built"),
    ],
)
def test_an_index_that_cannot_be_trusted_runs_everything(kwargs, start) -> None:
    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/test_a.py", "call-graph")])
    sel = _select(["src/a.py"], tiers, **kwargs)
    assert sel.run_all
    assert any(r.startswith(start) for r in sel.reasons), sel.reasons


def test_an_index_gap_no_one_traced_runs_everything() -> None:
    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/test_a.py", "call-graph")])
    assert _select(["src/a.py"], tiers, index_gap=["README.md"]).run_all is False
    stale = _select(["src/a.py"], tiers, index_gap=["README.md", "src/b.py"])
    assert stale.run_all
    assert "The index predates 1 changed file(s) outside this change (e.g. src/b.py)" in (
        stale.reasons[0]
    )
    unknown = _select(["src/a.py"], tiers, index_gap=None)
    assert unknown.run_all
    assert unknown.reasons[0].startswith("Cannot tell what changed since the index was built")


# -- an index behind the base -------------------------------------------------


def _behind(gap, inferred=(), **kwargs):
    """src/a.py changed; the index predates *gap*, every candidate in it rewired."""
    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/test_a.py", "call-graph"), *inferred])
    plan = plan_gap(gap, _NONE)
    plan = with_rewired(plan, plan.candidates, kwargs.pop("indexed_files", ()))
    return _select(["src/a.py"], tiers, index_gap=gap, gap=plan, **kwargs)


def test_an_index_behind_the_base_adds_the_tests_reaching_the_gap() -> None:
    sel = _behind(
        ["src/b.py", "src/c.py", "README.md"],
        inferred=[_inferred("src/b.py", "tests/test_b.py", "import-graph")],
    )
    assert sel.run_all is False
    assert sel.test_files == ("tests/test_a.py", "tests/test_b.py")
    # src/c.py has no test: it links none to the change, which is not a reason.
    assert "The index predates 2 changed file(s) outside this change" in sel.reasons[0]


@pytest.mark.parametrize(
    ("path", "why"),
    [
        ("uv.lock", "uv.lock changed after the index was built (1 such): dependencies"),
        ("web/tsconfig.json", "build or test configuration can change any test"),
        (".repowise/config.yaml", "Repowise's configuration changed"),
    ],
)
def test_configuration_changed_after_the_index_runs_everything(path, why) -> None:
    sel = _behind(["src/b.py", path])
    assert sel.run_all
    assert why in sel.reasons[0]
    assert plan_gap(["src/b.py", path], _NONE).candidates == ()


# -- a build file's name on an ordinary module ---------------------------------

_PROJECT = project_dirs(
    [
        "setup.py",
        "pyproject.toml",
        "libs/old/setup.cfg",
        "libs/old/setup.py",
        "libs/new/pyproject.toml",
        "libs/new/noxfile.py",
        "src/pkg/core/evidence/__init__.py",
        "src/pkg/core/evidence/setup.py",
        "tools/legacy/setup.py",
    ]
)


def test_project_dirs_are_the_root_and_dirs_with_a_manifest_no_module_can_be() -> None:
    # A setup.py does not vouch for its own directory.
    assert {".", "libs/old", "libs/new"} == _PROJECT


@pytest.mark.parametrize(
    "path", ["setup.py", "noxfile.py", "libs/old/setup.py", "libs/new/noxfile.py"]
)
def test_a_module_named_build_file_at_a_project_root_is_build_config(path) -> None:
    assert full_run_reason(path, project_dirs=_PROJECT) == BUILD_CONFIG_REASON


@pytest.mark.parametrize(
    "path", ["src/pkg/core/evidence/setup.py", "tools/legacy/setup.py", "src/pkg/noxfile.py"]
)
def test_a_module_named_build_file_away_from_a_project_root_is_code(path) -> None:
    assert full_run_reason(path, project_dirs=_PROJECT) is None
    # Without the checkout's files the name decides, which runs everything.
    assert full_run_reason(path) == BUILD_CONFIG_REASON


@pytest.mark.parametrize(
    "path", ["src/pkg/package.json", "src/pkg/Cargo.toml", "src/pkg/Makefile", "src/pkg/a/go.mod"]
)
def test_a_nested_data_manifest_stays_build_config(path) -> None:
    assert full_run_reason(path, project_dirs=_PROJECT) is not None


@pytest.mark.parametrize(
    "path", ["pytest.toml", ".pytest.toml", "libs/new/pytest.toml", ".pytest.ini"]
)
def test_a_pytest_toml_config_is_build_config(path) -> None:
    # pytest 9 reads its test roots from these, as from pytest.ini.
    assert full_run_reason(path, project_dirs=_PROJECT) == BUILD_CONFIG_REASON


def test_a_setup_module_is_selected_by_the_tests_reaching_it() -> None:
    path = "src/pkg/core/evidence/setup.py"
    tiers = _tiers(inferred=[_inferred(path, "tests/test_setup.py", "import-graph")])
    sel = _select([path], tiers, project_dirs=_PROJECT)
    assert sel.run_all is False
    assert sel.test_files == ("tests/test_setup.py",)
    # A module no test is known to reach still runs everything.
    assert _select(["tools/legacy/setup.py"], _tiers(), project_dirs=_PROJECT).run_all
    assert _select([path], tiers).run_all


def test_a_setup_module_changed_after_the_index_is_traced_not_a_full_run() -> None:
    path = "src/pkg/core/evidence/setup.py"
    assert plan_gap(["src/b.py", path], _NONE, project_dirs=_PROJECT).reasons == ()
    assert plan_gap(["src/b.py", "libs/old/setup.py"], _NONE, project_dirs=_PROJECT).reasons
    assert plan_gap(["src/b.py", path], _NONE).reasons


@pytest.mark.parametrize(
    "path",
    [
        "tests/fixtures/stacks/node/package.json",
        "tests/fixtures/stacks/rust/Cargo.toml",
        "tests/fixtures/stacks/maven/pom.xml",
    ],
)
def test_a_fixture_manifest_changed_after_the_index_is_test_data(path) -> None:
    assert plan_gap(["src/b.py", path], _NONE).reasons == ()
    assert plan_gap(["src/b.py", "package.json"], _NONE).reasons


def test_nothing_is_traced_when_the_change_runs_everything_anyway() -> None:
    assert plan_gap(["src/b.py"], _NONE, ["uv.lock", "src/a.py"]).candidates == ()
    assert plan_gap(["src/b.py"], _NONE, ["src/a.py"]).candidates == ("src/b.py",)


@pytest.mark.parametrize("path", [".github/workflows/ci.yml", "tests/fixtures/user.json"])
def test_ci_config_and_test_data_after_the_index_cannot_reach_the_change(path) -> None:
    assert _behind([path]).run_all is False
    assert plan_gap([path, "src/b.py", "ui/app.css"], _NONE).candidates == ("src/b.py",)


def test_a_production_package_init_after_the_index_stands_for_its_modules() -> None:
    files = ["pkg/__init__.py", "pkg/sub/x.py", "pkg/y.py", "other/z.py"]
    plan = plan_gap(["pkg/__init__.py", "other/z.py"], _NONE)
    assert with_rewired(plan, plan.candidates, files).targets == (
        "other/z.py",
        "pkg/__init__.py",
        "pkg/sub/x.py",
        "pkg/y.py",
    )
    # An __init__.py whose imports did not move stands for nothing.
    assert with_rewired(plan, ["other/z.py"], files).targets == ("other/z.py",)
    sel = _behind(
        ["pkg/__init__.py"],
        inferred=[_inferred("pkg/sub/x.py", "tests/test_x.py", "import-graph")],
        indexed_files=files,
    )
    assert sel.run_all is False and "tests/test_x.py" in sel.test_files


def test_a_gap_too_large_to_trace_runs_everything() -> None:
    gap = [f"src/m{i}.py" for i in range(MAX_INDEX_GAP + 1)]
    sel = _behind(gap)
    assert sel.run_all
    assert f"more than the {MAX_INDEX_GAP} worth tracing" in sel.reasons[0]
    assert plan_gap(gap, _NONE).candidates == ()


def test_a_test_deleted_after_the_index_is_not_a_stale_index() -> None:
    sel = _behind(
        ["src/b.py", "tests/test_b.py"],
        inferred=[_inferred("src/b.py", "tests/test_b.py", "import-graph")],
        missing=["tests/test_b.py"],
    )
    assert sel.run_all is False
    assert sel.test_files == ("tests/test_a.py",)


# The index: tests/test_c.py -> src/c.py -> src/a.py (the change);
# tests/test_b.py -> src/b.py -> src/x.py; tests/test_d.py -> src/d.py.
_INDEX = {"src/a.py": ("src/c.py",), "src/c.py": ("tests/test_c.py",)}
_INDEX |= {"src/x.py": ("src/b.py",), "src/b.py": ("tests/test_b.py",)}
_INDEX |= {"src/d.py": ("tests/test_d.py",)}
_FILES = {*_INDEX, *(t for ts in _INDEX.values() for t in ts), "src/y.py"}


def _split(rewirings, packages=(), index=_INDEX, added=()):
    from repowise.core.analysis.import_drift import Rewiring

    plan = GapPlan(candidates=tuple(rewirings), packages=frozenset(packages))
    found = {p: None if r is None else Rewiring(*map(frozenset, r)) for p, r in rewirings.items()}
    tests = [f for f in _FILES if f.startswith("tests/")]
    return split_rewired(plan, list(rewirings), found, [index], ["src/a.py"], _FILES, tests, added)


def test_a_rewired_gap_file_whose_new_edges_miss_the_change_adds_no_tests() -> None:
    # src/b.py now imports src/y.py, which reaches nothing changed.
    assert _split({"src/b.py": [["src/y.py"], [], []]}) == ([], ["src/b.py"])
    plan = with_rewired(plan_gap(["src/b.py"], _NONE), [], (), ["src/b.py"])
    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/test_a.py", "call-graph")])
    tiers["inferred"].append(_inferred("src/b.py", "tests/test_b.py", "import-graph"))
    sel = _select(["src/a.py"], tiers, index_gap=["src/b.py"], gap=plan)
    assert sel.test_files == ("tests/test_a.py",)
    assert "none of their new imports or strings leads to it" in " ".join(sel.reasons)


def test_a_rewired_gap_file_with_a_new_edge_onto_a_route_keeps_its_tests() -> None:
    # src/b.py now imports src/c.py, which reaches the change: test_b.py now does too.
    assert _split({"src/b.py": [["src/c.py"], [], []]}) == (["src/b.py"], [])
    # Through another rewired file: src/d.py now imports src/b.py.
    both = {"src/b.py": [["src/c.py"], [], []], "src/d.py": [["src/b.py"], [], []]}
    assert _split(both) == (["src/b.py", "src/d.py"], [])
    # Through a gained string naming a module on a route.
    assert _split({"src/b.py": [[], ["pkg", "c"], []]}) == (["src/b.py"], [])
    assert _split({"src/b.py": [[], [], ["src"]]}) == (["src/b.py"], [])
    plan = with_rewired(plan_gap(["src/b.py"], _NONE), ["src/b.py"], ())
    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/test_a.py", "call-graph")])
    tiers["inferred"].append(_inferred("src/b.py", "tests/test_b.py", "import-graph"))
    sel = _select(["src/a.py"], tiers, index_gap=["src/b.py"], gap=plan)
    assert sel.test_files == ("tests/test_a.py", "tests/test_b.py")


def test_a_rewired_gap_file_that_cannot_be_told_keeps_its_tests() -> None:
    # Unparseable (no rewiring), a new import of a file added since, a package init.
    assert _split({"src/b.py": None}) == (["src/b.py"], [])
    assert _split({"src/b.py": [["src/new.py"], [], []]}) == (["src/b.py"], [])
    assert _split({"src/b.py": [[], [], []]}, packages=["src/b.py"]) == (["src/b.py"], [])
    # A file reaching one that cannot be told may reach the change through it.
    unknown = {"src/d.py": None, "src/b.py": [["src/d.py"], [], []]}
    assert _split(unknown) == (["src/b.py", "src/d.py"], [])
    # A route never passes through a test: src/d.py depending on test_c.py
    # (which reaches the change) does not reach it.
    through_a_test = {**_INDEX, "tests/test_c.py": ("src/d.py",)}
    assert _split({"src/b.py": [["src/d.py"], [], []]}, index=through_a_test) == (
        [],
        ["src/b.py"],
    )
    # One already on a route in the index keeps its tests whatever it gained.
    assert _split({"src/c.py": [[], [], []]}) == (["src/c.py"], [])
    # A string naming a file added since, gained or not, may now reach it.
    held = {"src/b.py": [[], [], [], ["new"]]}
    assert _split(held) == ([], ["src/b.py"])
    assert _split(held, added=["src/new.py"]) == (["src/b.py"], [])
    # A package file's own name names only a package above the file: with
    # src/__init__.py on a route, "__init__.py" in src/b.py may name it, in
    # lib/z.py it cannot.
    on_route = {**_INDEX, "src/a.py": ("src/c.py", "src/__init__.py")}
    named = [[], ["__init__", "py"], []]
    assert _split({"src/b.py": named}, index=on_route) == (["src/b.py"], [])
    assert _split({"lib/z.py": named}, index=on_route) == ([], ["lib/z.py"])
    # A non-code index file is named by its own word: "index.html" in templates/.
    to_html = {**_INDEX, "src/a.py": ("src/c.py", "templates/index.html")}
    assert _split({"lib/z.py": [[], ["index", "html"], []]}, index=to_html) == (["lib/z.py"], [])
    # A test runs only itself, and may now walk a tree or spawn a process.
    assert _split({"tests/test_d.py": [[], [], []]}) == (["tests/test_d.py"], [])


def test_a_file_added_since_the_index_is_read_whole() -> None:
    from repowise.core.analysis.import_drift import Rewiring

    def split(new_imports):
        # src/b.py imports src/new.py (added since, so the index has no edges for it).
        rewirings = {
            "src/b.py": Rewiring(imports=frozenset({"src/new.py"})),
            "src/new.py": Rewiring(imports=frozenset(new_imports)),
        }
        plan = GapPlan(candidates=("src/b.py",))
        return split_rewired(
            plan, ["src/b.py"], rewirings, [_INDEX], ["src/a.py"], _FILES, (), ["src/new.py"]
        )

    # The added file imports only what reaches nothing changed: b.py's tests stay out.
    assert split({"src/y.py"}) == ([], ["src/b.py"])
    # It imports the change: b.py's tests now reach it through the added file.
    assert split({"src/a.py"}) == (["src/b.py"], [])


def test_a_gap_route_through_an_unimported_helper_runs_everything() -> None:
    sel = _behind(
        ["src/b.py"], inferred=[_inferred("src/b.py", "tests/helpers.py", "import-graph")]
    )
    assert sel.run_all
    assert sel.reasons[0].startswith(
        "Changed after the index was built: src/b.py is reached through the test helper"
    )


def test_the_inert_gap_reasons_name_real_full_run_groups() -> None:
    from repowise.core.analysis.test_selection import _FULL_RUN_GROUPS, _GAP_INERT

    assert {why for why, _ in _FULL_RUN_GROUPS} >= _GAP_INERT


# -- the subset ---------------------------------------------------------------


def test_the_subset_is_covering_ids_and_inferred_files() -> None:
    tiers = _tiers(
        covered={
            "tests/test_a.py::test_one|run": {
                "test_file": "tests/test_a.py",
                "source_files": ["src/a.py"],
            },
            "tests/test_a.py::test_one|setup": {
                "test_file": "tests/test_a.py",
                "source_files": ["src/a.py"],
            },
        },
        inferred=[
            _inferred("src/b.py", "tests/test_b.py", "call-graph"),
            _inferred("tests/test_c.py", "tests/test_c.py", "changed-test"),
        ],
    )
    sel = _select(["src/a.py", "src/b.py", "tests/test_c.py", "docs/guide.md"], tiers)
    assert not sel.run_all
    # Phases collapse to one node id.
    assert sel.tests == ("tests/test_a.py::test_one", "tests/test_b.py", "tests/test_c.py")
    assert sel.test_files == ("tests/test_a.py", "tests/test_b.py", "tests/test_c.py")
    assert sel.skipped_files == ("docs/guide.md",)
    assert sel.basis == {
        "docs/guide.md": "no-tests-needed",
        "src/a.py": "coverage",
        "src/b.py": "call-graph",
        "tests/test_c.py": "changed-test",
    }
    assert "1 changed file(s) are documentation: no tests needed." in sel.reasons


def test_a_node_id_is_rebased_on_the_resolved_test_file() -> None:
    # The runner ran from a package directory; the map resolved its file.
    tiers = _tiers(
        covered={"tests/test_a.py::T::test_x[1]|run": {
            "test_file": "pkg/tests/test_a.py", "source_files": ["pkg/a.py"]
        }}
    )
    assert _select(["pkg/a.py"], tiers).tests == ("pkg/tests/test_a.py::T::test_x[1]",)


def test_a_node_id_inside_a_whole_selected_file_is_dropped() -> None:
    tiers = _tiers(
        covered={"tests/test_a.py::test_one|run": {
            "test_file": "tests/test_a.py", "source_files": ["src/a.py"]
        }},
        inferred=[_inferred("src/b.py", "tests/test_a.py", "import-graph")],
    )
    assert _select(["src/a.py", "src/b.py"], tiers).tests == ("tests/test_a.py",)


def test_coverage_naming_a_test_without_a_file_runs_everything() -> None:
    tiers = _tiers(covered={"suite-label": {"test_file": None, "source_files": ["src/a.py"]}})
    sel = _select(["src/a.py"], tiers)
    assert sel.run_all
    assert sel.reasons == ("Coverage names suite-label for src/a.py, but not its file.",)


def test_always_run_is_appended_and_kept_on_a_full_run() -> None:
    config = TestSelectionConfig(always_run=("tests/test_smoke.py",))
    tiers = _tiers(inferred=[_inferred("src/b.py", "tests/test_b.py", "call-graph")])
    sel = _select(["src/b.py"], tiers, config=config)
    assert runner_args(sel, "pytest") == ["tests/test_b.py", "tests/test_smoke.py"]
    full = _select(["uv.lock"], config=config)
    assert full.to_dict()["always_run"] == ["tests/test_smoke.py"]
    assert runner_args(full, "pytest") == [RUN_ALL]


def test_a_stale_map_is_stated_for_the_files_it_matched_by_file() -> None:
    tiers = _tiers(
        covered={
            "t::x": {"test_file": "tests/test_a.py", "source_files": ["src/a.py"]},
            "t::y": {"test_file": "tests/test_b.py", "source_files": ["src/b.py"]},
        }
    )
    tiers["matched_by_file"] = ["src/b.py"]
    sel = _select(["src/a.py", "src/b.py"], tiers)
    assert not sel.run_all
    assert sel.reasons == (
        "The per-test map was measured at another commit, so covering tests of 1 changed "
        "file(s) are matched by file, not by changed line (e.g. src/b.py).",
    )
    # Every covered file matched by line: nothing to say.
    tiers["matched_by_file"] = []
    assert _select(["src/a.py", "src/b.py"], tiers).reasons == ()


# -- config -------------------------------------------------------------------


def test_config_reads_the_tests_block() -> None:
    cfg = TestSelectionConfig.from_repo_config(
        {"tests": {"full_run_on": ["schema/**"], "always_run": [" tests/test_smoke.py "]}}
    )
    assert cfg == TestSelectionConfig(("schema/**",), ("tests/test_smoke.py",))
    assert TestSelectionConfig.from_repo_config({}) == TestSelectionConfig()


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ("all", "tests must be a mapping"),
        ({"full_run_on": "schema/**"}, "tests.full_run_on must be a list of non-empty strings"),
        ({"always_run": ["ok", ""]}, "tests.always_run must be a list of non-empty strings"),
        ({"full_run": ["x"]}, "tests.full_run is not a setting"),
    ],
)
def test_config_refuses_what_it_cannot_use(block, message) -> None:
    with pytest.raises(ValueError, match=message):
        TestSelectionConfig.from_repo_config({"tests": block})


# -- runner arguments ---------------------------------------------------------


def _subset(tests=(), files=(), always=()):
    return Selection(run_all=False, reasons=(), tests=tests, test_files=files, always_run=always)


def test_pytest_gets_node_ids_and_files() -> None:
    sel = _subset(
        tests=("tests/test_a.py::test_x[a b]", "tests/test_b.py", "web/a.test.ts"),
        files=("tests/test_a.py", "tests/test_b.py", "web/a.test.ts"),
    )
    args = runner_args(sel, "pytest")
    assert args == ["tests/test_a.py::test_x[a b]", "tests/test_b.py"]
    # Quoted for a shell: the space inside the parameter id stays one argument.
    assert format_args(args) == "'tests/test_a.py::test_x[a b]' tests/test_b.py"


def test_go_gets_each_package_directory_once() -> None:
    sel = _subset(files=("a_test.go", "pkg/x/x_test.go", "pkg/x/y_test.go", "tests/test_a.py"))
    assert runner_args(sel, "go") == [".", "./pkg/x"]


def test_go_keeps_ranked_order_of_package_directories() -> None:
    # --prioritize rewrites test_files in likeliest-to-fail order; the Go
    # runner must keep that order instead of printing packages alphabetically.
    sel = _subset(files=("zeta/z_test.go", "alpha/a_test.go", "mid/m_test.go"))
    assert runner_args(sel, "go") == ["./zeta", "./alpha", "./mid"]


def test_go_appends_changed_packages_not_covered_by_test_files() -> None:
    sel = Selection(
        run_all=False,
        reasons=(),
        tests=("zeta/z_test.go",),
        test_files=("zeta/z_test.go",),
        packages=("pkg/q", "zeta"),
    )
    assert runner_args(sel, "go") == ["./zeta", "./pkg/q"]


def test_go_runs_the_package_of_every_changed_go_file_with_tests() -> None:
    """Same-package tests import nothing, so the graph alone can miss them."""
    tiers = _tiers(
        inferred=[
            _inferred("pkg/x/x.go", "cmd/main_test.go", "call-graph"),
            _inferred("pkg/y/y.go", "cmd/main_test.go", "call-graph"),
        ]
    )
    sel = _select(["pkg/x/x.go", "pkg/y/y.go"], tiers, go_test_dirs={"pkg/x", "cmd"})
    assert sel.packages == ("pkg/x",)
    assert runner_args(sel, "go") == ["./cmd", "./pkg/x"]


def test_jest_and_files_get_paths() -> None:
    sel = _subset(files=("web/a.test.ts", "web/b.spec.jsx", "tests/test_a.py"))
    assert runner_args(sel, "jest") == ["web/a.test.ts", "web/b.spec.jsx"]
    assert runner_args(sel, "files") == ["web/a.test.ts", "web/b.spec.jsx", "tests/test_a.py"]


@pytest.mark.parametrize(
    ("files", "runner"),
    [
        (("tests/test_a.py",), "pytest"),
        (("a_test.go", "pkg/b_test.go"), "go"),
        (("web/a.test.ts", "web/b.test.js"), "jest"),
        (("tests/test_a.py", "a_test.go"), "files"),
        ((), "files"),
    ],
)
def test_auto_picks_the_runner_every_selected_file_belongs_to(files, runner) -> None:
    assert resolve_runner(_subset(files=files), "auto") == runner
    assert resolve_runner(_subset(files=files), "jest") == "jest"


def test_a_full_run_prints_only_the_sentinel() -> None:
    full = Selection(run_all=True, reasons=("uv.lock changed",), test_files=("a_test.go",))
    for runner in ("pytest", "go", "jest", "files"):
        assert format_args(runner_args(full, runner)) == ":all"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("conftest.py", _KNOWN),
        ("tests/conftest.py", _KNOWN[:3]),
        ("tests/unit/conftest.py", _KNOWN[1:3]),
    ],
)
@pytest.mark.parametrize("deleted", [False, True])
def test_a_changed_conftest_selects_every_test_at_or_below_it(path, expected, deleted) -> None:
    changed, gone = ([], [path]) if deleted else ([path], [])
    sel = _select(changed, _tiers(), deleted=gone, known_tests=_KNOWN)
    assert not sel.run_all, sel.reasons
    assert sel.tests == expected
    assert sel.basis[path] == "conftest"
    # The change is the conftest itself: its tests are what it reaches.
    assert not sel.broadcast


def test_a_route_through_a_conftest_selects_the_tests_under_it() -> None:
    tiers = _tiers(
        inferred=[
            _inferred("src/a.py", "tests/unit/conftest.py", "import-graph"),
            _inferred("src/a.py", "other/test_c.py", "call-graph"),
        ]
    )
    sel = _select(["src/a.py"], tiers, known_tests=_KNOWN)
    assert not sel.run_all, sel.reasons
    assert sel.tests == ("other/test_c.py", "tests/unit/test_a.py", "tests/unit/sub/test_b.py")
    # They still run, but are counted apart from what the change reaches.
    assert sel.broadcast == dict.fromkeys(sel.tests[1:], "tests/unit/conftest.py")
    assert sel.reached_tests() == ["other/test_c.py"]
    assert "tests/unit/conftest.py is on its route" in sel.why["tests/unit/sub/test_b.py"]
    assert sel.to_dict()["broadcast"] == dict(sel.broadcast)


def test_a_test_the_conftest_broadcast_labels_is_broadcast_unless_evidence_reaches_it() -> None:
    tiers = _tiers(
        inferred=[
            _inferred("src/a.py", "tests/unit/conftest.py", "import-graph"),
            _inferred("src/a.py", "tests/unit/test_a.py", "conftest-broadcast"),
            _inferred("src/a.py", "tests/test_top.py", "conftest-broadcast"),
            _inferred("src/b.py", "tests/unit/sub/test_b.py", "import-graph"),
        ]
    )
    sel = _select(["src/a.py", "src/b.py"], tiers, known_tests=_KNOWN)
    assert not sel.run_all, sel.reasons
    assert set(sel.test_files) == set(_KNOWN) - {"other/test_c.py"}
    # src/b.py reaches test_b on its own; a broadcast row outside the
    # conftest's directory (an importer) still names that conftest.
    assert sel.broadcast == {
        "tests/unit/test_a.py": "tests/unit/conftest.py",
        "tests/test_top.py": "tests/unit/conftest.py",
    }
    assert sel.reached_tests() == ["tests/unit/sub/test_b.py"]


def test_a_full_run_or_a_plain_subset_has_no_broadcast() -> None:
    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/unit/test_a.py", "import-graph")])
    assert not _select(["src/a.py"], tiers, known_tests=_KNOWN).broadcast
    assert not _select(["uv.lock"], known_tests=_KNOWN).broadcast


def test_a_test_reached_only_by_a_long_import_chain_is_counted_apart_but_runs() -> None:
    tiers = _tiers(
        inferred=[
            _inferred("src/a.py", "tests/test_far.py", "import-graph"),
            _inferred("src/a.py", "tests/test_near.py", "import-graph"),
            _inferred("src/a.py", "tests/test_called.py", "call-graph"),
            _inferred("src/a.py", "tests/test_a.py", "import-graph"),
            _inferred("src/a.py", "tests/test_unmeasured.py", "import-graph"),
            _inferred("src/b.py", "tests/test_both.py", "import-graph"),
            _inferred("src/a.py", "tests/test_both.py", "call-graph"),
        ]
    )
    tiers["test_hops"] = {
        "tests/test_far.py": 3,
        "tests/test_near.py": 1,
        "tests/test_called.py": 4,
        "tests/test_a.py": 3,
        "tests/test_both.py": 5,
    }
    sel = _select(["src/a.py", "src/b.py"], tiers)
    assert not sel.run_all, sel.reasons
    # Every test still runs; only the long import-only one leaves the headline.
    assert len(sel.test_files) == 6
    assert sel.import_closure == {"tests/test_far.py": 3}
    assert "tests/test_far.py" not in sel.reached_tests()
    assert "import-closure: 3 hops away" in sel.why["tests/test_far.py"]
    # A direct importer, a call path (from any changed file), the paired name
    # and a test with no measured distance all stay in the headline.
    assert len(sel.reached_tests()) == 5


def test_a_test_importing_a_deleted_file_is_never_counted_apart() -> None:
    tiers = _tiers(
        inferred=[
            _inferred("src/gone.py", "tests/test_x.py", "import-graph"),
            _inferred("src/a.py", "tests/test_x.py", "import-graph"),
        ]
    )
    tiers["test_hops"] = {"tests/test_x.py": 4}
    sel = _select(["src/a.py"], tiers, deleted=["src/gone.py"])
    assert "tests/test_x.py" in sel.test_files and not sel.import_closure


def test_a_package_init_test_runs_and_names_why() -> None:
    tiers = _tiers(inferred=[_inferred("pkg/core.py", "tests/test_leaf.py", "package-init")])
    tiers["test_hops"] = {"tests/test_leaf.py": 3}
    sel = _select(["pkg/core.py"], tiers)
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ("tests/test_leaf.py",)
    assert sel.basis == {"pkg/core.py": "package-init"}
    assert "package-init: it imports a module under a package" in sel.why["tests/test_leaf.py"]
    # Import-time reach only, so far away it is counted apart, never dropped.
    assert sel.import_closure == {"tests/test_leaf.py": 3}


def test_a_covered_test_is_never_counted_apart() -> None:
    covered = {"tests/test_x.py::t": {"test_file": "tests/test_x.py", "source_files": ["src/a.py"]}}
    tiers = _tiers(covered=covered, inferred=[_inferred("src/a.py", "tests/test_x.py", "import-graph")])
    tiers["test_hops"] = {"tests/test_x.py": 4}
    assert not _select(["src/a.py"], tiers).import_closure


def test_a_route_through_an_imported_helper_selects_its_importers() -> None:
    tiers = _tiers(
        inferred=[
            _inferred("src/a.py", "tests/helpers.py", "import-graph"),
            _inferred("src/a.py", "tests/test_x.py", "import-graph"),
        ]
    )
    tiers["helper_importers"] = {"tests/helpers.py": ["tests/test_x.py"]}
    sel = _select(["src/a.py"], tiers)
    assert not sel.run_all, sel.reasons
    assert sel.tests == ("tests/test_x.py",)


@pytest.mark.parametrize("deleted", [False, True])
def test_a_changed_helper_selects_the_tests_that_import_it(deleted) -> None:
    path = "tests/helpers.py"
    changed, gone = ([], [path]) if deleted else ([path], [])
    tiers = _tiers(
        inferred=[
            _inferred(path, path, "changed-test"),
            _inferred(path, "tests/test_x.py", "import-graph"),
            _inferred(path, "tests/test_y.py", "import-graph"),
        ]
    )
    tiers["helper_importers"] = {path: ["tests/test_x.py"], "tests/test_x.py": ["tests/test_y.py"]}
    sel = _select(changed, tiers, deleted=gone)
    assert not sel.run_all, sel.reasons
    assert sel.tests == ("tests/test_x.py", "tests/test_y.py")
    assert sel.basis[path] == "helper-importers"


# -- what the graph cannot see ------------------------------------------------


def test_a_doc_some_code_names_runs_everything() -> None:
    readers = {"docs/agent/TOOLS.md": "tests/unit/test_tools.py"}
    sel = _select(["docs/agent/TOOLS.md", "docs/guide.md"], doc_readers=readers)
    assert sel.run_all
    assert sel.reasons[0] == (
        "docs/agent/TOOLS.md is named by tests/unit/test_tools.py, so a test may read it; "
        "the tests that do are not tracked."
    )
    assert sel.basis == {"docs/agent/TOOLS.md": "full-run", "docs/guide.md": "no-tests-needed"}


def test_doc_readers_are_code_naming_the_doc_or_a_doctest_glob() -> None:
    docs = ["README.md", "docs/guide.md"]
    sources = [
        ("pyproject.toml", 'readme = "README.md"\n'),
        ("src/help.py", 'HINT = "use --doctest-glob"\n'),
        ("tests/test_readme.py", 'ROOT / "README.md"\n'),
    ]
    assert doc_readers(docs, sources) == {"README.md": "tests/test_readme.py"}
    glob = [("pytest.ini", "[pytest]\naddopts = --doctest-glob='*.md'\n")]
    assert doc_readers(docs, glob) == {"README.md": "pytest.ini", "docs/guide.md": "pytest.ini"}


@pytest.mark.parametrize(
    ("path", "text", "loads"),
    [
        ("tests/conftest.py", 'pytest_plugins = ["tests.plugins.db"]\n', True),
        ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-p tests.plugin"\n', True),
        ("pytest.ini", "[pytest]\naddopts = -p no:cacheprovider -v\n", False),
        ("tests/test_a.py", 'pytest_plugins = ["x"]\n', False),
    ],
)
def test_plugin_loader_finds_plugins_loaded_by_name(path, text, loads) -> None:
    assert (plugin_loader([(path, text)]) == path) is loads


def test_a_helper_is_unknown_while_plugins_are_loaded_by_name() -> None:
    """A plugin's fixtures reach tests that never import it."""
    path = "tests/plugins/db.py"
    tiers = _tiers(
        inferred=[
            _inferred(path, path, "changed-test"),
            _inferred(path, "tests/test_x.py", "import-graph"),
        ]
    )
    tiers["helper_importers"] = {path: ["tests/test_x.py"]}
    assert not _select([path], tiers).run_all
    sel = _select([path], tiers, plugin_loader="tests/conftest.py")
    assert sel.run_all
    assert "tests/conftest.py loads pytest plugins by name" in sel.reasons[0]
    route = _tiers(
        inferred=[
            _inferred("src/a.py", path, "import-graph"),
            _inferred("src/a.py", "tests/test_x.py", "import-graph"),
        ]
    )
    route["helper_importers"] = {path: ["tests/test_x.py"]}
    reached = _select(["src/a.py"], route, plugin_loader="tests/conftest.py")
    assert reached.run_all
    assert reached.reasons[0].startswith("src/a.py is reached through a test helper:")


def test_a_test_the_graph_cannot_see_into_runs_with_every_subset() -> None:
    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/test_a.py", "import-graph")])
    sel = _select(["src/a.py"], tiers, unplaced_tests=["tests/test_cli.py"])
    assert not sel.run_all
    assert sel.tests == ("tests/test_a.py", "tests/test_cli.py")
    assert (
        "1 test file(s) the graph cannot see into run with every selection "
        "(e.g. tests/test_cli.py)." in sel.reasons
    )
    # Documentation alone still needs no test.
    assert _select(["docs/guide.md"], unplaced_tests=["tests/test_cli.py"]).tests == ()


def test_a_test_found_walking_the_tree_runs_with_every_subset_and_says_why() -> None:
    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/test_a.py", "import-graph")])
    lint = {"tests/test_no_copies.py": "it lists and reads files under a source directory"}
    sel = _select(
        ["src/a.py"],
        tiers,
        always_run_tests={**lint, "tests/test_gone.py": "it runs `tool` in a child process"},
        known_tests=["tests/test_a.py", "tests/test_no_copies.py"],
    )
    assert not sel.run_all
    # A detected test the checkout no longer has is left out.
    assert sel.tests == ("tests/test_a.py", "tests/test_no_copies.py")
    assert (
        "1 test file(s) that reach code outside their imports run with every selection "
        "(e.g. tests/test_no_copies.py: it lists and reads files under a source directory)."
        in sel.reasons
    )
    assert sel.why == {
        "tests/test_a.py": "src/a.py changed (import-graph)",
        "tests/test_no_copies.py": (
            "runs with every subset: it lists and reads files under a source directory"
        ),
    }


def test_a_spring_boot_test_runs_when_a_controller_changes() -> None:
    controller = "src/main/java/org/x/owner/OwnerController.java"
    slice_test = "src/test/java/org/x/owner/OwnerControllerTests.java"
    boot_test = "src/test/java/org/x/PetClinicIntegrationTests.java"
    spring = "it loads the whole Spring application context (@SpringBootTest)"
    tiers = _tiers(inferred=[_inferred(controller, slice_test, "import-graph")])
    sel = _select(
        [controller],
        tiers,
        always_run_tests={boot_test: spring},
        known_tests=[slice_test, boot_test],
    )
    assert not sel.run_all
    assert sel.tests == (slice_test, boot_test)
    assert sel.why[boot_test] == f"runs with every subset: {spring}"


def test_explain_says_what_selected_a_test_or_that_nothing_did() -> None:
    from repowise.core.analysis.test_selection import explain_test

    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/test_a.py", "call-graph")])
    sel = _select(["src/a.py"], tiers, config=TestSelectionConfig(always_run=("tests/smoke",)))
    assert explain_test(sel, "tests/test_a.py::test_one") == (
        True,
        ["Selected: src/a.py changed (call-graph)."],
    )
    assert explain_test(sel, "tests/smoke")[0] is True
    selected, lines = explain_test(sel, "tests/test_b.py")
    assert not selected and lines[0].startswith("Not selected: no changed file reaches it")
    full = _select(["uv.lock"])
    assert explain_test(full, "tests/test_b.py") == (
        True,
        ["Every test runs:", "uv.lock changed: dependencies can change any test."],
    )



def test_explain_names_a_conftest_import_check() -> None:
    from repowise.core.analysis.test_selection import explain_test

    tiers = _tiers(inferred=[_inferred("src/a.py", "tests/test_a.py", "conftest-import-check")])
    selected, lines = explain_test(_select(["src/a.py"], tiers), "tests/test_a.py")
    assert selected
    assert "this test is that conftest's import check" in lines[0]

def test_a_test_named_module_pytest_does_not_collect_is_not_runnable() -> None:
    """``core/test_paths.py`` is test-shaped, but a bare pytest never collects it."""
    config = '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
    roots = read_pytest_roots([("pyproject.toml", config)])
    assert not is_runnable_test("src/pkg/test_paths.py", roots)
    assert is_runnable_test("tests/test_a.py", roots)
    assert is_runnable_test("src/pkg/tests/test_b.py", roots)
    # With no config the name decides, as it does for pytest.
    assert is_runnable_test("src/pkg/test_paths.py")


def test_a_test_named_php_class_phpunit_does_not_collect_is_not_runnable() -> None:
    """``src/Testing/Attributes/UnitTest.php`` is test-shaped, but PHPUnit never collects it."""
    config = (
        '<phpunit><testsuites><testsuite name="Suite">'
        '<directory suffix="Test.php">./tests</directory>'
        '</testsuite></testsuites></phpunit>'
    )
    roots = read_phpunit_roots([("phpunit.xml.dist", config)])
    assert not is_runnable_test("src/Testing/Attributes/UnitTest.php", phpunit_roots=roots)
    assert is_runnable_test("tests/RouterTest.php", phpunit_roots=roots)
    assert is_runnable_test("tests/sub/DeepTest.php", phpunit_roots=roots)
    # With no config the name decides.
    assert is_runnable_test("src/Testing/Attributes/UnitTest.php")


def test_a_runner_gets_only_its_own_always_run_tests_and_hears_of_the_rest() -> None:
    config = TestSelectionConfig(
        always_run=("tests/test_smoke.py", "apps/android/FooTest.kt", "e2e/")
    )
    tiers = _tiers(inferred=[_inferred("src/b.py", "tests/test_b.py", "call-graph")])
    sel = _select(["src/b.py"], tiers, config=config, unplaced_tests=["ui/a.test.ts"])
    assert runner_args(sel, "pytest") == ["tests/test_b.py", "tests/test_smoke.py", "e2e/"]
    assert runner_args(sel, "jest") == ["ui/a.test.ts", "e2e/"]
    assert runner_args(sel, "files") == [
        "tests/test_b.py",
        "ui/a.test.ts",
        "tests/test_smoke.py",
        "apps/android/FooTest.kt",
        "e2e/",
    ]
    assert left_out(sel, "pytest") == {"files": ["apps/android/FooTest.kt"], "jest": ["ui/a.test.ts"]}
    assert runner_notes(sel, "pytest") == [
        "Selected tests for other runners are not in these pytest arguments (1 for files, "
        "1 for jest; e.g. ui/a.test.ts); run them in a job per runner."
    ]
    # Tests the indexer found walking the tree are split the same way.
    walked = _select(
        ["src/b.py"], tiers, known_tests=["tests/test_b.py", "app/LintTest.kt"],
        always_run_tests={"app/LintTest.kt": "it lists and reads files under a source directory"},
    )
    assert left_out(walked, "pytest") == {"files": ["app/LintTest.kt"]}
    assert runner_args(walked, "pytest") == ["tests/test_b.py"]
    # Case-blind: an upper-case extension is still the runner's own.
    upper = _select(["src/b.py"], tiers, unplaced_tests=["ui/B.TEST.TS", "tests/TEST_C.PY"])
    assert runner_args(upper, "jest") == ["ui/B.TEST.TS"]
    assert runner_args(upper, "pytest") == ["tests/test_b.py", "tests/TEST_C.PY"]
    assert runner_notes(sel, "files") == []
    assert runner_notes(_select(["uv.lock"], config=config), "pytest") == []


def test_an_apex_test_class_is_test_code() -> None:
    path = "force-app/main/default/classes/AccountServiceTest.cls"
    assert is_runnable_test(path)
    sel = _select([path], _tiers())
    assert not any("is not code" in r for r in sel.reasons), sel.reasons


def test_perl_tests_are_collected_and_their_helpers_are_code() -> None:
    assert is_runnable_test("t/basic.t")
    assert is_runnable_test("xt/author.t")
    assert is_code_file("t/lib/Helper.pm") and is_code_file("bin/run.pl")
    assert is_test_helper("t/lib/Helper.pm")
    assert not is_runnable_test("t/lib/Helper.pm")


@pytest.mark.parametrize("suffix", [".h", ".hh", ".hpp", ".hxx", ".cxx"])
def test_c_and_cpp_headers_are_code(suffix: str) -> None:
    assert is_code_file(f"include/shape/area{suffix}")


@pytest.mark.parametrize(
    "header",
    [
        "tests/shape_test_helpers.h",
        "tests/area_test.hpp",
        "tests/test_area.hxx",
        "include/shape/test_macros.hh",
    ],
)
def test_a_header_named_like_a_test_is_a_helper(header: str) -> None:
    """A runner builds the source file including it, never the header."""
    assert is_test_helper(header)
    assert not is_runnable_test(header)
    assert not is_runnable_test(header, is_test=True)


def test_a_cxx_source_named_like_a_test_is_still_one() -> None:
    assert is_runnable_test("tests/area_test.cxx")


def test_a_changed_test_header_no_test_includes_runs_everything() -> None:
    """Selecting the header itself would run no test at all."""
    path = "include/shape/test_macros.hpp"
    sel = _select([path], _tiers(inferred=[_inferred(path, path, "changed-test")]))
    assert sel.run_all
    assert sel.reasons[0].startswith(f"{path} is a test helper no test imports")


def test_a_changed_test_header_selects_the_tests_that_include_it() -> None:
    path = "tests/shape_test_helpers.h"
    tiers = _tiers(
        inferred=[
            _inferred(path, path, "changed-test"),
            _inferred(path, "tests/volume_test.cc", "call-graph"),
        ]
    )
    tiers["helper_importers"] = {path: ["tests/volume_test.cc"]}
    sel = _select([path], tiers, known_tests=["tests/area_test.cc", "tests/volume_test.cc"])
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ("tests/volume_test.cc",)


# -- changes inside function bodies ----------------------------------------------


def _function_tiers(**extra):
    tiers = _tiers(
        covered={
            "tests/test_a.py::t|run": {"test_file": "tests/test_a.py", "source_files": ["src/a.py"]}
        },
        **extra,
    )
    tiers["function_covered"] = ["src/a.py"]
    tiers["measured_test_files"] = ["tests/test_a.py", "tests/test_wide.py"]
    return tiers


def test_a_change_inside_covered_functions_runs_their_test_files_whole() -> None:
    """A fixture set up once per file runs the change for tests coverage did not credit."""
    tiers = _function_tiers(
        inferred=[
            _inferred("src/a.py", "tests/test_wide.py", "import-graph"),
            _inferred("src/a.py", "tests/conftest.py", "import-graph"),
        ]
    )
    selection = _select(["src/a.py"], tiers, known_tests=["tests/test_a.py", "tests/test_wide.py"])
    assert not selection.run_all
    assert selection.test_files == ("tests/test_a.py",)
    assert selection.tests == ("tests/test_a.py",)
    assert "it covers the changed function lines" in selection.why["tests/test_a.py"]
    assert any(
        r.startswith("src/a.py: 1 test file(s) cover the changed function lines")
        for r in selection.reasons
    )
    assert selection.broadcast == {}


def test_a_test_the_map_never_ran_keeps_the_graphs_word() -> None:
    tiers = _function_tiers(inferred=[_inferred("src/a.py", "tests/test_new.py", "import-graph")])
    selection = _select(["src/a.py"], tiers)
    assert set(selection.test_files) == {"tests/test_a.py", "tests/test_new.py"}
    assert any("1 test file(s) the map never ran still run for it" in r for r in selection.reasons)


def test_a_module_level_change_keeps_the_graph_tests_beside_coverage() -> None:
    tiers = _tiers(
        covered={
            "tests/test_a.py::t|run": {"test_file": "tests/test_a.py", "source_files": ["src/a.py"]}
        },
        inferred=[_inferred("src/a.py", "tests/test_wide.py", "import-graph")],
    )
    selection = _select(["src/a.py"], tiers)
    assert set(selection.test_files) == {"tests/test_a.py", "tests/test_wide.py"}
    assert selection.tests == ("tests/test_a.py::t", "tests/test_wide.py")


def _module_tiers(readers: list[str], **extra):
    tiers = _tiers(
        covered={
            "tests/test_a.py::t|run": {"test_file": "tests/test_a.py", "source_files": ["src/a.py"]}
        },
        **extra,
    )
    tiers["module_covered"] = {"src/a.py": readers}
    tiers["measured_test_files"] = ["tests/test_a.py", "tests/test_wide.py", "tests/test_far.py"]
    return tiers


def test_a_module_level_change_runs_the_tests_reading_its_names() -> None:
    """A measured test that ran no code reading a changed name, and imports none, is left out."""
    tiers = _module_tiers(
        ["tests/test_a.py", "tests/test_far.py"],
        inferred=[
            _inferred("src/a.py", "tests/test_wide.py", "import-graph"),
            _inferred("src/a.py", "tests/test_new.py", "import-graph"),
        ],
    )
    selection = _select(["src/a.py"], tiers)
    assert not selection.run_all
    # test_far reads a changed name through a module the graph walk did not name;
    # test_new was never measured, so the graph's word stands.
    assert set(selection.test_files) == {
        "tests/test_a.py",
        "tests/test_far.py",
        "tests/test_new.py",
    }
    assert "module-readers" in selection.why["tests/test_far.py"]
    assert any(
        r.startswith("src/a.py: 2 test file(s) ran code reading a name its module-level change")
        and "1 test file(s) the map never ran still run for it" in r
        for r in selection.reasons
    )


def test_function_coverage_still_runs_the_tests_every_subset_runs() -> None:
    selection = _select(["src/a.py"], _function_tiers(), unplaced_tests=["tests/test_z.py"])
    assert set(selection.test_files) == {"tests/test_a.py", "tests/test_z.py"}


def test_tcl_dot_test_files_are_collected_and_their_helpers_are_code() -> None:
    assert is_runnable_test("tests/parser.test", is_test=True)
    assert is_runnable_test("generic/parser.test", is_test=True)
    assert not is_runnable_test("tests/parser.test")
    assert not is_runnable_test("lib/api.test")
    assert not is_runnable_test("data/input.test")
    assert not is_runnable_test("data/input.test", is_test=False)
    assert is_code_file("tests/helpers.tcl") and is_test_helper("tests/helpers.tcl")
    assert not is_runnable_test("tests/all.tcl")
    assert not is_runnable_test("tests/helpers.tcl")


def test_indexed_tcl_test_outside_test_tree_is_selected() -> None:
    test = "generic/parser.test"
    tiers = _tiers(inferred=[_inferred("lib/parser.tcl", test, "import-graph")])
    sel = _select(["lib/parser.tcl"], tiers, known_tests=[test])
    assert not sel.run_all
    assert sel.test_files == (test,)


@pytest.mark.parametrize("test", ["generic/parser.test", "tests/parser.test"])
def test_changed_indexed_tcl_test_selects_itself(test: str) -> None:
    tiers = _tiers(inferred=[_inferred(test, test, "changed-test")])
    sel = _select([test], tiers, known_tests=[test])
    assert not sel.run_all
    assert sel.test_files == (test,)


def test_checkout_tcl_tests_are_detected_from_contents() -> None:
    from types import SimpleNamespace

    from repowise.core.analysis.test_collection import (
        Checkout,
        empty_result,
        select,
    )

    texts = {
        "generic/parser.test": "package require tcltest\n",
        "tests/test_py.py": "def test_ok(): pass\n",
        "tests/input.test": "plain data\n",
        "tests/missing.test": None,
    }
    checkout = Checkout(
        tracked=list(texts),
        pytest_texts=[],
        roots=read_pytest_roots(()),
        read=texts.get,
        exists=lambda path: path in texts,
    )
    tests, unreadable = checkout.tests
    assert tests == ["generic/parser.test", "tests/test_py.py"]
    assert unreadable == ["tests/missing.test"]

    change = SimpleNamespace(files={"lib/a.tcl": None}, deleted=set(), label="HEAD")
    plan = SimpleNamespace(namers={}, scopes={}, project_dirs=set())
    sel = select(change, empty_result(1), _NONE, checkout, plan)
    assert sel.run_all
    assert any("Cannot read tests/missing.test" in r for r in sel.reasons)


def test_conftest_import_check_recognizes_indexed_tcl_tests() -> None:
    from repowise.core.analysis.conftest_routes import _add_import_check, _Scope

    scope = _Scope({}, {}, ["tests/a.test", "tests/b.test"], True)
    chosen: dict[str, str] = {}
    assert _add_import_check("tests/conftest.py", chosen, scope) == "tests/a.test"
    assert _add_import_check("tests/conftest.py", chosen, scope) is None
    assert chosen == {"tests/a.test": "conftest-import-check"}


@pytest.mark.parametrize("path", ["src/Button.stories.tsx", "packages/ui/.storybook/preview.ts"])
def test_storybook_material_does_not_force_a_full_run(path: str) -> None:
    assert full_run_reason(path) is None
    assert full_run_reason(path, extra=[path]) == "it matches tests.full_run_on"
