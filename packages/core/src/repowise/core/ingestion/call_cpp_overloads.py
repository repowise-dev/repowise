"""C++ overload choice by argument type, mixed into ``CallResolver``.

The overload phases choose by argument count. Among members that tie there,
C++ prefers the one whose parameters the arguments reach by the better
implicit conversion: an exact match over a promotion (``char`` to ``int``,
``float`` to ``double``), a promotion over a standard conversion (any other
arithmetic pair, a pointer to ``void*`` or ``bool``, ``nullptr`` to a
pointer), and any of those over a user-defined conversion. A temporary binds
an rvalue reference over an lvalue one, a named value cannot bind an rvalue
reference at all, and with conversions equal a function beats a template.

Only arguments whose type is read count. A literal types itself; a named
local, parameter or field, ``this``, ``*this``, ``&x`` and ``x.f`` / ``x->f``
are typed from their declarations. Two members are ranked only on arguments
both are judged on; an argument one of them cannot judge must meet the same
parameter type in both, or the pair is not ranked. A tie that remains keeps
the phases' answer. A name that is neither a builtin nor a repository type
is judged only against its own spelling, since it may name the type it is
compared with. A repository alias every declaration of its name spells alike
(``using Vec3Arg = const Vec3;``) is read as the type it stands for, in
parameters and arguments both.

An argument the parser leaves unread is read off the call's source text when
its shape gives its type: a construction ``T(..)`` or ``T{..}`` is a ``T``
temporary, an element ``a[i]`` of an array or pointer ``a`` is a named ``T``,
and a call ``f(..)``, ``A::f(..)``, ``x.f(..)`` whose every candidate returns
one repository class by value gives a temporary of that class.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from .call_cpp_constructions import _TYPEDEF, _USING_ALIAS
from .call_overload_selection import _parameter_names
from .call_receiver_typing._shared import _FUNCTION_KINDS, _TYPE_KINDS
from .models import CPP_EXPRESSION, CPP_NOT_VA_LIST, CPP_TEMPORARY, CallSite, Symbol
from .return_types import signature_parameters
from .symbol_identity import erased_type, outer_scope
from .type_names import bare_type_name

# Spellings one type has, as ``erased_type`` writes them, folded to one. The
# exact-width integers are these types on every data model C++ targets; the
# 64-bit ones and ``size_t`` are not, so they stay apart.
_CPP_CANONICAL = {
    "unsigned": "unsigned_int",
    "signed": "int",
    "signed_int": "int",
    "short_int": "short",
    "signed_short": "short",
    "signed_short_int": "short",
    "unsigned_short_int": "unsigned_short",
    "long_int": "long",
    "signed_long": "long",
    "unsigned_long_int": "unsigned_long",
    "long_long_int": "long_long",
    "unsigned_long_long_int": "unsigned_long_long",
    "int8_t": "signed_char",
    "uint8_t": "unsigned_char",
    "int16_t": "short",
    "uint16_t": "unsigned_short",
    "int32_t": "int",
    "uint32_t": "unsigned_int",
}

# Types an integral promotion takes to ``int``.
_CPP_PROMOTED_TO_INT = frozenset(
    {
        "bool",
        "char",
        "signed_char",
        "unsigned_char",
        "short",
        "unsigned_short",
        "wchar_t",
        "char8_t",
        "char16_t",
    }
)

_CPP_ARITHMETIC = _CPP_PROMOTED_TO_INT | frozenset(
    {
        "char32_t",
        "int",
        "unsigned_int",
        "long",
        "unsigned_long",
        "long_long",
        "unsigned_long_long",
        "float",
        "double",
        "long_double",
        "int64_t",
        "uint64_t",
        "size_t",
        "ssize_t",
        "ptrdiff_t",
        "intptr_t",
        "uintptr_t",
        "intmax_t",
        "uintmax_t",
    }
)

# A member's own template parameters, from ``template <class T, typename... U>``.
_TEMPLATE_PARAMETER = re.compile(r"\b(?:class|typename)\s*(?:\.\.\.\s*)?([A-Za-z_]\w*)")

# A declaration's head: specifiers, then ``const unsigned int``, ``ns::W<T>``.
_HEAD = (
    r"(?<![\w.>:])(?:(?:static|constexpr|inline|thread_local|register|mutable|extern)\s+)*"
    r"(?P<type>(?:(?:const|volatile|unsigned|signed|short|long|struct|class|enum|typename)\s+)*"
    r"(?:[A-Za-z_]\w*\s*::\s*)*[A-Za-z_]\w*(?:\s*<(?:[^<>]|<[^<>]*>)*>)?"
    r"(?:\s+(?:const|volatile|int|long|short|char|double)\b)*)"
)
_MARKS = r"\s*(?:[*&]\s*)+(?:const\s+)?|\s+"
# One more declarator of a list: ``, *b = 0``; an initializer holding a call is not read.
_DECLARATOR = r"\s*(?:\[[^\]]*\]\s*)?(?:=[^,;(){{}}]*)?"

# ``T x``, ``const unsigned int* const x``, ``ns::W<T>& x`` ending on ``=;,){[(:``.
_DECLARED = _HEAD + rf"(?P<marks>{_MARKS}){{name}}\s*(?P<closer>[=;,){{{{\[(:])"

# A later declarator of ``T a, *b;``: its own marks and *name*.
_LATER_DECLARED = (
    _HEAD
    + rf"(?:{_MARKS})[A-Za-z_]\w*{_DECLARATOR}(?:,\s*(?:[*&]\s*)*[A-Za-z_]\w*{_DECLARATOR})*"
    + r",\s*(?P<marks>(?:[*&]\s*)*){name}\s*(?P<closer>[=;,\[])"
)

# A structured binding declaring *name*: ``auto& [a, name] =``.
_BINDING = r"\bauto\s*&{{0,2}}\s*\[[^\]]*\b{name}\b[^\]]*\]"

# The spelling of a declaration whose type is not read.
_UNREAD = "?"

# Leads an argument type whose value, or pointee, is ``const`` (``const char*``).
_CONST = "const "
_CONST_PARAMETER = re.compile(r"\bconst\b")

_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)

# Words that open a statement, never a declaration's type.
_NOT_TYPES = frozenset(
    {
        "return",
        "delete",
        "new",
        "throw",
        "case",
        "goto",
        "else",
        "do",
        "using",
        "typedef",
        "operator",
        "sizeof",
        "co_return",
        "co_yield",
        "co_await",
        "template",
        "namespace",
        "public",
        "private",
        "protected",
        "friend",
        "virtual",
        "auto",
        "decltype",
        "explicit",
    }
)

# ``this``, ``*this``, ``&x``, ``x.f``, ``x->f``, ``&x->f``, ``this->f``.
_EXPRESSION = re.compile(r"(?P<amp>&)?(?P<star>\*)?(?P<head>\w+)(?:(?P<op>\.|->)(?P<field>\w+))?")

# What may stand between a call's name and its argument list: template
# arguments, and the variable of ``T v(..)``.
_BEFORE_ARGUMENTS = re.compile(rb"\s*(?:<[^;{}()]*>)?\s*(?:[A-Za-z_]\w*\s*)?[({]")
# An argument list longer than this is not read.
_ARGUMENTS_SCAN = 4096
_ARGUMENT_COMMENT = re.compile(rb"//[^\n]*|/\*.*?\*/", re.S)
# What splitting an argument list reads: brackets and commas, quoted literals skipped whole.
_ARGUMENT_TOKENS = re.compile(rb'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[()\[\]{},]')
# ``f``, ``A::f``, ``x.f``, ``x->f``, ``this->f``: what one call in an argument names.
_CALLEE = re.compile(
    r"(?:(?P<receiver>\w+)\s*(?P<op>\.|->)\s*)?(?P<scope>(?:[A-Za-z_]\w*\s*::\s*)*)"
    r"(?P<name>[A-Za-z_]\w*)"
)
# ``a[i]``, ``x.f[i]``, ``x->f[i]``: the subscripted value.
_SUBSCRIPTED = re.compile(r"(?P<base>\w+(?:(?:\.|->)\w+)?)\s*\[")
# Aliases followed this many hops into one another.
_ALIAS_HOPS = 4
_WORD = re.compile(r"(?<![\w:.])[A-Za-z_]\w*")


class _Fit(NamedTuple):
    """How one argument reaches one parameter; lower is better, None unjudged.

    *deduced* marks a parameter spelled as the member's own template
    parameter, whose type the call itself sets.
    """

    viable: bool
    rank: int | None
    binding: int | None
    deduced: bool = False


class _Templates(NamedTuple):
    """A member's own template parameter names, and its class template's."""

    own: frozenset[str]
    enclosing: frozenset[str]


def _canonical(type_name: str) -> str:
    base = type_name.rstrip("*&")
    return _CPP_CANONICAL.get(base, base) + type_name[len(base) :]


def _reference(parameter: str) -> str:
    """``&&``, ``&`` or ``""``: how *parameter* binds its argument."""
    return parameter[len(parameter.rstrip("&")) :]


def _cpp_type_rank(parameter: str, argument: str, known: frozenset[str]) -> int | None:
    """How *argument*'s type reaches *parameter*'s, references dropped: 0 exact,
    1 promoted, 2 by a standard conversion, 3 otherwise; None when not judged.

    *known* says which names are repository types: two different ones are
    different types, while an alias may be either.
    """
    p, a = _canonical(parameter.rstrip("&")), _canonical(argument.rstrip("&"))
    if p == a:
        return 0
    if a == "nullptr_t":
        return 2 if p.endswith("*") else None
    if p in _CPP_ARITHMETIC and a in _CPP_ARITHMETIC:
        promoted = (a in _CPP_PROMOTED_TO_INT and p == "int") or (a, p) == ("float", "double")
        return 1 if promoted else 2
    if a.endswith("*") and p in ("void*", "bool"):
        return 2
    return _distinct_type_rank(p, a, known)


def _distinct_type_rank(p: str, a: str, known: frozenset[str]) -> int | None:
    """``_cpp_type_rank`` past the standard conversions: 3 for two known types, else None."""
    if not (_is_known(p, known) and _is_known(a, known)):
        return None
    if p.endswith("*") and a.endswith("*") and p.count("*") == a.count("*") == 1:
        # A class pointer may reach a base class's by a standard conversion.
        return 3 if p.rstrip("*") in _CPP_ARITHMETIC or a.rstrip("*") in _CPP_ARITHMETIC else None
    return 3


def _is_known(type_name: str, known: frozenset[str]) -> bool:
    held = type_name.rstrip("*")
    return held in _CPP_ARITHMETIC or held in known


def _cpp_fit(
    parameter: str, written: str, argument: str | None, template: _Templates, known: frozenset[str]
) -> _Fit:
    """How *argument* (a type, ``T&`` for a named value, or a mark) reaches *parameter*.

    *parameter* is erased; *written*, the parameter as declared, says whether
    it is ``const``. A parameter spelled as one of the member's own template
    parameters takes any argument exactly, as deduction makes it, except
    ``T&&``: a forwarding reference, whose fit turns on the argument's
    constness, is unjudged. A parameter of the class template is a type the
    call does not show.
    """
    reference = _reference(parameter)
    base = parameter.rstrip("&")
    held = base.rstrip("*")
    deduced = held in template.own
    if argument is None or argument == CPP_NOT_VA_LIST:
        return _Fit(True, None, None, deduced)
    if deduced and reference == "&&":
        return _Fit(True, None, None, True)
    constant = argument.startswith(_CONST)
    argument = argument.removeprefix(_CONST)
    named = argument.endswith("&")
    if deduced:
        rank = _deduced_rank(base, argument)
    elif held in template.enclosing or argument == CPP_TEMPORARY:
        rank = None
    else:
        rank = _cpp_type_rank(base, argument, known)
    held_by = "own" if deduced else "enclosing" if held in template.enclosing else ""
    viable = _binds(reference, base, written, named, constant, rank, held_by)
    binding = 0 if named or reference != "&" else 1
    return _Fit(viable, rank, binding, deduced)


def _deduced_rank(base: str, argument: str) -> int | None:
    """The rank of a parameter spelled as the member's own template parameter: exact when deduced."""
    if not base.endswith("*"):
        return 0
    if argument == CPP_TEMPORARY:
        return None
    return 0 if argument.rstrip("&").endswith("*") else 3


