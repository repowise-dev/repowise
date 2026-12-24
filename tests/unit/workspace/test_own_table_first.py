"""A repo that creates a table reads its own, not another repo's table of that name."""

from __future__ import annotations

import pytest

from repowise.core.workspace.contracts import Contract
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
