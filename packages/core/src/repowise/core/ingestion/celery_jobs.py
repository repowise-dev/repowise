"""Celery: which functions are tasks, and where the code starts one.

``send_email.delay(1)`` puts ``send_email`` on a queue, for a worker to run.
The method's name proves nothing (RQ, a debounced function and a repository's
own queue have ``delay`` too), so a send counts only when its receiver resolves
to a function a Celery decorator makes a task.

That decorator is often not Celery's own name: ``task = app.task`` in another
module, a Flask-style ``make_celery()``, or a wrapper that applies it.
:func:`celery_names` reads what each module says of such names, and
:class:`CeleryTasks` follows them through the imports.

A send may also be handed over uncalled, as the first argument of ``partial`` or
as an argument of ``on_commit``.

Ceiling: a class task (``class Sync(Task)``) and ``send_task("name")`` give
nothing. A name both defined and imported in one module is read as the defined
one.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import Literal

from .decorator_names import decorator_base
from .import_index import ImportNameMaps
from .models import CallSite, Import, NamedBinding, ParsedFile, Symbol
from .resolved_call import ResolvedCall

__all__ = ["CeleryTasks", "celery_names", "starts_a_task", "task_uses", "uses_a_task_method"]

#: Methods of a task that start it.
START_METHODS = frozenset({"delay", "apply_async"})
#: Methods that only name it, for a schedule or a chain another call starts.
_SIGNATURE_METHODS = frozenset({"s", "si"})
_TASK_METHODS = START_METHODS | _SIGNATURE_METHODS
#: Calls that may be handed a send to make later.
_HANDOVERS = frozenset({"partial", "on_commit"})

_Kind = Literal["class", "app", "builder", "decorator"]
#: What the ``celery`` package holds under these names, its older modules included.
_CELERY: dict[str, _Kind] = {
    "Celery": "class",
    "app.Celery": "class",
    "app.base.Celery": "class",
    "current_app": "app",
    "app.current_app": "app",
    "_state.current_app": "app",
    "shared_task": "decorator",
    "app.shared_task": "decorator",
    "task": "decorator",
    "task.task": "decorator",
    "task.periodic_task": "decorator",
    "task.base.periodic_task": "decorator",
    "decorators.task": "decorator",
    "decorators.periodic_task": "decorator",
}
#: Where :meth:`CeleryTasks._defined` finds a name of the package itself.
_PACKAGE = "celery"
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def celery_names(tree: ast.Module) -> frozenset[tuple[str, str, str]]:
    """``(name, how, what)`` for each module-level name that may lead to a task decorator.

    *how* is ``is`` (``task = app.task``), ``made`` (``app = Celery()``) or
    ``uses`` (a function that decorates with, or returns a call of, *what*).
    Only names that mention a task or Celery are kept; whether they are
    Celery's is asked once every module is read.
    """
    found: set[tuple[str, str, str]] = set()
    renamed = _renamed_from_celery(tree)
    for stmt in _statements(tree.body):
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            how = "made" if isinstance(stmt.value, ast.Call) else "is"
            what = _dotted(stmt.value.func if isinstance(stmt.value, ast.Call) else stmt.value)
            if what and _may_lead_to_celery(what, renamed):
                found.update((t.id, how, what) for t in targets if isinstance(t, ast.Name))
        elif isinstance(stmt, _FUNCTIONS):
            found.update((stmt.name, "uses", what) for what in _applied(stmt, renamed))
    return frozenset(found)


def _statements(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """The statements of a module, those under an ``if`` or a ``try`` included."""
    for stmt in body:
        yield stmt
        if isinstance(stmt, (ast.If, ast.Try)):
            yield from _statements(stmt.body)
            yield from _statements(stmt.orelse)
        if isinstance(stmt, ast.Try):
            for handler in stmt.handlers:
                yield from _statements(handler.body)


def _applied(
    fn: ast.FunctionDef | ast.AsyncFunctionDef, renamed: set[str]
) -> Iterator[str]:
    """What makes the thing *fn* returns: a decorator of a nested function, or a call."""
    nodes = [node for node in ast.walk(fn) if node is not fn]
    returned = {
        name.id
        for node in nodes
        if isinstance(node, ast.Return) and node.value is not None
        for name in ast.walk(node.value)
        if isinstance(name, ast.Name)
    }
    for node in nodes:
        for expr in _makers(node, returned):
            what = _dotted(expr)
            if what and _may_lead_to_celery(what, renamed):
                yield what


def _makers(node: ast.AST, returned: set[str]) -> list[ast.expr]:
    """What *node* makes one of the *returned* names with, or the call it returns."""
    if isinstance(node, _FUNCTIONS):
        return node.decorator_list if node.name in returned else []
    if not isinstance(node, (ast.Return, ast.Assign)) or not isinstance(node.value, ast.Call):
        return []
    if isinstance(node, ast.Return):
        return [node.value]
    named = {target.id for target in node.targets if isinstance(target, ast.Name)}
    return [node.value] if named & returned else []


def _renamed_from_celery(tree: ast.Module) -> set[str]:
    """``job`` for ``from celery import shared_task as job``."""
    return {
        alias.asname
        for stmt in _statements(tree.body)
        if isinstance(stmt, ast.ImportFrom)
        and (stmt.module or "").partition(".")[0] == _PACKAGE
        for alias in stmt.names
        if alias.asname
    }


def _may_lead_to_celery(what: str, renamed: set[str]) -> bool:
    if what.partition(".")[0] in renamed:
        return True
    last = what.rpartition(".")[2].lower()
    return "task" in last or "celery" in last or last == "current_app"


def _dotted(node: ast.expr | None) -> str | None:
    """``app.task`` for ``app.task``, ``app.task(bind=True)`` and ``app.task()(fn)``;
    ``Celery`` for ``Celery[MyTask]``."""
    while isinstance(node, (ast.Call, ast.Subscript)):
        node = node.func if isinstance(node, ast.Call) else node.value
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)])


def uses_a_task_method(calls: list[CallSite]) -> bool:
    return any(
        call.target_name in _HANDOVERS
        or (call.receiver_name and call.target_name in _TASK_METHODS)
        for call in calls
    )


def task_uses(tree: ast.Module, calls: list[CallSite]) -> list[CallSite]:
    """The *calls* that start or name a task if their receiver is one, and the
    sends handed over uncalled, each as a call made where it is handed over.

    A receiver the code binds itself (a parameter, a local, a module variable)
    is left out: it is neither an import nor a function of the module.
    """
    if not uses_a_task_method(calls):
        return []
    scopes = [
        _Scope(node)
        for node in ast.walk(tree)
        if isinstance(node, (*_FUNCTIONS, *_COMPREHENSIONS, ast.Lambda, ast.ClassDef))
    ]
    module = _bound_in(tree)
    found = []
    for call in [*calls, *_handed_over(tree, calls)]:
        if not call.receiver_name or call.target_name not in _TASK_METHODS:
            continue
        around = [scope for scope in scopes if scope.start <= call.line <= scope.end]
        inner = max(around, key=lambda scope: scope.start, default=None)
        # Only code directly in a class body sees the names bound there.
        seen = (scope.names for scope in around if scope is inner or not scope.is_class)
        if call.receiver_name.partition(".")[0] not in module.union(*seen):
            found.append(call)
    return found


def _handed_over(tree: ast.Module, calls: list[CallSite]) -> Iterator[CallSite]:
    """``x.delay`` in ``partial(x.delay, 1)`` or ``on_commit(x.delay)``."""
    # The parser's record of the outer call says which function makes it.
    outer = {(c.line, c.target_name): c for c in calls if c.target_name in _HANDOVERS}
    if not outer:
        return
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = _reference(node.func) or ""
        name = func.rpartition(".")[2]
        if func in ("partial", "functools.partial"):
            handed = node.args[:1]
        elif name == "on_commit":
            handed = [*node.args, *(keyword.value for keyword in node.keywords)]
        else:
            continue
        if (call := outer.get((node.lineno, name))) is None:
            continue
        for arg in handed:
            if (
                isinstance(arg, ast.Attribute)
                and arg.attr in START_METHODS
                and (receiver := _reference(arg.value))
            ):
                yield CallSite(arg.attr, receiver, call.caller_symbol_id, call.line, None)


def _reference(node: ast.expr) -> str | None:
    """``a.b`` for a plain name or attribute chain, None where it holds a call or index."""
    inner = node
    while isinstance(inner, ast.Attribute):
        inner = inner.value
    return _dotted(node) if isinstance(inner, ast.Name) else None


def starts_a_task(call: CallSite) -> bool:
    return call.target_name in START_METHODS


class _Scope:
    """The lines a function, class body or comprehension spans, and the names bound there."""

    def __init__(self, node: ast.AST) -> None:
        body = getattr(node, "body", None)
        first = body[0] if isinstance(body, list) else node
        # Defaults and decorators are read outside it.
        self.start: int = first.lineno
        self.end: int = node.end_lineno or first.lineno
        self.is_class = isinstance(node, ast.ClassDef)
        self.names = _bound_in(node)


def _bound_in(scope: ast.AST) -> set[str]:
    """Names *scope* itself binds other than by an import, a module's functions aside."""
    names = (
        {arg.arg for arg in ast.walk(scope.args) if isinstance(arg, ast.arg)}
        if isinstance(scope, (*_FUNCTIONS, ast.Lambda))
        else set()
    )
    body = getattr(scope, "body", [])
    if isinstance(scope, _COMPREHENSIONS):
        body = [part.target for part in scope.generators]
    waiting = list(body) if isinstance(body, list) else [body]
    while waiting:
        node = waiting.pop()
        if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            if not isinstance(scope, ast.Module):
                names.add(node.name)
        elif not isinstance(node, (ast.Lambda, *_COMPREHENSIONS)) and not _is_fallback(node):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                names.add(node.id)
            waiting.extend(ast.iter_child_nodes(node))
    return names


