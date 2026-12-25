"""C# references to types outside the repository (``external_call_sites``).

:class:`.csharp_scope.CSharpScopes` says what a name means; this mixin reads
what a call or a member path does on the type bound.

A static member and an instance method are checked against the type catalog, so
``list.Where(..)``, an extension method, is never recorded as ``List<T>``'s.
A type only its package knows (one an alias or a full name spells) keeps its
static calls, which no extension method can answer, and no instance call.
"""

from __future__ import annotations

from bisect import bisect_left

from ..external_calls import BoundType, ExternalRefKind
from ..languages.receiver_types import external_type_name
from ..models import CallSite, Symbol, TypeMention
from ..resolvers.dotnet.type_catalog import type_catalog
from ..resolvers.dotnet.type_scope import segments
from ..return_types import declared_return_type
from ..symbol_identity import file_of_symbol, local_symbol_id, make_symbol_id
from ..type_names import bare_type_name
from ._shared import _TYPE_KINDS
from .csharp_scope import CSharpScopes, ImportRow, _CSharpFile


class CSharpTypeVisibility(CSharpScopes):
    """Which non-repo type a C# spelling names from a given scope."""

    # -- Entry points (``call_external.TYPE_BINDERS``) ---------------------

    def _csharp_import_rows(self, file_path: str) -> tuple[ImportRow, ...]:
        """One ``(line, local name, target, member)`` per ``using`` of non-repo code."""
        held = self._csharp_file(file_path)
        return held.rows if held is not None else ()

    def _csharp_external_type(
        self, file_path: str, scope_id: str, written: str
    ) -> BoundType | None:
        """The non-repo type *written* names where only a type can stand, or None."""
        held = self._csharp_file(file_path)
        if held is None or segments(written)[0] in held.parameters:
            return None
        key = (scope_id, written)
        if key not in held.types:
            held.types[key] = held.scope.bind(written, self._csharp_scope(held, scope_id))
        return held.types[key]

    def _csharp_mention(
        self, file_path: str, scope_id: str, mention: TypeMention
    ) -> tuple[BoundType, str, str] | None:
        """``(type, name as written, member)`` of one mention, or None."""
        if mention.kind == "member":
            return self._csharp_member_read(file_path, scope_id, mention.name)
        name = mention.name
        if mention.kind == "annotation":
            # ``[Authorize]`` is ``AuthorizeAttribute``.
            name = f"{name.removesuffix('Attribute')}Attribute"
        found = self._csharp_external_type(file_path, scope_id, name)
        if found is None or (mention.kind == "annotation" and not found.fqn.endswith("Attribute")):
            return None
        return found, mention.name, "<init>" if mention.kind == "new" else ""

    def _csharp_call(
        self, file_path: str, call: CallSite
    ) -> tuple[BoundType, str, str, ExternalRefKind] | None:
        """``(type, receiver, method, kind)`` of a call on a non-repo type, or None.

        A construction is left to the mentions. Ceilings: a receiver typed with
        a keyword or one of the scan's ``builtin_types`` (``Task``, ``Uri``), a
        field path (``this.x.M()``) and a field another file declares.
        """
        held = self._csharp_file(file_path)
        if held is None or call.is_construction or call.argument_count is None:
            return None
        if not call.receiver_name:
            return self._csharp_static_import_call(held, call)
        return self._csharp_receiver_call(held, "".join(call.receiver_name.split()), call)

    # -- Calls and member paths --------------------------------------------

    def _csharp_receiver_call(
        self, held: _CSharpFile, receiver: str, call: CallSite
    ) -> tuple[BoundType, str, str, ExternalRefKind] | None:
        """``receiver.M(..)``, where *receiver* is a variable, a type or ``new X(..)``."""
        caller_id = call.caller_symbol_id or ""
        declared = self._csharp_variable_type(held, caller_id, receiver, call.line)
        if declared is None or declared == receiver:
            # Not a variable, or one named as its type (``Encoding Encoding``).
            found = self._csharp_static_call(held, caller_id, receiver, call)
            if found is not None:
                return found
            declared = declared or held.constructed.get((call.line, receiver))
        if not declared:
            return None
        return self._csharp_instance_call(held, caller_id, receiver, declared, call)

    def _csharp_variable_type(
        self, held: _CSharpFile, caller_id: str, receiver: str, line: int
    ) -> str | None:
        """The type name *receiver* is declared with, ``""`` for a variable whose
        type is not read, None for no variable."""
        head = segments(receiver)[0]
        declared, _scope, declared_in = self._receiver_type_and_scope(
            held.path, caller_id, "csharp", head, line
        )
        if declared is None:
            return "" if self._csharp_is_variable(held, caller_id, head) else None
        name = declared.partition("`")[0]
        start, end = self._spans_for(held.path).get(caller_id, (0, 1 << 30))
        readable = (
            head == receiver
            and declared_in == held.path
            # Another declaration of the name in this body writes no type.
            and not _any_within(held.variables.get(head, []), start, end)
            and external_type_name(declared) is None  # an array
            and name.isidentifier()
            # The scan keeps the last name only, and ``A.Request r`` is no ``Request``.
            and name not in held.qualified
        )
        return declared if readable else ""

    def _csharp_is_variable(self, held: _CSharpFile, caller_id: str, name: str) -> bool:
        """Whether *name* is a local, a parameter, a type parameter, or a field
        or property of a type around the caller or of its repo ancestors, not
        named as its type."""
        if (
            name in held.parameters
            or name in held.variables
            or self._body_binds(held.path, caller_id, "csharp", name)
        ):
            return True
        member = self._csharp_member(self._csharp_classes(held, caller_id).ids, name)
        if member is None or member.kind in (*_TYPE_KINDS, "method", "function"):
            return False
        return bare_type_name(declared_return_type(member.signature or "") or "") != name

    def _csharp_member(self, class_ids: tuple[str, ...], name: str) -> Symbol | None:
        """The member *name* of the first of *class_ids* to declare one. A class in
        a namespace block carries it in its id, and its members do not."""
        for class_id in class_ids:
            path, owner = file_of_symbol(class_id), self._symbols_by_id[class_id].name
            for member_id in (make_symbol_id(class_id, name), make_symbol_id(path, owner, name)):
                scope = self._namesake_scopes.get(member_id)
                if scope is not None and scope != local_symbol_id(class_id):
                    continue  # of another class of this name in the file
                if (member := self._symbols_by_id.get(member_id)) is not None:
                    return member
        return None

    def _csharp_static_call(
        self, held: _CSharpFile, caller_id: str, receiver: str, call: CallSite
    ) -> tuple[BoundType, str, str, ExternalRefKind] | None:
        """``X.M(..)`` where *receiver* spells the non-repo type ``X`` and nothing more."""
        found = held.scope.bind_prefix(receiver, self._csharp_scope(held, caller_id))
        if found is None or found.used != len(segments(receiver)):
            return None
        catalog, fqn = type_catalog(), found.type.fqn
        if held.scope.is_catalogued(fqn) and not catalog.has_static(
            fqn, call.target_name, call.argument_count
        ):
            return None
        return found.type, receiver, call.target_name, "static_call"

    def _csharp_instance_call(
        self, held: _CSharpFile, caller_id: str, receiver: str, declared: str, call: CallSite
    ) -> tuple[BoundType, str, str, ExternalRefKind] | None:
        """``x.M(..)`` where *receiver* is a value of the type *declared* spells,
        and ``M`` a method the type or a base declares with that many arguments."""
        bound = self._csharp_external_type(held.path, caller_id, declared)
        catalog = type_catalog()
        frames = catalog.frames_of(held.target_frameworks)
        if bound is None or not catalog.has_method(
            bound.fqn, call.target_name, call.argument_count or 0, frames
        ):
            return None
        return bound, receiver, call.target_name, "call"

    def _csharp_member_read(
        self, file_path: str, scope_id: str, path: str
    ) -> tuple[BoundType, str, str] | None:
        """``(type, its name as written, member)`` for a path reading a static
        member of a non-repo type (``HttpContext.Current``, ``HttpStatusCode.OK``)."""
        held = self._csharp_file(file_path)
        parts = segments(path)
        if held is None or self._csharp_is_variable(held, scope_id, parts[0]):
            return None
        found = held.scope.bind_prefix(path, self._csharp_scope(held, scope_id))
        if found is None or found.used >= len(parts):
            # ``x is Uri`` names the type alone, unless ``Uri`` is a constant.
            return (found.type, path, "") if found is not None and len(parts) == 1 else None
        member = parts[found.used]
        if held.scope.is_catalogued(found.type.fqn) and not type_catalog().has_static(
            found.type.fqn, member
        ):
            return None
        return found.type, ".".join(parts[: found.used]), member

    def _csharp_static_import_call(
        self, held: _CSharpFile, call: CallSite
    ) -> tuple[BoundType, str, str, ExternalRefKind] | None:
        """A bare ``M(..)`` that only a ``using static`` of a non-repo type can supply."""
        statics = held.scope.statics_at(call.line)
        if not statics or self._csharp_owns_method(held, call):
            return None
        name = call.target_name
        bound = [held.scope.import_target(target, is_type=True) for target in statics]
        outside = {b.fqn: b for b in bound if b is not None}
        holding = [t for t in outside if type_catalog().has_static(t, name, call.argument_count)]
        # The catalog cannot say what an unknown type holds, so one may hold any name.
        holding += [t for t in outside if not held.scope.is_catalogued(t)]
        # A repo type among them (None) may declare the method itself.
        if None in bound and name in self._global_symbols:
            return None
        return (outside[holding[0]], name, name, "static_call") if len(holding) == 1 else None

    def _csharp_owns_method(self, held: _CSharpFile, call: CallSite) -> bool:
        """Whether a bare call's name may be a local's, the file's, or a method of
        the types around the caller or of their bases, which win over a ``using static``."""
        name, count, caller_id = call.target_name, call.argument_count or 0, call.caller_symbol_id
        classes, catalog = self._csharp_classes(held, caller_id or ""), type_catalog()
        return (
            classes.unknown_base
            or name in held.variables
            or self._body_binds(held.path, caller_id or "", "csharp", name)
            or any(
                self._symbol_paths_by_id[sym_id] == held.path
                for sym_id in self._global_symbols.get(name, ())
            )
            or any(self._declares(class_id, name) is not None for class_id in classes.ids)
            or any(
                catalog.has_static(base, name, count) or catalog.has_method(base, name, count)
                for base in classes.bases
            )
        )


def _any_within(lines: list[int], start: int, end: int) -> bool:
    """Whether one of the sorted *lines* falls in ``start..end``."""
    at = bisect_left(lines, start)
    return at < len(lines) and lines[at] <= end
