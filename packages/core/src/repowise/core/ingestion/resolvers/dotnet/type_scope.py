"""What a type name in a C# file means, when it names a type outside the repository.

A name is looked up as C# does: innermost namespace declaration first, and at
each one the types of the namespace and of those around it, then its aliases,
then the namespaces its ``using`` directives import. The namespaces' types come
from :mod:`.type_catalog`. A repo type met on the way ends the search.

An imported namespace that is neither the repo's nor catalogued (a NuGet
package's) may hold any name. Two imports of one declaration holding a name
do not compile, so a name the catalog is certain of still binds beside such an
import, but a name only some framework versions have does not, and nor does one
an outer declaration imports.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import NamedTuple

from ...external_calls import BoundType, ExternalBinding
from .type_catalog import TypeCatalog
from .usings import ProjectImports, Usings

_GLOBAL = "global::"


class RepoType(NamedTuple):
    """One repo declaration of a name: its namespace, and for a nested type its
    outer type's name. A namespace of None may be any (another language's type)."""

    namespace: str | None
    owner: str | None


class RepoTypes(NamedTuple):
    """The repository's side of a lookup."""

    namespaces: frozenset[str]
    #: Those and every namespace around them.
    prefixes: frozenset[str]
    #: The declarations of a name written with its arity (``Box`1``).
    named: Callable[[str], tuple[RepoType, ...]]

    def declares(self, namespace: str, name: str) -> bool:
        return any(
            t.namespace is None or (t.namespace == namespace and t.owner is None)
            for t in self.named(name)
        )


class Block(NamedTuple):
    """One namespace declaration: its lines, its full name and its own usings."""

    start: int
    end: int
    name: str
    usings: Usings


class Found(NamedTuple):
    """A bound type and how many segments of the written path name it."""

    type: BoundType
    used: int


@dataclass(frozen=True)
class Scope:
    """Where a name is written: its line, and the types it can name a member of."""

    line: int
    #: Names of the repo types around it and of their repo ancestors.
    owners: frozenset[str] = frozenset()
    #: Full names of the catalogued types those derive from.
    bases: tuple[str, ...] = ()


def _imports(usings: Usings, repo_type: RepoType) -> bool:
    """Whether *usings* bring *repo_type* in: by its namespace, or nested in a ``using static`` type."""
    if repo_type.owner is None:
        return repo_type.namespace in usings.namespaces
    return any(t.rpartition(".")[2] == repo_type.owner for t in usings.statics)


def segments(written: str) -> list[str]:
    """``A.B`1.C`` as its names, a ``global::`` in front left out. ``X::Y`` goes
    through the alias ``X``."""
    return written.removeprefix(_GLOBAL).replace("::", ".").split(".")


