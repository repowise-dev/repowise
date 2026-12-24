"""The address a deploy file gives a setting of the program a call is in.

``API_URL`` is a setting of many repos, each with its own value. A value counts
for a call only when it is set on a program placed on the call's own code, or in
an ``.env`` file of its own repo.
"""

from __future__ import annotations

from collections import defaultdict
from functools import cached_property
from typing import TYPE_CHECKING, NamedTuple

from repowise.core.workspace.deployed import APP, deployed_units
from repowise.core.workspace.service_names import ENV, ServiceName, ServiceNameMap

if TYPE_CHECKING:
    from collections.abc import Callable

    from repowise.core.workspace.contracts import Contract


class _Set(NamedTuple):
    folder: str
    host: str
    source: str
    file: str


class SettingValues:
    """The settings of each repo's programs, from the deploy files *names* was read from.

    *place* gives the repo a host names, None for a host outside the workspace.
    """

    def __init__(self, names: ServiceNameMap, place: Callable[[str], str | None]) -> None:
        self._names = names
        self._place = place

    @cached_property
    def _set(self) -> dict[tuple[str, str], list[_Set]]:
        """By repo and setting, what each program of the repo is given."""
        out: dict[tuple[str, str], list[_Set]] = defaultdict(list)
        for unit in deployed_units(self._names, {}).units:
            for w in unit.workloads if unit.kind == APP else ():
                for key, host in w.hosts:
                    out[unit.repo, key.lower()].append(_Set(unit.folder, host, w.source, w.file))
        return out

    def of(self, call: Contract) -> ServiceName | None:
        """Where the setting *call* starts with leads, None when no file says so for its program."""
        key = str(call.meta.get("base_token") or "").lower()
        known = self._names.lookup(key, ENV)
        rows = self._nearest(self._set.get((call.repo, key), []), call.file_path)
        if not rows:
            in_env_file = known is not None and known.source == "env_file"
            return known if in_env_file and known.file.startswith(f"{call.repo}/") else None
        repos = {self._place(row.host) for row in rows}
        repo = repos.pop() if len(repos) == 1 else None
        if repo is None:
            return None
        # The map keeps one path a key: another program's may be another one, so then none is known.
        path = known.value_path if known is not None and known.repo == repo else None
        return ServiceName(key, ENV, repo, rows[0].source, rows[0].file, path)

    @staticmethod
    def _nearest(rows: list[_Set], file: str) -> list[_Set]:
        """The *rows* of the program *file* is in; all of them for code no one program holds."""
        around = [r for r in rows if not r.folder or file.startswith(f"{r.folder}/")]
        deepest = max((len(r.folder) for r in around), default=0)
        return [r for r in around if len(r.folder) == deepest] or rows
