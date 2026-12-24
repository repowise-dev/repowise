"""One repository's part of a workspace's stored contracts, as if it were alone.

A run view hides a program that was read from a repo its reader may not see
(:func:`.access.visible_run_view`), so a repo whose images another member
deploys would show nothing. Here the rows of the other repos are left out
before anything is built from them, and the calls are matched again on what is
left: a call that two repos serve has one answer again.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ..extractors.masstransit import NAMED_HERE
from ..service_names import ServiceNameMap

if TYPE_CHECKING:
    from collections.abc import Mapping

    from repowise.core.build_units.services import RepoServices

    from ..contracts import Contract, ContractStore


def _own(contract: Contract) -> bool:
    """Whether the repo of *contract* says itself what the contract is called."""
    return contract.meta.get("broker") != "masstransit" or bool(contract.meta.get(NAMED_HERE))


def one_repo_store(
    store: ContractStore, repo: str, services_by_repo: Mapping[str, RepoServices] | None = None
) -> ContractStore:
    """What *store* holds of the repo with alias *repo*, linked within itself.

    *services_by_repo* are those the workspace run matched the calls with.
    Links made by hand are workspace settings, and stay out. *store* is not changed.
    """
    from ..contracts import link_contracts

    names = ServiceNameMap.from_dict(store.service_names).for_repo(repo)
    # Matching writes in ``meta``, also which other repo a call reaches.
    contracts = [replace(c, meta=dict(c.meta)) for c in store.rows_for_repo(repo) if _own(c)]
    matched = link_contracts(contracts, {}, names, services_by_repo)
    return replace(
        store,
        contracts=contracts,
        contract_links=matched.links,
        service_links=matched.service_links,
        service_names=names.to_dict(),
        extraction_stats={r: s for r, s in store.extraction_stats.items() if r == repo},
        repo_provenance={r: p for r, p in store.repo_provenance.items() if r == repo},
    )
