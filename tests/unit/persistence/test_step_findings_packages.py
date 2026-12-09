"""``step_findings`` adds, for an import row's never-run libraries, where the repo calls them."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from repowise.core.ingestion.external_calls import ExternalCallSite
from repowise.core.persistence.crud import replace_external_call_sites, step_findings
from repowise.core.persistence.models import EvidenceRun, EvidenceSymbolCost, GraphEdge
from tests.unit.persistence.helpers import insert_repo, make_wiki_symbol


def _site(path: str, line: int, caller: str, package: str) -> ExternalCallSite:
    return ExternalCallSite(
        file_path=path,
        line=line,
        caller_symbol_id=f"{path}::{caller}",
        ecosystem="pypi",
        module=package,
        package=package,
        external_node=f"external:{package}",
        local_name=package,
        symbol_path="parse",
        binding="module",
    )


def _import_row(inside: list[dict], run_id: str | None = "r1") -> SimpleNamespace:
    return SimpleNamespace(
        symbol_id="pkg/__init__.py::<module>",
        drivers_json=None,
        inside_json=json.dumps(inside),
        run_id=run_id,
    )


def _run(repo_id: str, run_id: str = "r1", truncated: int = 0) -> EvidenceRun:
    return EvidenceRun(
        id=run_id,
        repository_id=repo_id,
        run_key=run_id,
        kind="profile",
        format="repowise-evidence-v1",
        source="cli",
        workload_name="pkg insert rows data.csv",
        workload_class="entry_point",
        units_truncated=truncated,
    )


def _calls(repo_id: str, source: str, target: str) -> GraphEdge:
    return GraphEdge(
        repository_id=repo_id, source_node_id=source, target_node_id=target, edge_type="calls"
    )


#: The checkout's importer: it reads dateutil only inside its functions.
RECIPES = """from dateutil import parser


def parsedate(value):
    return parser.parse(value)
