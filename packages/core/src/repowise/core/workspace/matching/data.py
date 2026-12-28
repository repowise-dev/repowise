"""Data matching: a service that models another service's table shares it.

The exact pass links a table's readers (SQL, query builders) to the services
declaring it. A service that only *models* a table (an ORM class, no migration)
while another service defines its schema reads that service's table all the
same, and no consumer row says so. The pass here links them.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from repowise.core.workspace.contracts import normalize_contract_id
from repowise.core.workspace.origins import LinkStrategy

from .common import internal
from .schemas import in_test

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from .common import MatchState
    from .schemas import SchemaScripts

# How strongly a declaration claims a table: creating its schema, evolving it,
# or only modelling it.
_SCHEMA_RANK = {"create": 0, "alter": 1}
_MODEL_RANK = 2


def _rank(c: Contract) -> tuple[int, str, int]:
    return (_SCHEMA_RANK.get(c.meta.get("schema", ""), _MODEL_RANK), c.file_path, c.line or 0)


def accepts(provider: Contract, consumer: Contract) -> bool:
    """Whether *consumer* can read *provider*'s table.

    A table on an embedded database (SQLite) lives in a file its own repo
    opens, so no other repo reads it or declares it: when either side is
    embedded, two repos sharing a table name have two databases. A schema only
    a test sets up (a fixture) is no database another repo reads either. Within
    one repo the name still links.
    """
    if provider.repo == consumer.repo:
        return True
    embedded = consumer.meta.get("embedded") or provider.meta.get("embedded")
    fixture = "schema" in provider.meta and in_test(provider)
    return not embedded and not fixture


def own_schema_first(
    providers: list[Contract], reader: Contract, scripts: SchemaScripts
) -> list[Contract]:
    """*providers* in *reader*'s repo when the table is that repo's own, else all of them.

    A repo that creates its table reads that one: another repo's table of the
    same name (``users``, ``events``) is a second table. So does one that creates
    the database of the service declaring the table, the reader's own when it
    does (:meth:`.schemas.SchemaScripts.builds_database_of`): the step creating
    this table was not read. Any other repo that only models or alters it may share
    another's, and keeps every candidate, as does one whose tests alone create
    it (a fixture copies the shared schema).
    """
    own = [p for p in providers if p.repo == reader.repo]
    declared = [p for p in (reader, *own) if p.role == "provider" and not in_test(p)]
    creates = any(p.meta.get("schema") == "create" for p in declared)
    by_reader = [p for p in declared if p.service == reader.service] or declared
    if creates or any(scripts.builds_database_of(p.repo, p.service) for p in by_reader):
        return own
    return providers


def own_database(
    providers: list[Contract], reader: Contract, scripts: SchemaScripts
) -> list[Contract]:
    """*providers* that can declare *reader*'s own table: by its repo, then by its schema script."""
    return scripts.of_own_database(own_schema_first(providers, reader, scripts), reader)


def shared_table_pass(state: MatchState) -> None:
    """Link each service that only models a table to the one defining its schema.

    Only when exactly one service defines it (a migration or DDL creating or
    altering it), counted in the modelling service's own repo when the table is
    that repo's own (:func:`own_schema_first`): two services that each migrate
    ``users`` are far more often two apps with their own databases than one
    shared table, and two services that only model a table say nothing about
    whose it is. A declaration in a test says nothing either way. Each modelling
    service is linked once, from its first model to the owner's strongest
    declaration in a schema of its own database (:class:`.schemas.SchemaScripts`).
    """
    for key, providers in state.provider_index.items():
        if not key.startswith("data::"):
            continue
        by_service: dict[tuple[str, str | None], list[Contract]] = defaultdict(list)
        for p in providers:
            if not in_test(p):
                by_service[(p.repo, p.service)].append(p)
        if len(by_service) < 2:
            continue
        best = [min(group, key=_rank) for group in by_service.values()]
        owners = [c for c in best if _rank(c)[0] < _MODEL_RANK]
        for other in best:
            defining = own_schema_first(owners, other, state.schema_scripts)
            if len(defining) != 1:
                continue
            owner = defining[0]
            declared = state.schema_scripts.of_own_database(
                by_service[(owner.repo, owner.service)], other
            )
            owner = min(declared, key=_rank)
            if other is not owner and not internal(owner, other) and accepts(owner, other):
                state.add(other, owner, LinkStrategy.SHARED_TABLE)


def qualified_table_pass(state: MatchState) -> None:
    """Link a schema-qualified consumer the exact pass missed to a bare table name.

    One side of a workspace can qualify where the other does not: a migration
    or ORM records ``owners`` while another repo's SQL reads ``core.owners``.
    The bare name is the same table only when exactly one repo declares it, or
    the table is the consumer's own repo's (:func:`own_schema_first`):
    two repos with ``owners`` are two tables far more often than one, the same
    uniqueness rule :func:`shared_table_pass` applies to declarations. Only
    consumers no provider claimed are tried, and the link is ``exact_id`` for
    the reason the gRPC matcher folds a qualified service name onto its bare
    one: under the uniqueness rule the two spellings are one table.
    """
    for consumer in state.unmatched("data"):
        own = normalize_contract_id(consumer.contract_id)
        if not own.startswith("data::"):
            continue
        schema, dot, bare = own[len("data::") :].partition(".")
        if not dot or not schema or not bare:
            continue
        declared = [p for p in state.provider_index.get(f"data::{bare}", []) if not in_test(p)]
        providers = own_database(declared, consumer, state.schema_scripts)
        if len({p.repo for p in providers}) != 1:
            continue
        for provider in providers:
            if internal(provider, consumer) or not accepts(provider, consumer):
                continue
            state.add(consumer, provider, LinkStrategy.EXACT_ID)