def _binds(
    reference: str,
    base: str,
    written: str,
    named: bool,
    constant: bool,
    rank: int | None,
    held_by: str,
) -> bool:
    """Can the argument bind the parameter, *written* as declared, at all?

    A non-``const`` ``T&`` takes only a non-``const`` named value of its own
    type, a ``T&&`` a temporary (a converted value is one), and a pointer to
    non-``const`` no pointer to ``const``. A parameter *held_by* the member's
    ``own`` template deduces any ``const``; one of the ``enclosing`` class
    template is taken to be the named value's own type.
    """
    text = written.partition("=")[0]
    pointee_const = _CONST_PARAMETER.search(text.split("*")[0]) is not None
    # A reference is to const when what it names is: ``const T&``, ``T* const&``.
    named_part = text.rsplit("*", 1)[-1] if base.endswith("*") else text
    reference_const = _CONST_PARAMETER.search(named_part) is not None
    if held_by != "own" and base.endswith("*") and constant and not pointee_const:
        return False
    if reference == "&" and not reference_const:
        own_type = held_by == "own" or (not constant and rank in (0, None, 3))
        return named and own_type
    if reference == "&&" and named:
        return rank in (1, 2, 3) and held_by != "enclosing"
    return True


def _compare(mine: _Fit, theirs: _Fit, p_mine: str, p_theirs: str) -> int | None:
    """-1 when *mine* fits better, 1 when *theirs* does, 0 alike, None when not comparable."""
    if mine.viable != theirs.viable:
        return -1 if mine.viable else 1
    if mine.rank is None or theirs.rank is None:
        verdict = _compare_unjudged(mine, theirs, p_mine, p_theirs)
        if verdict != 0:
            return verdict
    elif mine.rank != theirs.rank:
        return -1 if mine.rank < theirs.rank else 1
    if mine.binding is None or theirs.binding is None:
        return 0 if _reference(p_mine) == _reference(p_theirs) else None
    return (mine.binding > theirs.binding) - (mine.binding < theirs.binding)


