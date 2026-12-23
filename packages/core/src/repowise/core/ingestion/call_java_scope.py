"""Bare Java calls, looked up in the types around them (JLS 15.12.1).

``m()`` names a member of the innermost enclosing type that has one, declared
or inherited, or a statically imported method. Java has no free functions, so
a method known to be out of reach of the call is never what the name means;
where the types around the call are not all known, the name tiers' answer stands.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import NamedTuple

from .call_overload_selection import _could_recurse
from .call_receiver_typing._shared import _TYPE_KINDS
from .lang_helpers.anonymous_classes import is_anonymous_member
from .lang_helpers.java_text_bodies import TextBody, class_bodies
from .models import CallSite, Symbol
from .resolved_call import ResolvedCall
from .resolvers.java import _is_static, java_package_of
from .resolvers.jvm_workspace import JAVA_LANG_IMPLICIT_TYPES
from .symbol_identity import file_of_symbol
from .type_names import bare_type_name

# The tiers that match a bare name on a file, a package or the repository,
# with no look at whose member it is.
_NAME_ONLY_ORIGINS = frozenset({"same_file", "import_merged", "global_unique", "same_package"})

# A type no file of the index declares and no import places outside: it may derive from any.
_UNKNOWN_TYPE = "?"

# ``Comparator$2``, the second anonymous ``Comparator`` one declaration holds.
_ANONYMOUS_ORDINAL = re.compile(r"\$\d+$")


class _TypeBody(NamedTuple):
    """The lines one type's members span; *anonymous* is a class with no symbol."""

    start: int
    end: int
    scope: str
    anonymous: bool


class _FileTypes(NamedTuple):
    """One file's type bodies, innermost first, and whose member each method is.

    A method id names only its own class, which two nested classes of a file may
    share, so the lines decide. A method they leave open has no owner.
    """

    bodies: list[_TypeBody]
    owners: dict[str, str | None]
    members: dict[tuple[str, str], list[str]]


