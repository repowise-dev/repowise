"""What a Python call returns: a class its annotation names, or a module object it hands on."""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Callable, Iterable
from functools import cache

from ..decorator_names import decorator_base, is_property_accessor, is_property_getter
from ..languages.python_modules import module_parts
from ..languages.receiver_types import CallAssignment, scan_binding_positions
from ..models import NamedBinding, ParsedFile, Symbol
from ..return_types import declared_return_type
from ..type_names import bare_type_name, dotted_type_segments, type_qualifier
from ._shared import _FUNCTION_KINDS, _TYPE_KINDS

# A ``return`` statement opening its line, or following a compound statement's
# header on it (``if flag: return x``), with what it returns.
_RETURN = re.compile(
    r"^\s*(?:(?:async\s+)?(?:if|elif|else|for|while|with|try|except|finally|case)\b[^#\n]*?:\s*)?"
    r"return\b(.*)$"
)
_YIELD = re.compile(r"\byield\b")
# A name or dotted name, alone on the rest of the line but for a comment; its
# first segment is the local name an import binds.
_NAME_RETURNED = re.compile(r"\s*(([A-Za-z_]\w*)(?:\.[A-Za-z_]\w*)*)\s*(?:#.*)?")
# A string literal on one line: a parenthesis or a ``#`` in it is text.
_STRING = re.compile(r"""'''.*?'''|\"{3}.*?\"{3}|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""")
_CLS_RETURNED = re.compile(r"\s*cls\s*\(")
# ``cls = other`` (or ``for cls in``, ``as cls``) in a body: ``cls`` is no longer the class.
_CLS_REBOUND = re.compile(r"^\s*cls\s*(?::[^=]+)?=(?!=)|\bfor\s+cls\b|\bas\s+cls\b")
_IMPORT_LINE = re.compile(r"^\s*(?:from\s+[\w.]+\s+)?import\s")
# A statement no path runs past: a return or raise, alone or after a ``with``
# header on its line.
_ENDS = re.compile(r"^\s*(?:(?:async\s+)?with\b[^#\n]*?:\s*)?(?:return|raise)\b")


def _ends_in_return(lines: list[str], body: list[int], start_line: int) -> bool:
    """Whether the last statement of the body in *body* (lines of a def at
    *start_line*) is at the body's own indentation and returns or raises.

    Ceiling: a body ending in an ``if``/``else`` or ``try`` whose every branch
    returns reads as falling through, so the function types nothing.
    """

    def indent(text: str) -> int:
        return len(text) - len(text.lstrip())

    head = indent(lines[start_line - 1]) if start_line <= len(lines) else 0
    # The body opens after the line closing the ``def`` header, past any
    # argument lines a multi-line signature holds.
    opened = next(
        (n for n in body if n <= len(lines) and lines[n - 1].split("#", 1)[0].rstrip().endswith(":")),
        None,
    )
    if opened is None:
        return False
    statements = [
        lines[n - 1]
        for n in body
        if opened < n <= len(lines)
        and lines[n - 1].strip()
        and not lines[n - 1].lstrip().startswith("#")
        and indent(lines[n - 1]) > head
    ]
    if not statements:
        return False
    # What sits deeper after a return or raise, or closes its bracket, is part of it.
    own = min(map(indent, statements))
    last = [s for s in statements if indent(s) == own and s.lstrip()[0] not in ")]}"][-1:]
    return bool(last) and _ENDS.match(last[0]) is not None


def _is_whole_cls_call(code: str) -> bool:
    """Whether the ``cls(..)`` that *code* starts with ends its statement.

    ``cls(x) if ok else None`` goes on past its closing ``)``. *code* runs on
    through the lines after the return, so a call spread over them is closed.
    """
    depth = 0
    for index, char in enumerate(code):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return not code[index + 1 :].partition("\n")[0].strip()
    return False


def _returns_only_cls_calls(body: list[str]) -> bool:
    """Whether the body lines never yield, and every ``return`` (one at least) is ``cls(...)``."""
    if any(_YIELD.search(text) for text in body):
        return False
    code = [_STRING.sub('""', text).partition("#")[0] for text in body]
    returned = [
        "\n".join([ret.group(1), *code[index + 1 :]])
        for index, text in enumerate(code)
        if (ret := _RETURN.match(text))
    ]
    return bool(returned) and all(
        _CLS_RETURNED.match(expr) and _is_whole_cls_call(expr) for expr in returned
    )


