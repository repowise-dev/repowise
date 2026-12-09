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

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from .common import MatchState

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
    embedded, two repos sharing a table name have two databases. Within one
    repo the name still links.
    """
    embedded = consumer.meta.get("embedded") or provider.meta.get("embedded")
    return not embedded or provider.repo == consumer.repo


def shared_table_pass(state: MatchState) -> None:
    """Link each service that only models a table to the one defining its schema.

    Only when exactly one service defines it (a migration or DDL creating or
    altering it): two services that each migrate ``users`` are far more often
    two apps with their own databases than one shared table, and two services
    that only model a table say nothing about whose it is. Each modelling
    service is linked once, from its first model to the owner's strongest
    declaration.
    """
    for key, providers in state.provider_index.items():
        if not key.startswith("data::"):
            continue
        by_service: dict[tuple[str, str | None], list[Contract]] = defaultdict(list)
        for p in providers:
            by_service[(p.repo, p.service)].append(p)
        if len(by_service) < 2:
            continue
        best = [min(group, key=_rank) for group in by_service.values()]
        owners = [c for c in best if _rank(c)[0] < _MODEL_RANK]
        if len(owners) != 1:
            continue
        owner = owners[0]
        for other in best:
            if other is not owner and not internal(owner, other) and accepts(owner, other):
                state.add(other, owner, LinkStrategy.SHARED_TABLE)


def qualified_table_pass(state: MatchState) -> None:
    """Link a schema-qualified consumer the exact pass missed to a bare table name.

    One side of a workspace can qualify where the other does not: a migration
    or ORM records ``owners`` while another repo's SQL reads ``core.owners``.
    The bare name is the same table only when exactly one repo declares it:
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
        providers = state.provider_index.get(f"data::{bare}", [])
        if len({p.repo for p in providers}) != 1:
            continue
        for provider in providers:
            if internal(provider, consumer) or not accepts(provider, consumer):
                continue
            state.add(consumer, provider, LinkStrategy.EXACT_ID)
