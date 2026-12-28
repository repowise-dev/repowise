"""Overload sets mixed into ``CallResolver``: indexing them and choosing a member.

Every tier answers with a set's representative; ``_narrow_overload`` picks the
member by argument count, then by the typed arguments.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import replace
from functools import cache

from .call_receiver_typing import _FUNCTION_KINDS, _TYPE_KINDS
from .language_data import get_builtin_types
from .languages.receiver_types import _CPP_TYPE, external_type_name
from .models import CallSite, ParsedFile, Symbol
from .resolved_call import ResolvedCall
from .resolvers.cpp import _HEADER_EXTS
from .return_types import signature_parameter_range, signature_parameters
from .symbol_identity import (
    build_variant_set,
    erased_parameter_types,
    erased_type,
    file_of_symbol,
    non_const_twin_ids,
    pair_overloads,
    split_symbol_id,
)

# Languages whose prototypes and bodies pair member by member, and whose
# ``static`` (or anonymous-namespace) symbols no other translation unit sees.
C_LINKAGE_LANGUAGES = ("c", "cpp", "objectivec")


def is_cpp_header(path: str, language: str | None) -> bool:
    """Is *path* a C/C++ header, compiled only inside the translation units that include it?"""
    return language in C_LINKAGE_LANGUAGES and path.lower().endswith(_HEADER_EXTS)


def _overload_phase(admitted: tuple[int, int | None], argument_count: int) -> int | None:
    """The first phase in which a member with *admitted* arguments takes the call.

    0 for exactly that arity, 1 when its defaults admit the count (Java's first
    phase, C#'s normal form), 2 when its varargs or ``params`` expand to it,
    and None when it cannot take the call.
    """
    fewest, most = admitted
    if argument_count < fewest:
        return None
    if most is None:
        return 2
    if argument_count > most:
        return None
    return 0 if fewest == most else 1


_ArgumentTypes = tuple[str | None, ...] | None


# What an Apex argument of each builtin type converts to without a cast.
_APEX_CONVERSIONS = {
    "integer": frozenset({"long", "decimal", "double"}),
    "long": frozenset({"decimal", "double"}),
    "decimal": frozenset({"double"}),
    "id": frozenset({"string"}),
    "string": frozenset({"id"}),
    "date": frozenset({"datetime"}),
}


# Builtin types no repository class can extend or implement.
_APEX_VALUE_TYPES = frozenset(
    {"blob", "boolean", "date", "datetime", "decimal", "double", "id", "integer", "list",
     "long", "map", "set", "string", "time"}
)


def _exact_apex_fit(
    members: list[tuple[str, list[str]]],
    argument_types: tuple[str | None, ...],
    repo_types: frozenset[str],
) -> str | None:
    """The one Apex member whose parameters are exactly the typed arguments' types.

    Apex widens and converts by rules the Java tables do not hold, so only an
    exact match, compared without case, is evidence. Where the members differ
    on an untyped argument's parameter, it decides only when no other member
    could take the typed arguments too: that argument may be one the exact
    member cannot take.
    """
    typed = [(index, argument.lower()) for index, argument in enumerate(argument_types) if argument]

    def takes(parameters: list[str], accepts) -> bool:
        return all(
            index < len(parameters) and accepts(parameters[index].lower(), argument)
            for index, argument in typed
        )

    exact = [member for member, parameters in members if takes(parameters, str.__eq__)]
    if len(exact) != 1:
        return None
    if _untyped_agree(members, argument_types, False):
        # The untyped arguments cannot tell the members apart.
        return exact[0]
    others = [parameters for member, parameters in members if member != exact[0]]

    def may_take(parameter: str, argument: str) -> bool:
        return _apex_may_take(parameter, argument, repo_types)

    return None if any(takes(parameters, may_take) for parameters in others) else exact[0]


def _apex_may_take(parameter: str, argument: str, repo_types: frozenset[str]) -> bool:
    """Could an Apex parameter of type *parameter* take an argument of type *argument*?

    By an implicit conversion, as ``Object``, or as a supertype. A
    repository class may extend or implement any class or interface that is
    not a value type; an sObject (``Account``, ``ApexTrigger``) reaches only
    ``SObject``.
    """
    if parameter in (argument, "object") or parameter in _APEX_CONVERSIONS.get(argument, ()):
        return True
    if argument in _apex_builtin_types():
        return False
    if argument not in repo_types:
        return parameter == "sobject"
    return parameter not in _APEX_VALUE_TYPES


@cache
def _apex_builtin_types() -> frozenset[str]:
    return frozenset(name.lower() for name in get_builtin_types("apex"))


def _untyped_agree(
    members: list[tuple[str, list[str]]], argument_types: tuple[str | None, ...], expanded: bool
) -> bool:
    """Whether every member takes each untyped argument as the same parameter type."""
    return all(
        len({_parameter_at(parameters, index, expanded) for _, parameters in members}) == 1
        for index, argument in enumerate(argument_types)
        if argument is None
    )


def _parameter_at(parameters: list[str], index: int, expanded: bool) -> str | None:
    """The parameter type that takes argument *index*.

    Through *expanded* varargs, the trailing array's element type takes the
    argument at its position and every one after it.
    """
    if expanded and parameters and index >= len(parameters) - 1:
        return parameters[-1].removesuffix("[]")
    return parameters[index] if index < len(parameters) else None


def _jvm_member_refusing(symbol: Symbol | None, argument_count: int | None) -> bool:
    """Whether *symbol* is a Java or Kotlin function that cannot take *argument_count*.

    Asked for a caller in a language with no type engine (Scala, Groovy). A
    Kotlin ``override`` inherits defaults its own list does not write, but never
    a parameter, so only more arguments than it lists refuse it.
    """
    if symbol is None or argument_count is None or symbol.language not in ("java", "kotlin"):
        return False
    if symbol.kind not in _FUNCTION_KINDS:
        return False
    if symbol.language == "kotlin" and "override" in symbol.modifiers:
        admitted = signature_parameter_range(symbol.signature or "", "kotlin")
        return admitted is not None and admitted[1] is not None and argument_count > admitted[1]
    return not _takes(symbol, argument_count)


def _could_recurse(symbol: Symbol | None, argument_count: int | None) -> bool:
    """Whether a call of *argument_count* arguments to *symbol*'s own name may be *symbol*.

    Not where arity binds (C++) and *symbol* cannot take the count: the call
    means another overload of the name, an inherited one.
    """
    if symbol is None or argument_count is None:
        return True
    return symbol.language != "cpp" or _takes(symbol, argument_count)


# ``va_list ap, aq`` up to the end of its declaration or parameter list.
_VA_LIST_DECLARATION = re.compile(r"\b(?:__builtin_)?va_list\b([^;(){}]*)")
# The last word of a parameter, before any array brackets: its name.
_PARAMETER_NAME = re.compile(r"\b(\w+)\s*(?:\[[^\]]*\]\s*)*$")
_VA_LIST_DECLARATOR = re.compile(r"\s*[&*]*\s*(\w+)\s*(?:=.*)?$", re.S)


def _declarator_names(declarators: str) -> Iterator[str]:
    """The names a declarator list (``ap, aq = x``) declares, up to a second word.

    ``va_list ap, int n)``: a second word starts the next parameter.
    """
    for declarator in declarators.split(","):
        named = _VA_LIST_DECLARATOR.match(declarator)
        if named is None:
            return
        yield named.group(1)


def _parameter_names(symbol: Symbol | None) -> frozenset[str]:
    """The names a C-family callable's parameters declare (``const char* msg`` gives ``msg``)."""
    parameters = signature_parameters(symbol.signature or "") if symbol else None
    return frozenset(
        named.group(1)
        for parameter in parameters or ()
        if (named := _PARAMETER_NAME.search(parameter.split("=", 1)[0]))
    )


