"""Which schema script a service's database is built from, when a repo holds several.

One repo can keep the scripts of two databases (``configdb.sql``, ``portaldb.sql``)
that both create a table of one name. Nothing in such a row says whose it is, but
the service's other tables do: it uses ``configdb``'s and none of ``portaldb``'s.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING

from repowise.core.code_origin import is_migration_path, path_origin

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

#: Tables a script must create that the other does not, and that the service
#: uses, to be told apart: one alone can be a table added in a later script.
_MIN_OWN_TABLES = 2

#: Origins whose tables say nothing about the repo's own database.
_NOT_THE_REPOS = frozenset({"docs_example", "vendored"})


def in_test(c: Contract) -> bool:
    return path_origin(c.file_path) == "test"


def _is_script(c: Contract) -> bool:
    """Whether *c* is created by a whole schema script: migrations build one database in steps."""
    return (
        c.meta.get("schema") == "create" and not is_migration_path(c.file_path) and not in_test(c)
    )


class SchemaScripts:
    """The tables each schema script and each repo creates, and each service uses."""

    def __init__(self, rows: Iterable[Contract]) -> None:
        self._created: dict[tuple[str, str], set[str]] = defaultdict(set)
        self._used: dict[tuple[str, str | None], set[str]] = defaultdict(set)
        self._own: dict[tuple[str, str | None, frozenset[str]], set[str]] = {}
        # Migrations included, by repo: they often sit outside the service that models the table.
        self._migrated: dict[str, set[str]] = defaultdict(set)
        self._modelled: dict[tuple[str, str | None], set[str]] = defaultdict(set)
        self._builds: dict[tuple[str, str | None], bool] = {}
        for c in rows:
            if c.contract_type != "data" or in_test(c):
                continue
            if _is_script(c):
                self._created[(c.repo, c.file_path)].add(c.contract_id)
            elif "schema" not in c.meta:  # a query or a model
                self._used[(c.repo, c.service)].add(c.contract_id)
            if c.role == "provider" and path_origin(c.file_path) not in _NOT_THE_REPOS:
                if "schema" not in c.meta:
                    self._modelled[(c.repo, c.service)].add(c.contract_id)
                elif c.meta["schema"] == "create":
                    self._migrated[c.repo].add(c.contract_id)

    def builds_database_of(self, repo: str, service: str | None) -> bool:
        """Whether *repo* creates more than half of the tables its *service* models.

        Fewer say nothing: a service on a shared database can add a few tables
        beside the many it reads. Ceiling: one that adds more than it reads is
        taken to have its own database, and needs a manual link.
        """
        key = (repo, service)
        if key not in self._builds:  # asked for every row of the service
            modelled = self._modelled.get(key, set())
            created = modelled & self._migrated.get(repo, set())
            self._builds[key] = 2 * len(created) > len(modelled)
        return self._builds[key]

    def of_own_database(self, providers: list[Contract], reader: Contract) -> list[Contract]:
        """*providers* without those of a database *reader*'s service does not use.

        That is another database's script, and a model in a service that reads
        only such scripts. One script always stays.
        """
        scripts = frozenset(
            p.file_path for p in providers if p.repo == reader.repo and _is_script(p)
        )
        if len(scripts) < 2:
            return providers
        own = self._scripts_of(reader, scripts)
        other = scripts - own
        if not other:
            return providers
        telling = own - self._partial(reader.repo, scripts)
        return [
            p
            for p in providers
            if p.repo != reader.repo
            or p.meta.get("schema") == "alter"  # a step on a script no row names
            or (
                p.file_path not in other
                if p.meta.get("schema") == "create"
                else telling & self._scripts_of(p, scripts)
            )
        ]

    def _partial(self, repo: str, scripts: frozenset[str]) -> set[str]:
        """Those of *scripts* creating only part of what another does: they fit every service."""
        created = {path: self._created[(repo, path)] for path in scripts}
        return {path for path in scripts if any(created[path] < o for o in created.values())}

    def _scripts_of(self, c: Contract, scripts: frozenset[str]) -> set[str]:
        """Those of *scripts* that can build the database of *c*'s service."""
        key = (c.repo, c.service, scripts)
        if key not in self._own:
            used = self._used.get(key[:2], set())
            created = {path: self._created[(c.repo, path)] for path in scripts}
            self._own[key] = {
                path
                for path in scripts
                if not any(_two_databases(used, created[own], created[path]) for own in scripts)
            }
        return self._own[key]


def _two_databases(used: set[str], own: set[str], other: set[str]) -> bool:
    """Whether *used* is served by the script creating *own* and by none of *other*'s tables."""
    return (
        len(other - own) >= _MIN_OWN_TABLES
        and len(used & (own - other)) >= _MIN_OWN_TABLES
        and not used & (other - own)
    )
