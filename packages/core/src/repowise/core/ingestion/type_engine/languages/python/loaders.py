"""Classes loaded by a text that names them: ``get_class("shop.cart", "Cart")``.

A function counts as a loader only where what it hands back comes from code that imports
by name, through whatever functions of the repo are in between. The text of a call then
has to name one class of the repo. Anything else is left unknown.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from ...definitions import Frame
from ...facts import Expr
from ...index import MemberInfo
from ...types import Type
from .operations import Argument, placement
from .program import is_method

if TYPE_CHECKING:
    from .reading import PythonReader


class Loader(NamedTuple):
    #: The parameters that go into the name of what is loaded.
    params: frozenset[int]
    #: Whether the first text is the label of a Django app, and the class is in its models.
    app: bool


_IMPORTERS = frozenset(
    {
        "importlib.__import__",
        "importlib.import_module",
        "pkgutil.resolve_name",
        "django.utils.module_loading.import_string",
        "werkzeug.utils.import_string",
    }
)
_MODELS = "django.apps.apps.get_model"
_GETATTR = "~builtins::getattr()#0"
_DOTTED = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*")
_MAX_DEPTH = 30

#: The texts one argument writes out: one, or a tuple for a list of them.
Texts = str | tuple[str, ...]
Args = Sequence[tuple[str | None, Expr]]


def loaded(reader: PythonReader, target: Type, args: Args) -> Type:
    """The class that a call of *target* loads by the texts among *args*, a tuple of them
    for a list of names; None where that is not certain."""
    if target is None or not any(_texts(expr) for _, expr in args):
        return None
    if target[0] == "x":
        app = target[1] == _MODELS
        if not app and target[1] not in _IMPORTERS:
            return None
        given = [_texts(expr) if label is None else None for label, expr in args]
        return _named_by(reader, given, None, app)
    if target[0] != "b":
        return None
    function = reader.index.member(target[1])
    loader = _loader(reader, function) if function is not None else None
    if function is None or loader is None:
        return None
    held = _by_parameter(function, target, args)
    if held is None:
        return None
    texts, package = [], None
    for i in sorted(loader.params):
        if i in held:
            texts.append(_texts(held[i]))
        elif isinstance(default := _texts(function.decl.params[i].default), str):
            package = default
    return _named_by(reader, texts, package, loader.app)


def _texts(expr: Any) -> Texts | None:
    if not expr:
        return None
    if expr[0] == "lit" and expr[1] == "str" and len(expr) > 2:
        written: str | None = expr[2]
        return written if written and _DOTTED.fullmatch(written.replace(":", ".")) else None
    if expr[0] in ("list", "tuple"):
        each = [_texts(one) for one in expr[1]]
        if each and all(isinstance(one, str) for one in each):
            return tuple(each)  # type: ignore[arg-type]
    return None


def _named_by(reader: PythonReader, texts: Sequence[Texts | None], package: str | None, app: bool) -> Type:
    """The class named by a module and a name, or by both in one text."""
    if len(texts) == 1 and isinstance(whole := texts[0], str):
        module, _, name = whole.replace(":", ".").rpartition(".")
        return reader.program.class_in(module, name, None, app, alone=True) if module else None
    if len(texts) != 2 or not isinstance(module := texts[0], str) or texts[1] is None:
        return None
    if isinstance(names := texts[1], str):
        return reader.program.class_in(module, names, package, app)
    return ("t", tuple(reader.program.class_in(module, name, package, app) for name in names), ())


def _by_parameter(function: MemberInfo, target: Any, args: Args) -> dict[int, Expr] | None:
    """Which expression each parameter is given, None where that cannot be told."""
    skipped = 1 if target[2] is not None and is_method(function) else 0
    placed = placement(function.decl.params[skipped:], [Argument(label) for label, _ in args])
    if placed is None or None in placed:
        return None
    return {skipped + at: expr for at, (_, expr) in zip(placed, args, strict=True) if at is not None}


def _loader(reader: PythonReader, function: MemberInfo) -> Loader | None:
    """How *function* loads what it hands back, None where it does not."""

    def compute() -> Loader | None:
        asked = reader.program.member(function.id)
        own = type(reader)(reader.program, asked)
        return _Trace(own).of(asked.decl.value, Frame(asked.place), 0)

    return reader.index.answer(("loader", function.id), compute, None)


class _Trace:
    """Follows what one function hands back to where it comes from."""

    def __init__(self, reader: PythonReader) -> None:
        self._reader = reader
        self._seen: set[int] = set()

    def of(self, expr: Any, env: Frame, depth: int) -> Loader | None:
        if not expr or depth > _MAX_DEPTH or id(expr) in self._seen:
            return None
        self._seen.add(id(expr))
        form = expr[0]
        if form == "slice":
            return self.of(expr[2], Frame(env.at, expr[1]), depth + 1)
        if form == "call":
            return self._call(expr, env, depth)
        parts: Sequence[Expr] = ()
        if form == "use":
            parts = [env.defs[i] for i in expr[1]]
        elif form in ("returned", "list", "tuple"):
            parts = expr[1]
        elif form in ("choice", "bool"):
            parts = expr[-2:]
        elif form == "narrow" or (form == "item" and expr[2] and expr[2][:2] == ("lit", "int")):
            parts = expr[1:2]
        elif form in ("declared", "comp"):
            parts = expr[2:3]
        found = [one for part in parts if (one := self.of(part, env, depth + 1)) is not None]
        if not found:
            return None
        return Loader(frozenset().union(*(one.params for one in found)), any(one.app for one in found))

    def _call(self, expr: Any, env: Frame, depth: int) -> Loader | None:
        _, target, args = expr
        every = [value for _, value in args]
        t = self._reader.read(target, env)
        if target == ("global", "__import__") or (t is not None and t[0] == "x" and t[1] in _IMPORTERS):
            return Loader(_parameters(every, env), False)
        if t is not None and t[:2] == ("x", _MODELS):
            return Loader(_parameters(every, env), True)
        if t is not None and t[0] == "b":
            if t[1] == _GETATTR and len(every) > 1:
                holder = self.of(every[0], env, depth + 1)
                return holder and holder._replace(params=holder.params | _parameters(every[1:2], env))
            return self._through(t, args, env)
        # A loader that was itself loaded, from a setting, and is handed the texts.
        inner = self.of(target, env, depth + 1)
        params = _parameters(every, env) if inner is not None and not inner.params else None
        return inner._replace(params=params) if inner is not None and params else None

    def _through(self, target: Any, args: Args, env: Frame) -> Loader | None:
        """By another function of the repo."""
        function = self._reader.index.member(target[1])
        inner = _loader(self._reader, function) if function is not None else None
        held = _by_parameter(function, target, args) if function is not None and inner is not None else None
        if inner is None or held is None:
            return None
        return inner._replace(params=_parameters([held[i] for i in inner.params if i in held], env))


def _parameters(exprs: Sequence[Expr], env: Frame) -> frozenset[int]:
    """The parameters of the function that *exprs* are made of."""
    found: set[int] = set()
    pending: list[Any] = list(exprs)
    followed: set[int] = set()
    while pending:
        expr = pending.pop()
        if not isinstance(expr, tuple) or not expr:
            continue
        if expr[0] == "param":
            found.add(expr[2])
        elif expr[0] == "use":
            pending += [env.defs[i] for i in expr[1] if i not in followed]
            followed.update(expr[1])
        else:
            pending += expr
    return frozenset(found)