def _own_body(symbol: Symbol, symbols: Iterable[Symbol]) -> list[int]:
    """*symbol*'s lines, its signature's included, outside any def or class nested in it."""
    nested = [
        (s.start_line, s.end_line)
        for s in symbols
        if (s.kind in _FUNCTION_KINDS or s.kind in _TYPE_KINDS)
        and symbol.start_line < s.start_line <= symbol.end_line
    ]
    return [
        n
        for n in range(symbol.start_line, symbol.end_line + 1)
        if not any(start <= n <= end for start, end in nested)
    ]


def _declares_cls(symbol: Symbol, symbols: Iterable[Symbol]) -> bool:
    """Whether a def or class inside *symbol* is itself named ``cls``."""
    return any(
        s.name == "cls"
        and (s.kind in _FUNCTION_KINDS or s.kind in _TYPE_KINDS)
        and symbol.start_line < s.start_line <= symbol.end_line
        for s in symbols
    )


def _binds_outside_imports(
    name: str,
    body: Iterable[int],
    lines: list[str],
    symbols: Iterable[Symbol],
    positions: Iterable[tuple[int, int, str]],
) -> bool:
    """Whether *name* is bound, in *body* or at module scope, other than by an import.

    *positions* are the file's ``scan_binding_positions``. A def or class of
    that name anywhere in the file counts.
    """
    defined = [s for s in symbols if s.kind in _FUNCTION_KINDS or s.kind in _TYPE_KINDS]
    if any(s.name == name for s in defined):
        return True
    own = set(body)
    scoped = [(s.start_line, s.end_line) for s in defined]
    return any(
        line in own or not any(start <= line <= end for start, end in scoped)
        for line, _, bound in positions
        if bound == name and line <= len(lines) and not _IMPORT_LINE.match(lines[line - 1])
    )


def _name_returned(expr: str) -> str | None:
    """The name or dotted name *expr* is, or None for any other expression."""
    name = _NAME_RETURNED.fullmatch(expr)
    return None if name is None else name.group(1)


def _import_sources(parsed: ParsedFile) -> dict[str, set[str]]:
    """``{name a file's imports bind: what each import binds it to, as written}``."""
    out: dict[str, set[str]] = {}
    for imp in parsed.imports:
        out.setdefault(imp.module_path, set()).add(imp.module_path)
        for binding in imp.bindings:
            source = f"{imp.module_path}:{binding.exported_name}"
            out.setdefault(binding.local_name, set()).add(source)
    return out


def _telling_return(
    symbol: Symbol,
    parsed: ParsedFile,
    lines: list[str],
    imported: dict[str, set[str]],
    positions: Callable[[], tuple[tuple[int, int, str], ...]],
) -> str | None:
    """What *symbol*'s body returns when that types a call, else None.

    *positions* gives the file's ``scan_binding_positions``, asked only when needed.
    """
    own = _own_body(symbol, parsed.symbols)
    if not _ends_in_return(lines, own, symbol.start_line):
        return None
    body = [lines[n - 1] for n in own if n <= len(lines)]
    if _returns_only_cls_calls(body):
        if _declares_cls(symbol, parsed.symbols) or any(
            _CLS_REBOUND.search(line) for line in lines[symbol.start_line : symbol.end_line]
        ):
            return None
        return " ".join([f"{symbol.parent_name}.cls", *(decorator_base(d) for d in symbol.decorators)])
    names = {_name_returned(ret.group(1)) for line in body if (ret := _RETURN.match(line))}
    if not names or not names <= imported.keys() or any(_YIELD.search(line) for line in body):
        return None
    if any(
        _binds_outside_imports(dotted_type_segments(name)[0], own, lines, parsed.symbols, positions())
        for name in names
    ):
        return None
    return " ".join(sorted({source for name in names for source in imported[name]}))


def python_body_returns(parsed: ParsedFile, text: str) -> dict[str, str]:
    """``{function name: what its body returns}`` where another file's call is typed by it.

    A classmethod returning ``cls(...)`` and a function handing on an imported
    module, which ``PythonReturnTypes`` reads from the body, so a caller can
    tell whether an edit changed one. Functions of one name share an entry.
    """
    if parsed.file_info.language != "python":
        return {}
    lines = text.splitlines()
    imported = _import_sources(parsed)
    # Few functions return either, so only those have their body cut out.
    telling = [
        n
        for n, line in enumerate(lines, 1)
        if (ret := _RETURN.match(line))
        and (_CLS_RETURNED.match(ret.group(1)) or _name_returned(ret.group(1)) in imported)
    ]

    @cache
    def positions() -> tuple[tuple[int, int, str], ...]:
        return scan_binding_positions(text, "python")

    out: dict[str, str] = {}
    for symbol in parsed.symbols:
        at = bisect_left(telling, symbol.start_line)
        if symbol.kind not in _FUNCTION_KINDS or not any(
            n <= symbol.end_line for n in telling[at : at + 1]
        ):
            continue
        found = _telling_return(symbol, parsed, lines, imported, positions)
        if found is not None:
            out[symbol.name] = f"{out[symbol.name]}|{found}" if symbol.name in out else found
    return out