def _compare_unjudged(mine: _Fit, theirs: _Fit, p_mine: str, p_theirs: str) -> int | None:
    """``_compare`` where a type is not judged: 0 sends it on to the binding."""
    # A type not judged, if it were the argument's too, would make the two
    # members one signature; a deduced one may still become it.
    if _spelled(mine) and not theirs.deduced:
        return -1
    if _spelled(theirs) and not mine.deduced:
        return 1
    return 0 if _canonical(p_mine.rstrip("&")) == _canonical(p_theirs.rstrip("&")) else None


def _spelled(fit: _Fit) -> bool:
    """Is *fit* the argument's own type, by spelling rather than by deduction?"""
    return fit.rank == 0 and not fit.deduced


class _Member(NamedTuple):
    parameters: list[str]
    fits: list[_Fit]
    template: bool


def _better(mine: _Member, theirs: _Member) -> bool:
    """Is *mine* the better overload: no argument fits worse, and one fits better or *theirs* is a template?"""
    verdicts = [
        _compare(a, b, pa, pb)
        for a, b, pa, pb in zip(
            mine.fits, theirs.fits, mine.parameters, theirs.parameters, strict=False
        )
    ]
    if None in verdicts or 1 in verdicts:
        return False
    return -1 in verdicts or (theirs.template and not mine.template)


