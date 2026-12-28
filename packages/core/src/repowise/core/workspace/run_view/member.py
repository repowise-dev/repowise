"""The run view of one workspace member, from what its workspace has stored.

For a member that keeps no contracts of its own. It names nothing of the others
(:mod:`.one_repo`). The build reads the member's index, which takes a second on
a large one, so the last views are kept in memory.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..part_kinds import code_kinds
from ..repo_index import (
    load_libraries_by_repo,
    load_services_by_repo,
    load_starts_by_repo,
    services_or_last,
)
from .build import build_run_view
from .one_repo import one_repo_store

if TYPE_CHECKING:
    from repowise.core.build_units.services import RepoServices

    from ..contracts import ContractStore

_log = logging.getLogger("repowise.workspace.run_view")

_State = tuple[tuple[int, int] | None, ...]

#: How many members' views are kept.
_KEPT = 16
#: The build of each member's view, done or running, and the state of the files it reads.
_builds: OrderedDict[tuple[Path, str], tuple[_State, asyncio.Task[dict[str, Any] | None]]] = (
    OrderedDict()
)


async def read_run_view(
    store: ContractStore,
    services_by_repo: Mapping[str, RepoServices],
    repos: Mapping[str, Path],
    named: Mapping[str, RepoServices] | None = None,
) -> dict[str, Any]:
    """The view of *repos* (alias to checkout) from *store* and what their indexes hold.

    *named* holds the last names of the services of a repo that could not be read.
    """
    services = services_or_last(services_by_repo, repos, store.contracts, named)
    libraries = await load_libraries_by_repo(repos, services)
    starts = await load_starts_by_repo(repos, services)
    try:
        shipped = {repo: set().union(*by.values()) for repo, by in libraries.items()}
        kinds = code_kinds(store, services, shipped, starts)
    except Exception:  # a kind only says how a part is drawn
        _log.warning("The kinds of the parts are not known", exc_info=True)
        kinds = {}
    return build_run_view(store, services, libraries, repos, kinds)


async def member_run_view(
    workspace_root: Path, repo: str, repo_path: Path
) -> dict[str, Any] | None:
    """The run view of the member *repo* alone. Requests at once share one build.

    None when the workspace has not read *repo* yet, or an older version did. A
    build that fails raises.
    """
    from ..contracts import contract_store_path

    contracts = contract_store_path(workspace_root)
    # Every index run writes state.json; wiki.db also changes between them.
    state = await asyncio.to_thread(_state, contracts, repo_path / ".repowise" / "state.json")
    key = (contracts, repo)
    kept = _builds.get(key)
    if kept is None or kept[0] != state:
        kept = (state, asyncio.create_task(_build(contracts, repo, repo_path)))
        kept[1].add_done_callback(partial(_drop_failed, key))
        _builds[key] = kept
        if len(_builds) > _KEPT:
            _builds.popitem(last=False)
    _builds.move_to_end(key)
    # A request that is dropped leaves the build to the others.
    return await asyncio.shield(kept[1])


def _drop_failed(key: tuple[Path, str], build: asyncio.Task[dict[str, Any] | None]) -> None:
    failed = build.cancelled() or build.exception() or build.result() is None
    if failed and key in _builds and _builds[key][1] is build:
        del _builds[key]


def _state(*files: Path) -> _State:
    def one(path: Path) -> tuple[int, int] | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_size

    return tuple(one(f) for f in files)


async def _build(contracts: Path, repo: str, repo_path: Path) -> dict[str, Any] | None:
    try:
        # Reading a large index takes the processor too, so it has a thread and a loop of its own.
        return await asyncio.to_thread(lambda: asyncio.run(_read(contracts, repo, repo_path)))
    except Exception:
        _log.warning("Run view of '%s' not built", repo, exc_info=True)
        raise


async def _read(contracts: Path, repo: str, repo_path: Path) -> dict[str, Any] | None:
    from ..contracts import CONTRACTS_VERSION, read_contract_store

    store = read_contract_store(contracts)
    # An older store lacks what tells the member's rows from those of the others.
    if store is None or store.version < CONTRACTS_VERSION:
        return None
    if repo not in store.service_names.get("repos", ()):
        return None
    repos = {repo: repo_path}
    loaded = await load_services_by_repo(repos)
    named = None if repo in loaded else _last_named(contracts)
    services = services_or_last(loaded, repos, store.rows_for_repo(repo), named)
    return await read_run_view(one_repo_store(store, repo, services), services, repos, named)


def _last_named(contracts: Path) -> Mapping[str, RepoServices] | None:
    """The services as the workspace beside *contracts* named them last."""
    from ..system_graph import load_system_graph, services_from_nodes

    graph = load_system_graph(contracts.parent.parent)
    return services_from_nodes(n.to_dict() for n in graph.known_nodes) if graph else None