class FileScope:
    """The name lookup of one C# file."""

    def __init__(
        self,
        catalog: TypeCatalog,
        repo: RepoTypes,
        project: ProjectImports,
        blocks: Iterable[Block],
        usings: Usings,
        nodes: dict[str, str],
    ) -> None:
        self._catalog = catalog
        self._repo = repo
        self._frames = catalog.frames_of(project.target_frameworks)
        #: Outermost first; a file-scoped namespace runs to the end of the file.
        self._blocks = sorted(blocks, key=lambda b: (b.start, -b.end))
        self._root = usings.merged(project.usings)
        self._nodes = {**project.nodes, **nodes}
        scopes = [self._root, *(b.usings for b in self._blocks)]
        imported = {ns for u in scopes for ns in u.namespaces if ns not in repo.namespaces}
        #: Namespaces known to be outside the repo, whose types need not be.
        self._external = imported | project.packages
        self._external_prefixes = frozenset(
            ns.rsplit(".", depth)[0] for ns in self._external for depth in range(ns.count(".") + 1)
        )
        self._levels: dict[int, tuple[tuple[tuple[str, ...], Usings], ...]] = {}

    # -- Public lookups ----------------------------------------------------

    def bind(self, written: str, scope: Scope) -> BoundType | None:
        """The non-repo type *written* names where only a type can stand."""
        found = self._resolve(written, scope, expression=False)
        return found.type if found is not None and found.used == len(segments(written)) else None

    def bind_prefix(self, path: str, scope: Scope) -> Found | None:
        """The non-repo type a member path (``HttpContext.Current``) starts with."""
        return self._resolve(path, scope, expression=True)

    def is_catalogued(self, full_name: str) -> bool:
        return self._catalog.split(full_name) is not None

    def statics_at(self, line: int) -> tuple[str, ...]:
        """The types ``using static`` imports at *line*."""
        return tuple(t for _, usings in self._levels_at(line) for t in usings.statics)

    def import_target(self, target: str, *, is_type: bool) -> BoundType | None:
        """What a ``using`` of the absolute name *target* reaches outside the repo, or None."""
        if not is_type or self._is_external_namespace(target):
            outside = target in self._catalog.namespaces or target not in self._repo.namespaces
            binding: ExternalBinding = "explicit" if is_type else "namespace"
            return BoundType(target, target, binding, self._node(target)) if outside else None
        return self._alias_target(target, [])

    # -- Lookup ------------------------------------------------------------

    def _levels_at(self, line: int) -> tuple[tuple[tuple[str, ...], Usings], ...]:
        """``(namespaces, usings)`` per enclosing declaration, innermost first; the file last."""
        found = self._levels.get(line)
        if found is None:
            levels: list[tuple[tuple[str, ...], Usings]] = [(("",), self._root)]
            around = ""
            for block in self._blocks:
                if not block.start <= line <= block.end:
                    continue
                chain, name = [], block.name.rpartition(".")[0]
                while name and name != around:
                    chain.append(name)
                    name = name.rpartition(".")[0]
                # ``namespace A.B`` is ``B`` inside ``A``, and its usings are ``B``'s.
                levels.append((tuple(chain), Usings()))
                levels.append(((block.name,), block.usings))
                around = block.name
            found = self._levels[line] = tuple(reversed(levels))
        return found

    def _resolve(self, written: str, scope: Scope, *, expression: bool) -> Found | None:
        parts = segments(written)
        if written.startswith(_GLOBAL):
            return self._absolute(parts, expression=expression)
        declared = self._repo.named(parts[0])
        if self._is_member_type(parts[0], declared, scope):
            return None
        for chain, usings in self._levels_at(scope.line):
            found, settled = self._in_namespaces(chain, parts, declared, expression=expression)
            if not settled and parts[0] in usings.aliases:
                target = usings.aliases[parts[0]]
                found, settled = self._through_alias(target, parts, expression=expression), True
            if not settled:
                found, settled = self._imported(usings, parts, declared)
            if settled:
                return found
        return None

    def _is_member_type(self, head: str, declared: tuple[RepoType, ...], scope: Scope) -> bool:
        """Whether *head* may be a type nested in one around the scope or in a base of it."""
        return any(
            t.namespace is None or (t.owner and t.owner in scope.owners) for t in declared
        ) or any(self._catalog.nested_in(base, head) for base in scope.bases)

    def _in_namespaces(
        self,
        chain: tuple[str, ...],
        parts: list[str],
        declared: tuple[RepoType, ...],
        *,
        expression: bool,
    ) -> tuple[Found | None, bool]:
        """What the head of *parts* names in the namespaces of *chain*, and
        whether that ends the search."""
        head = parts[0]
        for namespace in chain:
            if any(t.owner is None and t.namespace == namespace for t in declared):
                return None, True
            if namespace and self._catalog.holds(namespace, head, self._frames) == "certain":
                return self._nested(namespace, head, "namespace", parts), True
            inner = f"{namespace}.{head}" if namespace else head
            if len(parts) > 1 and self._is_namespace(inner):
                path = [*segments(inner), *parts[1:]]
                return self._absolute(path, expression=expression, ahead=inner), True
        return None, False

    def _imported(
        self, usings: Usings, parts: list[str], declared: tuple[RepoType, ...]
    ) -> tuple[Found | None, bool]:
        """What one declaration's usings make of the head of *parts*, and
        whether that ends the search."""
        head = parts[0]
        if any(_imports(usings, repo_type) for repo_type in declared):
            return None, True
        held = {ns: self._catalog.holds(ns, head, self._frames) for ns in usings.namespaces}
        holding = [ns for ns, how in held.items() if how is not None]
        nested = any(self._catalog.nested_in(t, head) for t in usings.statics)
        unknown = any(map(self._is_unknown, usings.namespaces))
        if len(holding) != 1 or nested:
            # An unknown package may hold a bare name; a namespace is never one's.
            return None, bool(holding) or nested or (unknown and len(parts) == 1)
        if unknown and held[holding[0]] == "possible":
            return None, True
        return self._nested(holding[0], head, "namespace", parts), True

    def _through_alias(self, target: str, parts: list[str], *, expression: bool) -> Found | None:
        rest = parts[1:]
        if self._is_namespace(target):
            if not rest:
                return None
            found = self._absolute([*segments(target), *rest], expression=expression)
            return (
                None
                if found is None
                else Found(found.type._replace(binding="explicit"), found.used - target.count("."))
            )
        bound = self._alias_target(target, [] if expression else rest)
        if bound is None:
            return None
        if not self.is_catalogued(bound.fqn):
            return Found(bound, 1 if expression else len(parts))
        namespace = bound.package
        found = self._nested(
            namespace, bound.fqn[len(namespace) + 1 :], "explicit", [parts[0], *rest]
        )
        return found._replace(type=found.type._replace(external_node=self._node(target)))

    def _alias_target(self, target: str, rest: list[str]) -> BoundType | None:
        """The non-repo type *target* (a full name) is, with *rest* appended where
        the catalog does not know it."""
        catalogued = self._catalog.split(target)
        namespace, _, name = target.rpartition(".")
        if catalogued is not None:
            namespace, name = catalogued
        if self._repo.declares(namespace, name.partition(".")[0]):
            return None
        if catalogued is None:
            # A directive's target is a full name, so it needs no known namespace.
            outside, own = self._reach(segments(target))
            if not namespace or own > outside:
                return None
            target = ".".join([target, *rest])
        return BoundType(target, namespace, "explicit", self._node(target) or self._node(namespace))

    def _absolute(self, parts: list[str], *, expression: bool, ahead: str = "") -> Found | None:
        """The type a path from the global namespace names. *ahead* is the full
        name the written path's head stands for, whose outer part is not written."""
        offset = ahead.count(".")
        cuts = range(len(parts) - 1, 0, -1)
        if any(self._repo.declares(".".join(parts[:i]), parts[i]) for i in cuts):
            return None
        for i in cuts:
            namespace = ".".join(parts[:i])
            if self._catalog.holds(namespace, parts[i]):
                found = self._nested(namespace, parts[i], "qualified", parts[i:])
                return Found(found.type, found.used + i - offset)
        # Where the repo's namespaces reach as far, the name may be a generated repo type.
        outside, own = self._reach(parts)
        if outside <= own:
            return None
        namespace = ".".join(parts[:-1])
        # ``Serilog.Log.Logger.Write()``: with the last segment no known
        # namespace's own, the path may read a member, so it names no type.
        if expression and not self._is_external_namespace(namespace):
            return None
        bound = BoundType(".".join(parts), namespace, "qualified", self._node(namespace))
        return Found(bound, len(parts) - offset)

    def _nested(
        self, namespace: str, name: str, binding: ExternalBinding, parts: list[str]
    ) -> Found:
        """*name* of *namespace* with the nested types the rest of *parts* names."""
        used = 1
        while used < len(parts) and self._catalog.holds(namespace, f"{name}.{parts[used]}"):
            name = f"{name}.{parts[used]}"
            used += 1
        return Found(
            BoundType(f"{namespace}.{name}", namespace, binding, self._node(namespace)), used
        )

    # -- Names -------------------------------------------------------------

    def _node(self, target: str) -> str:
        return self._nodes.get(target, "")

    def _is_external_namespace(self, name: str) -> bool:
        return name in self._catalog.namespaces or name in self._external

    def _is_namespace(self, name: str) -> bool:
        return (
            name in self._repo.prefixes
            or name in self._catalog.namespaces
            or name in self._external_prefixes
        )

    def _is_unknown(self, namespace: str) -> bool:
        return namespace not in self._repo.namespaces and namespace not in self._catalog.namespaces

    def _reach(self, parts: list[str]) -> tuple[int, int]:
        """How many segments of *parts* the longest namespace known outside the
        repo covers, and the longest of the repo's."""
        names = {i: ".".join(parts[:i]) for i in range(1, len(parts))}
        outside = max((i for i, n in names.items() if self._is_external_namespace(n)), default=0)
        return outside, max((i for i, n in names.items() if n in self._repo.prefixes), default=0)
