"""The ``impacted-tests`` resolution path: changed lines -> impacted tests.

Exercises :func:`resolve_impacted` against a seeded ``test_coverage`` table so
the honest outcomes are pinned and stay distinguishable: a coverage-backed hit,
an inferred candidate when a changed file has no coverage rows (the import graph
first, a filename-pattern guess second), and "unknown" when nothing knows of a
test. The diff parser and CRUD line-intersection are tested separately.
"""

from __future__ import annotations

import pytest

from repowise.core.analysis.health.coverage import TestCoverage
from repowise.core.analysis.test_collection import empty_result as _empty_result
from repowise.core.analysis.test_collection import resolve_impacted as _resolve_impacted
from repowise.core.persistence.crud import save_test_coverage
from tests.unit.persistence.helpers import insert_repo

# Repo tree the filename-pattern fallback resolves guesses against.
_REPO_KEYS = {
    "src/foo.py",
    "src/bar.py",
    "src/lonely.py",
    "tests/test_bar.py",
}


def _rec(test_id: str, source_file: str, lines: list[int], test_file: str):
    return TestCoverage(
        test_id=test_id,
        file_path=source_file,
        covered_lines=lines,
        source_format="coverage.py",
        test_file=test_file,
    )


async def _seed(async_session):
    repo = await insert_repo(async_session)
    await save_test_coverage(
        async_session,
        repo.id,
        [
            _rec("tests/test_foo.py::test_a|run", "src/foo.py", [1, 2, 3], "tests/test_foo.py"),
            _rec("tests/test_foo.py::test_b|run", "src/foo.py", [8, 9], "tests/test_foo.py"),
        ],
        source_format="coverage.py",
    )
    await async_session.commit()
    return repo


async def test_covered_change_returns_exact_tests(async_session) -> None:
    repo = await _seed(async_session)
    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"src/foo.py": {2}}, _REPO_KEYS, out)

    assert set(out["covered"]) == {"tests/test_foo.py::test_a|run"}
    assert out["covered"]["tests/test_foo.py::test_a|run"]["source_files"] == ["src/foo.py"]
    assert out["inferred"] == []
    assert out["unknown"] == []


async def test_change_missing_covered_lines_falls_to_guess_or_unknown(async_session) -> None:
    repo = await _seed(async_session)
    out = _empty_result(3)
    # foo.py line 99 has no covering test; bar.py has no coverage at all but a
    # paired test; lonely.py has neither coverage nor a paired test.
    changed = {"src/foo.py": {99}, "src/bar.py": {5}, "src/lonely.py": {1}}
    await _resolve_impacted(async_session, repo.id, changed, _REPO_KEYS, out)

    # foo.py: had rows for the file but none intersect line 99, and its pair
    # (test_foo.py) is NOT in _REPO_KEYS, so it lands in unknown.
    assert "src/foo.py" in out["unknown"]
    assert "src/lonely.py" in out["unknown"]
    # No graph rows are seeded here, so the filename pattern is what answers.
    assert out["inferred"] == [
        {"source_file": "src/bar.py", "test_file": "tests/test_bar.py", "via": "filename-pattern"}
    ]
    assert out["covered"] == {}


async def test_one_test_covering_multiple_changed_files_dedupes(async_session) -> None:
    repo = await insert_repo(async_session)
    await save_test_coverage(
        async_session,
        repo.id,
        [
            _rec("t::shared|run", "src/foo.py", [1], "tests/t.py"),
            _rec("t::shared|run", "src/bar.py", [2], "tests/t.py"),
        ],
        source_format="coverage.py",
    )
    await async_session.commit()

    out = _empty_result(2)
    await _resolve_impacted(
        async_session, repo.id, {"src/foo.py": {1}, "src/bar.py": {2}}, _REPO_KEYS, out
    )
    assert set(out["covered"]) == {"t::shared|run"}
    assert sorted(out["covered"]["t::shared|run"]["source_files"]) == ["src/bar.py", "src/foo.py"]


async def test_import_graph_answers_before_the_filename_pattern(async_session) -> None:
    """A recorded edge beats a name-shaped guess, and says so.

    ``src/bar.py`` has both: a graph edge from a behaviour-named test and a
    conventionally named ``tests/test_bar.py``. The graph is the one with
    evidence behind it, so it is the one reported.
    """
    from repowise.core.persistence.models import GraphEdge, GraphNode

    repo = await insert_repo(async_session)
    for path, is_test in (
        ("tests/test_round_trips.py", True),
        ("tests/test_bar.py", True),
        ("src/bar.py", False),
    ):
        async_session.add(
            GraphNode(repository_id=repo.id, node_id=path, node_type="file", is_test=is_test)
        )
    async_session.add(
        GraphEdge(
            repository_id=repo.id,
            source_node_id="tests/test_round_trips.py",
            target_node_id="src/bar.py",
            edge_type="imports",
        )
    )
    await async_session.commit()

    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"src/bar.py": {5}}, _REPO_KEYS, out)

    assert out["inferred"] == [
        {
            "source_file": "src/bar.py",
            "test_file": "tests/test_round_trips.py",
            "via": "import-graph",
        }
    ]
    assert out["unknown"] == []


async def test_a_changed_test_file_is_its_own_candidate(async_session) -> None:
    """"That test has no test" is true and useless; run the test you changed."""
    from repowise.core.persistence.models import GraphNode

    repo = await insert_repo(async_session)
    async_session.add(
        GraphNode(
            repository_id=repo.id,
            node_id="tests/test_bar.py",
            node_type="file",
            is_test=True,
        )
    )
    await async_session.commit()

    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"tests/test_bar.py": {1}}, _REPO_KEYS, out)

    assert out["inferred"] == [
        {
            "source_file": "tests/test_bar.py",
            "test_file": "tests/test_bar.py",
            "via": "changed-test",
        }
    ]
    assert out["unknown"] == []
    assert out["test_hops"] == {"tests/test_bar.py": 0}


async def _graph(session, repo_id, tests: set[str], files: set[str], imports: list[tuple]):
    """File nodes (tests flagged) and ``imports`` edges ``(importer, imported)``."""
    from repowise.core.persistence.models import GraphEdge, GraphNode

    for path in sorted(tests | files):
        session.add(
            GraphNode(repository_id=repo_id, node_id=path, node_type="file", is_test=path in tests)
        )
    for source, target in imports:
        session.add(
            GraphEdge(
                repository_id=repo_id,
                source_node_id=source,
                target_node_id=target,
                edge_type="imports",
            )
        )
    await session.commit()