# What ``with`` and ``async with`` call for the value they bind.
CONTEXT_METHODS = frozenset({"__enter__", "__aenter__"})
# What ``context_results`` records for a method that hands back its own object.
_OWN_OBJECT = "self"
_ONE_LINE_RETURNS_SELF = re.compile(r"\s*(?:async\s+)?def\b.*:\s*return\s+self\s*(?:#.*)?")


def _returns_self(
    symbol: Symbol, parsed: ParsedFile, lines: list[str], self_bound: list[int]
) -> bool:
    """Whether every ``return`` of the method *symbol* is ``self``, never rebound in it.

    *self_bound* holds a line for each binding of ``self`` in the file, the
    parameter's included. Read as ``_python_returned_module`` reads a body,
    but for a one-line ``def``, which is read here.
    """
    if symbol.start_line == symbol.end_line:
        return _ONE_LINE_RETURNS_SELF.fullmatch(lines[symbol.start_line - 1]) is not None
    body = _own_body(symbol, parsed.symbols)
    returned = [_RETURN.match(lines[n - 1]) for n in body]
    names = [_NAME_RETURNED.fullmatch(r.group(1)) for r in returned if r is not None]
    return (
        bool(names)
        and all(name is not None and name.group(1) == "self" for name in names)
        and not any(_YIELD.search(lines[n - 1]) for n in body)
        and sum(line in body for line in self_bound) == 1
        and _ends_in_return(lines, body, symbol.start_line)
    )


def _context_result(
    symbol: Symbol, parsed: ParsedFile, lines: list[str], self_bound: list[int]
) -> str | None:
    """What the ``__enter__`` or ``__aenter__`` *symbol* yields, for ``context_results``."""
    if symbol.is_async is not (symbol.name == "__aenter__") or symbol.end_line > len(lines):
        return None
    written = (declared_return_type(symbol.signature or "") or "").strip("\"' ")
    if _returns_self(symbol, parsed, lines, self_bound) or bare_type_name(written) == "Self":
        return _OWN_OBJECT
    return written if written.isidentifier() else None


def context_results(parsed: ParsedFile, text: str) -> dict[str, str | None]:
    """``{method id: what it yields}`` for each ``__enter__``/``__aenter__`` in *parsed*.

    ``_OWN_OBJECT`` where every return is ``self`` or the annotation is
    ``Self``, else the bare class name the annotation writes, else None. The
    body answers first: a method annotated with its own class still hands a
    subclass back as itself. Two defs of one id that disagree yield None.
    """
    methods = [
        s for s in parsed.symbols if s.name in CONTEXT_METHODS and s.kind in _FUNCTION_KINDS
    ]
    if parsed.file_info.language != "python" or not methods:
        return {}
    lines = text.splitlines()
    self_bound = [line for line, _, name in scan_binding_positions(text, "python") if name == "self"]
    out: dict[str, str | None] = {}
    for symbol in methods:
        result = _context_result(symbol, parsed, lines, self_bound)
        out[symbol.id] = result if out.get(symbol.id, result) == result else None
    return out


