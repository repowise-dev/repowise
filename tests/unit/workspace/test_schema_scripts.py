"""A service links to the schema script of its own database when its repo holds several."""

from __future__ import annotations

import pytest

from repowise.core.workspace.contracts import Contract
from repowise.core.workspace.diagnostics import UnmatchedReason, build_diagnostics
from repowise.core.workspace.matching import match_contracts, run_matching

CONFIG, PORTAL = "sql/configdb.sql", "sql/portaldb.sql"


def _row(role: str, path: str, table: str, service: str | None = None, **meta) -> Contract:
    return Contract(
        repo="shop",
        contract_id=f"data::{table}",
        contract_type="data",
        role=role,
        file_path=path,
        symbol_name="",
        confidence=0.9,
        service=service,
        meta=meta,
    )


def _script(path: str, *tables: str) -> list[Contract]:
    return [_row("provider", path, t, schema="create") for t in tables]


def _reads(service: str, *tables: str) -> list[Contract]:
    return [_row("consumer", f"{service}/{t}.py", t, service) for t in tables]


def _scripts_of(table: str, rows: list[Contract]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for lk in match_contracts(rows):
        if lk.contract_id == f"data::{table}":
            found.setdefault(lk.consumer_service or "", set()).add(lk.provider_file)
    return found


TWO_DATABASES = [
    *_script(CONFIG, "settings", "cluster", "release"),
    *_script(PORTAL, "settings", "role", "favorite"),
]


def test_each_service_reads_the_script_its_other_tables_are_in() -> None:
    rows = [
        *TWO_DATABASES,
        *_reads("biz", "settings", "cluster", "release"),
        *_reads("portal", "settings", "role", "favorite"),
    ]
    assert _scripts_of("settings", rows) == {"biz": {CONFIG}, "portal": {PORTAL}}


def test_a_model_links_to_the_script_of_its_own_database() -> None:
    models = [
        _row("provider", f"portal/{t}.py", t, "portal") for t in ("settings", "role", "favorite")
    ]
    assert _scripts_of("settings", [*TWO_DATABASES, *models]) == {"portal": {PORTAL}}


def test_a_service_whose_tables_do_not_say_keeps_both() -> None:
    both = {CONFIG, PORTAL}
    for tables in (
        ("settings",),
        ("settings", "role"),
        ("settings", "role", "favorite", "cluster"),
    ):
        rows = [*TWO_DATABASES, *_reads("api", *tables)]
        assert _scripts_of("settings", rows) == {"api": both}


def test_the_copies_of_one_schema_stay() -> None:
    copy = "sql/h2/portaldb.sql"
    rows = [
        *TWO_DATABASES,
        *_script(copy, "settings", "role", "favorite"),
        *_reads("portal", "settings", "role", "favorite"),
    ]
    assert _scripts_of("settings", rows) == {"portal": {PORTAL, copy}}


def test_migrations_build_one_database_in_steps() -> None:
    first, later = "db/migrations/1_init.sql", "db/migrations/2_rebuild.sql"
    rows = [
        *_script(first, "settings", "cluster", "release"),
        *_script(later, "settings", "role", "favorite"),
        *_reads("portal", "settings", "role", "favorite"),
    ]
    assert _scripts_of("settings", rows) == {"portal": {first, later}}


def test_a_query_does_not_link_to_the_model_of_a_service_on_the_other_database() -> None:
    models = [
        _row("provider", f"portal/{t}.py", t, "portal") for t in ("settings", "role", "favorite")
    ]
    rows = [*TWO_DATABASES, *models]
    other = [*rows, *_reads("biz", "settings", "cluster", "release")]
    assert _scripts_of("settings", other)["biz"] == {CONFIG}
    same = [*rows, *_reads("report", "settings", "role", "favorite")]
    assert _scripts_of("settings", same)["report"] == {PORTAL, "portal/settings.py"}


@pytest.mark.parametrize("extra", ["src/test/resources/schema.sql", "sql/delta/v2.sql"])
def test_a_test_schema_or_a_partial_script_decides_nothing(extra: str) -> None:
    models = [
        _row("provider", f"portal/{t}.py", t, "portal") for t in ("settings", "role", "favorite")
    ]
    reads = _reads("biz", "settings", "cluster", "release")
    rows = [*TWO_DATABASES, *_script(extra, "settings"), *models, *reads]
    assert _scripts_of("settings", rows)["biz"] == {CONFIG, extra}


def test_a_qualified_reader_takes_the_script_of_its_own_database() -> None:
    reader = _row("consumer", "biz/q.py", "app.settings", "biz")
    rows = [*TWO_DATABASES, reader, *_reads("biz", "cluster", "release")]
    assert _scripts_of("settings", rows) == {"biz": {CONFIG}}


def test_a_copy_with_one_more_table_does_not_shield_the_script_it_extends() -> None:
    copy = "sql/h2/configdb.sql"
    models = [_row("provider", f"biz/{t}.py", t, "biz") for t in ("settings", "cluster", "release")]
    rows = [
        *TWO_DATABASES,
        *_script(copy, "settings", "cluster", "release", "audit"),
        *models,
        *_reads("portal", "settings", "role", "favorite"),
    ]
    assert _scripts_of("settings", rows)["portal"] == {PORTAL}


def test_a_full_dump_stays_beside_the_script_of_the_database() -> None:
    dump = "sql/all.sql"
    rows = [
        *TWO_DATABASES,
        *_script(dump, "settings", "cluster", "release", "role", "favorite"),
        *_reads("biz", "settings", "cluster", "release"),
    ]
    assert _scripts_of("settings", rows) == {"biz": {CONFIG, dump}}


def test_a_script_in_the_readers_own_service_rules_out_the_other_database() -> None:
    own = [
        _row("provider", CONFIG, t, "biz", schema="create")
        for t in ("settings", "cluster", "release")
    ]
    rows = [
        *own,
        *_script(PORTAL, "settings", "role", "favorite"),
        *_reads("biz", "settings", "cluster", "release"),
    ]
    assert match_contracts(rows) == []
    report = build_diagnostics(rows, [])
    assert {u.reason for u in report.in_service_consumers} == {UnmatchedReason.INTERNAL_ONLY}
    assert report.unmatched_consumers == []


def test_a_partial_script_does_not_hide_the_model_of_the_readers_own_service() -> None:
    models = [_row("provider", f"biz/{t}.py", t, "biz") for t in ("settings", "cluster", "release")]
    rows = [
        *TWO_DATABASES,
        *_script("sql/delta/v2.sql", "settings", "cluster"),
        *models,
        *_reads("biz", "settings"),
    ]
    settings = [c for c in rows[:-1] if c.contract_id == "data::settings"]
    kept = run_matching(rows).schema_scripts.of_own_database(settings, rows[-1])
    assert {c.file_path for c in kept} == {CONFIG, "sql/delta/v2.sql", "biz/settings.py"}


def test_a_delta_that_alters_the_table_is_not_judged_as_a_model() -> None:
    delta = "sql/delta/portal-v2.sql"
    rows = [
        *TWO_DATABASES,
        _row("provider", delta, "settings", schema="alter"),
        *(_row("consumer", f"tools/{t}.py", t) for t in ("cluster", "release")),
        *_reads("portal", "settings", "role", "favorite"),
    ]
    assert _scripts_of("settings", rows) == {"portal": {PORTAL, delta}}
