"""What a type name in a C# file means: a type of the repository or one outside it.

A name is looked up as C# does: innermost namespace declaration first, and at
each one the types of the namespace and of those around it, then its aliases,
then the namespaces its ``using`` directives import. The namespaces' types come
from :mod:`.type_catalog`. The first type met ends the
search, and :meth:`FileScope.bind` keeps only one outside the repository.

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
from .type_catalog import TypeCatalog, with_enclosing
from .usings import ProjectImports, Usings

_GLOBAL = "global::"


class RepoType(NamedTuple):
    """One repo declaration of a name: its namespace, and for a nested type its
    outer type's name. A namespace of None may be any (another language's type).
    The name is the declared one, without its arity, even where an alias is written."""

    namespace: str | None
    owner: str | None
    name: str


class RepoTypes(NamedTuple):
    """The repository's side of a lookup."""

    namespaces: frozenset[str]
    #: Those and every namespace around them.
    prefixes: frozenset[str]
    #: The declarations of a name written with its arity (``Box`1``).
    named: Callable[[str], tuple[RepoType, ...]]

    def top_level(self, namespace: str, name: str) -> RepoType | None:
        """The type *name* that *namespace* declares, or may (one of any namespace)."""
        placed = (t for t in self.named(name) if t.namespace == namespace and t.owner is None)
        return next(placed, None) or next(
            (t for t in self.named(name) if t.namespace is None), None
        )

    def declares(self, namespace: str, name: str) -> bool:
        return self.top_level(namespace, name) is not None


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


class FoundInRepo(NamedTuple):
    """The same for a repo type. Its nested types are left to the caller."""

    type: RepoType
    used: int


class NamespaceName(NamedTuple):
    """A namespace a name stands for, in full."""

    name: str


class _Offer(NamedTuple):
    """What the usings of one declaration offer for a name."""

    #: The repo's types of the name in an imported namespace.
    imported: tuple[RepoType, ...]
    #: Whether the framework surely has one too.
    clash: bool
    #: The namespaces outside the repo that have the name, and how sure that is.
    holding: tuple[tuple[str, str], ...]
    #: Whether a type imported by ``using static`` has a nested one.
    nested: bool
    #: Whether an imported namespace is one nobody read.
    unknown: bool


#: For a name none of the usings has, as most are, by whether one of them is unread.
_NOTHING = {unread: _Offer((), False, (), False, unread) for unread in (False, True)}


class AliasName(NamedTuple):
    """An alias of the file or the project, and what its target's plain name finds."""

    name: str
    found: Found | FoundInRepo | NamespaceName | None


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