def _pairs(out: dict, source: str) -> dict[str, str]:
    return {g["test_file"]: g["via"] for g in out["inferred"] if g["source_file"] == source}


async def test_the_import_graph_reaches_tests_through_modules_and_other_tests(
    async_session,
) -> None:
    """A test two imports away, and one importing a test that reaches it, still run it."""
    repo = await insert_repo(async_session)
    await _graph(
        async_session,
        repo.id,
        tests={"tests/test_api.py", "tests/base.py", "tests/test_child.py"},
        files={"src/api.py", "src/core.py"},
        imports=[
            ("src/api.py", "src/core.py"),
            ("tests/test_api.py", "src/api.py"),
            ("tests/base.py", "src/core.py"),
            ("tests/test_child.py", "tests/base.py"),
        ],
    )

    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"src/core.py": {1}}, set(), out)

    assert _pairs(out, "src/core.py") == {
        "tests/base.py": "import-graph",
        "tests/test_api.py": "import-graph",
        "tests/test_child.py": "import-graph",
    }
    assert out["unknown"] == []
    # Fewest dependency hops from the change, for ordering; 1 is a direct import.
    assert out["test_hops"] == {
        "tests/base.py": 1,
        "tests/test_api.py": 2,
        "tests/test_child.py": 2,
    }


async def test_graph_candidates_are_not_capped(async_session) -> None:
    from repowise.core.analysis.test_reachability import MAX_TESTS_PER_TARGET

    repo = await insert_repo(async_session)
    tests = {f"tests/test_{i:03}.py" for i in range(MAX_TESTS_PER_TARGET + 5)}
    await _graph(
        async_session, repo.id, tests, {"src/hub.py"}, [(t, "src/hub.py") for t in tests]
    )

    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"src/hub.py": {1}}, set(), out)
    assert set(_pairs(out, "src/hub.py")) == tests


async def test_a_package_init_reaching_the_change_reaches_every_module_under_it(
    async_session,
) -> None:
    """Importing ``pkg.a.leaf`` runs ``pkg/__init__.py`` and ``pkg/a/__init__.py`` first."""
    repo = await insert_repo(async_session)
    await _graph(
        async_session,
        repo.id,
        tests={"tests/test_leaf.py", "tests/test_other.py", "tests/test_core.py"},
        files={"pkg/__init__.py", "pkg/a/__init__.py", "pkg/a/leaf.py", "pkg/core.py", "other/x.py"},
        imports=[
            ("pkg/__init__.py", "pkg/core.py"),
            ("tests/test_leaf.py", "pkg/a/leaf.py"),
            ("tests/test_other.py", "other/x.py"),
            ("tests/test_core.py", "pkg/core.py"),
        ],
    )

    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"pkg/core.py": {1}}, set(), out)

    assert _pairs(out, "pkg/core.py") == {
        "tests/test_core.py": "import-graph",
        "tests/test_leaf.py": "package-init",
    }


async def test_a_python_type_checking_import_is_no_route_but_a_typescript_one_is(
    async_session,
) -> None:
    """``if TYPE_CHECKING:`` never runs; ts-jest compiles ``import type`` with the test."""
    repo = await insert_repo(async_session)
    await _graph(
        async_session,
        repo.id,
        tests={"tests/test_leaf.py", "tests/test_core.py", "web/a.test.ts"},
        files={"pkg/__init__.py", "pkg/a/leaf.py", "pkg/core.py", "web/types.ts"},
        imports=[("tests/test_leaf.py", "pkg/a/leaf.py"), ("tests/test_core.py", "pkg/core.py")],
    )
    await _add_edge(async_session, repo.id, "pkg/__init__.py", "pkg/core.py", "imports", type_only=True)
    await _add_edge(async_session, repo.id, "web/a.test.ts", "web/types.ts", "imports", type_only=True)

    out = _empty_result(2)
    await _resolve_impacted(
        async_session, repo.id, {"pkg/core.py": {1}, "web/types.ts": {1}}, set(), out
    )

    assert _pairs(out, "pkg/core.py") == {"tests/test_core.py": "import-graph"}
    assert _pairs(out, "web/types.ts") == {"web/a.test.ts": "import-graph"}


async def _lazy_package(session, repo_id, init_to_mid: dict, mid_to_core: dict) -> None:
    """``pkg/__init__.py`` -> ``pkg/mid.py`` -> ``pkg/core.py`` with the given edge flags."""
    await _graph(
        session,
        repo_id,
        tests={"tests/test_leaf.py", "tests/test_pkg.py", "tests/test_far.py"},
        files={"pkg/__init__.py", "pkg/a/leaf.py", "pkg/mid.py", "pkg/core.py", "app/caller.py"},
        imports=[
            ("tests/test_leaf.py", "pkg/a/leaf.py"),
            ("tests/test_pkg.py", "pkg/__init__.py"),
            ("tests/test_far.py", "app/caller.py"),
        ],
    )
    await _add_edge(session, repo_id, "pkg/__init__.py", "pkg/mid.py", "imports", **init_to_mid)
    await _add_edge(session, repo_id, "pkg/mid.py", "pkg/core.py", "imports", **mid_to_core)
    await _add_edge(session, repo_id, "app/caller.py", "pkg/a/leaf.py", "imports", deferred=True)


@pytest.mark.parametrize(
    ("init_to_mid", "mid_to_core"),
    [({}, {}), ({"deferred": True}, {}), ({}, {"deferred": True})],
    ids=["eager", "lazy-in-init", "lazy-below-init"],
)
async def test_a_lazy_import_still_carries_a_package_edge(
    async_session, init_to_mid, mid_to_core
) -> None:
    """Unlike a ``TYPE_CHECKING`` import, a lazy one runs: ``__init__.py`` may call
    the function holding it at import time, or a test may reach a lazy
    ``__getattr__`` through ``pkg.name`` after importing only a submodule."""
    repo = await insert_repo(async_session)
    await _lazy_package(async_session, repo.id, init_to_mid, mid_to_core)

    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"pkg/core.py": {1}}, set(), out)

    assert _pairs(out, "pkg/core.py") == {
        "tests/test_pkg.py": "import-graph",
        "tests/test_leaf.py": "package-init",
        "tests/test_far.py": "package-init",
    }


