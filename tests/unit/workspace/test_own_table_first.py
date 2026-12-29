"""A repo that creates a table reads its own, not another repo's table of that name."""

from __future__ import annotations

import pytest

from repowise.core.workspace.contracts import Contract
from repowise.core.workspace.diagnostics import UnmatchedReason, build_diagnostics
from repowise.core.workspace.extractors.data.ddl import ddl_targets
from repowise.core.workspace.matching import match_contracts


def _row(repo: str, role: str, path: str, service: str | None = None, table="users", **meta):
    return Contract(
        repo=repo,
        contract_id=f"data::{table}",
        contract_type="data",
        role=role,
        file_path=path,
        symbol_name="",
        confidence=0.9,
        service=service,
        meta=meta,
    )


def _links(*rows: Contract) -> set[tuple[str, str]]:
    return {
        (f"{lk.consumer_repo}/{lk.consumer_file}", f"{lk.provider_repo}/{lk.provider_file}")
        for lk in match_contracts(list(rows))
    }


OTHER = _row("shop", "provider", "migrations/1.sql", schema="create")


def test_a_reader_in_a_repo_that_creates_the_table_links_to_no_other_repo() -> None:
    own = _row("wiki", "provider", "db/1.sql", schema="create")
    assert _links(OTHER, own, _row("wiki", "consumer", "query.py")) == set()


def test_a_table_only_a_test_creates_is_read_by_no_other_repo() -> None:
    fixture = _row("shop", "provider", "tests/schema.sql", schema="create")
    assert _links(fixture, _row("wiki", "consumer", "query.py")) == set()
    assert _links(fixture, _row("shop", "consumer", "api/query.py", "api")) == {
        ("shop/api/query.py", "shop/tests/schema.sql")
    }


def test_a_model_in_a_file_named_like_a_test_still_serves_another_repo() -> None:
    model = _row("shop", "provider", "src/app/test_run.py")
    assert _links(model, _row("wiki", "consumer", "query.py")) == {
        ("wiki/query.py", "shop/src/app/test_run.py")
    }


def test_it_still_links_to_the_service_of_its_own_repo_that_creates_it() -> None:
    own = _row("wiki", "provider", "db/1.sql", "db", schema="create")
    reader = _row("wiki", "consumer", "api/query.py", "api")
    assert _links(OTHER, own, reader) == {("wiki/api/query.py", "wiki/db/1.sql")}


@pytest.mark.parametrize(
    "own",
    [
        _row("wiki", "provider", "models.py"),
        _row("wiki", "provider", "db/2.sql", schema="alter"),
        _row("wiki", "provider", "tests/fixtures/schema.sql", schema="create"),
    ],
    ids=["only models it", "only alters it", "only its tests create it"],
)
def test_a_repo_that_does_not_create_the_table_may_read_anothers(own: Contract) -> None:
    link = ("wiki/query.py", "shop/migrations/1.sql")
    assert link in _links(OTHER, own, _row("wiki", "consumer", "query.py"))


def test_a_repo_without_the_table_reads_every_repo_that_creates_it() -> None:
    second = _row("wiki", "provider", "db/1.sql", schema="create")
    found = _links(OTHER, second, _row("report", "consumer", "query.py"))
    assert found == {
        ("report/query.py", "shop/migrations/1.sql"),
        ("report/query.py", "wiki/db/1.sql"),
    }


def test_a_model_links_to_its_own_repos_schema_beside_another_repos() -> None:
    own = _row("wiki", "provider", "db/1.sql", "db", schema="create")
    model = _row("wiki", "provider", "api/user.py", "api")
    assert _links(OTHER, own, model) == {("wiki/api/user.py", "wiki/db/1.sql")}


def test_a_qualified_reader_takes_the_bare_table_its_own_repo_creates() -> None:
    own = _row("wiki", "provider", "db/1.sql", "db", schema="create")
    reader = _row("wiki", "consumer", "api/query.py", "api", table="core.users")
    assert _links(OTHER, own, reader) == {("wiki/api/query.py", "wiki/db/1.sql")}


def test_a_test_that_creates_the_table_does_not_make_its_repo_an_owner() -> None:
    fixture = _row("wiki", "provider", "tests/schema.sql", "db", schema="create")
    model = _row("wiki", "provider", "api/user.py", "api")
    assert _links(OTHER, fixture, model) == {("wiki/api/user.py", "shop/migrations/1.sql")}


def test_a_test_does_not_hide_the_schema_its_repo_creates() -> None:
    fixture = _row("wiki", "provider", "__tests__/schema.sql", "db", schema="create")
    own = _row("wiki", "provider", "db/1.sql", "db", schema="create")
    model = _row("wiki", "provider", "api/user.py", "api")
    assert _links(OTHER, fixture, own, model) == {("wiki/api/user.py", "wiki/db/1.sql")}


def test_a_reader_of_its_own_table_is_reported_as_internal() -> None:
    rows = [
        OTHER,
        _row("wiki", "provider", "db/1.sql", schema="create"),
        _row("wiki", "consumer", "query.py"),
    ]
    found = build_diagnostics(rows, match_contracts(rows)).in_service_consumers
    assert [u.reason for u in found] == [UnmatchedReason.INTERNAL_ONLY]


