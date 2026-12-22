"""Closure parameters typed from the call they are handed to."""

from __future__ import annotations

import re
from typing import NamedTuple

from ..languages.receiver_types import (
    _CSHARP_IDENT,
    CSharpLambda,
    DartCallback,
    RangeClause,
    _split_csharp_list,
    callbacks_binding,
    callbacks_in_span,
    csharp_lambdas_binding,
    csharp_lambdas_in_span,
    range_element_types,
    scan_csharp_lambdas,
    scan_dart_callbacks,
    types_in_span,
)
from ..symbol_identity import file_of_symbol, make_symbol_id
from ._shared import _SOURCE_CACHE_FILES, _store_capped


class _TypedCallback(NamedTuple):
    """A callback and the element type its parameter was read as, if any."""

    callback: DartCallback
    type_name: str | None


class CallbackParameterTypes:
    """Typing of ``items.forEach((p) => p.m())``'s ``p`` from ``items``' element."""

    def _callback_parameter(
        self, file_path: str, caller_id: str, language: str, name: str, line: int
    ) -> tuple[bool, str | None]:
        """``(bound, type)`` for *name* as a closure parameter on *line* of one body.

        ``bound`` is whether a function literal there declares *name*, which
        then hides a local or field of the same name even where its type is
        unknown. The type is None unless every literal binding it on that line
        agrees: the parameter lives only inside its literal's span, so a
        sibling closure or a later local of the name keeps its own reading.
        Ceiling: the span is read in lines, so a use of the name on the
        literal's last line but outside it reads as the parameter.
        """
        if language != "dart":
            return False, None
        typed = self._callbacks_typed_in(file_path, caller_id, language)
        binding = callbacks_binding((t.callback for t in typed), name, line)
        if not binding:
            return False, None
        types = {t.type_name for t in typed if t.callback in binding}
        return True, next(iter(types)) if len(types) == 1 else None

    def _callbacks_typed_in(
        self, file_path: str, caller_id: str, language: str
    ) -> tuple[_TypedCallback, ...]:
        """Every one-element ``Iterable`` callback in one body, typed where it can be.

        In source order, so a callback over an outer callback's parameter
        (``rs.forEach((r) => r.items.forEach((i) => i.m()))``) sees it typed.
        """
        key = (file_path, caller_id)
        found = self._callback_types.get(key)
        if found is not None:
            return found

        span = self._spans_for(file_path).get(caller_id)
        typed: list[_TypedCallback] = []
        if span is not None:
            callbacks = callbacks_in_span(self._callback_scan_for(file_path), *span)
            if callbacks:
                body_types = self._declared_types_in(file_path, caller_id, language)
                containers = types_in_span(
                    self._range_scan_for(file_path, language).containers, *span
                )
                for callback in callbacks:
                    scoped = dict(body_types)
                    for outer in typed:
                        if outer.callback.start <= callback.start <= outer.callback.end:
                            scoped[outer.callback.name] = outer.type_name
                    typed.append(
                        _TypedCallback(
                            callback,
                            self._callback_element_type(
                                file_path, caller_id, language, callback, scoped, containers
                            ),
                        )
                    )

        found = tuple(typed)
        _store_capped(self._callback_types, key, found, _SOURCE_CACHE_FILES)
        return found

    def _callback_element_type(
        self,
        file_path: str,
        caller_id: str,
        language: str,
        callback: DartCallback,
        types: dict[str, str | None],
        containers: dict[str, str | None],
    ) -> str | None:
        """The element type of the container *callback* walks, or None if unknown.

        The container is read as a for-in clause reads it, so the two agree on
        what is a container and what is not. ``this.items`` and a bare name
        the body does not bind are fields of the caller's class. A receiver
        that is no ``Iterable`` of a known element (a repo class's own
        ``map``, a ``Map``) yields nothing.
        """
        spelling, written_in = self._callback_container(
            file_path, caller_id, language, callback, types, containers
        )
        elements = range_element_types(spelling, language, self._externally_bound_names(written_in))
        return elements[1] if elements else None

    def _callback_container(
        self,
        file_path: str,
        caller_id: str,
        language: str,
        callback: DartCallback,
        types: dict[str, str | None],
        containers: dict[str, str | None],
    ) -> tuple[str | None, str]:
        """How the container one callback walks is spelled, and in which file."""
        head, member = callback.head, callback.member
        if head == "this" and member and not callback.call:
            return self._caller_field_container(file_path, caller_id, language, member)
        if head == "this":
            return None, file_path
        unbound = head not in types and head not in containers
        if (
            not member
            and unbound
            and head not in self._bound_names_in(file_path, caller_id, language)
        ):
            return self._caller_field_container(file_path, caller_id, language, head)
        # Not a loop, but the same ``head[.member[()]]`` read as a for-in's.
        clause = RangeClause(callback.start, "", callback.name, head, member, callback.call)
        return self._ranged_container(file_path, language, clause, types, containers, caller_id)

    def _caller_field_container(
        self, file_path: str, caller_id: str, language: str, name: str
    ) -> tuple[str | None, str]:
        """The container spelling of the caller's class field *name*.

        Ceiling: a field an ancestor declares is not found.
        """
        class_id = self._caller_class_id(caller_id)
        fields = self._container_fields_in(file_path, language).get(class_id, {})
        return fields.get(name), file_path

    def _callback_scan_for(self, file_path: str) -> tuple[DartCallback, ...]:
        """One file's callbacks, scanned once however many bodies ask."""
        found = self._callback_scans.get(file_path)
        if found is None:
            found = scan_dart_callbacks(self._text_of(file_path))
            _store_capped(self._callback_scans, file_path, found, _SOURCE_CACHE_FILES)
        return found