def _only(types: Iterable[RepoType]) -> FoundInRepo | None:
    """The one repo type a path's first segment names; None where several could be meant."""
    held = tuple(types)
    return FoundInRepo(held[0], 1) if len(held) == 1 else None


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
        sees_namespace: Callable[[str], bool] = lambda _: True,
    ) -> None:
        self._catalog = catalog
        #: Whether the file's project sees code of the repo in a namespace.
        self._sees = sees_namespace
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
        self._external_prefixes = with_enclosing(self._external)
        #: By the declarations around a line.
        self._levels: dict[tuple[int, ...], tuple[tuple[tuple[str, ...], Usings], ...]] = {}
        #: What the usings of each declaration (by id, all held above) offer for a name.
        self._offered: dict[tuple[int, str], _Offer] = {}

    # -- Public lookups ----------------------------------------------------

    def lookup(self, written: str, scope: Scope, *, expression: bool) -> Found | FoundInRepo | None:
        """The type *written* starts with, of the repo or outside it. None for no
        type, and where more than one could be meant.

        With *expression* the path may go on to a member.
        """
        parts = segments(written)
        if written.startswith(_GLOBAL):
            return self._absolute(parts, expression=expression)
        declared = self._repo.named(parts[0])
        found, settled = self._member_type(parts[0], declared, scope)
        if settled:
            return found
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

    def head(self, name: str, line: int) -> Found | FoundInRepo | NamespaceName | AliasName | None:
        """What the first *name* of a path means at *line*: a type or a namespace,
        whichever the search meets first. Nested types are left to the caller.

        A namespace the file's project does not see hides nothing. It is the answer
        only where the search meets nothing else, as a reference may be missing."""
        declared = self._repo.named(name)
        unseen: NamespaceName | None = None
        for chain, usings in self._levels_at(line):
            for namespace in chain:
                found, settled = self._in_namespaces(
                    (namespace,), [name], declared, expression=False
                )
                if settled:
                    return found
                inner = f"{namespace}.{name}" if namespace else name
                if self._is_namespace(inner):
                    if self._is_seen(inner):
                        return NamespaceName(inner)
                    unseen = unseen or NamespaceName(inner)
            if name in usings.aliases:
                target = usings.aliases[name]
                if self._is_namespace(target):
                    return AliasName(name, NamespaceName(target))
                return AliasName(name, self._through_alias(target, [name], expression=True))
            found, settled = self._imported(usings, [name], declared)
            # A package nobody can read may hold the name too. A repo type of that name
            # further out is the likelier one.
            guess = found is None and bool(declared) and not self._is_held(usings, name)
            if settled and not guess:
                return found or unseen
        return unseen

    def within(self, namespace: str, name: str) -> Found | FoundInRepo | NamespaceName | None:
        """What *name* means in the namespace *namespace*, given in full."""
        full = f"{namespace}.{name}"
        repo_type = self._repo.top_level(namespace, name)
        # A type whose namespace nobody read does not hide a namespace that is known.
        if repo_type is not None and (
            repo_type.namespace is not None or not self._is_namespace(full)
        ):
            return FoundInRepo(repo_type, 1)
        if self._catalog.holds(namespace, name):
            return self._nested(namespace, name, "qualified", [name])
        if self._is_namespace(full):
            return NamespaceName(full)
        if self._is_external_namespace(namespace):
            return Found(BoundType(full, namespace, "qualified", self._node(namespace)), 1)
        return None

    def namespaces_at(self, line: int) -> frozenset[str]:
        """The namespaces whose members are in scope at *line*: those around it and
        those imported there."""
        return frozenset(
            name for chain, usings in self._levels_at(line) for name in (*chain, *usings.namespaces)
        )

    def imports_unread(self, line: int) -> bool:
        """Whether a namespace imported at *line* may hold types nobody has read."""
        return any(
            self._is_unknown(ns) for _, usings in self._levels_at(line) for ns in usings.namespaces
        )

    def bind(self, written: str, scope: Scope) -> BoundType | None:
        """The non-repo type *written* names where only a type can stand."""
        found = self.lookup(written, scope, expression=False)
        if isinstance(found, Found) and found.used == len(segments(written)):
            return found.type
        return None

    def bind_prefix(self, path: str, scope: Scope) -> Found | None:
        """The non-repo type a member path (``HttpContext.Current``) starts with."""
        found = self.lookup(path, scope, expression=True)
        return found if isinstance(found, Found) else None

    def is_repo_namespace(self, full_name: str) -> bool:
        return full_name in self._repo.prefixes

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
        inside = tuple([i for i, b in enumerate(self._blocks) if b.start <= line <= b.end])
        found = self._levels.get(inside)
        if found is None:
            levels: list[tuple[tuple[str, ...], Usings]] = [(("",), self._root)]
            around = ""
            for block in map(self._blocks.__getitem__, inside):
                chain, name = [], block.name.rpartition(".")[0]
                while name and name != around:
                    chain.append(name)
                    name = name.rpartition(".")[0]
                # ``namespace A.B`` is ``B`` inside ``A``, and its usings are ``B``'s.
                levels.append((tuple(chain), Usings()))
                levels.append(((block.name,), block.usings))
                around = block.name
            found = self._levels[inside] = tuple(reversed(levels))
        return found

    def _member_type(
        self, head: str, declared: tuple[RepoType, ...], scope: Scope
    ) -> tuple[Found | FoundInRepo | None, bool]:
        """The type nested in one around the scope, or in a base of it, that *head*
        may be, and whether that ends the search."""
        nested = [t for t in declared if t.namespace is None or t.owner in scope.owners]
        if nested:
            return _only(nested), True
        return None, any(self._catalog.nested_in(base, head) for base in scope.bases)

    def _in_namespaces(
        self,
        chain: tuple[str, ...],
        parts: list[str],
        declared: tuple[RepoType, ...],
        *,
        expression: bool,
    ) -> tuple[Found | FoundInRepo | None, bool]:
        """What the head of *parts* names in the namespaces of *chain*, and
        whether that ends the search."""
        head = parts[0]
        for namespace in chain:
            own = [t for t in declared if t.owner is None and t.namespace == namespace]
            if own:
                return _only(own), True
            if namespace and self._catalog.holds(namespace, head, self._frames) == "certain":
                return self._nested(namespace, head, "namespace", parts), True
            inner = f"{namespace}.{head}" if namespace else head
            if len(parts) > 1 and self._is_namespace(inner):
                path = [*segments(inner), *parts[1:]]
                return self._absolute(path, expression=expression, ahead=inner), True
        return None, False

    def _imported(
        self, usings: Usings, parts: list[str], declared: tuple[RepoType, ...]
    ) -> tuple[Found | FoundInRepo | None, bool]:
        """What one declaration's usings make of the head of *parts*, and
        whether that ends the search."""
        head = parts[0]
        offered = self._offered.get((id(usings), head))
        if offered is None:
            offered = self._offered[id(usings), head] = self._offer(usings, head, declared)
        if offered.imported:
            return (None if offered.clash else _only(offered.imported)), True
        holding, nested, unknown = offered.holding, offered.nested, offered.unknown
        if len(holding) != 1 or nested:
            # An unknown package may hold a bare name; a namespace is never one's.
            return None, bool(holding) or nested or (unknown and len(parts) == 1)
        ((namespace, how),) = holding
        if unknown and how == "possible":
            return None, True
        return self._nested(namespace, head, "namespace", parts), True

    def _offer(self, usings: Usings, head: str, declared: tuple[RepoType, ...]) -> _Offer:
        imported = tuple([t for t in declared if _imports(usings, t)])
        held = [
            (ns, self._catalog.holds(ns, head, self._frames))
            for ns in dict.fromkeys(usings.namespaces)
        ]
        holding = tuple([(ns, how) for ns, how in held if how is not None])
        nested = any(self._catalog.nested_in(t, head) for t in usings.statics)
        unknown = any(map(self._is_unknown, usings.namespaces))
        if not (imported or holding or nested):
            return _NOTHING[unknown]
        # C# refuses a name that two imported namespaces declare. A repo type in the
        # framework's own namespace (a polyfill) goes before the framework's.
        own = {t.namespace for t in imported}
        return _Offer(
            imported,
            any(how == "certain" and ns not in own for ns, how in holding),
            holding,
            nested,
            unknown,
        )

    def _is_held(self, usings: Usings, name: str) -> bool:
        """Whether a namespace or type *usings* import is known to have the type *name*."""
        return any(self._catalog.holds(ns, name) for ns in usings.namespaces) or any(
            self._catalog.nested_in(t, name) for t in usings.statics
        )

    def _through_alias(
        self, target: str, parts: list[str], *, expression: bool
    ) -> Found | FoundInRepo | None:
        rest = parts[1:]
        if self._is_namespace(target):
            if not rest:
                return None
            found = self._absolute([*segments(target), *rest], expression=expression)
            if found is None:
                return None
            used = found.used - target.count(".")
            if isinstance(found, FoundInRepo):
                return found._replace(used=used)
            return Found(found.type._replace(binding="explicit"), used)
        bound = self._alias_target(target, [] if expression else rest)
        if bound is None:
            namespace, _, name = target.rpartition(".")
            repo_type = self._repo.top_level(namespace, name)
            return FoundInRepo(repo_type, 1) if repo_type is not None else None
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

    def _absolute(
        self, parts: list[str], *, expression: bool, ahead: str = ""
    ) -> Found | FoundInRepo | None:
        """The type a path from the global namespace names. *ahead* is the full
        name the written path's head stands for, whose outer part is not written."""
        offset = ahead.count(".")
        cuts = range(len(parts) - 1, 0, -1)
        for i in cuts:
            repo_type = self._repo.top_level(".".join(parts[:i]), parts[i])
            if repo_type is not None:
                return FoundInRepo(repo_type, i + 1 - offset)
        for i in cuts:
            namespace = ".".join(parts[:i])
            if self._catalog.holds(namespace, parts[i]):
                found = self._nested(namespace, parts[i], "qualified", parts[i:])
                return Found(found.type, found.used + i - offset)
        # Where the repo's namespaces reach as far, the name may be a generated repo type.
        outside, own = self._reach(parts)
        if outside <= own:
            # A head that is a namespace is no type of the same name.
            repo_type = self._repo.top_level("", parts[0]) if not own else None
            return FoundInRepo(repo_type, 1) if repo_type is not None else None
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

    def _is_seen(self, namespace: str) -> bool:
        """Whether the file's project sees *namespace*, of the repo or outside it."""
        outside = namespace in self._catalog.namespaces or namespace in self._external_prefixes
        return outside or self._sees(namespace)

    def _is_unknown(self, namespace: str) -> bool:
        return namespace not in self._repo.namespaces and namespace not in self._catalog.namespaces

    def _reach(self, parts: list[str]) -> tuple[int, int]:
        """How many segments of *parts* the longest namespace known outside the
        repo covers, and the longest of the repo's."""
        names = {i: ".".join(parts[:i]) for i in range(1, len(parts))}
        outside = max((i for i, n in names.items() if self._is_external_namespace(n)), default=0)
        return outside, max((i for i, n in names.items() if n in self._repo.prefixes), default=0)