async def test_a_file_level_lookup_also_asks_the_graph(async_session) -> None:
    """Matched by file (a deleted file, a stale map), coverage alone is not enough."""
    repo = await _seed(async_session)
    await _graph(
        async_session,
        repo.id,
        tests={"tests/test_other.py"},
        files={"src/foo.py"},
        imports=[("tests/test_other.py", "src/foo.py")],
    )

    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"src/foo.py": None}, _REPO_KEYS, out)

    assert set(out["covered"]) == {
        "tests/test_foo.py::test_a|run",
        "tests/test_foo.py::test_b|run",
    }
    assert _pairs(out, "src/foo.py") == {"tests/test_other.py": "import-graph"}
    assert out["unknown"] == []


async def test_coverage_adds_to_the_graph_and_never_replaces_it(async_session) -> None:
    """A test the coverage run missed still runs when the graph shows it reaching the file."""
    repo = await _seed(async_session)
    await _graph(
        async_session,
        repo.id,
        tests={"tests/test_other.py"},
        files={"src/foo.py"},
        imports=[("tests/test_other.py", "src/foo.py")],
    )

    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"src/foo.py": {2}}, _REPO_KEYS, out)

    assert set(out["covered"]) == {"tests/test_foo.py::test_a|run"}
    assert _pairs(out, "src/foo.py") == {"tests/test_other.py": "import-graph"}


async def test_a_graph_read_failure_is_reported_not_swallowed(async_session, monkeypatch) -> None:
    from repowise.core.analysis import test_collection

    async def _broken(*_a, **_k):
        raise RuntimeError("edge table locked")

    monkeypatch.setattr(test_collection, "_graph_candidates", _broken)
    repo = await insert_repo(async_session)
    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"src/a.py": {1}}, set(), out)
    assert out["graph_error"] == "RuntimeError: edge table locked"


async def test_data_files_are_not_routes_and_helper_importers_are_reported(
    async_session,
) -> None:
    """A JSON file flagged as test material is data; a helper's importers are listed."""
    repo = await insert_repo(async_session)
    await _graph(
        async_session,
        repo.id,
        tests={"tests/golden/out.json", "tests/helpers.py", "tests/test_a.py"},
        files={"src/a.py"},
        imports=[
            ("tests/golden/out.json", "src/a.py"),
            ("tests/helpers.py", "src/a.py"),
            ("tests/test_a.py", "tests/helpers.py"),
        ],
    )

    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"src/a.py": {1}}, set(), out)

    assert _pairs(out, "src/a.py") == {
        "tests/helpers.py": "import-graph",
        "tests/test_a.py": "import-graph",
    }
    assert out["helper_importers"]["tests/helpers.py"] == ["tests/test_a.py"]
    # Imported, so not read for; with no reader the selection keeps today's answer.
    assert out["helper_readers"] == {}


async def test_a_helper_no_test_imports_lists_the_test_code_naming_it(async_session) -> None:
    repo = await insert_repo(async_session)
    await _graph(
        async_session,
        repo.id,
        tests={"tests/e2e/tools/client.py", "tests/test_a.py", "tests/test_b.py"},
        files={"src/a.py"},
        imports=[("tests/e2e/tools/client.py", "src/a.py"), ("tests/test_a.py", "src/a.py")],
    )
    files = {
        "tests/e2e/tools/client.py": "import a",
        "tests/test_a.py": "import a",
        "tests/test_b.py": 'RUN = ["python", "tests/e2e/tools/client.py"]',
    }
    out = _empty_result(1)
    await _resolve_impacted(
        async_session, repo.id, {"src/a.py": {1}}, set(), out, read_source=files.get
    )
    assert out["helper_readers"] == {"tests/e2e/tools/client.py": ["tests/test_b.py"]}


_CONFTEST = '''
import pytest
from app import store


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(store, "_cache", None)


@pytest.fixture
def db():
    return store.open()
'''


async def _conftest_graph(session, repo_id, *, stamped: bool) -> None:
    """A conftest importing ``store``, one test asking for its ``db`` fixture, two not."""
    from repowise.core.persistence.models import GraphEdge, GraphNode

    tests = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]
    await _graph(
        session,
        repo_id,
        tests={*tests, "tests/conftest.py"},
        files={"src/app/store.py", "src/app/util.py"},
        imports=[("src/app/store.py", "src/app/util.py"), ("tests/conftest.py", "src/app/store.py")],
    )
    for sym in ("tests/conftest.py::db", "tests/conftest.py::_isolate", "tests/test_a.py::test_x"):
        session.add(GraphNode(repository_id=repo_id, node_id=sym, node_type="symbol"))
    for test in tests:
        session.add(
            GraphEdge(
                repository_id=repo_id,
                source_node_id=test,
                target_node_id="tests/conftest.py",
                edge_type="framework",
                hint_source="pytest_conftest",
            )
        )
    session.add(
        GraphEdge(
            repository_id=repo_id,
            source_node_id="tests/test_a.py::test_x",
            target_node_id="tests/conftest.py::db",
            edge_type="framework_binds",
            hint_source="pytest_fixture" if stamped else None,
        )
    )
    await session.commit()


async def test_a_conftest_reached_through_its_imports_runs_only_the_tests_it_can_break(
    async_session,
) -> None:
    """Only ``db`` runs the changed code; the autouse fixture just patches it."""
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)

    out = _empty_result(1)
    await _resolve_impacted(
        async_session,
        repo.id,
        {"src/app/util.py": None},
        set(),
        out,
        pytest_texts={"tests/conftest.py": _CONFTEST},
    )

    assert _pairs(out, "src/app/util.py") == {"tests/test_a.py": "conftest-fixture"}
    assert any("only through its imports" in n for n in out["conftest_notes"])


