"""The first-party plugin catalog: its entries, the repository signals and each entry's state."""

from __future__ import annotations

import importlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

from repowise.core import source_sync
from repowise.core.persistence import create_engine, create_session_factory, get_session
from repowise.core.persistence.crud import upsert_repository
from repowise.core.persistence.database import init_db
from repowise.core.plugins.catalog import CATALOG, Signal, catalog_rows, entry, load_signals
from repowise.core.settings.model import Setting
from repowise.core.settings.plugins import plugin_setting
from repowise.core.source_sync import PlannedSource, fetching_seams, record_result, sync_command

_PLUGINS = Path(__file__).resolve().parents[3] / "plugins"


def test_entries_are_listed_once_in_rung_order_with_payoff_copy() -> None:
    from repowise.server.routers.telemetry import VIEWS

    assert [e.id for e in CATALOG] == [
        "sentry",
        "opentelemetry",
        "postgres",
        "linear",
        "forge",
        "documents",
    ]
    assert entry("postgres") is CATALOG[2] and entry("nope") is None
    for e in CATALOG:
        assert e.rung == 5 and e.kinds and e.docs.startswith("https://docs.repowise.dev/")
        assert e.unlocks.endswith(".")
        # The short line a page's step band says, held to the rule payoffs' shape.
        assert len(e.payoff) <= 72 and e.payoff.endswith("."), e.id
        assert not any(c in e.payoff for c in ";:—–"), e.id
        assert e.view in VIEWS
        # Production data lands on Production; issue history marks commits as fixes;
        # a document reader's sections belong to their files.
        production = "issue_link" not in e.kinds or "error_event" in e.kinds
        view = "repo.production" if production else "repo.commits"
        assert e.view == ("repo.files" if e.kinds == ("document_section",) else view), e.id
        # No em or en dash, no clause-break hyphen, no semicolon.
        assert not any(c in e.unlocks for c in ("\u2014", "\u2013", " - ", ";"))
        if e.id == "documents":  # not a source: the next update reads the files
            assert e.verify == "repowise update"
        elif e.id != "opentelemetry":  # every source runs through `sources sync`
            assert e.verify == sync_command(e.id)
    # Linear has no signal in the index yet, so it is listed and never suggested.
    assert entry("linear").signal is None


def test_each_mark_is_an_icon_slug_never_a_url() -> None:
    assert [e.mark for e in CATALOG] == [
        "sentry",
        "opentelemetry",
        "postgresql",
        "linear",
        "github",
        "documents",
    ]
    for e in CATALOG:
        assert re.fullmatch(r"[a-z0-9]+", e.mark), e.mark
        assert "://" not in e.mark and "." not in e.mark and "/" not in e.mark


def _declared(item_id: str) -> tuple[Setting, ...]:
    """The settings the plugin (or the built-in forge source) declares, from its own module."""
    if item_id == "forge":
        from repowise.core.settings.areas import plugins as forge

        return forge.SETTINGS
    src = str(_PLUGINS / f"repowise-{item_id}" / "src")
    sys.path.insert(0, src)
    try:
        module = importlib.import_module(f"repowise_{item_id}")
    finally:
        sys.path.remove(src)
    # This checkout's copy, not one installed in the environment.
    assert Path(module.__file__).resolve().is_relative_to(_PLUGINS)
    return tuple(v for v in vars(module).values() if isinstance(v, Setting))


@pytest.mark.parametrize("item", [e for e in CATALOG if e.settings], ids=lambda e: e.id)
def test_the_settings_asked_before_install_are_the_plugins_own(item) -> None:
    declared = _declared(item.id)
    assert declared
    # Exactly the ones it requires, so the steps read the same once it is installed.
    assert set(item.settings) == {s.key for s in declared if s.default is None}


@pytest.mark.parametrize("item", [e for e in CATALOG if e.settings], ids=lambda e: e.id)
def test_the_settings_steps_read_the_same_once_the_plugin_is_installed(item) -> None:
    from repowise.core.plugins.catalog import CatalogRow, missing_settings
    from repowise.core.settings.plugins import source_values

    _, _, missing = source_values(_declared(item.id), {}, {})
    planned = PlannedSource(_EVIDENCE, item.id, object(), {}, None, tuple(missing))
    after = CatalogRow(
        item, "needs_settings", missing=tuple(source_sync.not_configured(planned)["missing"])
    )
    before = CatalogRow(item, "not_installed")

    def asked(row):  # in step order: the settings an agent sets, then the secret
        return [m["key"] for m in sorted(missing_settings(row), key=lambda m: m["secret"])]

    assert asked(before) == asked(after) and asked(before)


# --- state rows ---------------------------------------------------------------

_EVIDENCE, _ISSUES = fetching_seams()
_ORG = plugin_setting("sentry", "org", "str", None, "Sentry organization slug.")


