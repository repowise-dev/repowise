"""What a Python call returns: a class its annotation names, or a module object it hands on."""

from __future__ import annotations

import posixpath
import re
from typing import TypeVar

from ..decorator_names import decorator_base, is_property_accessor, is_property_getter
from ..languages.python_modules import module_parts
from ..models import NamedBinding, Symbol
from ..return_types import declared_return_type, signature_parameters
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
_IMPORT_LINE = re.compile(r"^\s*(?:from\s+[\w.]+\s+)?import\s")
# A statement no path runs past: a return or raise, alone or after a ``with``
# header on its line.
_ENDS = re.compile(r"^\s*(?:(?:async\s+)?with\b[^#\n]*?:\s*)?(?:return|raise)\b")


_T = TypeVar("_T")


def _def_body_opened(lines: list[str], body: list[int], default: _T) -> int | _T:
    """The line closing the ``def`` header in *body*, past any argument lines
    a multi-line signature holds, or *default* where no line closes it."""
    return next(
        (
            n
            for n in body
            if n <= len(lines) and lines[n - 1].split("#", 1)[0].rstrip().endswith(":")
        ),
        default,
    )


def _ends_in_return(lines: list[str], body: list[int], start_line: int) -> bool:
    """Whether the last statement of the body in *body* (lines of a def at
    *start_line*) is at the body's own indentation and returns or raises.

    Ceiling: a body ending in an ``if``/``else`` or ``try`` whose every branch
    returns reads as falling through, so the function types nothing.
    """

    def indent(text: str) -> int:
        return len(text) - len(text.lstrip())

    head = indent(lines[start_line - 1]) if start_line <= len(lines) else 0
    opened = _def_body_opened(lines, body, None)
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
    last = statements[-1]
    return indent(last) == min(map(indent, statements)) and _ENDS.match(last) is not None