@pytest.mark.parametrize("word", ["TEMP", "TEMPORARY"])
def test_a_temporary_table_is_no_declaration(word: str) -> None:
    assert ddl_targets(f"CREATE {word} TABLE users AS SELECT * FROM accounts;") == []


def test_a_test_schema_does_not_make_a_qualified_reader_ambiguous() -> None:
    fixture = _row("wiki", "provider", "tests/schema.sql", schema="create")
    reader = _row("report", "consumer", "query.py", table="core.users")
    assert _links(OTHER, fixture, reader) == {("report/query.py", "shop/migrations/1.sql")}


def _owner(repo: str, *tables: str, models: tuple[str, ...]) -> list[Contract]:
    """*repo* migrating *tables* and modelling *models*."""
    return [
        *(_row(repo, "provider", "migrations/1.py", table=t, schema="create") for t in tables),
        *(_row(repo, "provider", "models.py", table=t) for t in models),
    ]


def test_a_repo_that_creates_most_of_its_tables_does_not_depend_on_a_same_named_one() -> None:
    # The migration creating `users` was not read (it goes through a helper).
    wiki = _owner("wiki", "pages", "links", models=("pages", "links", "users"))
    query = _row("wiki", "consumer", "query.py")
    assert _links(OTHER, *wiki, query) == set()
    altered = _row("wiki", "provider", "migrations/2.py", schema="alter")
    assert _links(OTHER, *wiki, altered, query) == set()


@pytest.mark.parametrize("also", [(), ("users",)], ids=["alone", "beside a service with its own"])
def test_a_service_does_not_get_its_database_from_another_of_its_repo(also) -> None:
    api = [
        _row("wiki", "provider", path, "api", table=t, **meta)
        for path, meta, tables in (
            ("api/1.sql", {"schema": "create"}, ("pages", "links")),
            ("api/models.py", {}, ("pages", "links", *also)),
        )
        for t in tables
    ]
    reporter = [
        _row("wiki", "provider", "reporter/models.py", "reporter"),
        _row("wiki", "consumer", "reporter/query.py", "reporter"),
    ]
    to_shop = {lk for lk in _links(OTHER, *api, *reporter) if lk[1].startswith("shop/")}
    assert to_shop == {
        ("wiki/reporter/models.py", "shop/migrations/1.sql"),
        ("wiki/reporter/query.py", "shop/migrations/1.sql"),
    }


@pytest.mark.parametrize("folder", ["examples/demo", "vendor/lib"])
def test_the_tables_of_an_example_do_not_make_a_database(folder: str) -> None:
    demo = [
        _row("wiki", "provider", f"{folder}/{path}", table=t, **meta)
        for t in ("todo", "item")
        for path, meta in (("1.sql", {"schema": "create"}), ("models.py", {}))
    ]
    model = _row("wiki", "provider", "models.py")
    assert _links(OTHER, *demo, model) == {("wiki/models.py", "shop/migrations/1.sql")}


def test_a_repo_that_creates_few_of_its_tables_shares_anothers() -> None:
    shop = [_row("shop", "provider", "migrations/1.sql", table=t, schema="create") for t in "abc"]

    def shared(rows: list[Contract]) -> list[tuple[str, str, str]]:
        links = match_contracts([*shop, *rows])
        return sorted((lk.consumer_repo, lk.contract_id, lk.provider_repo) for lk in links)

    wiki = _owner("wiki", "pages", models=("pages", "a", "b", "c"))
    assert shared(wiki) == [("wiki", f"data::{t}", "shop") for t in "abc"]
    # Half is not most of them.
    half = _owner("wiki", "pages", "links", models=("pages", "links", "a", "b"))
    assert shared(half) == [("wiki", f"data::{t}", "shop") for t in "ab"]


def test_a_table_only_another_repo_declares_is_still_read_there() -> None:
    wiki = _owner("wiki", "pages", "links", models=("pages", "links"))
    assert _links(OTHER, *wiki, _row("wiki", "consumer", "query.py")) == {
        ("wiki/query.py", "shop/migrations/1.sql")
    }


def test_a_model_still_reaches_the_schema_another_service_of_its_repo_creates() -> None:
    own = [
        _row("wiki", "provider", "db/1.sql", "db", table=t, schema="create")
        for t in ("users", "pages")
    ]
    models = [_row("wiki", "provider", "api/m.py", "api", table=t) for t in ("users", "pages")]
    assert _links(OTHER, *own, *models) == {("wiki/api/m.py", "wiki/db/1.sql")}


def test_the_tables_only_tests_create_do_not_make_a_database() -> None:
    fixtures = [
        _row("wiki", "provider", "tests/schema.sql", table=t, schema="create")
        for t in ("pages", "links")
    ]
    models = _owner("wiki", models=("pages", "links", "users"))
    assert _links(OTHER, *fixtures, *models) == {("wiki/models.py", "shop/migrations/1.sql")}
