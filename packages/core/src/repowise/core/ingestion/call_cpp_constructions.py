"""C++ calls written through a type name: ``T(x)``, ``T(a, b)``, ``Alias(x)``.

C++ spells a construction and a conversion like a call, so a bare call can
land on a class, one of its constructors or a type alias. The constructions
written without a call (``new T(..)``, ``new T{..}``, ``T{..}``, ``T v(..)``,
``T v{..}``) are call sites too, with the type as target, and bind by the first
rule; one that lands on anything but a class or its constructor (a function,
an alias) draws no edge. Two rules settle a call:

- ``T()``, ``T(x)`` and ``T(a, b)`` on a repository class that declares
  constructors call the one whose parameters admit that argument count, chosen
  the way any overload set is (an exact arity first, then defaults). A tie the
  overload phases cannot break, or no constructor that fits, draws no edge:
  neither the class node nor a constructor of another arity is what the call
  ran. ``T<int>(x)`` names the class template: which constructors it has is its
  specialization's. A class that declares no constructor at all (value-initialisation,
  an aggregate) is named by the class node.
- ``Alias(x)`` through a ``using``/``typedef`` of a non-class type
  (``using size_type = uint32_t``), of a library type (``std::pair<..>``) or of
  a class the repository does not declare is a conversion, never a call, so it
  draws no edge. An alias of a repository class keeps its edge to the alias.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace
from itertools import accumulate

from .call_receiver_typing._shared import _FUNCTION_KINDS
from .models import CallSite, Symbol
from .resolved_call import ResolvedCall
from .return_types import signature_parameter_range, signature_parameters
from .symbol_identity import erased_type, id_segment_name, outer_scope
from .type_names import bare_type_name, strip_type_arguments

# The C++ kinds a function-style cast can construct; an enum cast calls nothing.
_CONSTRUCTIBLE_KINDS = frozenset({"class", "struct"})
_USING_ALIAS = re.compile(r"\busing\s+(?P<name>\w+)\s*(?:\[\[[^\]]*\]\]\s*)?=\s*(?P<target>[^;]+);")
_TYPEDEF = re.compile(r"\btypedef\s+(?P<target>[^;]+?)\s*\b(?P<name>\w+)\s*;")
# ``typedef struct {..} Name;`` declares the class it names.
_TYPEDEF_CLASS_BODY = re.compile(
    r"\s*typedef\s+(?:struct|class|union)\b[^;{]*\{.*\}\s*(?P<name>\w+)\s*;", re.S
)
_INLINE_CLASS = "{"
# A constructor head with its parameter list, and whether ``= delete`` follows it.
_CONSTRUCTOR_HEAD = re.compile(
    r"\b(?P<name>\w+)\s*\((?:[^()]|\([^()]*\))*\)"
    r"\s*(?:noexcept\s*(?:\([^()]*\))?\s*)?(?P<deleted>=\s*delete\b)?"
)
_FRIEND = re.compile(r"\bfriend\b")


def _param_text(head: str) -> str:
    """The parameter list of a constructor head or signature, whitespace removed."""
    return "".join(head[head.find("(") + 1 : head.rfind(")")].split())


def _declared_deleted(text: str, constructor: Symbol) -> bool:
    """Does *text* declare *constructor*, found by its own parameter list, ``= delete``?"""
    params = _param_text(constructor.signature or "")
    for match in _CONSTRUCTOR_HEAD.finditer(text):
        if match.group("name") == constructor.name and _param_text(match.group(0)) == params:
            return bool(match.group("deleted"))
    return False


def _in_class_with_friend(bodies: list[tuple[int, int, str]], line: int) -> bool:
    """Does the innermost class body around *line* declare a friend?"""
    owner = min(
        (body for body in bodies if body[0] <= line <= body[1]),
        key=lambda body: body[1] - body[0],
        default=None,
    )
    return owner is not None and bool(_FRIEND.search(owner[2]))


_TYPE_QUALIFIERS = re.compile(r"\b(?:typename|const|volatile|struct|class|union)\b")
# ``(constructor id, admitted argument count range)`` pairs, one class's or file's.
_Members = tuple[tuple[str, tuple[int, int | None] | None], ...]
# An alias of an alias is followed this many hops before it counts as unresolved.
_ALIAS_HOPS = 4


class CppConstructionMixin:
    """The callee a C++ call through a type name binds to, or none for a conversion."""

    def _cpp_type_name_callee(self, resolved: ResolvedCall, call: CallSite) -> ResolvedCall | None:
        """*resolved* settled for a receiver-less C++ call that names a type."""
        callee = self._symbols_by_id.get(resolved.callee_id)
        if callee is None or call.receiver_name or call.receiver_call:
            return resolved
        if call.is_construction and self._cpp_builds_no_class(callee):
            # ``new T(..)``, ``T v(..)`` or ``T{..}`` builds a class: a same-named
            # function, variable or alias is not what ran.
            return None
        if callee.language != "cpp":
            return resolved
        if callee.kind == "type_alias":
            return resolved if self._cpp_alias_names_repo_class(callee) else None
        if callee.kind not in _CONSTRUCTIBLE_KINDS and not self._is_cpp_constructor(callee):
            return resolved
        members = self._cpp_constructor_group(resolved, callee)
        if not members and callee.kind in _CONSTRUCTIBLE_KINDS:
            # No user constructor: the construction is named by its class.
            return resolved
        if call.argument_types == ():
            # ``T<int>(x)``: a specialization may hold other constructors than those read here.
            class_id = (
                callee.id
                if callee.kind in _CONSTRUCTIBLE_KINDS
                else self._cpp_constructed_class(callee)
            )
            return replace(resolved, callee_id=class_id) if class_id else None
        copied = self._cpp_implicitly_copied(resolved, callee, members, call)
        if copied is not None:
            return replace(resolved, callee_id=copied)
        found = self._deciding_members(
            self._cpp_runnable_constructors(members, resolved.caller_id),
            call.argument_count,
            call.argument_types,
        )
        return replace(resolved, callee_id=found[0]) if len(found) == 1 else None

    def _cpp_implicitly_copied(
        self, resolved: ResolvedCall, callee: Symbol, members: _Members, call: CallSite
    ) -> str | None:
        """The class *call* builds from a value of itself with no user constructor, if any.

        One argument read as the class itself takes the copy or move
        constructor over any conversion. A class that declares neither has
        them implicitly, and the class names that construction; a temporary
        of the class initializes the object directly (C++17), whatever it
        declares. A constructor template could take the argument as closely,
        and a name two classes share may mean the other one: neither is read.
        """
        if call.argument_count != 1 or not call.argument_types:
            return None
        class_id = (
            (self._redirect_to_definition(resolved) or resolved).callee_id
            if callee.kind in _CONSTRUCTIBLE_KINDS
            else self._cpp_constructed_class(callee)
        )
        if class_id is None:
            return None
        name = self._symbols_by_id[class_id].name
        argument = call.argument_types[0] or ""
        if argument.removeprefix("const ").rstrip("&") != name:
            return None
        declared = {
            i for _, i, _ in self._declared_types_named(name) if not self._cpp_function_local(i[0])
        }
        if len(declared) != 1:
            return None
        temporary = not argument.endswith("&")
        copies = any(self._cpp_may_copy(m, name, temporary) for m, _ in members)
        return None if copies else class_id

    def _cpp_may_copy(self, constructor: str, name: str, temporary: bool) -> bool:
        """Can user *constructor* of class *name* take its value: a template, or a copy or move
        of a named value?"""
        symbol = self._symbols_by_id[constructor]
        if symbol.template_parameters:
            return True
        first = (signature_parameters(symbol.signature or "") or [""])[0]
        return not temporary and erased_type(self._cpp_unaliased(first)).rstrip("&") == name

    def _cpp_runnable_constructors(self, members: _Members, caller_id: str) -> _Members:
        """*members* less those a construction in *caller_id* can never run.

        Code that compiles never selects a deleted constructor, nor a private one
        outside its class: the noncopyable idiom's copy constructor is no rival to
        the one-argument constructor beside it. A class that declares a friend
        keeps its private constructors, since the friend may be the caller.
        Ceiling: the caller's class is matched by name, so a member of a nested
        class reads as an outsider and a same-named class elsewhere as inside.
        """
        scopes = set(caller_id.split("::")[1:-1])
        return tuple(
            member
            for member in members
            if member[0] not in self._cpp_deleted_constructors
            and not (
                member[0] in self._cpp_private_constructors
                and id_segment_name(
                    bare_type_name(self._symbols_by_id[member[0]].parent_name or "")
                )
                not in scopes
            )
        )

    def _cpp_builds_no_class(self, callee: Symbol) -> bool:
        """Is C or C++ *callee* neither a class nor a constructor, so no construction reaches it?"""
        return (
            callee.language in ("c", "cpp")
            and callee.kind not in _CONSTRUCTIBLE_KINDS
            and not self._is_cpp_constructor(callee)
        )

    def _cpp_mark_unrunnable(self, path: str, constructors: list[Symbol]) -> None:
        """Record which of *path*'s *constructors* are deleted, or private to a friendless class.

        A constructor is matched to its own text by its parameter list, so a
        neighbour's ``= delete`` on the same line marks only that neighbour.
        """
        lines = self._lines_of(path)
        bodies = [
            (s.start_line, s.end_line, " ".join(lines[s.start_line - 1 : s.end_line]))
            for s in getattr(self._parsed_files.get(path), "symbols", ())
            if s.kind in _CONSTRUCTIBLE_KINDS
        ]
        for s in constructors:
            if _declared_deleted(" ".join(lines[s.start_line - 1 : s.end_line]), s):
                self._cpp_deleted_constructors.add(s.id)
            if s.visibility == "private" and not _in_class_with_friend(bodies, s.start_line):
                self._cpp_private_constructors.add(s.id)

    def _cpp_constructor_group(self, resolved: ResolvedCall, callee: Symbol) -> _Members:
        """The constructors a call on class or constructor *callee* may mean, with admitted counts.

        A class answers with the constructors its body declares. A constructor
        answers with its class's, when that body declares this very constructor
        (an out-of-line definition in a .cc keeps its header siblings), else
        with the group its own file declares. Another file's same-named class
        that does not declare it is no evidence.
        """
        if callee.kind in _CONSTRUCTIBLE_KINDS:
            # A forward declaration stands for the class body that holds the constructors.
            return self._cpp_class_constructors(
                (self._redirect_to_definition(resolved) or resolved).callee_id
            )
        class_id = self._cpp_constructed_class(callee)
        if class_id is not None:
            members = self._cpp_class_constructors(class_id)
            if any(
                member == callee.id or self._decl_to_def.get(member) == callee.id
                for member, _ in members
            ):
                return members
        scope = outer_scope(callee.id)
        path = self._symbol_paths_by_id.get(callee.id, "")
        # Keyed apart from a class id the same scope may spell.
        return self._cpp_constructors_where(
            f"{path}|{scope}", path, callee.name, lambda s: outer_scope(s.id) == scope
        )

    def _cpp_class_constructors(self, class_id: str) -> _Members:
        """The constructors declared in the body of class *class_id*.

        Read from the body's span: a nested class's id carries its outer class,
        while its constructors' ids do not.
        """
        owner = self._symbols_by_id[class_id]
        return self._cpp_constructors_where(
            class_id,
            self._symbol_paths_by_id.get(class_id, ""),
            owner.name,
            lambda s: owner.start_line <= s.start_line <= owner.end_line,
        )

    def _cpp_constructors_where(
        self, key: str, path: str, name: str, in_group: Callable[[Symbol], bool]
    ) -> _Members:
        """The constructors of class *name* in *path* that *in_group* admits, cached under *key*.

        A constructor of a class local to a function body is never a candidate.
        """
        members = self._cpp_constructors.get(key)
        if members is None:
            by_name = self._cpp_file_constructors.get(path)
            if by_name is None:
                by_name = self._cpp_file_constructors[path] = defaultdict(list)
                for s in getattr(self._parsed_files.get(path), "symbols", ()):
                    if self._is_cpp_constructor(s):
                        by_name[s.name].append(s)
                self._cpp_mark_unrunnable(path, [s for v in by_name.values() for s in v])
            # An in-class declaration and its inline definition share one id; the
            # declaration comes first and is the one that carries default arguments.
            ranges: dict[str, tuple[int, int | None] | None] = {}
            for s in by_name.get(name, ()):
                if in_group(s) and not self._cpp_function_local(s.id):
                    ranges.setdefault(s.id, signature_parameter_range(s.signature or "", "cpp"))
            members = self._cpp_constructors[key] = tuple(ranges.items())
        return members

    def _cpp_one_constructed_type(self, candidates: set[str], call: CallSite) -> str | None:
        """The one class *candidates* construct, when they are a class and its own constructors.

        The class stands for the set; ``_cpp_type_name_callee`` then picks the
        constructor the call's arguments fit.
        """
        types = [c for c in candidates if self._symbols_by_id[c].kind in _CONSTRUCTIBLE_KINDS]
        if len(types) != 1 or self._symbols_by_id[types[0]].language != "cpp":
            return None
        constructors = candidates - {types[0]}
        if not constructors or not all(
            self._is_cpp_constructor(self._symbols_by_id[c])
            and self._cpp_constructed_class(self._symbols_by_id[c]) == types[0]
            for c in constructors
        ):
            return None
        return types[0]

    def _cpp_function_local(self, sym_id: str) -> bool:
        """Is C++ *sym_id* declared inside a function body, where only that body names it?

        Read from line spans, since a nested id does not carry its enclosing
        function's overload suffix: a member of a class local to a function counts.
        """
        symbol = self._symbols_by_id.get(sym_id)
        if symbol is None or symbol.language != "cpp":
            return False
        path = self._symbol_paths_by_id.get(sym_id, "")
        local = self._cpp_function_local_ids.get(path)
        if local is None:
            symbols = getattr(self._parsed_files.get(path), "symbols", ())
            bodies = sorted(
                (s.start_line, s.end_line)
                for s in symbols
                if s.kind in _FUNCTION_KINDS and s.end_line > s.start_line
            )
            starts = [start for start, _ in bodies]
            # reach[i]: the furthest end line among the bodies opening at or before bodies[i].
            reach = list(accumulate((end for _, end in bodies), max))
            local = self._cpp_function_local_ids[path] = frozenset(
                s.id
                for s in symbols
                if (i := bisect_left(starts, s.start_line)) and reach[i - 1] >= s.end_line
            )
        return sym_id in local

    @staticmethod
    def _is_cpp_constructor(symbol: Symbol) -> bool:
        return (
            symbol.kind == "method"
            and bool(symbol.parent_name)
            and id_segment_name(bare_type_name(symbol.parent_name or "")) == symbol.name
        )

    def _cpp_constructed_class(self, constructor: Symbol) -> str | None:
        """The class *constructor* belongs to: the one its file declares, else the only one.

        Ceiling: an out-of-line constructor whose class name several
        repository classes share stays a constructor.
        """
        declared = [
            entry
            for entry in self._declared_types_named(constructor.name)
            if self._symbols_by_id[entry[1][0]].kind in _CONSTRUCTIBLE_KINDS
        ]
        own = [entry for entry in declared if entry[1][0] == outer_scope(constructor.id)]
        path = self._symbol_paths_by_id.get(constructor.id)
        local = [entry for entry in declared if entry[0] == path]
        chosen = own or local or declared
        return chosen[0][1][0] if len(chosen) == 1 else None

    def _cpp_alias_names_repo_class(self, alias: Symbol, hops: int = _ALIAS_HOPS) -> bool:
        """Does C++ type alias *alias* name a class or struct the repository declares?

        Only a verdict reached with the full hop budget is cached, so a chain
        cut short (or a cycle) never poisons a later direct lookup.
        """
        cached = self._cpp_alias_classes.get(alias.id)
        if cached is not None:
            return cached
        verdict = False
        target = self._cpp_alias_target(alias)
        if target is not None and hops > 0:
            head = bare_type_name(target)
            if target == _INLINE_CLASS:
                verdict = True
            elif head:
                verdict = any(
                    self._symbols_by_id[entry[1][0]].kind in _CONSTRUCTIBLE_KINDS
                    for entry in self._declared_types_named(head)
                ) or any(
                    self._cpp_alias_names_repo_class(self._symbols_by_id[sym_id], hops - 1)
                    for sym_id in self._global_symbols.get(head, ())
                    if sym_id != alias.id
                    and self._symbols_by_id[sym_id].kind == "type_alias"
                    and self._symbols_by_id[sym_id].language == "cpp"
                )
        if hops == _ALIAS_HOPS:
            self._cpp_alias_classes[alias.id] = verdict
        return verdict

    def _cpp_alias_target(self, alias: Symbol) -> str | None:
        """The type *alias* stands for, as written, or None when it names no plain type.

        None for a pointer, reference, array or function type, a ``std::``
        type and a member of a template (``typename Impl<C>::type``):
        converting to one constructs no class the repository can name.
        """
        path = self._symbol_paths_by_id.get(alias.id)
        lines = self._lines_of(path) if path else []
        text = " ".join(lines[alias.start_line - 1 : alias.end_line])
        inline = _TYPEDEF_CLASS_BODY.match(text)
        if inline is not None:
            return _INLINE_CLASS if inline.group("name") == alias.name else None
        for pattern in (_USING_ALIAS, _TYPEDEF):
            for match in pattern.finditer(text):
                if match.group("name") != alias.name:
                    continue
                target = _TYPE_QUALIFIERS.sub(" ", match.group("target")).strip()
                shape = strip_type_arguments(target)
                if any(mark in shape for mark in "*&[(") or re.match(r"(?:::)?std::", shape):
                    return None
                if re.search(r">\s*::\s*\w+$", target):
                    return None
                return target
        return None