def _refuses_without_va_list(
    symbol: Symbol, argument_count: int, argument_types: _ArgumentTypes
) -> bool:
    """Does C++ *symbol* take a ``va_list`` at an argument that cannot be one?

    Only a ``va_list`` variable passes as one, so ``Error("%s", s)`` calls
    ``Error(const char*, ...)``, never its ``Error(const char*, va_list)`` twin.
    An argument of unknown type (a field, ``*p``, a global) may be one.
    """
    if symbol.language != "cpp" or "va_list" not in (symbol.signature or ""):
        return False
    passed = argument_types or ()
    return any(
        parameter == "va_list" and i < len(passed) and _cpp_not_va_list(passed[i])
        for i, parameter in enumerate(erased_parameter_types(symbol)[:argument_count])
    )


def _cpp_not_va_list(argument: str | None) -> bool:
    """Is a C++ argument of type or mark *argument* (``_cpp_arguments``) proven no ``va_list``?"""
    return argument is not None and argument.rstrip("&") != "va_list"


def _takes(symbol: Symbol, argument_count: int) -> bool:
    """Whether *symbol*'s parameters admit *argument_count*; an unread signature does."""
    admitted = signature_parameter_range(symbol.signature or "", symbol.language)
    return admitted is None or _overload_phase(admitted, argument_count) is not None