@pytest.mark.parametrize(
    ("plugins", "narrowed"),
    [
        ('pytest_plugins = ("pytest_aiohttp.plugin", "pytester")\n', True),
        ('pytest_plugins = ["pytester", "app.store"]\n', False),
    ],
)
async def test_a_conftest_loading_only_installed_plugins_is_still_narrowed(
    async_session, plugins, narrowed
) -> None:
    """A plugin no indexed file can be leaves the conftest's fixtures readable."""
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)

    out = _empty_result(1)
    await _resolve_impacted(
        async_session,
        repo.id,
        {"src/app/util.py": None},
        set(),
        out,
        pytest_texts={"tests/conftest.py": _CONFTEST + plugins},
    )

    picks = _pairs(out, "src/app/util.py")
    if narrowed:
        assert picks == {"tests/test_a.py": "conftest-fixture"}
    else:
        assert "tests/conftest.py" in picks
        assert any("loads pytest plugins" in n for n in out["conftest_notes"])


async def test_an_index_without_stamped_fixture_requests_keeps_every_test(async_session) -> None:
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=False)

    out = _empty_result(1)
    await _resolve_impacted(
        async_session,
        repo.id,
        {"src/app/util.py": None},
        set(),
        out,
        pytest_texts={"tests/conftest.py": _CONFTEST},
    )

    assert "tests/conftest.py" in _pairs(out, "src/app/util.py")
    assert any("before fixture requests were recorded" in n for n in out["conftest_notes"])


async def test_a_conftest_only_patching_the_route_runs_one_import_check(async_session) -> None:
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    source = _CONFTEST.split("@pytest.fixture\ndef db")[0]

    out = _empty_result(1)
    await _resolve_impacted(
        async_session,
        repo.id,
        {"src/app/util.py": None},
        set(),
        out,
        pytest_texts={"tests/conftest.py": source},
    )

    assert _pairs(out, "src/app/util.py") == {"tests/test_a.py": "conftest-import-check"}


async def test_an_autouse_fixture_reading_a_constant_reaches_only_the_defining_module(
    async_session,
) -> None:
    """``store.SIZE`` is store's text: a change behind store runs the import check only."""
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    source = (
        "import pytest\nfrom app import store\n\n\n@pytest.fixture(autouse=True)\n"
        "def _size():\n    assert store.SIZE\n"
    )
    files = {"src/app/store.py": "from app import util\n\nSIZE = 3\n"}

    picks = {}
    for changed in ("src/app/util.py", "src/app/store.py"):
        out = _empty_result(1)
        await _resolve_impacted(
            async_session,
            repo.id,
            {changed: None},
            set(),
            out,
            pytest_texts={"tests/conftest.py": source},
            read_source=files.get,
        )
        picks[changed] = _pairs(out, changed)

    assert picks["src/app/util.py"] == {"tests/test_a.py": "conftest-import-check"}
    # The change is in the module the constant is read from.
    assert "tests/conftest.py" in picks["src/app/store.py"]


@pytest.mark.parametrize(
    ("body", "narrowed"),
    [("_seen.clear()", True), ("util.flush()", False)],
)
async def test_an_autouse_fixture_calling_a_function_reaches_only_what_the_function_uses(
    async_session, body: str, narrowed: bool
) -> None:
    """``store.reset()`` reaches a change behind store only when reset uses what store imports."""
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    source = (
        "import pytest\nfrom app import store\n\n\n@pytest.fixture(autouse=True)\n"
        "def _fresh():\n    store.reset()\n"
    )
    store = f"from app import util\n\n_seen = {{}}\n\ndef reset():\n    {body}\n"
    files = {"src/app/store.py": store}

    out = _empty_result(1)
    await _resolve_impacted(
        async_session,
        repo.id,
        {"src/app/util.py": None},
        set(),
        out,
        pytest_texts={"tests/conftest.py": source},
        read_source=files.get,
    )

    picks = _pairs(out, "src/app/util.py")
    if narrowed:
        assert picks == {"tests/test_a.py": "conftest-import-check"}
    else:
        # A behavioural route keeps every test, each labelled as the conftest's broadcast.
        assert picks == {
            "tests/conftest.py": "import-graph",
            **dict.fromkeys(
                ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"], "conftest-broadcast"
            ),
        }


@pytest.mark.parametrize("where", ["top", "fixture"])
async def test_an_autouse_fixture_reading_a_re_exported_constant_runs_one_import_check(
    async_session, where: str
) -> None:
    """``store`` re-exports ``NAMES`` from ``names``, which the change is not in."""
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    imports, body = "from app.store import NAMES", "assert list(NAMES)"
    if where == "fixture":
        imports, body = "", f"{imports}\n    {body}"
    source = f"import pytest\n{imports}\n\n\n@pytest.fixture(autouse=True)\ndef _n():\n    {body}\n"
    files = {
        "src/app/store.py": "from app import util\nfrom app.names import NAMES as NAMES\n",
        "src/app/names.py": "NAMES = ('a', 'b')\n",
    }

    out = _empty_result(1)
    await _resolve_impacted(
        async_session,
        repo.id,
        {"src/app/util.py": None},
        set(),
        out,
        pytest_texts={"tests/conftest.py": source},
        read_source=files.get,
    )

    assert _pairs(out, "src/app/util.py") == {"tests/test_a.py": "conftest-import-check"}


async def test_a_conftest_route_that_cannot_be_judged_keeps_every_test(async_session) -> None:
    """No text for the conftest: unknown runs more, never fewer."""
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)

    out = _empty_result(1)
    await _resolve_impacted(
        async_session, repo.id, {"src/app/util.py": None}, set(), out, pytest_texts={}
    )

    picks = _pairs(out, "src/app/util.py")
    assert {"tests/test_a.py", "tests/test_b.py", "tests/test_c.py"} <= set(picks)
    assert any("tests/conftest.py could not be read" in n for n in out["conftest_notes"])


async def _add_edge(session, repo_id, source, target, edge_type, hint=None, **flags) -> None:
    from repowise.core.persistence.models import GraphEdge

    session.add(
        GraphEdge(
            repository_id=repo_id,
            source_node_id=source,
            target_node_id=target,
            edge_type=edge_type,
            hint_source=hint,
            **flags,
        )
    )
    await session.commit()


async def _narrowed(session, repo_id) -> dict[str, str]:
    out = _empty_result(1)
    await _resolve_impacted(
        session,
        repo_id,
        {"src/app/util.py": None},
        set(),
        out,
        pytest_texts={"tests/conftest.py": _CONFTEST},
    )
    return out


