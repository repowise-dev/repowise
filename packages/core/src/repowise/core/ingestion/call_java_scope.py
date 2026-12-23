"""Bare Java calls, looked up in the types around them (JLS 15.12.1).

``m()`` names a member of the innermost enclosing type that has one, declared
or inherited, or a statically imported method. Java has no free functions, so
a method of any other class is never what the name means.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from .call_overload_selection import _could_recurse
from .call_receiver_typing._shared import _TYPE_KINDS
from .lang_helpers.anonymous_classes import is_anonymous_member
from .models import CallSite, Symbol
from .resolved_call import ResolvedCall

# The tiers that match a bare name on a file, a package or the repository,
# with no look at whose member it is.
_NAME_ONLY_ORIGINS = frozenset({"same_file", "import_merged", "global_unique", "same_package"})

# ``Comparator$2``, the second anonymous ``Comparator`` one declaration holds.
_ANONYMOUS_ORDINAL = re.compile(r"\$\d+$")


class _TypeBody(NamedTuple):
    """The lines one type's members span; *anonymous* is a class with no symbol."""

    start: int
    end: int
    scope: str
    anonymous: bool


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
        name = call.target_name
        if name not in self._global_symbols:
            return None
        for body in self._java_bodies_around(file_path, call.line):
            declared = self._java_declared_method(file_path, body, name)
            if declared is not None and self._java_takes(declared, call.argument_count):
                return None
            type_id = self._java_body_type(file_path, body, caller_id)
            if type_id is None:
                continue
            found = self._declares(type_id, name) if body.anonymous else None
            found = found or self._ancestor_method(type_id, name, caller_id, class_chain_first=True)
            if found is not None and self._is_java_method(self._symbols_by_id.get(found)):
                return ResolvedCall(caller_id, found, 0.90, call.line, "enclosing_inherited")
            if declared is not None:
                return None
        return None

    def _java_reaches(self, file_path: str, found: ResolvedCall, caller_id: str) -> bool:
        """Can a bare name at *found*'s line mean the method a name-only tier answered with?"""
        callee = self._symbols_by_id.get(found.callee_id)
        if found.origin not in _NAME_ONLY_ORIGINS or not self._is_java_method(callee):
            return True
        if is_anonymous_member(callee):
            return True  # only a call from inside that class is answered with one
        owner = self._caller_class_id(callee.id)
        for body in self._java_bodies_around(file_path, found.line):
            type_id = self._java_body_type(file_path, body, caller_id)
            if type_id is not None and (type_id == owner or owner in self._ancestors_of(type_id)):
                return True
        return False

    def _is_java_method(self, symbol: Symbol | None) -> bool:
        """Is *symbol* a method, and no constructor? ``new X(..)`` is a receiver-less call too."""
        return (
            symbol is not None and symbol.kind == "method" and not self._is_constructible(symbol.id)
        )

    def _java_bodies_around(self, file_path: str, line: int) -> list[_TypeBody]:
        """The type bodies that hold *line*, innermost first."""
        bodies = self._java_type_bodies.get(file_path)
        if bodies is None:
            parsed = self._parsed_files.get(file_path)
            found = {
                _TypeBody(s.start_line, s.end_line, s.id, False)
                if s.kind in _TYPE_KINDS
                else _TypeBody(s.start_line, s.end_line, s.parent_name or "", True)
                for s in (parsed.symbols if parsed else ())
                if s.kind in _TYPE_KINDS or is_anonymous_member(s)
            }
            bodies = sorted(found, key=lambda b: (-b.start, b.end, b.scope))
            self._java_type_bodies[file_path] = bodies
        return [body for body in bodies if body.start <= line <= body.end]

    def _java_declared_method(self, file_path: str, body: _TypeBody, name: str) -> str | None:
        """What *body*'s own type declares under *name*, a field apart."""
        if body.anonymous:
            sym_id = self._file_methods.get(file_path, {}).get((body.scope, name))
        else:
            sym_id = self._declares(body.scope, name)
        return self._callable_or_none(sym_id)

    def _java_takes(self, sym_id: str, argument_count: int | None) -> bool:
        """Can *sym_id*, or another overload of it, take *argument_count* arguments?"""
        members = [member for member, _ in self._overload_members.get(sym_id, ())] or [sym_id]
        return any(
            _could_recurse(self._symbols_by_id.get(member), argument_count) for member in members
        )

    def _java_body_type(self, file_path: str, body: _TypeBody, caller_id: str) -> str | None:
        """The type *body* belongs to; for an anonymous class, the repository type it extends."""
        if not body.anonymous:
            return body.scope
        base = _ANONYMOUS_ORDINAL.sub("", body.scope.rpartition("::")[2])
        found = self._java_class_named(file_path, caller_id, base)
        return found[1] if found is not None else None