"""


INSIDE = [
    {"name": "dateutil", "kind": "library", "share": 0.6, "called": False},
    {"name": "structlog", "kind": "library", "share": 0.2, "called": False},
    {"name": "click", "kind": "library", "share": 0.2},
]


def _imports(repo_id: str, source: str, target: str, *, deferred: bool = False) -> GraphEdge:
    return GraphEdge(
        repository_id=repo_id,
        source_node_id=source,
        target_node_id=target,
        edge_type="imports",
        deferred=deferred,
    )


def _variable(repo_id: str, path: str, name: str):
    symbol = make_wiki_symbol(repo_id, path, name)
    symbol.kind = "variable"
    return symbol


_LIVE = {"pkg/recipes.py", "pkg/log.py", "tests/test_recipes.py", "pkg/cli.py"}


async def _seed(session, tmp_path, recipes: str = RECIPES) -> str:
    (tmp_path / "pkg").mkdir(exist_ok=True)
    (tmp_path / "pkg" / "recipes.py").write_text(recipes, encoding="utf-8")
    repo = await insert_repo(session, local_path=str(tmp_path))
    sites = {
        "pkg/recipes.py": [
            _site("pkg/recipes.py", 30, "parsedate", "dateutil"),
            _site("pkg/recipes.py", 60, "parsedatetime", "dateutil"),
        ],
        "pkg/log.py": [_site("pkg/log.py", 3, "logger", "structlog")],
        # A test calling the package at its top level says nothing about production.
        "tests/test_recipes.py": [_site("tests/test_recipes.py", 2, "__module__", "dateutil")],
        "pkg/cli.py": [_site("pkg/cli.py", 9, "main", "click")],
    }
    await replace_external_call_sites(session, repo.id, sites, scope=None, live_paths=set(sites))
    session.add_all(
        [
            make_wiki_symbol(repo.id, "pkg/recipes.py", "parsedate", start_line=28),
            make_wiki_symbol(repo.id, "pkg/recipes.py", "parsedatetime", start_line=58),
            _variable(repo.id, "pkg/log.py", "logger"),
            _imports(repo.id, "pkg/recipes.py", "external:dateutil.parser"),
            _imports(repo.id, "tests/test_recipes.py", "external:dateutil"),
            # Imported inside a function: never loaded at the module's top level.
            _imports(repo.id, "pkg/lazy.py", "external:dateutil", deferred=True),
            _run(repo.id),
        ]
    )
    await session.flush()
    return repo.id


async def test_an_import_rows_never_run_libraries_get_their_call_sites(
    async_session, tmp_path
) -> None:
    repo_id = await _seed(async_session, tmp_path)
    facts = await step_findings(async_session, repo_id, [_import_row(INSIDE)])
    assert facts == [
        {
            "kind": "package_calls",
            "package": "dateutil",
            "callers": ["pkg/recipes.py::parsedate", "pkg/recipes.py::parsedatetime"],
            "callers_total": 2,
            "at_import": False,
        },
        {
            "kind": "package_calls",
            "package": "structlog",
            "callers": [],
            "callers_total": 0,
            "at_import": True,
        },
    ]


async def test_no_package_read_without_a_never_run_library(async_session, tmp_path) -> None:
    repo_id = await _seed(async_session, tmp_path)
    called = [{"name": "dateutil", "kind": "library", "share": 0.6}]
    assert await step_findings(async_session, repo_id, [_import_row(called)]) == []
    # A function row's callees are never package facts.
    fn = SimpleNamespace(
        symbol_id="pkg/recipes.py::parsedate", drivers_json=None, inside_json=json.dumps(INSIDE)
    )
    assert await step_findings(async_session, repo_id, [fn]) == []


async def test_a_default_value_call_or_a_top_level_importer_keeps_it_at_import(
    async_session, tmp_path
) -> None:
    repo_id = await _seed(async_session, tmp_path)
    # ``def parsedate(value=parser.parse("now")):`` calls it when defined.
    sites = {"pkg/recipes.py": [_site("pkg/recipes.py", 28, "parsedate", "dateutil")]}
    await replace_external_call_sites(
        async_session, repo_id, sites, scope=frozenset(sites), live_paths=_LIVE
    )
    [dateutil, _] = await step_findings(async_session, repo_id, [_import_row(INSIDE)])
    assert dateutil["at_import"] is True
    sites = {"pkg/recipes.py": [_site("pkg/recipes.py", 30, "parsedate", "dateutil")]}
    await replace_external_call_sites(
        async_session, repo_id, sites, scope=frozenset(sites), live_paths=_LIVE
    )
    async_session.add(_imports(repo_id, "pkg/startup.py", "external:dateutil"))
    await async_session.flush()
    [dateutil, _] = await step_findings(async_session, repo_id, [_import_row(INSIDE)])
    assert dateutil["at_import"] is True


async def test_incomplete_call_sites_give_no_package_facts(async_session) -> None:
    repo = await insert_repo(async_session)
    assert await step_findings(async_session, repo.id, [_import_row(INSIDE)]) == []


@pytest.mark.parametrize(
    "recipes",
    [
        RECIPES + "\nParser = parser.parser\n",  # a module-level read
        RECIPES + "\n__all__ = ['parser']\n",  # a re-export
        RECIPES.replace("def parsedate", "@parser.register\ndef parsedate"),  # a decorator
        "from dateutil import *\n",  # binds names nobody can list
        "def broken(:\n",  # unreadable as Python
    ],
)
async def test_an_importer_reading_it_outside_functions_keeps_it_at_import(
    async_session, tmp_path, recipes
) -> None:
    repo_id = await _seed(async_session, tmp_path, recipes)
    [dateutil, _] = await step_findings(async_session, repo_id, [_import_row(INSIDE)])
    assert dateutil["at_import"] is True


async def test_an_importer_missing_from_the_checkout_keeps_it_at_import(
    async_session, tmp_path
) -> None:
    repo_id = await _seed(async_session, tmp_path)
    (tmp_path / "pkg" / "recipes.py").unlink()
    [dateutil, _] = await step_findings(async_session, repo_id, [_import_row(INSIDE)])
    assert dateutil["at_import"] is True


async def test_import_time_code_calling_a_calling_function_keeps_it_at_import(
    async_session, tmp_path
) -> None:
    repo_id = await _seed(async_session, tmp_path)
    # ``setup()`` at the top level runs parsedate when the module loads.
    async_session.add_all(
        [
            make_wiki_symbol(repo_id, "pkg/boot.py", "setup"),
            _calls(repo_id, "pkg/boot.py::setup", "pkg/recipes.py::parsedate"),
            _calls(repo_id, "pkg/boot.py::__module__", "pkg/boot.py::setup"),
        ]
    )
    await async_session.flush()
    [dateutil, _] = await step_findings(async_session, repo_id, [_import_row(INSIDE)])
    assert dateutil["at_import"] is True


async def test_function_only_callers_and_test_callers_leave_it_deferred(
    async_session, tmp_path
) -> None:
    repo_id = await _seed(async_session, tmp_path)
    async_session.add_all(
        [
            make_wiki_symbol(repo_id, "pkg/cli.py", "insert"),
            _calls(repo_id, "pkg/cli.py::insert", "pkg/recipes.py::parsedate"),
            # A test module calling it when collected says nothing about production.
            _calls(repo_id, "tests/test_recipes.py::__module__", "pkg/recipes.py::parsedate"),
        ]
    )
    await async_session.flush()
    [dateutil, _] = await step_findings(async_session, repo_id, [_import_row(INSIDE)])
    assert dateutil["at_import"] is False


async def test_a_calling_function_that_ran_or_an_unknown_run_gives_no_fact(
    async_session, tmp_path
) -> None:
    repo_id = await _seed(async_session, tmp_path)
    # No run, or a run that is not stored: what it sampled is unknown.
    for run in (None, "gone"):
        assert await step_findings(async_session, repo_id, [_import_row(INSIDE, run)]) == []
    # parsedate ran (say, ``numpy.array`` inside it, a built-in with no frame of
    # the package's): the run may have used the package.
    async_session.add(
        EvidenceSymbolCost(
            run_id="r1", symbol_id="pkg/recipes.py::parsedate", repository_id=repo_id
        )
    )
    async_session.add(_run(repo_id, "r2", truncated=3))
    await async_session.flush()
    facts = await step_findings(async_session, repo_id, [_import_row(INSIDE)])
    assert [f["package"] for f in facts] == ["structlog"]
    # A run cut by the row cap may have dropped parsedate.
    assert await step_findings(async_session, repo_id, [_import_row(INSIDE, "r2")]) == []


async def test_a_loop_counts_only_when_its_owner_ran_in_every_run(async_session) -> None:
    from repowise.core.persistence.crud.analysis.evidence import _loops_that_ran

    repo_id = (await insert_repo(async_session)).id
    loop = {"kind": "io_in_loop", "path": ["src/jobs.py::sync_all", "src/api.py::list_users"]}
    ownerless = {"kind": "io_in_loop"}
    other = {"kind": "eager_default"}
    findings = [loop, ownerless, other]
    async_session.add(
        EvidenceSymbolCost(run_id="r1", symbol_id="src/jobs.py::sync_all", repository_id=repo_id)
    )
    await async_session.flush()

    def row(run_id: str) -> SimpleNamespace:
        return SimpleNamespace(symbol_id="src/api.py::load", run_id=run_id)

    # Ran in r1: kept; an owner unknown stays, as does any other kind.
    assert await _loops_that_ran(async_session, repo_id, [row("r1")], findings) == findings
    # Rows of r1 and r2: sync_all never ran in r2, and r1 does not vouch for it.
    both = await _loops_that_ran(async_session, repo_id, [row("r1"), row("r2")], findings)
    assert both == [ownerless, other]