async def _hide_requests(session, *tests: str) -> None:
    """Stamp *tests*' conftest edges as asking for fixtures in a way no edge records."""
    from sqlalchemy import update

    from repowise.core.persistence.models import GraphEdge

    await session.execute(
        update(GraphEdge)
        .where(GraphEdge.source_node_id.in_(tests), GraphEdge.edge_type == "framework")
        .values(hint_source="pytest_conftest_unrecorded")
    )
    await session.commit()


async def test_a_request_the_index_cannot_record_selects_only_the_file_making_it(
    async_session,
) -> None:
    """``test_b`` may ask for ``db`` unseen; ``test_c``'s requests are all recorded."""
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    await _hide_requests(async_session, "tests/test_b.py")

    out = await _narrowed(async_session, repo.id)

    assert _pairs(out, "src/app/util.py") == {
        "tests/test_a.py": "conftest-fixture",
        "tests/test_b.py": "conftest-fixture",
    }
    assert any(
        "and tests/test_b.py asking for fixtures in a way the index cannot record" in n
        for n in out["conftest_notes"]
    )


async def test_requests_hidden_everywhere_select_every_test_under_the_conftest(
    async_session,
) -> None:
    """A helper asking for fixtures stamps every conftest edge: every test is a user."""
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    await _hide_requests(async_session, "tests/test_a.py", "tests/test_b.py", "tests/test_c.py")

    out = await _narrowed(async_session, repo.id)

    assert set(_pairs(out, "src/app/util.py")) == {
        "tests/test_a.py",
        "tests/test_b.py",
        "tests/test_c.py",
    }


async def test_an_unresolved_conftest_import_keeps_every_test(async_session) -> None:
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    await _add_edge(async_session, repo.id, "tests/test_c.py", "external:conftest", "imports")

    out = await _narrowed(async_session, repo.id)

    assert "tests/conftest.py" in _pairs(out, "src/app/util.py")
    assert any("could not resolve" in n for n in out["conftest_notes"])


async def test_an_unresolved_type_only_conftest_import_keeps_the_narrowing(
    async_session,
) -> None:
    """An import under ``if TYPE_CHECKING:`` never runs, so it hides no importer."""
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    await _add_edge(
        async_session, repo.id, "tests/test_c.py", "external:conftest", "imports", type_only=True
    )

    out = await _narrowed(async_session, repo.id)

    assert "tests/conftest.py" not in _pairs(out, "src/app/util.py")
    assert not any("could not resolve" in n for n in out["conftest_notes"])


async def test_an_unresolved_deferred_conftest_import_keeps_every_test(async_session) -> None:
    """A function-body import does run, so it still blocks the narrowing."""
    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    await _add_edge(
        async_session, repo.id, "tests/test_c.py", "external:conftest", "imports", deferred=True
    )

    out = await _narrowed(async_session, repo.id)

    assert "tests/conftest.py" in _pairs(out, "src/app/util.py")
    assert any("could not resolve" in n for n in out["conftest_notes"])


async def test_a_resolved_conftest_import_keeps_its_importer(async_session) -> None:
    """``from conftest import helper`` is an import: that test runs whatever it reaches."""
    from sqlalchemy import update

    from repowise.core.persistence.models import GraphEdge

    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    await async_session.execute(
        update(GraphEdge)
        .where(GraphEdge.source_node_id == "tests/test_c.py", GraphEdge.edge_type == "framework")
        .values(edge_type="imports", hint_source=None)
    )
    await async_session.commit()

    out = await _narrowed(async_session, repo.id)

    assert _pairs(out, "src/app/util.py") == {
        "tests/test_a.py": "conftest-fixture",
        "tests/test_c.py": "conftest-fixture",
    }


async def test_a_shared_read_is_kept_for_one_lookup_and_key(async_session) -> None:
    from repowise.core.analysis.test_collection import one_test_lookup, read_once

    reads: list[str] = []

    async def ask(name: str) -> str:
        async def read() -> str:
            reads.append(name)
            return name

        return await read_once(async_session, ("runs", name), read)

    with one_test_lookup(async_session):
        assert [await ask("a"), await ask("b"), await ask("a")] == ["a", "b", "a"]
    assert reads == ["a", "b"]
    await ask("a")
    await ask("a")
    assert reads == ["a", "b", "a", "a"]


async def test_asking_only_which_tests_finds_the_same_ones(async_session) -> None:
    """The scope narrowing skips the ranking and the plain import walk, never a test."""
    from repowise.core.analysis.test_collection import _graph_candidates

    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    # A module only its package's ``__init__.py`` loads for a test.
    for source, target in (
        ("src/app/__init__.py", "src/app/late.py"),
        ("tests/test_b.py", "src/app/util.py"),
    ):
        await _add_edge(async_session, repo.id, source, target, "imports")
    targets = ["src/app/util.py", "src/app/late.py", "tests/conftest.py"]
    texts = {"tests/conftest.py": _CONFTEST}

    full = await _graph_candidates(async_session, repo.id, targets, pytest_texts=texts)
    only = await _graph_candidates(
        async_session, repo.id, targets, pytest_texts=texts, tests_only=True
    )

    assert {t: {test for test, _ in picks} for t, picks in only.candidates.items()} == {
        t: {test for test, _ in picks} for t, picks in full.candidates.items()
    }
    assert "package-init" in {via for _, via in full.candidates["src/app/late.py"]}
    assert (only.hops, only.readers) == ({}, {})


async def test_a_reaching_fixture_nobody_requests_selects_only_the_import_check(
    async_session,
) -> None:
    from sqlalchemy import delete

    from repowise.core.persistence.models import GraphEdge

    repo = await insert_repo(async_session)
    await _conftest_graph(async_session, repo.id, stamped=True)
    await async_session.execute(
        delete(GraphEdge).where(GraphEdge.target_node_id == "tests/conftest.py::db")
    )
    # Another fixture request elsewhere shows the index records them.
    await _add_edge(
        async_session, repo.id, "tests/test_b.py::test_x", "tests/other.py::f",
        "framework_binds", "pytest_fixture",
    )

    out = await _narrowed(async_session, repo.id)

    assert _pairs(out, "src/app/util.py") == {"tests/test_a.py": "conftest-import-check"}