class CppOverloadTypesMixin:
    """C++ argument typing and the conversion ranking among tied overloads."""

    def _cpp_typed_takers(
        self, found: list[str], argument_types: tuple[str | None, ...]
    ) -> list[str]:
        """*found* narrowed to the members no other one beats on argument conversions.

        Unchanged when none is beaten; what remains may still tie.
        """
        known = self._cpp_repo_type_names()
        members = {}
        for member in found:
            symbol = self._symbols_by_id[member]
            own = frozenset(_TEMPLATE_PARAMETER.findall(symbol.template_parameters or ""))
            template = _Templates(own, self._cpp_template_parameters(outer_scope(member)))
            shadowed = own | template.enclosing
            written = [
                self._cpp_unaliased(p, shadowed)
                for p in signature_parameters(symbol.signature or "") or []
            ]
            parameters = [erased_type(p) for p in written]
            fits = [
                _cpp_fit(p, w, a, template, known)
                for p, w, a in zip(parameters, written, argument_types, strict=False)
            ]
            members[member] = _Member(parameters, fits, bool(symbol.template_parameters))
        best = [
            member
            for member in found
            if not any(_better(members[o], members[member]) for o in found if o != member)
        ]
        return best if best and len(best) < len(found) else found

    def _cpp_repo_type_names(self) -> frozenset[str]:
        """The names the repository declares C++ classes, structs and enums by, and no alias by."""
        names = getattr(self, "_cpp_type_names", None)
        if names is None:
            types, aliases = set(), set()
            for symbol in self._symbols_by_id.values():
                if symbol.language == "cpp":
                    if symbol.kind in _TYPE_KINDS:
                        types.add(symbol.name)
                    elif symbol.kind == "type_alias":
                        aliases.add(symbol.name)
            names = self._cpp_type_names = frozenset(types - aliases)
        return names

    def _cpp_arguments(self, file_path: str, call: CallSite) -> tuple[str | None, ...] | None:
        """Each argument's type (``T&`` for a named value), a mark, or None when unread.

        A ``va_list`` local is ``va_list``; a name the caller declares with a
        type the scan cannot read is ``CPP_NOT_VA_LIST``.
        """
        marks = call.argument_types or ()
        names = call.argument_names or ()
        count = max(len(marks), len(names), call.argument_count or 0)
        caller_id = call.caller_symbol_id or ""
        texts: list[str] = []
        types = []
        for index in range(count):
            name = names[index] if index < len(names) else None
            mark = marks[index] if index < len(marks) else None
            if not name and mark in (None, CPP_NOT_VA_LIST):
                if not texts:
                    texts = self._cpp_argument_texts(file_path, call) or [""] * count
                mark = self._cpp_text_argument(file_path, caller_id, texts[index]) or mark
            else:
                mark = self._cpp_marked_argument(file_path, caller_id, name, mark)
            types.append(self._cpp_unaliased_argument(mark) if mark else mark)
        return tuple(types) if any(types) else None

    def _cpp_marked_argument(
        self, file_path: str, caller_id: str, name: str | None, mark: str | None
    ) -> str | None:
        """The type of a named argument, or of one the parser marked for the resolver."""
        if name:
            return self._cpp_named_argument(file_path, caller_id, name)
        if mark and mark.startswith(CPP_EXPRESSION):
            return self._cpp_expression_type(file_path, caller_id, mark[len(CPP_EXPRESSION) :])
        return mark

    def _cpp_alias_types(self) -> dict[str, str]:
        """``{alias name: the type it stands for, as written}`` for the C++ aliases read through.

        Every declaration of the name must write one target, a builtin or a
        repository class (through at most a few other such aliases), with no
        template arguments; a name a type also takes is left alone.
        """
        found = getattr(self, "_cpp_aliases_read", None)
        if found is None:
            written = self._cpp_alias_spellings()
            known = self._cpp_repo_type_names() | _CPP_ARITHMETIC
            found = {
                name: target
                for name in written
                if _canonical(erased_type(target := _followed(name, written)).rstrip("*&")) in known
            }
            self._cpp_aliases_read = found
        return found

    def _cpp_alias_spellings(self) -> dict[str, str]:
        """``{alias name: target}`` for the C++ aliases every declaration of which writes one plain target."""
        targets: dict[str, set[str]] = {}
        for symbol in self._symbols_by_id.values():
            if symbol.language == "cpp" and symbol.kind == "type_alias":
                targets.setdefault(symbol.name, set()).add(self._cpp_alias_written(symbol) or "")
        return {
            name: target
            for name, spelled in targets.items()
            if len(spelled) == 1
            and (target := next(iter(spelled)))
            and not any(mark in target for mark in "<*")
            and _plain_target(target)
            and not self._declared_types_named(name)
        }

    def _cpp_alias_written(self, alias: Symbol) -> str | None:
        """The type *alias* stands for, as its ``using`` or ``typedef`` writes it."""
        path = self._symbol_paths_by_id.get(alias.id)
        text = " ".join(self._lines_of(path)[alias.start_line - 1 : alias.end_line]) if path else ""
        for pattern in (_USING_ALIAS, _TYPEDEF):
            for match in pattern.finditer(text):
                if match.group("name") == alias.name:
                    return " ".join(match.group("target").split())
        return None

    def _cpp_unaliased(self, written: str, shadowed: frozenset[str] = frozenset()) -> str:
        """The declaration *written* with its type's alias, if one is read through, replaced.

        A name in *shadowed* (a template parameter in scope) is not the alias.
        """
        aliases = self._cpp_alias_types()
        if not aliases:
            return written
        return _unalias_head(written, {k: v for k, v in aliases.items() if k not in shadowed})

    def _cpp_unaliased_argument(self, argument: str) -> str:
        """An argument type (``_cpp_arguments``) whose type is an alias read as its target."""
        rest = argument.removeprefix(_CONST)
        base = rest.rstrip("*&")
        target = self._cpp_alias_types().get(base)
        if target is None:
            return argument
        constant = argument.startswith(_CONST) or _CONST_PARAMETER.search(target) is not None
        return (_CONST if constant else "") + erased_type(target).rstrip("&") + rest[len(base) :]

    def _cpp_argument_texts(self, file_path: str, call: CallSite) -> list[str] | None:
        """Each argument of *call* as written, or None when its list cannot be read whole."""
        if not call.start_byte or not call.argument_count:
            return None
        data = self._cpp_bytes_of(file_path)
        name = call.target_name.encode("utf-8")
        start = call.start_byte
        if data[start : start + len(name)] != name:
            return None
        # Comments blanked in place first, so none can close or split the list.
        window = _ARGUMENT_COMMENT.sub(
            lambda m: b" " * len(m[0]), data[start + len(name) : start + _ARGUMENTS_SCAN]
        )
        head = _BEFORE_ARGUMENTS.match(window)
        parts = _split_arguments(window, head.end() - 1) if head else None
        if parts is None or len(parts) != call.argument_count:
            return None
        return [" ".join(part.decode("utf-8", "replace").split()) for part in parts]

    def _cpp_text_argument(self, file_path: str, caller_id: str, text: str) -> str | None:
        """The type of an argument written *text*: an element, a construction or a call's result."""
        if text.endswith("]"):
            return self._cpp_element_type(file_path, caller_id, text)
        called = _one_call(text)
        if called is None:
            return None
        parts, count = called
        name, scope, receiver = parts["name"], parts["scope"], parts["receiver"]
        if receiver:
            owner = self._cpp_receiver_class(file_path, caller_id, receiver, parts["op"])
            candidates = self._cpp_methods_named(owner, name)
        elif not scope and self._cpp_value_type(file_path, caller_id, name) is not None:
            return None
        else:
            built = self._cpp_built_type(name)
            if built is not None:
                return built
            if scope:
                candidates = self._cpp_methods_named(bare_type_name(scope.rstrip(": ")), name)
            else:
                candidates = self._cpp_bare_callees(caller_id, name)
        returned = {self._cpp_chain_return_class(sym, count) for sym in candidates}
        heads = {self._cpp_value_return(sym) for sym in candidates}
        if len(returned) != 1 or None in returned or heads != {True}:
            return None
        return returned.pop()

    def _cpp_value_return(self, sym_id: str) -> bool:
        """Does *sym_id*'s head, as written before its name, return by value?

        The returned class is read with ``*``, ``&`` and ``const`` dropped, so
        only a plain value is that class, as a temporary.
        Ceiling: a head split over lines is read on the name's line only.
        """
        symbol = self._symbols_by_id[sym_id]
        path = self._symbol_paths_by_id.get(sym_id)
        lines = self._lines_of(path) if path else []
        line = lines[symbol.start_line - 1] if 0 < symbol.start_line <= len(lines) else ""
        head, found, _ = line.partition(f"{symbol.name}(")
        return (
            bool(found) and not any(mark in head for mark in "*&") and "const" not in head.split()
        )

    def _cpp_methods_named(self, owner: str | None, name: str) -> list[str]:
        return [sym for _, sym in self._global_methods.get((owner, name), ())] if owner else []

    def _cpp_built_type(self, name: str) -> str | None:
        """``T`` for a construction ``T(..)`` of the one repository class *name*, or an alias of one."""
        target = self._cpp_alias_types().get(name)
        if target is not None:
            held = erased_type(target).rstrip("&")
            return held if _canonical(held) in self._cpp_repo_type_names() else None
        identities = {identity for _, identity, _ in self._declared_types_named(name)}
        if len(identities) != 1:
            return None
        type_id, arity = identities.pop()
        if arity != "0" or self._symbols_by_id[type_id].kind not in ("class", "struct"):
            return None
        functions = self._global_symbols.get(name, ())
        if any(self._symbols_by_id[f].kind == "function" for f in functions):
            return None
        return name

    def _cpp_bare_callees(self, caller_id: str, name: str) -> list[str]:
        """The members of the caller's class a bare call *name* may mean, else the free functions.

        Name lookup finds a member first. Ceiling: a member a base class
        declares is not looked for, so the free functions answer instead.
        """
        caller = self._symbols_by_id.get(caller_id)
        if caller is not None and caller.parent_name:
            members = self._cpp_methods_named(bare_type_name(caller.parent_name), name)
            if members:
                return members
        return [
            sym
            for sym in self._global_symbols.get(name, ())
            if self._symbols_by_id[sym].kind == "function"
            and self._symbols_by_id[sym].language == "cpp"
        ]

    def _cpp_receiver_class(
        self, file_path: str, caller_id: str, receiver: str, op: str
    ) -> str | None:
        """The bare class name of *receiver* in ``receiver.f()`` or ``receiver->f()``."""
        if receiver == "this":
            caller = self._symbols_by_id.get(caller_id)
            return bare_type_name(caller.parent_name or "") if caller and op == "->" else None
        found = self._cpp_value_type(file_path, caller_id, receiver)
        if found is None:
            return None
        found = self._cpp_unaliased_argument(found).removeprefix(_CONST).rstrip("&")
        if found.endswith("*") != (op == "->"):
            return None
        return found.rstrip("*") or None

    def _cpp_element_type(self, file_path: str, caller_id: str, text: str) -> str | None:
        """``T&`` for ``a[i]`` where ``a`` (or ``x.a``, ``x->a``) is a ``T`` array or pointer."""
        match = _SUBSCRIPTED.match(text)
        if match is None or _closing(text, match.end() - 1) != len(text) - 1:
            return None
        found = self._cpp_expression_type(file_path, caller_id, match["base"])
        if found is None:
            return None
        held = found.rstrip("&")
        return held[:-1] + "&" if held.endswith("*") else None

    def _cpp_named_argument(self, file_path: str, caller_id: str, name: str) -> str | None:
        if name in self._cpp_va_list_names(file_path, caller_id):
            return "va_list"
        found = self._cpp_value_type(file_path, caller_id, name)
        if found is not None:
            return found
        declared = self._names_declared_by(file_path, caller_id) | _parameter_names(
            self._symbols_by_id.get(caller_id)
        )
        return CPP_NOT_VA_LIST if name in declared else None

    def _cpp_value_type(self, file_path: str, caller_id: str, name: str) -> str | None:
        """``T&``: the declared type of the local, parameter or field *name*, read as a named value.

        The caller's own declarations first; a name it does not declare is
        its class's field. Two declarations of the name in the caller (a
        shadowing block) type nothing.
        """
        key = (file_path, caller_id, name)
        cache = self._cpp_caches()
        if key not in cache:
            spellings = self._cpp_spellings_in(file_path, caller_id, name, body=True)
            if not spellings and not self._declares_name(file_path, caller_id, name):
                class_file, class_id = self._field_owner(file_path, caller_id, "cpp")
                spellings = self._cpp_spellings_in(class_file, class_id, name, body=False)
            cache[key] = _named(spellings.pop()) if len(spellings) == 1 else None
        return cache[key]

    def _cpp_caches(self) -> dict:
        """One dict for the argument reads; no two kinds of key compare equal."""
        cache = getattr(self, "_cpp_argument_reads", None)
        if cache is None:
            cache = self._cpp_argument_reads = {}
        return cache

    def _cpp_spellings_in(self, path: str, owner_id: str, name: str, *, body: bool) -> set[str]:
        """The erased types *name* is declared with in *owner_id*'s span of *path*.

        In a function (*body*), a parameter or a local at the start of a
        statement; in a class, a member outside every function body it holds.
        A declaration whose type is not read (``auto``, a lambda or ``catch``
        parameter, a structured binding) adds ``_UNREAD``, so a name it
        shadows types nothing.
        """
        cache = self._cpp_caches()
        key = (path, owner_id, name, body)
        if key in cache:
            return set(cache[key])
        text = self._cpp_scope_text(path, owner_id, body)
        signature_end = text.find("{") if body else 0
        found = {
            spelling
            for pattern in (_DECLARED, _LATER_DECLARED)
            for match in re.finditer(pattern.format(name=re.escape(name)), text)
            if (spelling := _spelling(text, match, name, body, pattern is _DECLARED, signature_end))
        }
        if body and re.search(_BINDING.format(name=re.escape(name)), text):
            found.add(_UNREAD)
        cache[key] = frozenset(found)
        return found

    def _cpp_scope_text(self, path: str, owner_id: str, body: bool) -> str:
        """*owner_id*'s span of *path* without comments; a class's without its function bodies."""
        cache = self._cpp_caches()
        key = (path, owner_id, body)
        if key not in cache:
            span = self._spans_for(path).get(owner_id)
            lines = self._lines_of(path)[span[0] - 1 : span[1]] if span else []
            if span and not body:
                for sym_id, (start, end) in self._spans_for(path).items():
                    kind = getattr(self._symbols_by_id.get(sym_id), "kind", None)
                    if kind in _FUNCTION_KINDS and span[0] <= start and end <= span[1]:
                        lines[start - span[0] : end - span[0] + 1] = [";"] * (end - start + 1)
            cache[key] = _COMMENT.sub(" ", "\n".join(lines))
        return cache[key]

    def _cpp_expression_type(self, file_path: str, caller_id: str, text: str) -> str | None:
        """The type of ``this``, ``*this``, ``&x``, ``x.f`` or ``x->f``, as ``_cpp_arguments`` spells one."""
        parts = _EXPRESSION.fullmatch(text)
        caller = self._symbols_by_id.get(caller_id)
        if parts is None or caller is None:
            return None
        head, field = parts["head"], parts["field"]
        if head == "this":
            if caller.kind not in _FUNCTION_KINDS or not caller.parent_name:
                return None
            found = f"{caller.parent_name}*" if not parts["star"] else f"{caller.parent_name}&"
            if field is not None:
                found = self._cpp_field_of(found, parts["op"], field) if not parts["star"] else None
        else:
            found = self._cpp_value_type(file_path, caller_id, head)
            if found is not None and field is not None:
                found = self._cpp_field_of(found, parts["op"], field)
        if found is None or not parts["amp"]:
            return found
        return found.rstrip("&") + "*"

    def _cpp_field_of(self, owner: str, op: str, field: str) -> str | None:
        """``F&``: field *field* of the one repository class *owner* names, through ``.`` or ``->``."""
        pointer = owner.rstrip("&").endswith("*")
        if pointer != (op == "->"):
            return None
        class_id = self._unique_type_id(owner.rstrip("&*"), "cpp")
        if class_id is None:
            return None
        spellings = self._cpp_spellings_in(
            self._symbol_paths_by_id[class_id], class_id, field, body=False
        )
        return _named(spellings.pop()) if len(spellings) == 1 else None