class JavaClassScopeMixin:
    """The member a bare Java call reaches through the types whose bodies hold it."""

    def _is_java_bare_call(self, file_path: str, call: CallSite) -> bool:
        """Is *call* a Java ``name(..)`` with nothing written before the name?"""
        return self._language_of(file_path) == "java" and not (
            call.receiver_name
            or call.receiver_call
            or call.scope_name
            or call.bare_name_fallback
            or call.is_construction
        )

    def _java_inherited_member(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> ResolvedCall | None:
        """The inherited method *call* names in the innermost type that has the name.

        A declared method that takes the arguments is left to the tiers, which
        know recursion and overloads.
        """
        if call.target_name not in self._global_symbols:
            return None
        for body in self._java_bodies_around(file_path, call.line):
            if not self._java_body_holds(body, call.line, caller_id):
                continue
            has_name, found = self._java_member_seen_in(file_path, body, call, caller_id)
            if found is not None and found != caller_id:
                return ResolvedCall(caller_id, found, 0.90, call.line, "enclosing_inherited")
            if has_name:
                return None
        return None

    def _java_member_seen_in(
        self, file_path: str, body: _TypeBody, call: CallSite, caller_id: str
    ) -> tuple[bool, str | None]:
        """Whether *body*'s type has a member of *call*'s name, and the inherited one it means."""
        name, count = call.target_name, call.argument_count
        declared = self._java_declared_methods(file_path, body, name)
        type_id = self._java_body_type(file_path, body, caller_id)
        if type_id is None or self._java_first_taking(declared, count):
            return bool(declared), None
        groups = self._java_inherited_groups(type_id, name, file_path)
        if body.anonymous:
            groups.insert(0, self._java_members(type_id, name))
        inherited = [member for group in groups for member in group]
        found = self._java_first_taking(inherited, count)
        if found is None and not declared and inherited:
            found = inherited[0]
        return bool(declared or inherited), found

    def _java_reaches(
        self, file_path: str, call: CallSite, found: ResolvedCall, caller_id: str
    ) -> bool:
        """Can *call* mean the method a tier *found* by its name? False only when it cannot."""
        callee = self._symbols_by_id.get(found.callee_id)
        inherited = found.origin == "enclosing_inherited"
        if not (inherited or found.origin in _NAME_ONLY_ORIGINS) or not self._is_java_method(
            callee
        ):
            return True
        # Only a call from inside an anonymous class is answered with its member.
        owner = None if is_anonymous_member(callee) else self._java_owner(callee.id)
        if owner is None or file_of_symbol(owner) != self._symbol_paths_by_id.get(callee.id):
            return True
        bodies = self._java_bodies_around(file_path, call.line)
        if any(body.scope == owner for body in bodies):
            return True
        if not self._java_accessible(callee, file_path):
            return False
        inheritable = self._java_inheritable(callee, owner, file_path)
        if inherited:
            return inheritable
        if self._java_statically_imported(file_path, owner, callee.name):
            return True
        return inheritable and any(
            self._java_may_be(type_id, owner)
            for type_id in self._java_types_around(file_path, bodies, call, caller_id)
        )

    def _is_java_method(self, symbol: Symbol | None) -> bool:
        """Is *symbol* a method, and no constructor? ``new X(..)`` is a receiver-less call too."""
        return (
            symbol is not None and symbol.kind == "method" and not self._is_constructible(symbol.id)
        )

    def _java_file_types(self, file_path: str) -> _FileTypes:
        """*file_path*'s type bodies and the owner of each of its methods, read once."""
        types = self._java_types.get(file_path)
        if types is None:
            parsed = self._parsed_files.get(file_path)
            types = self._java_types[file_path] = _file_types(parsed.symbols if parsed else ())
        return types

    def _java_bodies_around(self, file_path: str, line: int) -> list[_TypeBody]:
        """The type bodies that hold *line*, innermost first."""
        return [b for b in self._java_file_types(file_path).bodies if b.start <= line <= b.end]

    def _java_body_holds(self, body: _TypeBody, line: int, caller_id: str) -> bool:
        """Does *body*, which spans *line*, hold *caller_id*'s code there?

        A body's first or last line may hold code from beside it.
        """
        caller = self._symbols_by_id.get(caller_id)
        if caller is None or caller.kind != "method":
            return line not in (body.start, body.end)
        if body.anonymous:
            return f"{caller.parent_name}::".startswith(f"{body.scope}::")
        if line not in (body.start, body.end) or is_anonymous_member(caller):
            return True
        return self._java_encloses(body.scope, self._java_owner(caller_id))

    def _java_encloses(self, outer_id: str, type_id: str | None) -> bool:
        """Is *type_id* the type *outer_id*, or one its body holds?

        A nested type's id holds only the type right around it, so the lines tell.
        """
        outer, inner = self._symbols_by_id.get(outer_id), self._symbols_by_id.get(type_id or "")
        if outer is None or inner is None or outer is inner:
            return outer is not None and outer is inner
        span, held = (outer.start_line, outer.end_line), (inner.start_line, inner.end_line)
        if span == held:
            return inner.parent_name == outer.name
        return span[0] <= held[0] and held[1] <= span[1]

    def _java_owner(self, method_id: str) -> str | None:
        """The id of the type that declares *method_id*, None where its file leaves it open."""
        path = self._symbol_paths_by_id.get(method_id, "")
        return self._java_file_types(path).owners.get(method_id)

    def _java_members(self, type_id: str, name: str) -> list[str]:
        """The methods *type_id* itself declares as *name*, constructors apart."""
        members = self._java_file_types(file_of_symbol(type_id)).members.get((type_id, name), ())
        return [m for m in members if self._is_java_method(self._symbols_by_id.get(m))]

    def _java_declared_methods(self, file_path: str, body: _TypeBody, name: str) -> list[str]:
        """The methods *body*'s own type declares as *name*."""
        if not body.anonymous:
            return self._java_members(body.scope, name)
        sym_id = self._callable_or_none(
            self._file_methods.get(file_path, {}).get((body.scope, name))
        )
        if sym_id is None:
            return []
        return [member for member, _ in self._overload_members.get(sym_id, ())] or [sym_id]

    def _java_first_taking(self, methods: Iterable[str], argument_count: int | None) -> str | None:
        """The first of *methods* that can take *argument_count* arguments."""
        return next(
            (m for m in methods if _could_recurse(self._symbols_by_id.get(m), argument_count)), None
        )

    def _java_inherited_groups(self, type_id: str, name: str, file_path: str) -> list[list[str]]:
        """What *type_id* inherits as *name*, one group per type that declares it.

        Superclasses come first, nearest first. The interfaces follow only
        when one of them, past those it overrides, declares the name.
        """

        def inherited(owner: str) -> list[str]:
            return [
                m
                for m in self._java_members(owner, name)
                if self._java_inheritable(self._symbols_by_id[m], owner, file_path)
            ]

        chain = list(self._superclass_chain(type_id))
        groups = [found for owner in chain if (found := inherited(owner))]
        interfaces = {
            owner: found
            for owner in self._java_ancestors(type_id)
            if owner not in chain and (found := inherited(owner))
        }
        overridden = {base for owner in interfaces for base in self._java_ancestors(owner)}
        nearest = [found for owner, found in interfaces.items() if owner not in overridden]
        return groups + nearest if len(nearest) == 1 else groups

    def _java_accessible(self, member: Symbol, from_file: str) -> bool:
        """May code in *from_file*, outside the type that declares *member*, name it?"""
        path = self._symbol_paths_by_id.get(member.id, "")
        if member.visibility == "private":
            return path == from_file
        return member.visibility != "internal" or self._same_jvm_package(path, from_file)

    def _java_inheritable(self, member: Symbol, owner: str, from_file: str) -> bool:
        """Does a type in *from_file* below *owner* inherit its *member* (JLS 8.4.8)?

        Not a private one, a package-private one of another package, or an
        interface's static method.
        """
        interface = getattr(self._symbols_by_id.get(owner), "kind", None) == "interface"
        return (
            member.visibility != "private"
            and not (interface and "static" in member.modifiers)
            and self._java_accessible(member, from_file)
        )

    def _java_ancestors(self, type_id: str) -> tuple[str, ...]:
        """Every resolved ancestor of *type_id*, however far."""
        found = self._java_ancestor_ids.get(type_id)
        if found is None:
            seen, stack = {type_id}, [type_id]
            while stack:
                fresh = set(self._followed_parents(stack.pop())) - seen
                seen |= fresh
                stack.extend(fresh)
            found = self._java_ancestor_ids[type_id] = tuple(sorted(seen - {type_id}))
        return found

    def _java_possible_types(self, type_id: str) -> frozenset[str]:
        """*type_id* and all it may derive from, an unresolved supertype read by its name."""
        found = self._java_possible.get(type_id)
        if found is None:
            seen, stack = {type_id}, [type_id]
            while stack:
                node = stack.pop()
                fresh = {*self._followed_parents(node), *self._java_open_parents(node)} - seen
                seen |= fresh
                stack.extend(fresh)
            found = self._java_possible[type_id] = frozenset(seen)
        return found

    def _java_may_be(self, type_id: str, owner: str) -> bool:
        """May *type_id* be *owner* or derive from it?"""
        possible = self._java_possible_types(type_id)
        return owner in possible or _UNKNOWN_TYPE in possible

    def _java_open_parents(self, type_id: str) -> Iterator[str]:
        """The repository types an unresolved supertype of *type_id* may be."""
        symbol, path = self._symbols_by_id.get(type_id), file_of_symbol(type_id)
        parsed = self._parsed_files.get(path)
        if symbol is None or parsed is None:
            return
        resolved = {self._symbols_by_id[p].name for p in self._followed_parents(type_id)}
        for relation in parsed.heritage:
            if relation.child_name == symbol.name and relation.parent_name not in resolved:
                yield from self._java_types_spelled(path, relation.written or relation.parent_name)

    def _java_types_spelled(self, file_path: str, written: str) -> list[str]:
        """What *written*, which resolved to no type, may still mean in *file_path*.

        The repository types of its name, else a type the index lacks (generated,
        excluded, local to a method). Nothing where the package, an import or
        ``java.lang`` puts it outside the repository.
        """
        package, name = java_package_of(written), bare_type_name(written)
        head = written[len(package) :].lstrip(".").partition(".")[0]
        if package:
            index = self._get_jvm_index()
            if index is None or package not in index.packages:
                return []
        elif head in self._externally_bound_names(file_path):
            return []
        found = [
            sym_id
            for sym_id in self._global_symbols.get(name, ())
            if self._symbols_by_id[sym_id].kind in _TYPE_KINDS
            and (not package or index.package_for_file(file_of_symbol(sym_id)) == package)
        ]
        outside = not package and (head in JAVA_LANG_IMPLICIT_TYPES)
        return found or ([] if outside else [_UNKNOWN_TYPE])

    def _java_statically_imported(self, file_path: str, owner: str, name: str) -> bool:
        """Does an ``import static`` of *file_path* bring in *name* from *owner* or an heir of it?

        Several may name one method: each adds its overloads.
        """
        parsed = self._parsed_files.get(file_path)
        for imp in parsed.imports if parsed else ():
            written, _, member = imp.module_path.rpartition(".")
            if member not in ("*", name) or not _is_static(imp):
                continue
            opened = self._java_written_type(file_path, file_path, written)
            types = [opened] if opened else self._java_types_spelled(file_path, written)
            if any(self._java_may_be(type_id, owner) for type_id in types):
                return True
        return False

    def _java_types_around(
        self, file_path: str, bodies: list[_TypeBody], call: CallSite, caller_id: str
    ) -> Iterator[str]:
        """The types *call* sits in, an anonymous or local class standing for its supertypes."""
        for body in bodies:
            type_id = self._java_body_type(file_path, body, caller_id)
            if type_id is not None:
                yield type_id
        # A local class, and an initializer in an anonymous one, have no symbol.
        for name in self._java_text_supertypes(file_path, call):
            found = self._java_class_named(file_path, caller_id, name)
            if found is not None:
                yield found[1]
            else:
                yield from self._java_types_spelled(file_path, name)

    def _java_text_supertypes(self, file_path: str, call: CallSite) -> set[str]:
        """The supertypes written in the headings of the class bodies open at *call*."""
        bodies: list[TextBody] | None = self._java_text_bodies.get(file_path)
        if bodies is None:
            bodies = self._java_text_bodies[file_path] = class_bodies(self._text_of(file_path))
        return {
            name
            for body in bodies
            if body.start <= call.line <= body.end
            for name in body.supertypes
        }

    def _java_body_type(self, file_path: str, body: _TypeBody, caller_id: str) -> str | None:
        """The type *body* belongs to; for an anonymous class, the repository type it extends."""
        if not body.anonymous:
            return body.scope
        base = _ANONYMOUS_ORDINAL.sub("", body.scope.rpartition("::")[2])
        found = self._java_class_named(file_path, caller_id, base)
        return found[1] if found is not None else None


def _file_types(symbols: Iterable[Symbol]) -> _FileTypes:
    """The bodies, method owners and members of one file's *symbols*."""
    symbols = list(symbols)
    by_name: dict[str, list[Symbol]] = {}
    bodies: set[_TypeBody] = set()
    for symbol in symbols:
        if symbol.kind in _TYPE_KINDS:
            by_name.setdefault(symbol.name, []).append(symbol)
            bodies.add(_TypeBody(symbol.start_line, symbol.end_line, symbol.id, False))
        elif is_anonymous_member(symbol):
            scope = symbol.parent_name or ""
            bodies.add(_TypeBody(symbol.start_line, symbol.end_line, scope, True))
    owners: dict[str, str | None] = {}
    members: dict[tuple[str, str], list[str]] = {}
    for symbol in symbols:
        if symbol.kind != "method" or is_anonymous_member(symbol):
            continue
        owner = _owner_of(symbol, by_name.get(symbol.parent_name or "", ()))
        # Two classes' same-signature methods can share an id.
        owners[symbol.id] = owner if owners.get(symbol.id, owner) == owner else None
        if owner is not None:
            members.setdefault((owner, symbol.name), []).append(symbol.id)
    # One line can hold nested types: the deeper scope is the inner one.
    ordered = sorted(
        bodies, key=lambda b: (-b.start, b.end, not b.anonymous, -b.scope.count("::"), b.scope)
    )
    return _FileTypes(ordered, owners, members)


def members_of_shared_names(symbols: Iterable[Symbol]) -> tuple[tuple[str, str | None], ...]:
    """``(id, declaring type)``, in source order, for what types that share a name declare.

    Empty in the usual file, whose ids already say it: another file's calls depend
    on the owner, and moving a method between two ``Builder`` classes keeps its id.
    """
    symbols = list(symbols)
    types: dict[str, list[Symbol]] = {}
    for symbol in symbols:
        if symbol.kind in _TYPE_KINDS:
            types.setdefault(symbol.name, []).append(symbol)
    shared = {name: found for name, found in types.items() if len(found) > 1}
    return tuple(
        (s.id, None if s.kind in _TYPE_KINDS else _owner_of(s, shared[s.parent_name or ""]))
        for s in sorted(symbols, key=lambda s: (s.start_line, s.end_line, s.id))
        if (s.name if s.kind in _TYPE_KINDS else s.parent_name) in shared
    )


def _owner_of(method: Symbol, types: Iterable[Symbol]) -> str | None:
    """Which of *types*, those named as *method*'s class, declares it: the only one, or by lines."""
    types = list(types)
    if len(types) > 1:
        types = [
            t for t in types if t.start_line <= method.start_line and method.end_line <= t.end_line
        ]
    return types[0].id if len(types) == 1 else None