async def test_narrow_scopes_resolves_a_reached_conftest_as_the_selection_does(
    async_session, tmp_path, monkeypatch
) -> None:
    """A few-hop walk that stopped at the conftest gets the test that can break.

    It reads only the candidates, so it never pays for the helper scan, which
    reads every test file.
    """
    import subprocess

    from repowise.core.analysis import conftest_routes, test_collection
    from repowise.core.analysis.test_collection import narrow_scopes, one_test_lookup

    def _scanned(*_args, **_kwargs):
        raise AssertionError("narrow_scopes scanned for helper readers")

    monkeypatch.setattr(test_collection, "_unimported_helper_readers", _scanned)

    (tmp_path / "tests").mkdir()
    (tmp_path / ".repowise").mkdir()
    (tmp_path / "tests/conftest.py").write_text(_CONFTEST, encoding="utf-8")
    # The conftests come from the checkout's tracked files.
    for args in (["init", "-q"], ["add", "tests/conftest.py"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    repo = await insert_repo(async_session, local_path=str(tmp_path))
    await _conftest_graph(async_session, repo.id, stamped=True)
    test_files = {"tests/conftest.py", "tests/test_a.py", "tests/test_b.py", "tests/test_c.py"}

    reached = {"src/app/util.py": ["tests/conftest.py"], "src/other.py": ["tests/test_c.py"]}
    out = await narrow_scopes(async_session, repo.id, reached, test_files)

    assert out == {"src/app/util.py": ["tests/test_a.py"], "src/other.py": ["tests/test_c.py"]}

    # What the entries' texts say is kept in the checkout's index folder.
    assert (tmp_path / ".repowise" / conftest_routes._NAMES_FILENAME).is_file()
    monkeypatch.setattr(conftest_routes, "_read_local_names", _scanned)
    assert await narrow_scopes(async_session, repo.id, reached, test_files) == out

    # Two askers in one lookup: the second gets the first one's answers, and only
    # a target it alone asks for is looked up, over the checkout already read.
    checkout, reads, walked, broken = test_collection.read_checkout, [], [], [True]
    candidates = test_collection._graph_candidates

    def _read(path, head=None):
        reads.append(path)
        return checkout(path, head)

    async def _walk(session, repo_id, targets, **kwargs):
        walked.append(targets)
        if broken and broken.pop():
            raise OSError("database is locked")
        return await candidates(session, repo_id, targets, **kwargs)

    monkeypatch.setattr(test_collection, "read_checkout", _read)
    monkeypatch.setattr(test_collection, "_graph_candidates", _walk)
    util, store = "src/app/util.py", "src/app/store.py"
    more = {**reached, store: ["tests/conftest.py"]}
    with one_test_lookup(async_session):
        # A walk that failed answers with every test under the scope, for that asker only.
        failed = await narrow_scopes(async_session, repo.id, reached, test_files)
        assert len(failed[util]) == 3
        first = await narrow_scopes(async_session, repo.id, reached, test_files)
        second = await narrow_scopes(async_session, repo.id, more, test_files)
        # A target the index does not hold can move the others' answers: all are walked.
        unindexed = {**more, "src/new.py": ["tests/conftest.py"]}
        third = await narrow_scopes(async_session, repo.id, unindexed, test_files)
    assert walked == [[util], [util], [store], [store, util, "src/new.py"]]
    assert len(reads) == 1
    assert first == out
    # Nothing is kept once the block ends, so this one reads and walks again.
    assert second == await narrow_scopes(async_session, repo.id, more, test_files)
    assert third == await narrow_scopes(async_session, repo.id, unindexed, test_files)
    assert len(reads) == 3


async def test_one_lookup_answers_when_the_indexed_paths_cannot_be_read(
    async_session, tmp_path, monkeypatch
) -> None:
    from repowise.core.analysis import test_reachability
    from repowise.core.analysis.test_collection import narrow_scopes, one_test_lookup

    repo = await insert_repo(async_session, local_path=str(tmp_path))
    await _conftest_graph(async_session, repo.id, stamped=True)
    test_files = {"tests/conftest.py", "tests/test_a.py", "tests/test_b.py", "tests/test_c.py"}

    async def _locked(session, repo_id):
        raise OSError("database is locked")

    monkeypatch.setattr(test_reachability, "cached_file_paths", _locked)
    with one_test_lookup(async_session):
        out = await narrow_scopes(
            async_session, repo.id, {"src/app/util.py": ["tests/conftest.py"]}, test_files
        )

    assert out == {"src/app/util.py": ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]}


async def test_narrow_scopes_keeps_every_test_under_a_conftest_it_cannot_read(
    async_session, tmp_path
) -> None:
    from repowise.core.analysis.test_collection import narrow_scopes

    repo = await insert_repo(async_session, local_path=str(tmp_path))
    await _conftest_graph(async_session, repo.id, stamped=True)
    test_files = {"tests/conftest.py", "tests/test_a.py", "tests/test_b.py", "tests/test_c.py"}

    out = await narrow_scopes(
        async_session, repo.id, {"src/app/util.py": ["tests/conftest.py"]}, test_files
    )

    assert out == {"src/app/util.py": ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]}


async def test_narrow_scopes_keeps_the_whole_scope_for_a_target_the_walk_does_not_answer(
    async_session, tmp_path
) -> None:
    from repowise.core.analysis.test_collection import narrow_scopes

    repo = await insert_repo(async_session, local_path=str(tmp_path))
    await _conftest_graph(async_session, repo.id, stamped=True)
    test_files = {"tests/conftest.py", "tests/test_a.py", "tests/test_b.py", "tests/test_c.py"}

    out = await narrow_scopes(
        async_session, repo.id, {"src/unindexed.py": ["tests/conftest.py"]}, test_files
    )

    assert out == {"src/unindexed.py": ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]}