def _plain_target(target: str) -> bool:
    """Is *target* unqualified, or a ``std::`` builtin? Erasing a namespace equates two types."""
    if "::" not in target:
        return True
    return target.replace(" ", "").removeprefix("const").startswith("std::") and (
        _canonical(erased_type(target).rstrip("&")) in _CPP_ARITHMETIC
    )


# Words a declaration's type may open with that are no type name.
_QUALIFIERS = frozenset({"const", "volatile", "struct", "class", "union", "enum", "typename"})


def _unalias_head(written: str, aliases: dict[str, str]) -> str:
    """*written* with its type name, the first word past the qualifiers, read through *aliases*."""
    for match in _WORD.finditer(written):
        if match[0] in _QUALIFIERS:
            continue
        target = aliases.get(match[0])
        if target is None or ("&" in target and "&" in written[match.end() :]):
            # ``R&&`` with ``R = A&`` collapses to ``A&``; spliced text would read ``A&&&``.
            return written
        return written[: match.start()] + target + written[match.end() :]
    return written


def _followed(name: str, written: dict[str, str]) -> str:
    """The target of alias *name*, read through the aliases it names in turn."""
    target = written[name]
    for _ in range(_ALIAS_HOPS):
        held = _canonical(erased_type(target).rstrip("*&"))
        if held not in written or held == name:
            break
        target = _unalias_head(target, written)
    return target