class PythonReturnTypes:
    """Python return typing: the annotation's class, else a returned module object."""

    def _python_call_returns(self, symbol: Symbol, path: str, awaited: bool) -> str | None:
        """``_returned_type_id`` for a Python function.

        A property or an unawaited coroutine types nothing. With no class
        annotated, a classmethod returning only ``cls(..)`` types its call as
        its class, and a function that returns an imported module object
        types its call as that module's file path (``_python_returned_module``).
        """
        if is_property_accessor(symbol.decorators) or (symbol.is_async and not awaited):
            return None
        return (
            self._python_returned_class(symbol, path)
            or self._python_classmethod_returned_class(symbol, path)
            or self._python_returned_module(symbol, path)
        )

    def _python_returned_class(self, symbol: Symbol, path: str) -> str | None:
        """The class id *symbol*'s return annotation names, read in *path*.

        One class name, bare or module-qualified, quoted or not:
        ``Optional[T]`` and ``T | None`` type nothing, and a qualified name
        types only the one repository class its import head names.
        """
        raw = declared_return_type(symbol.signature or "")
        written = raw.strip("\"' ") if raw else ""
        if not written or not all(part.isidentifier() for part in written.split(".")):
            return None
        found = self._class_named(path, written)
        return None if found is None else found[1]

    def _python_dotted_class(self, file_path: str, type_name: str) -> tuple[str, str, str] | None:
        """``(file, class id, tier)`` for a dotted Python annotation in *file_path*.

        ``ops.DropIndexOp`` names the class only through the import that
        binds ``ops``: a module alias (``import pkg.ops as ops``), a
        from-imported submodule (``from . import ops``), or a dotted import
        head (``import pkg.ops`` read as ``pkg.ops.DropIndexOp``). Further
        lowercase segments walk submodules, a capitalised one is the class
        that module declares at top level (a package ``__init__`` re-export
        followed), and any segment after it a class nested in that one.
        A head no import binds, one bound outside the repository, one
        rebound at module scope, or a walk that names no single repository
        class types nothing: the tail alone is never guessed at.
        """
        parts = type_name.split(".")
        if len(parts) < 2 or not all(part.isidentifier() for part in parts):
            return None
        if self._python_dotted_head_refused(file_path, parts[0]):
            return None
        handled, found = self._python_bound_dotted_class(file_path, parts)
        if handled:
            return found
        return self._python_own_nested_class(file_path, parts)

    def _python_dotted_head_refused(self, file_path: str, head: str) -> bool:
        """Whether *head* is bound in a way no dotted walk may read through.

        A head an external import binds, or one rebound at module scope,
        refuses — unless it is a capitalised class this file itself
        declares, the outer class of ``Outer.Inner``, not a rebound import.
        """
        if head in self._externally_bound_names(file_path):
            return True
        own_class = (
            head[:1].isupper()
            and head not in self._import_bindings.get(file_path, {})
            and self._only_type_in(file_path, head) is not None
        )
        return not own_class and self._bound_outside_imports(file_path, [], head)

    def _python_bound_dotted_class(
        self, file_path: str, parts: list[str]
    ) -> tuple[bool, tuple[str, str, str] | None]:
        """``(handled, class)`` for the longest prefix of *parts* an import binds.

        The longest prefix wins: ``import pkg.ops`` binds ``pkg.ops``
        whole, ``from . import ops`` binds ``ops``, and a capitalised
        module alias (``import pkg.ops as Ops``) binds ``Ops``. A bound
        prefix handles the name even when it types nothing; only a name
        no import binds at all falls through unhandled.
        """
        for width in range(len(parts) - 1, 0, -1):
            binding = self._import_bindings.get(file_path, {}).get(".".join(parts[:width]))
            if binding is None:
                continue
            module_file = self._python_binding_module(file_path, binding)
            if module_file is None:
                return True, self._python_aliased_class_walk(file_path, binding, width, parts)
            if not self._python_imports_agree(file_path, ".".join(parts[:width]), module_file):
                return True, None
            return True, self._python_module_class(file_path, module_file, parts[width:])
        return False, None

    def _python_aliased_class_walk(
        self, file_path: str, binding: NamedBinding, width: int, parts: list[str]
    ) -> tuple[str, str, str] | None:
        """The nested class under a class alias heading *parts*, else None.

        A lowercase alias of a class (``import DropIndexOp as op``) heads
        only a nested-class walk, and only as the whole bound prefix.
        """
        if width != 1:
            return None
        class_id = self._imported_symbol(binding, parts[0])
        symbol = self._symbols_by_id.get(class_id) if class_id else None
        if symbol is None or symbol.kind != "class":
            return None
        located = self._located(file_path, class_id)
        return None if located is None else self._python_nested_class(located, parts[1:])

    def _python_own_nested_class(
        self, file_path: str, parts: list[str]
    ) -> tuple[str, str, str] | None:
        """``Outer.Inner`` with no import binding ``Outer``: the outer class
        as a bare name reads it, declared in this file."""
        if not parts[0][:1].isupper():
            return None
        found = self._class_named(file_path, parts[0])
        return None if found is None else self._python_nested_class(found, parts[1:])

    def _python_binding_module(self, file_path: str, binding: NamedBinding) -> str | None:
        """The module file *binding* binds in *file_path*, or None for a value.

        A module alias names its file outright; a from-imported name is a
        submodule only where ``_module_bound`` proves it (the source file is
        that submodule and publishes no symbol of its name).
        """
        if binding.is_module_alias:
            source = binding.source_file
            return source if source in self._parsed_files else None
        return self._module_bound(binding)

    def _python_imports_agree(self, file_path: str, name: str, module_file: str) -> bool:
        """Whether every import of *name* in *file_path* binds *module_file*.

        A ``try``/``except ImportError`` pair binding two modules, or one
        binding a value beside the module, leaves the head ambiguous.
        """
        parsed = self._parsed_files.get(file_path)
        bound = {
            self._python_binding_module(file_path, binding)
            for imp in (parsed.imports if parsed else ())
            for binding in imp.bindings
            if binding.local_name == name
        }
        return bound == {module_file}

    def _python_module_class(
        self, file_path: str, module_file: str, parts: list[str]
    ) -> tuple[str, str, str] | None:
        """The class *parts* names under the module at *module_file*."""
        walked = self._python_submodule_walk(module_file, parts)
        if walked is None:
            return None
        module_file, parts = walked
        if not parts:
            return None
        name, nested = parts[0], parts[1:]
        declaring, name = self._python_declaring_class(module_file, name)
        class_id = f"{declaring}::{name}"
        symbol = self._symbols_by_id.get(class_id)
        if symbol is None or symbol.kind != "class":
            return None
        tier = "same_file" if declaring == file_path else "import"
        return self._python_nested_class((declaring, class_id, tier), nested)

    def _python_submodule_walk(
        self, module_file: str, parts: list[str]
    ) -> tuple[str, list[str]] | None:
        """*module_file* walked through the lowercase submodule segments
        opening *parts*, with the segments left, or None where one names
        no submodule."""
        while parts and parts[0][:1].islower():
            module_file = self._python_submodule(module_file, parts[0]) or ""
            if not module_file:
                return None
            parts = parts[1:]
        return module_file, parts

    def _python_declaring_class(self, module_file: str, name: str) -> tuple[str, str]:
        """``(declaring file, declared name)`` for *name* read in *module_file*,
        a package ``__init__`` re-export followed to where it is declared."""
        declaring = self._barrel_origins.get(module_file, {}).get(name) or module_file
        if declaring != module_file:
            binding = self._import_bindings.get(module_file, {}).get(name)
            name = (binding.exported_name if binding else None) or name
        return declaring, name

    def _python_submodule(self, module_file: str, name: str) -> str | None:
        """The submodule *name* of the package at *module_file*, or None.

        Only a package has submodules. An attribute the ``__init__`` itself
        binds (a value, or an import of another module) shadows the
        submodule file, so it answers instead of the path guess.
        """
        if posixpath.basename(module_file) != "__init__.py":
            return None
        if self._published(module_file, name, top_level=True) is not None:
            return None
        binding = self._import_bindings.get(module_file, {}).get(name)
        if binding is not None:
            return self._python_binding_module(module_file, binding)
        package = posixpath.dirname(module_file)
        candidates = [
            candidate
            for candidate in (f"{package}/{name}.py", f"{package}/{name}/__init__.py")
            if candidate in self._parsed_files
        ]
        return candidates[0] if len(candidates) == 1 else None

    def _python_nested_class(
        self, found: tuple[str, str, str], parts: list[str]
    ) -> tuple[str, str, str] | None:
        """*found* walked through the classes nested in it that *parts* names."""
        file_path, class_id, tier = found
        for part in parts:
            class_id = f"{class_id}::{part}"
            symbol = self._symbols_by_id.get(class_id)
            if symbol is None or symbol.kind != "class":
                return None
        return file_path, class_id, tier

    def _python_from_imported_module(
        self, file_path: str, receiver_name: str | None, caller_id: str
    ) -> str | None:
        """The submodule file ``from pkg import util`` binds *receiver_name* to.

        ``util.warn()`` then reads as a module call, so an ``__init__``
        re-export of ``warn`` is followed as ``import pkg.util as util``
        already was. A name the caller rebinds, one rebound at module
        scope, or imports that disagree on the module bind nothing here.
        """
        if not receiver_name or self._language_of(file_path) != "python":
            return None
        binding = self._import_bindings.get(file_path, {}).get(receiver_name)
        if binding is None or binding.is_module_alias:
            return None
        module_file = self._module_bound(binding)
        if module_file is None or not self._python_imports_agree(
            file_path, receiver_name, module_file
        ):
            return None
        if self._python_module_name_rebound(file_path, caller_id, receiver_name):
            return None
        return module_file

    def _python_module_name_rebound(self, file_path: str, caller_id: str, name: str) -> bool:
        """Whether *name* is rebound at module scope or by the caller, so an
        import of it no longer proves what a call through it reaches."""
        return self._bound_outside_imports(file_path, [], name) or self._python_name_rebound(
            file_path, caller_id, name
        )

    def _python_classmethod_returned_class(self, symbol: Symbol, path: str) -> str | None:
        """The class a ``@classmethod`` returning only ``cls(..)`` builds.

        ``script = ScriptDirectory.from_config(config)`` holds a
        ``ScriptDirectory`` though ``from_config`` annotates nothing. Every
        return must construct the first parameter and nothing else, the
        body must not yield or fall through, and that parameter must not be
        rebound, shadowed by a nested def or class, or made ``global``.
        A metaclass owner types nothing: its ``cls`` is a class it makes,
        so ``cls()`` is that class's instance, not the metaclass's. A
        decorator beside ``@classmethod`` may replace the function, so it
        types nothing either.
        """
        class_id = self._python_classmethod_owner(symbol)
        cls_name = self._python_classmethod_cls_name(symbol)
        if class_id is None or cls_name is None:
            return None
        if not self._python_classmethod_body_returns_cls(symbol, path, cls_name):
            return None
        return class_id

    def _python_classmethod_owner(self, symbol: Symbol) -> str | None:
        """The class a plain ``@classmethod`` *symbol* belongs to, else None.

        A decorator beside ``@classmethod`` may replace the function, so
        it types nothing. A metaclass owner types nothing either: its
        ``cls`` is a class it makes, so ``cls()`` is that class's
        instance, not the metaclass's.
        """
        if not self._is_plain_classmethod(symbol):
            return None
        class_id = symbol.id.rpartition("::")[0]
        owner = self._symbols_by_id.get(class_id)
        if owner is None or owner.kind != "class" or self._python_metaclass(class_id):
            return None
        return class_id

    def _is_plain_classmethod(self, symbol: Symbol) -> bool:
        """Whether *symbol* is a method decorated with ``@classmethod`` alone."""
        return (
            symbol.kind == "method"
            and bool(symbol.decorators)
            and {decorator_base(d) for d in symbol.decorators} == {"classmethod"}
        )

    def _python_classmethod_cls_name(self, symbol: Symbol) -> str | None:
        """The first parameter's name, the class a classmethod receives."""
        parameters = signature_parameters(symbol.signature or "") or []
        if not parameters:
            return None
        cls_name = re.split(r"[:=]", parameters[0], maxsplit=1)[0].strip().lstrip("*")
        return cls_name if cls_name.isidentifier() else None

    def _python_classmethod_body_returns_cls(
        self, symbol: Symbol, path: str, cls_name: str
    ) -> bool:
        """Whether *symbol*'s body returns only ``cls_name(..)``, never yields
        or falls through, and never rebinds *cls_name*."""
        lines = self._lines_of(path)
        body = self._own_body_lines(symbol, path)
        if self._python_cls_shadowed(symbol, path, body, cls_name):
            return False
        if not self._python_returns_scan(lines, body, cls_name):
            return False
        return _ends_in_return(lines, body, symbol.start_line)

    def _python_returns_scan(self, lines: list[str], body: list[int], cls_name: str) -> bool:
        """Whether *body* holds at least one return, every return constructs
        ``cls_name(..)`` and nothing else, and nothing yields."""
        returns = 0
        for n in body:
            text = lines[n - 1] if n <= len(lines) else ""
            if _YIELD.search(text):
                return False
            ret = _RETURN.match(text)
            if ret is None:
                continue
            returns += 1
            if not self._returns_only_cls_call(lines, body, n, ret.group(1), cls_name):
                return False
        return returns > 0

    def _python_cls_shadowed(
        self, symbol: Symbol, path: str, body: list[int], cls_name: str
    ) -> bool:
        """Whether *cls_name* is rebound inside *symbol*'s own body.

        A nested def or class of the name, a ``global``/``nonlocal``/``del``
        of it, or any other binding below the ``def`` header (an assignment,
        a ``for`` or ``as`` target, a lambda parameter) shadows the class
        the parameter arrived as.
        """
        if self._python_nested_def_named(symbol, path, cls_name):
            return True
        lines = self._lines_of(path)
        opened = _def_body_opened(lines, body, symbol.start_line)
        if self._python_cls_global_or_del(lines, body, opened, cls_name):
            return True
        own = set(body)
        return any(
            bound == cls_name and opened < line and line in own
            for line, _, bound in self._binding_positions_for(path, "python")
        )

    def _python_nested_def_named(self, symbol: Symbol, path: str, name: str) -> bool:
        """Whether a def or class of *name* is nested inside *symbol*."""
        parsed = self._parsed_files.get(path)
        return any(
            s.name == name
            and (s.kind in _FUNCTION_KINDS or s.kind in _TYPE_KINDS)
            and symbol.start_line < s.start_line <= symbol.end_line
            for s in (parsed.symbols if parsed is not None else ())
        )

    def _python_cls_global_or_del(
        self, lines: list[str], body: list[int], opened: int, cls_name: str
    ) -> bool:
        """Whether the body below the ``def`` header at *opened* makes
        *cls_name* ``global``/``nonlocal`` or deletes it."""
        word = re.escape(cls_name)
        shadow = re.compile(rf"\b(?:global|nonlocal|del)\b[^#\n]*\b{word}\b")
        return any(shadow.search(lines[n - 1]) for n in body if opened < n <= len(lines))

    def _returns_only_cls_call(
        self, lines: list[str], body: list[int], start: int, rest: str, cls_name: str
    ) -> bool:
        """Whether the return at *start* returns ``cls_name(..)`` and nothing else.

        The call may spread over the body's following lines; what follows
        its closing parenthesis, a comment aside, must be nothing, so
        ``return cls().run()`` and ``return cls() or x`` type nothing.
        """
        text = rest.strip()
        if not re.match(rf"{re.escape(cls_name)}\s*\(", text):
            return False
        own = set(body)
        depth = 0
        for n in range(start, max(body, default=start) + 1):
            if n not in own or n > len(lines):
                return False
            chunk = text if n == start else lines[n - 1]
            depth, verdict = self._scan_cls_call_chunk(chunk, depth)
            if verdict is not None:
                return verdict
        return False

    def _scan_cls_call_chunk(self, chunk: str, depth: int) -> tuple[int, bool | None]:
        """Scan one line of a ``cls(..)`` call at bracket *depth*.

        Returns the depth the line leaves and, where the call closes or
        unbalances on it, the verdict: True only where nothing but a
        comment or ``;`` follows the closing parenthesis.
        """
        for index, char in enumerate(chunk):
            if char == "#":
                break
            if char in "([{":
                depth += 1
            elif char in ")]}":
                depth -= 1
                if depth == 0:
                    tail = chunk[index + 1 :].split("#", 1)[0].strip().rstrip(";")
                    return depth, not tail.strip()
                if depth < 0:
                    return depth, False
        return depth, None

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

    def _own_body_lines(self, symbol: Symbol, path: str) -> list[int]:
        """*symbol*'s lines, its signature's included, outside any def or class nested in it."""
        parsed = self._parsed_files.get(path)
        nested = [
            (s.start_line, s.end_line)
            for s in (parsed.symbols if parsed is not None else ())
            if (s.kind in _FUNCTION_KINDS or s.kind in _TYPE_KINDS)
            and symbol.start_line < s.start_line <= symbol.end_line
        ]
        return [
            n
            for n in range(symbol.start_line, symbol.end_line + 1)
            if not any(start <= n <= end for start, end in nested)
        ]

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

    def _bound_outside_imports(self, path: str, body: list[int], name: str) -> bool:
        """Whether *name* is bound, in *body* or at module scope, other than by an import.

        A def or class of that name anywhere in the file counts.
        """
        lines = self._lines_of(path)
        own = set(body)
        parsed = self._parsed_files.get(path)
        defined = [
            s
            for s in (parsed.symbols if parsed is not None else ())
            if s.kind in _FUNCTION_KINDS or s.kind in _TYPE_KINDS
        ]
        if any(s.name == name for s in defined):
            return True
        scoped = [(s.start_line, s.end_line) for s in defined]
        for line, _, bound in self._binding_positions_for(path, "python"):
            if bound != name or line > len(lines) or _IMPORT_LINE.match(lines[line - 1]):
                continue
            if line in own or not any(start <= line <= end for start, end in scoped):
                return True
        return False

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