class _TypedLambda(NamedTuple):
    """A C# lambda and the types its parameters were read as, or None per name."""

    lam: CSharpLambda
    types: tuple[str | None, ...]


class CSharpLambdaParameterTypes:
    """Typing of ``new C(cfg => cfg.M())``'s ``cfg`` from ``C``'s delegate parameter."""

    def _csharp_lambda_parameter(
        self, file_path: str, caller_id: str, name: str, line: int
    ) -> tuple[bool, str | None]:
        """``(bound, type)`` for *name* as a lambda parameter on *line* of one body.

        ``bound`` is whether a lambda there declares *name*, which hides a
        local or field of the same name even where its type is unread. The
        type is None unless every literal binding it on that line agrees,
        which is the single-matching-overload rule: the callee's name, the
        argument position, the argument count and the delegate's own
        parameters must pin one type. A parameter a declaration elsewhere
        shadows reads as bound with no type, never as the shadowed name.
        """
        typed = self._csharp_lambdas_typed_in(file_path, caller_id)
        binding = csharp_lambdas_binding((t.lam for t in typed), name, line)
        if not binding:
            return False, None
        types = {t.types[t.lam.params.index(name)] for t in typed if t.lam in binding}
        return True, next(iter(types)) if len(types) == 1 else None

    def _csharp_lambdas_typed_in(self, file_path: str, caller_id: str) -> tuple[_TypedLambda, ...]:
        """Every lambda argument in one body, typed where it can be, in source order."""
        key = (file_path, caller_id)
        found = self._csharp_lambda_types.get(key)
        if found is not None:
            return found

        span = self._spans_for(file_path).get(caller_id)
        typed: list[_TypedLambda] = []
        if span is not None:
            for lam in csharp_lambdas_in_span(self._csharp_lambda_scan_for(file_path), *span):
                typed.append(_TypedLambda(lam, self._csharp_lambda_argument_types(lam)))

        found = tuple(typed)
        _store_capped(self._csharp_lambda_types, key, found, _SOURCE_CACHE_FILES)
        return found

    def _csharp_lambda_scan_for(self, file_path: str) -> tuple[CSharpLambda, ...]:
        """One file's lambda arguments, scanned once however many bodies ask."""
        found = self._csharp_lambda_scans.get(file_path)
        if found is None:
            found = scan_csharp_lambdas(self._text_of(file_path))
            _store_capped(self._csharp_lambda_scans, file_path, found, _SOURCE_CACHE_FILES)
        return found

    def _csharp_lambda_argument_types(self, lam: CSharpLambda) -> tuple[str | None, ...]:
        """The delegate's parameter types *lam*'s parameters were handed, per name.

        Only ``Action`` and ``Func`` delegates are read, whose arguments name
        the lambda's parameters directly. The callee is every repo symbol the
        literal's call can name — a constructor for ``new C(..)``, a method of
        that name otherwise — read through every overload the index collapsed
        onto it, and one whose parameter count is not the call's argument
        count is no overload of it. One whose parameter at the literal's
        position is typed by a repo class, struct, interface or enum cannot
        take a lambda at all, so it is no reading either rather than an
        unread one — the tie a ``Config(Expr)`` next to a
        ``Config(Action<ICfg>)`` would otherwise leave untyped. Every
        survivor must read the same types, or the parameter stays unread.
        """
        readings = set()
        for sym_id in self._global_symbols.get(lam.callee, ()):
            sym = self._symbols_by_id.get(sym_id)
            if sym is None or sym.name != lam.callee:
                continue
            if lam.constructed:
                if sym.parent_name != lam.callee:
                    continue
            elif sym.kind not in ("method", "function"):
                continue
            for overload in self._csharp_overloads_of(sym):
                self._csharp_read_overload(overload, lam, readings)
        if len(readings) != 1:
            return (None,) * len(lam.params)
        return next(iter(readings))

    def _csharp_read_overload(self, sym, lam: CSharpLambda, readings: set) -> None:
        """Add one overload's reading of *lam*'s parameters to *readings*.

        An overload the literal cannot bind — wrong parameter count, or its
        parameter at the literal's position typed by a repo class — adds no
        reading at all; every other one adds exactly one, read or unread.
        """
        parameters = _csharp_signature_parameters(sym.signature)
        if parameters is None or len(parameters) != lam.count:
            return
        if self._csharp_lambda_unbindable(parameters[lam.index]):
            return
        declared = self._csharp_declared_type_parameters(sym)
        if declared is None:
            readings.add((None,) * len(lam.params))
            return
        readings.add(
            _csharp_delegate_parameters(parameters, lam.index, len(lam.params), declared)
        )

    def _csharp_declared_type_parameters(self, sym) -> frozenset[str] | None:
        """The type parameter names *sym* or its class declare, or None if unreadable.

        A name read here never types a lambda parameter, which is the safety
        the ``Pick<Item>`` ceiling asks: the ``Item`` is the method's own
        parameter, not the repo class of that name. The class's declaration
        is read too, so a ``class F<T>``'s ``T`` is refused as well.
        """
        declared: set[str] = set()
        if sym.type_parameter_count:
            names = _declaration_type_parameters(
                self._declaration_line(file_of_symbol(sym.id), sym), sym.name
            )
            if names is None:
                return None
            declared |= names
        parent = self._symbols_by_id.get(make_symbol_id(file_of_symbol(sym.id), sym.parent_name))
        if parent is not None and parent.type_parameter_count:
            line = self._declaration_line(file_of_symbol(parent.id), parent)
            names = _declaration_type_parameters(line, parent.name)
            if names is None:
                return None
            declared |= names
        return frozenset(declared)

    def _declaration_line(self, file_path: str, sym) -> str:
        """The source line *sym*'s declaration starts on."""
        lines = self._text_of(file_path).split("\n")
        at = sym.start_line - 1
        return lines[at] if 0 <= at < len(lines) else ""

    def _csharp_overloads_of(self, sym):
        """*sym* and every overload of it the global index collapsed onto it.

        The index lists an overload set once under its representative, so a
        set's other members are read from the member ids recorded for it;
        a lone symbol answers as itself.
        """
        members = self._overload_members.get(sym.id)
        if not members:
            return (sym,)
        found = tuple(
            overload
            for overload in (self._symbols_by_id.get(member_id) for member_id, _ in members)
            if overload is not None and overload.name == sym.name
        )
        return found or (sym,)

    def _csharp_lambda_unbindable(self, spelling: str) -> bool:
        """Whether a parameter typed as *spelling* cannot take a lambda at all.

        Only a bare name the repo declares as a ``class``, ``struct``,
        ``interface`` or ``enum`` answers yes: a custom ``delegate`` (a
        ``function`` symbol), a ``delegate``-typed or unknown name may take
        one and stays an unread reading. A lambda cannot bind to a plain
        class parameter, so its overload is dropped before the tie check.
        """
        written = _csharp_written_type(spelling)
        if not _CSHARP_IDENT.fullmatch(written) or written in ("Action", "Func"):
            return False
        for sym_id in self._global_symbols.get(written, ()):
            sym = self._symbols_by_id.get(sym_id)
            if (
                sym is not None
                and sym.name == written
                and sym.kind in ("class", "struct", "interface", "enum")
            ):
                return True
        return False