def _closing(text: str, opened: int) -> int:
    """The index of the bracket closing the one at *opened* in *text*, or -1."""
    depth = 0
    for index in range(opened, len(text)):
        if text[index] in "([{":
            depth += 1
        elif text[index] in ")]}":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _one_call(text: str) -> tuple[re.Match[str], int] | None:
    """``(callee parts, argument count)`` when *text* is one call or construction, whole."""
    opened = min((i for i in (text.find("("), text.find("{")) if i > 0), default=-1)
    if opened < 0 or _closing(text, opened) != len(text) - 1:
        return None
    parts = _CALLEE.fullmatch(text[:opened].strip())
    inner = (
        _split_arguments(text.encode("utf-8"), len(text[:opened].encode("utf-8")))
        if parts
        else None
    )
    if parts is None or inner is None:
        return None
    return parts, len(inner)


def _split_arguments(data: bytes, opened: int) -> list[bytes] | None:
    """The comma-separated parts of the list opening at *opened*, or None when it does not close.

    Brackets and quoted literals are skipped; a ``<`` is not, so a template
    argument list with a comma splits, and the count check refuses it.
    """
    if data[opened : opened + 1] not in (b"(", b"{"):
        return None
    depth, start, parts = 0, opened + 1, []
    end = min(len(data), opened + _ARGUMENTS_SCAN)
    for token in _ARGUMENT_TOKENS.finditer(data, opened, end):
        char = token.group()
        if char in (b"(", b"[", b"{"):
            depth += 1
        elif char in (b")", b"]", b"}"):
            depth -= 1
            if depth == 0:
                parts.append(data[start : token.start()].strip())
                return parts if parts != [b""] else []
        elif char == b"," and depth == 1:
            parts.append(data[start : token.start()].strip())
            start = token.end()
    return None


