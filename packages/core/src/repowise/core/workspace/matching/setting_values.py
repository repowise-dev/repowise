"""The address a deploy file gives a setting of the program a call is in.

``API_URL`` is a setting of many repos, each with its own value. A value counts
for a call only when it is set on a program placed on the call's own code, or in
an ``.env`` file of its own repo.
"""

from __future__ import annotations

import posixpath
from collections import defaultdict
from functools import cached_property
from typing import TYPE_CHECKING, NamedTuple

from repowise.core.workspace.deployed import APP, deployed_units
from repowise.core.workspace.service_names import ENV, HOST, ServiceName, ServiceNameMap

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from repowise.core.build_units.services import RepoServices
    from repowise.core.workspace.contracts import Contract


class _Set(NamedTuple):
    folder: str
    host: str
    source: str
    file: str


class Place(NamedTuple):
    """Where a host leads: a repo and, when known, its service, or *outside* the workspace."""

    repo: str | None
    service: str | None = None
    outside: bool = False


class SettingValues:
    """The settings of each repo's programs, from the deploy files *names* was read from.

    *place* gives where a host leads. *services* are those of each repo, as the run view
    has them: a workload can be placed by the name of a service's folder.
    """

    def __init__(
        self,
        names: ServiceNameMap,
        place: Callable[[str], Place],
        services: Mapping[str, RepoServices],
    ) -> None:
        self._names = names
        self._place = place
        self._services = services

    @cached_property
    def _set(self) -> tuple[dict[tuple[str, str], list[_Set]], dict[str, set[str]]]:
        """By repo and setting what each program of the repo is given, and the programs' folders."""
        out: dict[tuple[str, str], list[_Set]] = defaultdict(list)
        folders: dict[str, set[str]] = defaultdict(set)
        for unit in deployed_units(self._names, self._services).units:
            if unit.kind != APP:
                continue
            folders[unit.repo].add(unit.folder)
            for w in unit.workloads:
                for key, host in w.hosts:
                    out[unit.repo, key.lower()].append(_Set(unit.folder, host, w.source, w.file))
        return out, folders

    def of(self, call: Contract) -> ServiceName | None:
        """Where the setting *call* starts with leads, None when no file says so for its program.

        For an address outside the workspace it is that host, with no repo.
        """
        key = str(call.meta.get("base_token") or "").lower()
        known = self._names.lookup(key, ENV)
        rows = self._rows(call.repo, key, call.file_path)
        if not rows:
            return known if known is not None and self._is_own_env_file(known, call) else None
        places = {self._place(row.host) for row in rows}
        repos = {(p.repo, p.outside) for p in places}
        repo, outside = repos.pop() if len(repos) == 1 else (None, False)
        if outside:
            return ServiceName(rows[0].host, HOST, "", rows[0].source, rows[0].file)
        if repo is None:
            return None
        # The map keeps one path a key: another program's may be another one, so then none is known.
        path = known.value_path if known is not None and known.repo == repo else None
        service = places.pop().service if len(places) == 1 else None
        return ServiceName(key, ENV, repo, rows[0].source, rows[0].file, path, service)

    def _rows(self, repo: str, key: str, file: str) -> list[_Set]:
        """What the program *file* is in is given; what all are for code no one program holds."""
        given, folders = self._set
        rows = given.get((repo, key), [])
        own = _around(folders.get(repo, ()), file)
        return rows if own is None else [r for r in rows if r.folder == own]

    def _is_own_env_file(self, known: ServiceName, call: Contract) -> bool:
        """Whether *known* is from an ``.env`` file around *call*, in the same program.

        Ceiling: the map keeps one value a key, so two repos whose ``.env`` files
        disagree leave each call its default.
        """
        repo, _, file = known.file.partition("/")
        folder = posixpath.dirname(file)
        if known.source != "env_file" or repo != call.repo or not _holds(folder, call.file_path):
            return False
        programs = self._set[1].get(repo, ())
        return not folder or _around(programs, call.file_path) in (None, _around(programs, file))


def _holds(folder: str, file: str) -> bool:
    return not folder or file.startswith(f"{folder}/")


def _around(folders: Iterable[str], file: str) -> str | None:
    """The deepest of *folders* that holds *file*."""
    return max((f for f in folders if _holds(f, file)), key=len, default=None)