_CPP_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)


def _line_offset(raw: bytes, line: int) -> int:
    """The offset *line* (1-based) starts at in *raw*, or its length past the last line."""
    offset = 0
    for _ in range(line - 1):
        found = raw.find(b"\n", offset)
        if found < 0:
            return len(raw)
        offset = found + 1
    return offset


@cache
def _cpp_declarations_of(name: str) -> re.Pattern[str]:
    """``const T& name``, ``T const* name``, ``T name``: a C++ declaration of *name*, its const marked."""
    return re.compile(
        rf"(?<![\w.>:])(?:(?P<const>const)\s+)?{_CPP_TYPE}(?:\s+(?P<const_after>const))?"
        rf"\s*[*&]{{0,2}}\s*{re.escape(name)}\s*[=;,){{\[]"
    )


class OverloadSelectionMixin:
    """Overload-set indexing and member selection."""

    def _index_overload_sets(self, parsed: ParsedFile) -> dict[str, str]:
        """Record overload sets and Rust build variants for one parsed file."""
        members: dict[tuple[str, str | None], list[Symbol]] = defaultdict(list)
        variants: dict[str, list[Symbol]] = defaultdict(list)
        owned: dict[str, list[Symbol]] = defaultdict(list)
        plain = {sym.id: sym for sym in parsed.symbols if split_symbol_id(sym.id)[1] is None}

        for sym in parsed.symbols:
            base, payload = split_symbol_id(sym.id)
            if payload is None:
                continue
            twin = self._record_const_twin(sym.id, plain)
            if twin is not None:
                # A plain-id twin joins the set, so a call chooses between the two.
                members[(base, sym.extension_receiver)].append(twin)
            if payload[0].isdigit():
                members[(base, sym.extension_receiver)].append(sym)
            else:
                variant_of = build_variant_set(sym.id)
                if variant_of is not None:
                    variants[variant_of].append(sym)
                if variant_of != base:
                    owned[base].append(sym)

        representatives: dict[str, str] = {}

        for overloads in members.values():
            overloads.sort(key=lambda sym: sym.start_line)
            rep = overloads[0].id
            ranges: dict[str, tuple[int, int | None]] = {}

            for sym in overloads:
                representatives[sym.id] = rep
                admitted = signature_parameter_range(
                    sym.signature or "", sym.language
                )
                if admitted is None:
                    self._unranged_overload_sets.add(rep)
                else:
                    ranges.setdefault(sym.id, admitted)

            self._overload_members[rep] = tuple(ranges.items())

        self._overload_rep.update(representatives)

        for group in variants.values():
            group.sort(key=lambda sym: sym.start_line)
            ids = tuple(sym.id for sym in group)
            for sym_id in ids:
                representatives[sym_id] = ids[0]
                self._variant_siblings[sym_id] = ids

        # Indexed under the member that keeps the plain id, else under one that
        # no reordering of the file changes. Build variants of the name outside any
        # owner are its plain member, under theirs. The type engine picks for a call.
        for base, group in owned.items():
            if base in variants:
                first = variants[base][0].id
            else:
                first = base if base in plain else min(sym.id for sym in group)
            representatives.update((sym.id, first) for sym in group)

        return representatives

    def _record_const_twin(self, symbol_id: str, plain: Mapping[str, Symbol]) -> Symbol | None:
        """Link a C++ ``@const`` member and its non-const twin; the twin when it holds a plain id."""
        candidates = non_const_twin_ids(symbol_id)
        if candidates is None:
            return None
        typed, base = candidates
        twin = typed if typed in self._symbols_by_id else base
        if twin not in self._symbols_by_id:
            return None
        self._const_twins[symbol_id] = twin
        self._const_twins[twin] = symbol_id
        held = plain.get(base) if twin == base else None
        if held is not None and held.id in self._overload_rep:
            return None
        return held

    def _const_twin_target(self, target: str, caller_id: str, call: CallSite) -> str:
        """*target*, or its const twin when the object the call runs on is const."""
        twin = self._const_twins.get(target)
        if twin is None:
            return target
        const_id, other = (target, twin) if non_const_twin_ids(target) else (twin, target)
        return const_id if self._runs_on_const(caller_id, call) else other

    def _runs_on_const(self, caller_id: str, call: CallSite) -> bool:
        """Is the call's object const: ``this`` in a const member, or a receiver declared const?

        A receiver is read off its last declaration between the caller's first
        line and the call; a field or a global declared elsewhere reads as non-const.
        """
        caller = self._symbols_by_id.get(caller_id)
        if caller is None:
            return False
        name = call.receiver_name
        if name in (None, "this"):
            return "const" in caller.modifiers
        raw = self._raw_source(file_of_symbol(caller_id))
        start = _line_offset(raw, caller.start_line)
        # Up to the call itself, so a name redeclared later on its line is not read.
        end = call.start_byte if call.start_byte > start else _line_offset(raw, call.line + 1)
        span = _CPP_COMMENT.sub(" ", raw[start:end].decode("utf-8", "replace"))
        declared = list(_cpp_declarations_of(name).finditer(span))
        return bool(declared) and bool(declared[-1]["const"] or declared[-1]["const_after"])

    def _pair_overload_members(self) -> None:
        """Pair each member of a declared overload set with its definition.

        Outside C, C++ and Objective-C, ``_link_declarations`` pairs a declared
        set with a defined one by their representatives; the members pair here
        by parameter count and types (``pair_overloads``), so each declaration
        records its definition, even when the source defines one plain-id
        member. The C family pairs member by member there already. Either way
        the definition also admits the defaults its declaration writes: C++
        writes them on the header declaration only, so ``f(int, int)`` alone
        would refuse the one-argument call ``f(int, int = 0)`` admits.
        """
        symbols = self._symbols_by_id
        for declared, defined in list(self._decl_to_def.items()):
            declared_members = self._overload_members.get(declared, ())
            if not declared_members or symbols[declared].language in C_LINKAGE_LANGUAGES:
                continue
            defined_members = self._overload_members.get(defined, ())
            pairs = pair_overloads(
                [symbols[member] for member, _ in declared_members],
                [symbols[member] for member, _ in defined_members] or [symbols[defined]],
            )
            for member, target in pairs.items():
                self._decl_to_def[member] = target
            # The representative was linked by name alone; a definition its own
            # signature does not reach belongs to another member.
            if pairs and declared not in pairs:
                del self._decl_to_def[declared]
            if defined_members:
                self._carry_declared_floors(defined, declared_members, pairs)
        self._carry_member_floors()

    def _carry_member_floors(self) -> None:
        """Carry each C-family declared set's defaults onto the sets it pairs with.

        Walked by set rather than by link, so a set whose first member has no
        definition still lends its other members' defaults.
        """
        for rep, declared_members in list(self._overload_members.items()):
            if self._symbols_by_id[rep].language not in C_LINKAGE_LANGUAGES:
                continue
            by_defined: dict[str, dict[str, str]] = defaultdict(dict)
            for member, _ in declared_members:
                target = self._decl_to_def.get(member)
                if target is not None:
                    by_defined[self._overload_rep.get(target, target)][member] = target
            for defined, pairs in by_defined.items():
                if defined in self._overload_members:
                    self._carry_declared_floors(defined, declared_members, pairs)

    def _paired_member(self, decl: Symbol, decl_index: str, members: list[Symbol]) -> str | None:
        """The member of one definition set that C-family prototype *decl* declares.

        A lone definition of a lone prototype pairs by name, as it always has.
        Otherwise the parameter lists pair the way a declared set pairs with a
        defined one (``pair_overloads``).
        """
        if len(members) == 1 and decl.id not in self._overload_rep:
            return members[0].id
        declared = [self._symbols_by_id[m] for m, _ in self._overload_members.get(decl_index, ())]
        if all(sym.id != decl.id for sym in declared):
            declared.append(decl)
        return pair_overloads(declared, members).get(decl.id)

    def _carry_declared_floors(
        self,
        defined: str,
        declared_members: tuple[tuple[str, tuple[int, int | None]], ...],
        pairs: dict[str, str],
    ) -> None:
        """Lower each paired definition's fewest arguments to its declaration's."""
        floors: dict[str, int] = {}
        for member, (fewest, _most) in declared_members:
            target = pairs.get(member)
            if target is not None:
                floors[target] = min(fewest, floors.get(target, fewest))
        if floors:
            self._overload_members[defined] = tuple(
                (member, (min(fewest, floors.get(member, fewest)), most))
                for member, (fewest, most) in self._overload_members[defined]
            )

    def _build_variants(
        self, resolved: ResolvedCall, call: CallSite | None = None
    ) -> tuple[str, ...]:
        """The callees an edge fans out to: every build variant of its target.

        A variant calling its own name is recursion inside one build, where no
        sibling compiles, so it keeps its self edge and reaches no sibling.
        Go variants live in separate files, and a call reaches only the ones
        its own file can be built with (``GoBuildVariantsMixin``).
        """
        go_variants = self._go_build_variants(resolved, call)  # type: ignore[attr-defined]
        variants = go_variants or self._variant_siblings.get(
            resolved.callee_id, (resolved.callee_id,)
        )
        return (resolved.caller_id,) if resolved.caller_id in variants else variants

    def _refuses_recursion(self, sym_id: str | None, caller_id: str, call: CallSite) -> bool:
        """Is *sym_id* the caller itself, with nothing to prove the call recursion?

        Proof is a function that alone answers to its id and can take the
        arguments. Otherwise the call may mean a twin of the id (an explicit
        interface member, a generic or trait overload) or an inherited
        overload, so an own-scope tier declines it as it always has.
        """
        if sym_id != caller_id:
            return False
        caller = self._symbols_by_id.get(caller_id)
        return (
            caller is None
            or caller.kind not in _FUNCTION_KINDS
            or caller_id in self._shared_ids
            or not _could_recurse(caller, call.argument_count)
        )

    def _narrow_overload(self, resolved: ResolvedCall, call: CallSite) -> ResolvedCall | None:
        """Move an edge on an overload set onto the member its arguments call.

        Every tier answers with the set's representative; this is the one place
        a member is chosen (``_overload_target``). Landing on the caller is
        recursion only when the arguments pick it and the site reads as a call
        to itself; a fallback onto it is no edge.
        """
        partial = self._partial_constructor(resolved.callee_id, call)
        if partial is not None:
            return replace(resolved, callee_id=partial)
        rep = self._overload_rep.get(resolved.callee_id)
        if rep is None:
            callee = self._symbols_by_id.get(resolved.callee_id)
            return None if _jvm_member_refusing(callee, call.argument_count) else resolved
        target = self._overload_target(rep, call.argument_count, call.argument_types)
        target = self._const_twin_target(target, resolved.caller_id, call)
        if target != resolved.callee_id and not self._cpp_runnable_constructors(
            ((target, None),), resolved.caller_id
        ):
            # A C++ construction already chose past a constructor it can never run.
            return resolved
        if target == resolved.caller_id and not self._picks_itself(rep, target, call):
            return None
        return resolved if target == resolved.callee_id else replace(resolved, callee_id=target)

    def _partial_constructor(self, callee_id: str, call: CallSite) -> str | None:
        """The one constructor of a C# ``partial`` type, across its files, the call's arguments take.

        Each file's constructors form their own overload set, so the set the
        tiers landed in may lack the one ``new T(..)`` means. None when the
        callee is no such constructor or the arguments do not single one out.
        """
        callee = self._symbols_by_id.get(callee_id)
        if callee is None or callee.language != "csharp" or callee.name != callee.parent_name:
            return None
        fragments = self._partial_fragments.get((self._symbol_paths_by_id[callee_id], callee.name))
        if not fragments or len(fragments) < 2:
            return None
        members = [
            member
            for fragment in fragments
            if (ctor := self._file_methods.get(fragment, {}).get((callee.name, callee.name)))
            for member in self._overload_members.get(self._overload_rep.get(ctor, ctor))
            or [(ctor, signature_parameter_range(self._symbols_by_id[ctor].signature or "", "csharp"))]
        ]
        found = self._deciding_members(members, call.argument_count, call.argument_types)
        return found[0] if len(found) == 1 else None

    def _picks_itself(self, rep: str, caller_id: str, call: CallSite) -> bool:
        """Do the arguments pick the caller from its own set, at a site that reads as recursion?"""
        if caller_id != self._pick_overload(rep, call.argument_count, call.argument_types):
            return False
        if self._refuses_recursion(caller_id, caller_id, call):
            return False
        return self._site_shows_recursion(call)

    def _pick_overload(
        self, rep: str, argument_count: int | None, argument_types: _ArgumentTypes = None
    ) -> str | None:
        """The one member of *rep*'s set a call with *argument_count* arguments means.

        Asked in the order the languages apply: a member of exactly that arity,
        then one whose defaults admit the count (Java's first phase, C#'s normal
        form), then one whose varargs or ``params`` expand to it. The first
        phase with any candidate decides, and two candidates there are a tie.
        """
        found = self._deciding_overloads(rep, argument_count, argument_types)
        return found[0] if len(found) == 1 else None

    def _overload_target(
        self, rep: str, argument_count: int | None, argument_types: _ArgumentTypes = None
    ) -> str:
        """The member of *rep*'s set a call lands on.

        The member ``_pick_overload`` names, else the representative when the
        count cannot choose: it is unknown (a method reference), no member admits it, or a member's range is unknown, since
        that member may admit it too. A tie keeps the representative when it
        is one of the tied members. A tie among others takes the first of them in declaration
        order, the order the overload index records: ``charset(x)`` over
        ``charset()``, ``charset(String)`` and ``charset(Charset)`` never means
        the no-argument representative, but it does mean the set, which dead
        code judges as one unit and a constructor set needs for any inbound
        edge at all.
        """
        found = self._deciding_overloads(rep, argument_count, argument_types)
        if len(found) == 1:
            return found[0]
        tied = self._tied_without_representative(rep, found)
        return tied[0] if tied else rep

    def _tied_without_representative(self, rep: str, found: list[str]) -> list[str]:
        """*found* when it is a tie the representative is not in."""
        if len(found) > 1 and rep not in found:
            return found
        return []

    def _deciding_overloads(
        self, rep: str, argument_count: int | None, argument_types: _ArgumentTypes = None
    ) -> list[str]:
        """The members of the first phase with any candidate for *argument_count*.

        A tie there is broken by *argument_types* when the typed arguments
        fit exactly one member's parameters (``value(true)`` over ``value(String)``).
        """
        if rep in self._unranged_overload_sets:
            return []
        return self._deciding_members(self._overload_members.get(rep, ()), argument_count, argument_types)

    def _deciding_members(
        self,
        members: Iterable[tuple[str, tuple[int, int | None] | None]],
        argument_count: int | None,
        argument_types: _ArgumentTypes = None,
    ) -> list[str]:
        """``_deciding_overloads`` over *members*, ``(id, admitted count range)`` pairs.

        A member whose range is unread may take any count, so none is chosen.
        """
        members = list(members)
        if argument_count is None or any(admitted is None for _, admitted in members):
            return []
        members = [
            (member, admitted)
            for member, admitted in members
            if not _refuses_without_va_list(
                self._symbols_by_id[member], argument_count, argument_types
            )
        ]
        phases: dict[int, list[str]] = defaultdict(list)
        for member, admitted in members:
            phase = _overload_phase(admitted, argument_count)
            if phase is not None:
                phases[phase].append(member)
        phase = min(phases, default=None)
        found = phases[phase] if phases else []
        return self._typed_tie_break(found, argument_types, expanded=phase == 2)

    def _typed_tie_break(
        self, found: list[str], argument_types: _ArgumentTypes, *, expanded: bool
    ) -> list[str]:
        """*found* narrowed to the one member its typed arguments fit closest, if one does."""
        if len(found) < 2 or not argument_types:
            return found
        language = self._symbols_by_id[found[0]].language
        if language == "cpp":
            # Past the declared parameters a varargs call is not ranked.
            return found if expanded else self._cpp_typed_takers(found, argument_types)
        if language != "apex":
            # A caller in another language: its types are not spelled as the callee's.
            return found
        typed = [(m, erased_parameter_types(self._symbols_by_id[m])) for m in found]
        closest = _exact_apex_fit(typed, argument_types, self._folded_type_names())
        return found if closest is None else [closest]

    def _folded_type_names(self) -> frozenset[str]:
        """The repository's Apex type names, lowercased, built once."""
        if self._folded_types is None:
            self._folded_types = frozenset(
                symbol.name.lower()
                for symbol in self._symbols_by_id.values()
                if symbol.language == "apex" and symbol.kind in _TYPE_KINDS
            )
        return self._folded_types

    def _typed_arguments(self, file_path: str, call: CallSite) -> CallSite:
        """*call* with each named argument's declared type beside its literals' types.

        So ``f(start, n)`` is judged as ``f(1L, 2)`` is, in Apex and C++. Asked
        only of a call to a name an overload set carries.
        """
        language = self._language_of(file_path)
        if language == "cpp":
            # A class with one constructor or none: an implicit copy may still be what runs.
            names_type = call.target_name in self._cpp_repo_type_names()
            if names_type and call.argument_types == ():
                return call  # ``T<int>(x)`` names the class, whatever it is given.
            if names_type or call.target_name in self._overloaded_names:
                return replace(call, argument_types=self._cpp_arguments(file_path, call))
            return call
        if call.target_name not in self._overloaded_names:
            return call
        names = call.argument_names
        if not names:
            return call
        caller_id = call.caller_symbol_id or ""
        literals = call.argument_types or (None,) * len(names)
        types = tuple(
            literal
            or (self._argument_type(file_path, caller_id, name) if name else None)
            for literal, name in zip(literals, names, strict=True)
        )
        return replace(call, argument_types=types if any(types) else None)

    def _cpp_va_list_names(self, file_path: str, caller_id: str) -> frozenset[str]:
        """The names *caller_id* declares ``va_list``, parameters included (``va_list ap, aq;``).

        Ceiling: a field or a ``typedef`` of ``va_list`` is not read.
        """
        key = (file_path, caller_id)
        found = self._cpp_va_lists.get(key)
        if found is None:
            start, end = self._spans_for(file_path).get(caller_id, (1, 0))
            body = "\n".join(self._text_of(file_path).splitlines()[start - 1 : end])
            found = frozenset(
                name
                for declarators in _VA_LIST_DECLARATION.findall(body)
                for name in _declarator_names(declarators)
            )
            self._cpp_va_lists[key] = found
        return found

    def _argument_type(self, file_path: str, caller_id: str, name: str) -> str | None:
        """Argument *name*'s declared type, spelled as an overload id spells a parameter.

        Read as a receiver's is, except that a local of a builtin type stands
        (a receiver yields it to a field) and a field stands only where the
        body declares *name* with no type the scan reads: a wrong type here
        picks a wrong member, and nothing later checks it.
        """
        language = self._language_of(file_path) or ""
        _, body_types = self._typing_scope(file_path, caller_id, language, name)
        if name in body_types:
            type_name = body_types[name]
        else:
            type_name, scope, _ = self._receiver_type_and_scope(
                file_path, caller_id, language, name
            )
            if scope == "field" and self._declares_name(file_path, caller_id, name):
                return None
        if type_name is None or "::" in type_name:
            return None
        return erased_type(external_type_name(type_name) or type_name)

    def _overload_sibling_call(self, call: CallSite) -> ResolvedCall | None:
        """An overload calling another member of its own set, ``f(a)`` inside ``f(a, b)``.

        The tiers answer such a call with the set's representative, which is
        refused as recursion when the caller is that representative itself.
        The caller itself is left to the tiers, which judge its site.
        """
        caller_id = call.caller_symbol_id or ""
        rep = self._overload_rep.get(caller_id)
        if rep is None or call.receiver_name not in (None, "this", "self"):
            return None
        if self._symbols_by_id[caller_id].name != call.target_name:
            return None
        target = self._pick_overload(rep, call.argument_count, call.argument_types)
        if target is None or target == caller_id:
            return None
        return ResolvedCall(caller_id, target, 0.95, call.line, "same_file")
