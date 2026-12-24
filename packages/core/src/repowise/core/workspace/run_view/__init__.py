"""What runs, what it talks to, and where that was read: ``run_view.json``.

The system graph says which services depend on each other. This view says which
programs run: the deploy files' programs (:mod:`..deployed`), the topics and
stores between them, and the systems outside. :mod:`.build` makes it from the
stored contracts, :mod:`.access` is what a reader does with it.

One shape for a workspace (``.repowise-workspace/run_view.json``) and for one
repository (``.repowise/run_view.json``). It has its own version, and no key of
it is in ``system_graph.json``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.fsutils import atomic_write_text

from ..repo_index import load_libraries_by_repo, services_or_last
from .access import services_first, visible_run_view
from .build import RUN_VIEW_VERSION, build_run_view

if TYPE_CHECKING:
    from repowise.core.build_units.services import RepoServices

    from ..contracts import ContractStore

_log = logging.getLogger("repowise.workspace.run_view")

RUN_VIEW_FILENAME = "run_view.json"


def save_run_view(view: dict[str, Any], folder: Path) -> Path:
    """Write *view* into *folder* (a ``.repowise`` or ``.repowise-workspace`` folder)."""
    path = folder / RUN_VIEW_FILENAME
    atomic_write_text(path, json.dumps(view, indent=2))
    return path


async def write_run_view(
    store: ContractStore,
    services_by_repo: Mapping[str, RepoServices],
    repos: Mapping[str, Path],
    folder: Path,
    named: Mapping[str, RepoServices] | None = None,
) -> dict[str, Any] | None:
    """Build the view of *repos* (alias to checkout) and store it in *folder*; None when that failed.

    It is made from what the caller has just stored, so a failure here is logged
    and never fails the caller. The view from before is then removed, as it no
    longer says what the contracts beside it say. *named* holds the last names of
    the services of a repo that could not be read.
    """
    services = services_or_last(services_by_repo, repos, store.contracts, named)
    try:
        libraries = await load_libraries_by_repo(repos, services)
        view = build_run_view(store, services, libraries, repos)
        save_run_view(view, folder)
    except Exception:
        _log.warning("Run view not built", exc_info=True)
        (folder / RUN_VIEW_FILENAME).unlink(missing_ok=True)
        return None
    return view


def load_run_view(folder: Path) -> dict[str, Any] | None:
    """The view stored in *folder*; None when there is none this version can read."""
    try:
        view = json.loads((folder / RUN_VIEW_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return readable_run_view(view)


def readable_run_view(view: Any) -> dict[str, Any] | None:
    """*view*, parsed by a caller that stores it itself; None when this version cannot read it."""
    return view if isinstance(view, dict) and view.get("version") == RUN_VIEW_VERSION else None


__all__ = [
    "RUN_VIEW_FILENAME",
    "RUN_VIEW_VERSION",
    "build_run_view",
    "load_run_view",
    "readable_run_view",
    "save_run_view",
    "services_first",
    "visible_run_view",
    "write_run_view",
]