def _is_fallback(node: ast.AST) -> bool:
    """``run = None``, for where the import of ``run`` failed."""
    return (
        isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and node.value.value is None
    )


class CeleryTasks:
    """Which function a receiver names, and whether it is a Celery task.

    Over every parsed file, whose imports are resolved first.
    """

    def __init__(self, parsed_files: dict[str, ParsedFile], maps: ImportNameMaps) -> None:
        self._files = parsed_files
        self._maps = maps
        self._functions: dict[str, dict[str, Symbol]] = {}
        self._facts: dict[str, dict[str, list[tuple[str, str]]]] = {}
        self._kinds: dict[tuple[str, str], _Kind | None] = {}

    def used(self, path: str, call: CallSite) -> ResolvedCall | None:
        """The task *call* (one of :func:`task_uses`) starts or names, None for anything else."""
        receiver = call.receiver_name or ""
        found = self._defined(path, receiver, call.line)
        if found is None or found[0] == _PACKAGE:
            return None
        home, name = found
        task = self._functions_of(home).get(name)
        if task is None or not self._is_task(home, task):
            return None
        origin, confidence = (
            ("same_file", 0.95)
            if home == path
            else ("module_alias", 0.88)
            if "." in receiver
            else ("import_scoped", 0.90)
        )
        return ResolvedCall(call.caller_symbol_id or "", task.id, confidence, call.line, origin)

    def _is_task(self, path: str, function: Symbol) -> bool:
        return any(
            self._kind(path, decorator_base(text)) == "decorator" for text in function.decorators
        )

    # --- names -------------------------------------------------------------

    def _defined(
        self,
        path: str,
        dotted: str,
        line: int | None = None,
        seen: set[tuple[str, str]] | None = None,
    ) -> tuple[str, str] | None:
        """The file that defines the first name of *dotted*, read in *path*, and
        *dotted* as that file writes it. ``(celery, ...)`` for a name of the package.

        *seen* holds what this search has already read, for modules that import each other."""
        parsed = self._files.get(path)
        seen = set() if seen is None else seen
        if parsed is None or parsed.file_info.language != "python" or (path, dotted) in seen:
            return None
        seen.add((path, dotted))
        head = dotted.partition(".")[0]
        scoped = self._maps.local_binding(path, head, line)
        if scoped is not None:
            binding, guessed = scoped
            if binding is None or guessed:
                return None
            return self._through_import(parsed, binding, dotted, seen)
        if head in self._functions_of(path) or head in self._facts_of(path):
            return path, dotted
        # ``import a.b`` binds ``a.b``, so the longest name that fits, and of two the later.
        fits = sorted(
            (
                binding
                for imp in parsed.imports
                for binding in imp.bindings
                if dotted == binding.local_name or dotted.startswith(f"{binding.local_name}.")
            ),
            key=lambda b: len(b.local_name),
        )
        if fits:
            return self._through_import(parsed, fits[-1], dotted, seen)
        return self._through_star(parsed, dotted, seen)

    def _through_star(
        self, parsed: ParsedFile, dotted: str, seen: set[tuple[str, str]]
    ) -> tuple[str, str] | None:
        for imp in reversed(parsed.imports):
            if "*" not in imp.imported_names:
                continue
            if self._of_celery(imp, dotted):
                if _celery_kind(name := _in_package(imp, dotted)):
                    return _PACKAGE, name
            elif imp.resolved_file and (
                found := self._defined(imp.resolved_file, dotted, seen=seen)
            ):
                return found
        return None

    def _through_import(
        self, parsed: ParsedFile, binding: NamedBinding, dotted: str, seen: set[tuple[str, str]]
    ) -> tuple[str, str] | None:
        rest = dotted[len(binding.local_name) + 1 :]
        name = ".".join(filter(None, (binding.exported_name, rest)))
        for imp in parsed.imports:
            if binding in imp.bindings and self._of_celery(imp, name):
                return _PACKAGE, _in_package(imp, name)
        source = binding.source_file
        if source is None or not name:
            return None
        if binding.is_module_alias or binding.exported_name is None:
            return self._defined(source, rest, seen=seen) if rest else None
        found = self._defined(source, name, seen=seen)
        if found is None and rest and binding.exported_name == _module_name(source):
            # ``from pkg import tasks``: the name is the file itself.
            return self._defined(source, rest, seen=seen)
        return found

    def _of_celery(self, imp: Import, name: str) -> bool:
        """Whether *imp* reads *name* from the package, not from a ``celery.py`` here
        that declares it. The import resolver also finds such a file for a project
        whose own ``app/celery.py`` imports the package."""
        if imp.is_relative or imp.module_path.partition(".")[0] != _PACKAGE:
            return False
        here = self._files.get(imp.resolved_file or "")
        head = name.partition(".")[0]
        return here is None or not (
            head in self._facts_of(here.file_info.path)
            or any(sym.name == head and sym.parent_name is None for sym in here.symbols)
        )

    def _functions_of(self, path: str) -> dict[str, Symbol]:
        """The module-level functions of *path* by name."""
        if path not in self._functions:
            self._functions[path] = {
                sym.name: sym
                for sym in self._files[path].symbols
                if sym.kind == "function" and sym.parent_name is None
            }
        return self._functions[path]

    def _facts_of(self, path: str) -> dict[str, list[tuple[str, str]]]:
        if path not in self._facts:
            by_name = self._facts[path] = {}
            for name, how, what in sorted(self._files[path].celery_names):
                by_name.setdefault(name, []).append((how, what))
        return self._facts[path]

    # --- kinds -------------------------------------------------------------

    def _kind(
        self, path: str, dotted: str, search: dict[tuple[str, str], _Kind | None] | None = None
    ) -> _Kind | None:
        """What *dotted* is to Celery in *path*. Names that hold each other lead nowhere.

        *search* holds the answers met on the way. In a cycle they depend on where
        the search began, so only the first name's is kept."""
        found = self._defined(path, dotted)
        if found is None:
            return None
        home, name = found
        if home == _PACKAGE:
            return _celery_kind(name)
        head, _, rest = name.partition(".")
        key = (home, head)
        known = self._kinds if key in self._kinds else search or {}
        if key in known:
            return _attribute(known[key], rest)
        below = {} if search is None else search
        below[key] = None
        kinds = (
            _made(how, self._kind(home, what, below))
            for how, what in self._facts_of(home).get(head, ())
        )
        below[key] = next(filter(None, kinds), None)
        if search is None:
            self._kinds[key] = below[key]
        return _attribute(below[key], rest)