_CS_DELEGATE = re.compile(r"^(?:System\.)?(?:Action|Func)\s*<(.+)>\s*$")


def _csharp_signature_parameters(signature: str) -> tuple[str, ...] | None:
    """The parameter spellings of one C# signature, or None if unreadable."""
    opened = signature.find("(")
    if opened == -1:
        return None
    depth = 0
    for index in range(opened, len(signature)):
        char = signature[index]
        if char in "(<[":
            depth += 1
        elif char in ")>]":
            depth -= 1
            if depth == 0:
                parts = _split_csharp_list(signature[opened + 1 : index])
                return None if parts is None else tuple(part.strip() for part in parts)
    return None


def _csharp_written_type(spelling: str) -> str:
    """The type text *spelling* declares before its parameter's own name.

    A modifier (``ref``, ``out``, ``in``, ``params``) is dropped first; an
    untyped or nameless spelling answers as the empty string.
    """
    for modifier in ("ref ", "out ", "in ", "params "):
        spelling = spelling.removeprefix(modifier)
    name = spelling.rstrip()
    at = len(name) - 1
    while at >= 0 and (name[at].isalnum() or name[at] == "_"):
        at -= 1
    return name[: at + 1].strip()


def _csharp_delegate_parameters(
    parameters: tuple[str, ...], index: int, arity: int, declared: frozenset[str]
) -> tuple[str | None, ...]:
    """The lambda parameter types the delegate at argument *index* hands over.

    ``Func``'s last argument is its return, which a lambda parameter never
    takes. A parameter spelling that is no bare ``Action``/``Func`` — a
    custom delegate, a qualified or nested type, an array — leaves the
    literal's parameters unread, and so does one the method's own type
    parameters spell.
    """
    if index >= len(parameters):
        return (None,) * arity
    written = _csharp_written_type(parameters[index])
    match = _CS_DELEGATE.match(written)
    if match is None:
        return (None,) * arity
    args = _split_csharp_list(match.group(1))
    if args is None:
        return (None,) * arity
    if written.startswith("Func"):
        args = args[:-1]
    if len(args) != arity:
        return (None,) * arity
    return tuple(
        arg.strip()
        if _CSHARP_IDENT.fullmatch(arg.strip()) and arg.strip() not in declared
        else None
        for arg in args
    )


def _declaration_type_parameters(declaration: str, name: str) -> frozenset[str] | None:
    """The type parameter names ``name<..>`` declares on *declaration*'s line, or
    None where the line holds no list to read."""
    match = re.search(re.escape(name) + r"\s*<([^<>]*)>", declaration)
    return (
        frozenset(part.strip() for part in match.group(1).split(",") if part.strip())
        if match
        else None
    )