def _planned(name: str, seam=_EVIDENCE, **fields) -> PlannedSource:
    return PlannedSource(seam, name, object(), {}, None, **fields)


@pytest.fixture
def registered(monkeypatch):
    """The sources ``plan_sources`` returns, set by each test."""
    sources: list[PlannedSource] = []
    monkeypatch.setattr(source_sync, "plan_sources", lambda *a, **k: sources)
    return sources


def _states(tmp_path: Path, signals=None, **kwargs) -> dict[str, tuple[str, str | None]]:
    rows = catalog_rows(tmp_path, signals=signals or {}, environ={}, **kwargs)
    return {r.entry.id: (r.state, r.next_command) for r in rows}


def test_a_plugin_not_installed_says_the_command_that_adds_it(tmp_path, registered) -> None:
    states = _states(tmp_path)
    for name in ("sentry", "postgres", "linear", "documents"):
        assert states[name] == ("not_installed", f"repowise plugins add {name}")
    # Built in with no source: the step is its own command.
    assert states["opentelemetry"] == ("not_synced", "repowise evidence add traces.json")


def test_an_installed_plugin_that_did_not_load_is_not_offered_again(
    tmp_path, registered, monkeypatch
) -> None:
    from repowise.core.registry import plugins

    failed = plugins.PluginRecord("postgres", "entry point", "repowise_postgres:register", "failed")
    monkeypatch.setattr(plugins, "load_plugins", lambda: [failed])
    assert _states(tmp_path)["postgres"] == ("not_loaded", "repowise plugins")
    assert _states(tmp_path)["sentry"][0] == "not_installed"


def test_a_loaded_plugin_with_no_source_has_nothing_left(tmp_path, registered, monkeypatch) -> None:
    from repowise.core.plugins.catalog import row_steps
    from repowise.core.registry import plugins

    loaded = plugins.PluginRecord("documents", "entry point", "repowise_documents:register")
    monkeypatch.setattr(plugins, "load_plugins", lambda: [loaded])
    rows = {r.entry.id: r for r in catalog_rows(tmp_path, signals={}, environ={})}
    assert (rows["documents"].state, rows["documents"].next_command) == ("synced", None)
    assert row_steps(rows["documents"]) == []
    assert rows["sentry"].state == "not_installed"


def test_each_state_starts_at_the_first_missing_step(tmp_path, registered) -> None:
    gone = ("this repository has no origin or upstream remote.", "git remote add origin <url>")
    registered += [
        _planned("sentry", missing=(_ORG,)),
        _planned("sentry", _ISSUES, missing=(_ORG,)),
        _planned("postgres"),
        _planned("linear", _ISSUES),
        _planned("forge", _ISSUES, inapplicable=gone),
    ]
    record_result(tmp_path, registered[3], {"state": "stored", "batches": 1, "message": None}, "1")

    rows = {r.entry.id: r for r in catalog_rows(tmp_path, signals={}, environ={})}

    sentry = rows["sentry"]
    assert sentry.state == "needs_settings"
    assert [m["key"] for m in sentry.missing] == ["plugins.sentry.org"]
    assert sentry.next_command == sentry.missing[0]["fix"]
    assert (rows["postgres"].state, rows["postgres"].next_command) == (
        "not_synced",
        "repowise sources sync --source postgres",
    )
    assert (rows["linear"].state, rows["linear"].next_command) == ("synced", None)
    assert (rows["forge"].state, rows["forge"].next_command) == (
        "not_applicable",
        "git remote add origin <url>",
    )


def test_one_stored_seam_does_not_connect_a_source_whose_other_seam_never_stored(
    tmp_path, registered
) -> None:
    # Sentry's issue pass stored an empty batch; its error fetch never reached Sentry.
    registered += [_planned("sentry"), _planned("sentry", _ISSUES)]
    record_result(tmp_path, registered[1], {"state": "stored", "batches": 1, "message": None}, None)
    failed = {"state": "unavailable", "batches": 0, "message": "Sentry did not answer"}
    record_result(tmp_path, registered[0], failed, None)

    assert _states(tmp_path)["sentry"] == ("not_synced", "repowise sources sync --source sentry")
    # Every surface reads one state: the source counts as never synced, and only that.
    assert source_sync.sources_by_sync(tmp_path, {}) == (("sentry",), ())

    record_result(tmp_path, registered[0], {"state": "stored", "batches": 1, "message": None}, "1")
    assert _states(tmp_path)["sentry"] == ("synced", None)
    assert source_sync.sources_by_sync(tmp_path, {}) == ((), ("sentry",))


def test_a_stored_error_run_connects_opentelemetry(tmp_path, registered) -> None:
    assert _states(tmp_path, errors_stored=True)["opentelemetry"] == ("synced", None)