def _module_name(path: str) -> str:
    """``tasks`` for ``pkg/tasks.py`` and ``pkg/tasks/__init__.py``."""
    file = PurePosixPath(path)
    return file.parent.name if file.stem == "__init__" else file.stem


def _in_package(imp: Import, name: str) -> str:
    """*name* as *imp* reads it, from the top of the package."""
    return ".".join(filter(None, (imp.module_path.partition(".")[2], name)))


def _celery_kind(name: str) -> _Kind | None:
    """What *name* of the package is: the longest known name, then the attributes left."""
    parts = name.split(".")
    for end in range(len(parts), 0, -1):
        if kind := _CELERY.get(".".join(parts[:end])):
            return _attribute(kind, ".".join(parts[end:]))
    return None


def _attribute(kind: _Kind | None, dotted: str) -> _Kind | None:
    """What ``.dotted`` of a thing of *kind* is."""
    for name in filter(None, dotted.split(".")):
        kind = "decorator" if kind == "app" and name in ("task", "periodic_task") else None
    return kind


def _made(how: str, kind: _Kind | None) -> _Kind | None:
    """What a name is that stands for, is made by, or applies a thing of *kind*."""
    if how == "is":
        return kind
    if how == "made":
        return "app" if kind in ("class", "builder") else None
    if kind in ("class", "builder"):
        return "builder"
    return "decorator" if kind == "decorator" else None