async def test_the_ranking_orders_by_the_hops_the_collection_measures(async_session) -> None:
    """A test importing the changed file directly runs before one importing it through another."""
    from repowise.core.analysis.changed_lines import ChangeSet, FileDiff
    from repowise.core.analysis.test_ranking import rank_change
    from repowise.core.analysis.test_selection import Selection

    repo = await insert_repo(async_session)
    await _graph(
        async_session,
        repo.id,
        tests={"tests/test_far.py", "tests/test_near.py"},
        files={"src/api.py", "src/core.py"},
        imports=[
            ("src/api.py", "src/core.py"),
            ("tests/test_far.py", "src/api.py"),
            ("tests/test_near.py", "src/core.py"),
        ],
    )
    out = _empty_result(1)
    await _resolve_impacted(async_session, repo.id, {"src/core.py": None}, set(), out)
    assert out["test_hops"] == {"tests/test_near.py": 1, "tests/test_far.py": 2}

    change = ChangeSet({"src/core.py": FileDiff(path="src/core.py")}, set(), "t", None, None)
    tests = ("tests/test_far.py", "tests/test_near.py")
    selection = Selection(
        run_all=False,
        reasons=(),
        tests=tests,
        test_files=tests,
        basis={"src/core.py": "import-graph"},
    )
    ranked = await rank_change(None, repo.id, change, out, selection, lambda _p: None)
    assert [(r.test, r.tier, r.hops) for r in ranked] == [
        ("tests/test_near.py", "direct", 1),
        ("tests/test_far.py", "transitive", 2),
    ]


_CONTROLLER = "src/main/java/org/x/owner/OwnerController.java"
_SLICE_TEST = "src/test/java/org/x/owner/OwnerControllerTests.java"
_BOOT_TEST = "src/test/java/org/x/PetClinicIntegrationTests.java"
_SPRING = "it loads the whole Spring application context (@SpringBootTest)"


async def _spring_graph(session, repo_id, *, slice_reason, boot_reason) -> dict:
    """A slice test importing the controller; a boot test reaching it only by URL."""
    from sqlalchemy import update

    from repowise.core.analysis.test_collection import _place_tests
    from repowise.core.persistence.models import GraphNode

    await _graph(
        session,
        repo_id,
        tests={_SLICE_TEST, _BOOT_TEST},
        files={_CONTROLLER, "src/main/java/org/x/App.java"},
        imports=[(_SLICE_TEST, _CONTROLLER), (_BOOT_TEST, "src/main/java/org/x/App.java")],
    )
    for node_id, reason in ((_SLICE_TEST, slice_reason), (_BOOT_TEST, boot_reason)):
        await session.execute(
            update(GraphNode)
            .where(GraphNode.repository_id == repo_id, GraphNode.node_id == node_id)
            .values(always_run_reason=reason)
        )
    await session.commit()
    out = _empty_result(1)
    await _resolve_impacted(session, repo_id, {_CONTROLLER: {1}}, set(), out)
    await _place_tests(session, repo_id, out)
    return out


async def test_a_spring_boot_test_is_read_back_as_always_run(async_session) -> None:
    repo = await insert_repo(async_session)
    out = await _spring_graph(async_session, repo.id, slice_reason="", boot_reason=_SPRING)
    assert _pairs(out, _CONTROLLER) == {_SLICE_TEST: "import-graph"}
    assert out["always_run_tests"] == {_BOOT_TEST: _SPRING}
    assert out["index_problem"] is None


async def test_an_index_that_never_judged_its_jvm_tests_asks_for_an_update(async_session) -> None:
    repo = await insert_repo(async_session)
    out = await _spring_graph(async_session, repo.id, slice_reason=None, boot_reason=None)
    assert out["always_run_tests"] == {}
    assert out["index_problem"] == (
        f"The index has not checked 2 test file(s) for reaching code outside their imports "
        f"(e.g. {_BOOT_TEST}); run `repowise update`."
    )


async def test_an_abandoned_selection_stops_between_graph_walks(async_session) -> None:
    """A selection its caller gave up on stops walking, and is not filed as a graph error.

    The tier walks are most of a wide change's selection. A selection past its
    budget that kept walking held the interpreter against every block the
    reply still waited on.
    """
    from repowise.core.analysis.test_collection import SelectionCancelledError
    from repowise.core.persistence.models import GraphEdge, GraphNode

    repo = await insert_repo(async_session)
    for path, is_test in (("tests/test_round_trips.py", True), ("src/bar.py", False)):
        async_session.add(
            GraphNode(repository_id=repo.id, node_id=path, node_type="file", is_test=is_test)
        )
    async_session.add(
        GraphEdge(
            repository_id=repo.id,
            source_node_id="tests/test_round_trips.py",
            target_node_id="src/bar.py",
            edge_type="imports",
        )
    )
    await async_session.commit()

    out = _empty_result(1)
    with pytest.raises(SelectionCancelledError):
        await _resolve_impacted(
            async_session, repo.id, {"src/bar.py": {5}}, _REPO_KEYS, out, cancelled=lambda: True
        )
    assert out["graph_error"] is None


def _functions(path: str, start: int, end: int):
    from repowise.core.analysis.function_hunks import Body, FileFunctions

    return {path: FileFunctions(path, (Body(start, end, ("f",), (True,)),))}


async def _seed_with_importer(async_session):
    """``src/foo.py`` covered by ``test_a``; ``tests/test_wide.py`` only imports it."""
    from repowise.core.persistence.models import GraphEdge, GraphNode

    repo = await _seed(async_session)
    for path, is_test in (("tests/test_wide.py", True), ("src/foo.py", False)):
        async_session.add(
            GraphNode(repository_id=repo.id, node_id=path, node_type="file", is_test=is_test)
        )
    async_session.add(
        GraphEdge(
            repository_id=repo.id,
            source_node_id="tests/test_wide.py",
            target_node_id="src/foo.py",
            edge_type="imports",
        )
    )
    await async_session.commit()
    return repo


async def test_a_change_inside_covered_functions_is_answered_by_their_tests(async_session) -> None:
    """The whole body is looked up; selection reads which tests the map measured."""
    repo = await _seed_with_importer(async_session)
    out = _empty_result(1)
    # Line 5 is covered by no test, but the function body (1-4) is, by test_a.
    await _resolve_impacted(
        async_session,
        repo.id,
        {"src/foo.py": {5}},
        _REPO_KEYS,
        out,
        functions=_functions("src/foo.py", 1, 5),
    )
    assert set(out["covered"]) == {"tests/test_foo.py::test_a|run"}
    assert out["function_covered"] == ["src/foo.py"]
    assert out["measured_test_files"] == ["tests/test_foo.py"]
    assert out["unknown"] == []