class PythonReturnTypes:
    """Python return typing: the annotation's class, else a returned module object."""

    def _python_call_returns(self, symbol: Symbol, path: str, awaited: bool) -> str | None:
        """``_returned_type_id`` for a Python function.

        A property or an unawaited coroutine types nothing. With no class
        annotated, a function that returns an imported module object types
        its call as that module's file path (``_python_returned_module``).
        """
        if is_property_accessor(symbol.decorators) or (symbol.is_async and not awaited):
            return None
        return (
            self._python_returned_class(symbol, path)
            or self._python_classmethod_class(symbol, path)
            or self._python_returned_module(symbol, path)
        )

    def _python_classmethod_class(self, symbol: Symbol, path: str) -> str | None:
        """The class id of *symbol* when it is a ``@classmethod`` returning only ``cls(...)``."""
        if symbol.parent_name is None or not any(
            decorator_base(d) == "classmethod" for d in symbol.decorators
        ):
            return None
        if not self._is_python_cls_receiver(path, "cls", symbol.id) or self._redeclares_cls(
            symbol, path
        ):
            return None
        lines = self._lines_of(path)
        body = self._own_body_lines(symbol, path)
        if not _returns_only_cls_calls([lines[n - 1] for n in body if n <= len(lines)]):
            return None
        if not _ends_in_return(lines, body, symbol.start_line):
            return None
        return self._caller_class_id(symbol.id)

    def _redeclares_cls(self, symbol: Symbol, path: str) -> bool:
        """Whether a def or class inside *symbol* is itself named ``cls``."""
        parsed = self._parsed_files.get(path)
        return parsed is not None and _declares_cls(symbol, parsed.symbols)

    def _python_qualified_class(
        self, file_path: str, type_name: str
    ) -> tuple[str, str, str] | None:
        """``(file, class id, tier)`` for a Python dotted type: ``mod.Class`` or ``Outer.Inner``."""
        qualifier, cls_name = type_qualifier(type_name), bare_type_name(type_name)
        if not qualifier or not cls_name.isidentifier():
            return None
        head = dotted_type_segments(qualifier)[0]
        mod_file = self._module_named(file_path, (), qualifier, head)
        if mod_file is not None:
            declaring, tier = self._barrel_origins.get(mod_file, {}).get(cls_name) or mod_file, "import"
        else:
            # No module: ``Outer`` may be a class, declared here or imported.
            outer = self._class_named(file_path, head)
            if outer is None:
                return None
            declaring, _, tier = outer
        class_id = self._only_type_in(declaring, cls_name)
        return None if class_id is None else (declaring, class_id, tier)

    def _python_built_class(
        self, file_path: str, receiver: str | None, callee_id: str, type_id: str | None
    ) -> str | None:
        """*type_id*, or the class *receiver* names when the callee returns ``cls(...)``.

        ``Sub.create()`` on a classmethod ``Base`` declares builds a ``Sub``.
        Ceiling: called on an instance or on ``cls``, it stays the declaring class.
        """
        symbol = self._symbols_by_id.get(callee_id)
        if type_id is None or not receiver or symbol is None or symbol.language != "python":
            return type_id
        path = self._symbol_paths_by_id[callee_id]
        if (
            self._python_classmethod_class(symbol, path) != type_id
            or self._python_returned_class(symbol, path) is not None
        ):
            return type_id
        named = self._class_named(file_path, receiver)
        return type_id if named is None else named[1]

    def _python_returned_class(self, symbol: Symbol, path: str) -> str | None:
        """The class id *symbol*'s return annotation names, read in *path*.

        One bare class name, quoted or not: ``Optional[T]``, ``T | None`` and
        a qualified name type nothing.
        """
        raw = declared_return_type(symbol.signature or "")
        written = raw.strip("\"' ") if raw else ""
        found = self._class_named(path, written) if written.isidentifier() else None
        return None if found is None else found[1]

    def _python_returned_module(self, symbol: Symbol, path: str) -> str | None:
        """The repository module file every ``return`` of *symbol* hands on, else None.

        ``def load(): import mod; return mod`` returns the module object, so
        ``load().f()`` and ``m = load(); m.f()`` call ``mod.f``. Every return
        in the body, the defs and classes the parser lists inside it aside,
        must name the same module through an import (``mod``, an ``as``
        alias, or a dotted ``pkg.mod`` that ``import pkg.mod`` binds), the
        body must not yield, and its last statement must return or raise, so
        no path falls through to ``None``.

        Ceiling: a return on the ``def`` line, or spread over several lines,
        is not read, and the function types nothing. A decorator that
        replaces the function is not read either.
        """
        if symbol.id in self._returned_modules:
            return self._returned_modules[symbol.id]
        lines = self._lines_of(path)
        body = self._own_body_lines(symbol, path)
        returned: set[str | None] = set()
        for n in body:
            text = lines[n - 1] if n <= len(lines) else ""
            if _YIELD.search(text):
                returned = {None}
                break
            ret = _RETURN.match(text)
            if ret is None:
                continue
            name = _NAME_RETURNED.fullmatch(ret.group(1))
            returned.add(
                None if name is None else self._module_named(path, body, *name.group(1, 2))
            )
        found = next(iter(returned)) if len(returned) == 1 else None
        if found is not None and not _ends_in_return(lines, body, symbol.start_line):
            found = None
        self._returned_modules[symbol.id] = found
        return found

    def _entered_type_id(self, type_id: str | None, method: str) -> str | None:
        """The class id ``with`` binds when it enters a *type_id*, through its *method*.

        The first class in the MRO to declare *method* is the one that runs. A
        base outside the repository ends the walk, since it may declare it.
        """
        for owner in (self._mro(type_id) or (type_id,)) if type_id in self._symbols_by_id else ():
            path = self._symbol_paths_by_id.get(owner)
            if path is None:
                return None
            sym_id = self._declares(owner, method)
            if sym_id is None or self._type_checking_only(sym_id):
                continue
            result = self._context_results_for(path).get(sym_id)
            if result == _OWN_OBJECT:
                return type_id
            found = self._class_named(path, result) if result is not None else None
            return None if found is None else found[1]
        return None

    def _with_target_agrees(
        self,
        path: str,
        types: dict[str, str | None],
        target: CallAssignment,
        type_id: str | None,
        start: int,
    ) -> bool:
        """Whether a ``with`` that binds a *type_id* to *target* leaves its declared type standing.

        *type_id* None is a value nothing types, such as ``open(p)``. The
        name's earlier type says nothing about it, unless a bare ``c: Client``
        in the body that starts at *start* is there to say what it binds.
        """
        named = types[target.name]
        if named is None:
            return True
        if type_id is not None:
            found = self._class_named(path, named)
            return found is not None and found[1] == type_id
        lines = self._text_of(path).splitlines()
        return any(
            d.name == target.name
            and d.closer == "\n"
            and start < d.line <= target.line
            # The last parameter of a signature ends its line the same way.
            and not lines[d.line].lstrip().startswith(")")
            for d in self._declarations_for(path, "python")
        )

    def _context_results_for(self, path: str) -> dict[str, str | None]:
        found = self._context_results.get(path)
        if found is None:
            found = context_results(self._parsed_files[path], self._text_of(path))
            self._context_results[path] = found
        return found

    def _own_body_lines(self, symbol: Symbol, path: str) -> list[int]:
        """``_own_body`` of *symbol* in *path*."""
        parsed = self._parsed_files.get(path)
        return _own_body(symbol, parsed.symbols if parsed is not None else ())

    def _module_named(self, path: str, body: list[int], name: str, head: str) -> str | None:
        """The module file an import in *path* binds *name* to, as read in *body*.

        *head* is *name*'s first segment, the local name the import binds.

        A dotted name must be one ``import a.b`` spells whole. A plain name
        must be bound by imports only, in the body and at module scope, and
        every import of it in the file must bind the same module.
        """
        parsed = self._parsed_files.get(path)
        if parsed is None:
            return None
        if "." in name:
            files = {
                imp.resolved_file
                for imp in parsed.imports
                if imp.module_path == name
                and imp.raw_statement.lstrip().startswith("import ")
                and " as " not in imp.raw_statement
            }
        else:
            files = {
                self._module_bound(binding)
                for imp in parsed.imports
                for binding in imp.bindings
                if binding.local_name == name
            }
        found = next(iter(files)) if len(files) == 1 else None
        # Read the bindings only for a name an import binds to a module.
        if found is None or self._bound_outside_imports(path, body, head):
            return None
        return found

    def _module_bound(self, binding: NamedBinding) -> str | None:
        """The repository module file *binding* binds, or None for a value or an unresolved one."""
        source = binding.source_file
        if source is None or source not in self._parsed_files:
            return None
        if binding.is_module_alias:
            return source
        # ``from pkg import mod`` pins the binding to the submodule's own file,
        # which publishes no symbol of the module's name.
        exported = binding.exported_name
        parts = module_parts(source)
        if not exported or not parts or parts[-1] != exported:
            return None
        return None if self._published(source, exported, top_level=True) else source

    def _bound_outside_imports(self, path: str, body: Iterable[int], name: str) -> bool:
        """``_binds_outside_imports`` of *name* in *path*."""
        parsed = self._parsed_files.get(path)
        return _binds_outside_imports(
            name,
            body,
            self._lines_of(path),
            parsed.symbols if parsed is not None else (),
            self._binding_positions_for(path, "python"),
        )

    def _property_type_id(self, class_file: str, class_id: str, name: str) -> str | None:
        """The class a Python ``@property`` getter *class_id* declares returns.

        The getter, not its setter, which shares the id and returns nothing.
        """
        sym_id = self._declares(class_id, name)
        parsed = self._parsed_files.get(class_file)
        for symbol in parsed.symbols if parsed is not None and sym_id is not None else ():
            if symbol.id == sym_id and is_property_getter(symbol.decorators):
                return self._python_returned_class(symbol, class_file)
        return None