def test_suggested_entries_come_first_then_catalog_order(tmp_path, registered) -> None:
    signals = {
        "forge": Signal("forge", "forge_remote", "remote on github.com"),
        "postgres": Signal("postgres", "postgres_driver", "pg in package.json"),
    }
    rows = catalog_rows(tmp_path, signals=signals, environ={})
    assert [r.entry.id for r in rows] == [
        "postgres",
        "forge",
        "sentry",
        "opentelemetry",
        "linear",
        "documents",
    ]
    assert rows[0].signal is signals["postgres"] and rows[2].signal is None


# --- signals ------------------------------------------------------------------


@pytest.fixture
async def indexed(tmp_path: Path):
    root = (tmp_path / "repo").resolve()
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / ".repowise").mkdir()
    engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
    await init_db(engine)
    factory = create_session_factory(engine)
    async with get_session(factory) as session:
        repo = await upsert_repository(session, name="repo", local_path=str(root), url="")
        repo_id = repo.id
    try:
        yield root, factory, repo_id
    finally:
        await engine.dispose()


async def _add(factory, repo_id: str, *, deps=(), files=(), sites=()) -> None:
    from repowise.core.persistence.models import ExternalSystem, HealthFileMetric, StatementSiteRow

    async with get_session(factory) as session:
        session.add_all(
            ExternalSystem(repository_id=repo_id, name=name, ecosystem=eco, declared_in=path,
                           is_dev_dep=dev)
            for name, eco, path, dev in deps
        )  # fmt: skip
        session.add_all(
            HealthFileMetric(repository_id=repo_id, file_path=path, code_origin=origin)
            for path, origin in files
        )
        session.add_all(
            StatementSiteRow(repository_id=repo_id, ordinal=i, file_path=path, line=1,
                             channel=channel, target="table", via="call")
            for i, (path, channel) in enumerate(sites)
        )  # fmt: skip
        await session.commit()


async def test_signals_name_the_package_and_manifest_that_production_code_declares(
    indexed,
) -> None:
    root, factory, repo_id = indexed
    await _add(
        factory,
        repo_id,
        deps=(
            ("sentry-sdk", "pypi", "requirements.txt", False),
            ("psycopg2-binary", "pypi", "requirements.txt", False),
            # A dev dependency and a test fixture's manifest suggest nothing.
            ("@opentelemetry/sdk-node", "npm", "web/package.json", True),
            ("pg", "npm", "tests/fixtures/app/package.json", False),
        ),
        files=(
            ("app/main.py", "production"),
            ("web/src/index.ts", "production"),
            ("tests/fixtures/app/index.js", "test"),
        ),
    )
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/acme/app.git"], cwd=root, check=True
    )

    async with get_session(factory) as session:
        signals = await load_signals(session, repo_id, root)

    assert signals == {
        "sentry": Signal("sentry", "error_reporter:sentry", "sentry-sdk in requirements.txt"),
        "postgres": Signal("postgres", "postgres_driver", "psycopg2-binary in requirements.txt"),
        "forge": Signal("forge", "forge_remote", "remote on github.com"),
    }


async def test_signals_read_the_registry_package_of_an_alias(indexed) -> None:
    from repowise.core.persistence.models import ExternalSystem

    root, factory, repo_id = indexed
    await _add(factory, repo_id, files=(("web/src/index.ts", "production"),))
    async with get_session(factory) as session:
        session.add_all(
            ExternalSystem(repository_id=repo_id, name=name, package=package, ecosystem="npm",
                           declared_in="web/package.json", is_dev_dep=False)
            for name, package in (("db", "pg"), ("errors", "@sentry/node"))
        )  # fmt: skip
        await session.commit()

    async with get_session(factory) as session:
        signals = await load_signals(session, repo_id, root)

    assert signals == {
        "postgres": Signal("postgres", "postgres_driver", "pg in web/package.json"),
        "sentry": Signal("sentry", "error_reporter:sentry", "@sentry/node in web/package.json"),
    }


async def test_postgrest_calls_in_production_code_suggest_postgres(indexed) -> None:
    root, factory, repo_id = indexed
    await _add(
        factory,
        repo_id,
        files=(("src/db.ts", "production"), ("tests/db.test.ts", "test")),
        sites=(("src/db.ts", "postgrest"), ("tests/db.test.ts", "postgrest"), ("src/db.ts", "sql")),
    )

    async with get_session(factory) as session:
        signals = await load_signals(session, repo_id, root)

    # No remote: the forge has nothing to read.
    assert signals == {
        "postgres": Signal(
            "postgres", "statement_sites:postgrest", "1 PostgREST call in production code"
        )
    }


async def test_a_repository_with_no_reason_suggests_nothing(indexed) -> None:
    root, factory, repo_id = indexed
    async with get_session(factory) as session:
        assert await load_signals(session, repo_id, root) == {}