def _named(erased: str) -> str | None:
    """*erased* read as a named value, an lvalue: ``T&``. ``auto`` and the like type nothing."""
    if not erased or erased == _UNREAD or erased.split("_")[0] in _NOT_TYPES:
        return None
    return erased.rstrip("&") + "&"


def _spelling(
    text: str, match: re.Match[str], name: str, body: bool, parameter: bool, signature_end: int
) -> str | None:
    """The erased type *match* declares *name* with, ``_UNREAD``, or None when it declares nothing."""
    head = match.group("type").split()[0]
    if head in _NOT_TYPES:
        return _UNREAD if head == "auto" else None
    closer = match.group("closer")
    if (body or closer != "(") and _opens_declaration(text, match, signature_end, parameter):
        erased = erased_type(f"{match.group('type')}{match.group('marks')} {name}")
        # ``const T x`` and ``const T* x``: the value, or what it points at, is const.
        constant = _CONST_PARAMETER.search(match.group("type")) is not None
        return (_CONST if constant else "") + erased + ("*" if closer == "[" else "")
    # A lambda or ``catch`` parameter in the body: declared, with its type not read.
    return _UNREAD if body and parameter and _in_lambda_or_catch(text, match.start()) else None


def _in_lambda_or_catch(text: str, at: int) -> bool:
    """Is offset *at* inside the parameter list of a lambda (``[..](``) or a ``catch (``?"""
    depth = 0
    for index in range(at - 1, -1, -1):
        char = text[index]
        if char in ";{}":
            return False
        if char == ")":
            depth += 1
        elif char == "(":
            if depth == 0:
                return text[:index].rstrip().endswith(("]", "catch"))
            depth -= 1
    return False


def _opens_declaration(
    text: str, match: re.Match[str], signature_end: int, parameter: bool
) -> bool:
    """Does *match* start a declaration: a statement, or a *parameter* in the signature?"""
    before = text[: match.start()].rstrip()
    last = before[-1:]
    if last in ("", ";", "{", "}") or before.endswith(("public:", "private:", "protected:")):
        return True
    if not parameter:
        return False
    in_signature = signature_end < 0 or match.start() < signature_end
    if last in ("(", ",") and in_signature:
        return match.group("closer") != "("
    return last == "(" and before[:-1].rstrip().endswith("for")