async def test_a_change_inside_an_uncovered_function_asks_the_graph(async_session) -> None:
    repo = await _seed_with_importer(async_session)
    out = _empty_result(1)
    await _resolve_impacted(
        async_session,
        repo.id,
        {"src/foo.py": {20}},
        _REPO_KEYS,
        out,
        functions=_functions("src/foo.py", 20, 22),
    )
    assert out["covered"] == {}
    assert out["function_covered"] == []
    assert out["measured_test_files"] == []
    assert out["inferred"] == [
        {"source_file": "src/foo.py", "test_file": "tests/test_wide.py", "via": "import-graph"}
    ]


def _git(cwd, *args: str) -> str:
    import subprocess

    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


async def test_a_map_measured_before_the_base_matches_by_moved_line(
    async_session, tmp_path
) -> None:
    from repowise.core.analysis.changed_lines import change_set
    from repowise.core.analysis.test_collection import collect

    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@t.co")
    _git(tmp_path, "config", "user.name", "t")
    src = tmp_path / "src"
    src.mkdir()
    ten = [f"v{i} = {i}\n" for i in range(1, 11)]

    def commit(lines: list[str], message: str) -> str:
        (src / "foo.py").write_text("".join(lines), encoding="utf-8")
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-qm", message)
        return _git(tmp_path, "rev-parse", "HEAD")

    measured = commit(ten, "map")
    base = ["top = 0\n"] * 3 + ten  # the map's line 8 is the base's line 11
    commit(base, "shift")
    commit([*base[:10], "v8 = 80\n", *base[11:]], "change")
    change = change_set(str(tmp_path), "HEAD~1..HEAD")

    repo = await insert_repo(async_session)
    await save_test_coverage(
        async_session,
        repo.id,
        [
            _rec("tests/test_foo.py::test_a|run", "src/foo.py", [1, 2, 3], "tests/test_foo.py"),
            _rec("tests/test_foo.py::test_b|run", "src/foo.py", [8, 9], "tests/test_foo.py"),
        ],
        source_format="coverage.py",
        ingested_commit_sha=measured,
    )
    await async_session.commit()

    out = await collect(async_session, repo.id, str(tmp_path), change, known_tests=())
    assert not out["map_current"]
    assert set(out["covered"]) == {"tests/test_foo.py::test_b|run"}
    assert out["matched_by_file"] == []


async def test_a_module_level_change_is_answered_by_the_tests_reading_its_names(
    async_session, tmp_path
) -> None:
    """A constant's new value reaches the tests running code that reads it, not every importer."""
    import json

    from repowise.core.analysis.changed_lines import change_set
    from repowise.core.analysis.test_collection import collect
    from repowise.core.persistence.models import GraphEdge, GraphNode

    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@t.co")
    _git(tmp_path, "config", "user.name", "t")
    files = {
        "src/settings.py": "LIMIT = 3\nNAMES = ('a',)\n\n\ndef helper():\n    return LIMIT\n",
        "src/user.py": "from src.settings import LIMIT\n\n\ndef use():\n    return LIMIT\n",
        "src/other.py": "from src.settings import NAMES\n\n\ndef names():\n    return NAMES\n",
        "tests/test_user.py": "from src.user import use\n",
        "tests/test_other.py": "from src.other import names\n",
        "tests/test_settings.py": "from src.settings import helper\n",
        # A guard reading the source as text, through a helper that walks it.
        "tests/_tree.py": (
            "from pathlib import Path\n\n"
            'SRC = Path(__file__).resolve().parents[1] / "src"\n\n\n'
            "def sources():\n"
            '    return {p.name: p.read_text() for p in SRC.rglob("*.py")}\n'
        ),
        "tests/test_guard.py": "from src.other import names\nfrom tests._tree import sources\n",
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "src/settings.py").write_text(
        files["src/settings.py"].replace("LIMIT = 3", "LIMIT = 4"), encoding="utf-8"
    )
    _git(tmp_path, "commit", "-qam", "change")
    change = change_set(str(tmp_path), "HEAD~1..HEAD")

    repo = await insert_repo(async_session)
    await save_test_coverage(
        async_session,
        repo.id,
        [
            _rec("tests/test_settings.py::t|run", "src/settings.py", [6], "tests/test_settings.py"),
            _rec("tests/test_user.py::t|run", "src/user.py", [5], "tests/test_user.py"),
            _rec("tests/test_other.py::t|run", "src/other.py", [5], "tests/test_other.py"),
            _rec("tests/test_guard.py::t|run", "src/other.py", [5], "tests/test_guard.py"),
        ],
        source_format="coverage.py",
        ingested_commit_sha=base,
    )
    for path in files:
        async_session.add(
            GraphNode(
                repository_id=repo.id,
                node_id=path,
                node_type="file",
                is_test=path.startswith("tests/test_"),
            )
        )
    for source, target, names in (
        ("src/user.py", "src/settings.py", ["LIMIT"]),
        ("src/other.py", "src/settings.py", ["NAMES"]),
        ("tests/test_settings.py", "src/settings.py", ["helper"]),
        ("tests/test_user.py", "src/user.py", ["use"]),
        ("tests/test_other.py", "src/other.py", ["names"]),
        ("tests/test_guard.py", "src/other.py", ["names"]),
        ("tests/test_guard.py", "tests/_tree.py", ["sources"]),
    ):
        async_session.add(
            GraphEdge(
                repository_id=repo.id,
                source_node_id=source,
                target_node_id=target,
                edge_type="imports",
                imported_names_json=json.dumps(names),
            )
        )
    await async_session.commit()

    out = await collect(async_session, repo.id, str(tmp_path), change, known_tests=())
    assert out["map_current"]
    assert out["function_covered"] == []
    assert out["module_covered"] == {
        "src/settings.py": ["tests/test_settings.py", "tests/test_user.py"]
    }
    # test_guard runs no code reading LIMIT, but reads the source as text through
    # its helper, so the map does not speak for it and it is never left out.
    assert out["measured_test_files"] == [
        "tests/test_other.py",
        "tests/test_settings.py",
        "tests/test_user.py",
    ]

    # A module-level call in the change is not a binding: the graph keeps its answer.
    (tmp_path / "src/settings.py").write_text(
        files["src/settings.py"].replace("LIMIT = 3", "LIMIT = 4\nprint(LIMIT)"), encoding="utf-8"
    )
    _git(tmp_path, "commit", "-qam", "call")
    called = change_set(str(tmp_path), f"{base}..HEAD")
    out = await collect(async_session, repo.id, str(tmp_path), called, known_tests=())
    assert out["module_covered"] == {}
