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
    app: bool = False
    #: Whether it hands back the module, and not something in it.
    module: bool = False
    #: Whether the texts can be the name as given, with nothing put before or behind them.
    whole: bool = True
    #: Where it looks for modules when it is not told.
    package: str | None = None


_IMPORTERS = {
    "importlib.__import__": Loader(frozenset({0}), module=True),
    "importlib.import_module": Loader(frozenset({0}), module=True),
    "pkgutil.resolve_name": Loader(frozenset({0})),
    "django.utils.module_loading.import_string": Loader(frozenset({0})),
    "werkzeug.utils.import_string": Loader(frozenset({0})),
    "django.apps.apps.get_model": Loader(frozenset({0, 1}), app=True),
}
_GETATTR = "~builtins::getattr()#0"
#: Methods of a text that give parts of it.
_SPLITS = frozenset({"split", "rsplit", "partition", "rpartition", "strip"})
_DOTTED = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*")
_MAX_DEPTH = 30

#: The texts one argument writes out: one, or a tuple for a list of them.
Texts = str | tuple[str, ...]
Args = Sequence[tuple[str | None, Expr]]


def loaded(reader: PythonReader, target: Type, args: Args) -> Type:
    """The class that a call of *target* loads by the texts among *args*, a tuple of them
    for a list of names; None where that is not certain."""
    if not any(_texts(expr) for _, expr in args):
        return None
    loader, given = _asked(reader, target, args)
    if loader is None or loader.module:
        return None
    return _named_by(reader, loader, [_texts(expr) for expr in given])


def _asked(reader: PythonReader, target: Type, args: Args) -> tuple[Loader | None, list[Expr]]:
    """The loader that *target* is, and what the call gives it for each part of the name.
    No loader where a part is missing."""
    if target is None or target[0] not in ("x", "b"):
        return None, []
    if target[0] == "x":
        loader = _IMPORTERS.get(target[1])
        given = [expr for label, expr in args[: len(loader.params)] if label is None] if loader else []
        return (loader if given else None), given
    function = reader.index.member(target[1])
    loader = _loader(reader, function) if function is not None else None
    held = _by_parameter(function, target, args) if function is not None and loader is not None else None
    if function is None or loader is None or held is None:
        return None, []
    return _with_defaults(loader, function, held)


def _with_defaults(
    loader: Loader, function: MemberInfo, held: dict[int, Expr]
) -> tuple[Loader | None, list[Expr]]:
    left_out = sorted(loader.params - held.keys())
    if left_out:
        default = _texts(function.decl.params[left_out[0]].default)
        if len(left_out) > 1 or loader.package is not None or not isinstance(default, str):
            return None, []
        loader = loader._replace(whole=False, package=default)
    return loader, [held[i] for i in sorted(loader.params & held.keys())]


def _texts(expr: Any) -> Texts | None:
    if expr and expr[0] in ("list", "tuple"):
        each = [_text(one) for one in expr[1]]
        known = tuple(one for one in each if one is not None)
        return known if known and len(known) == len(each) else None
    return _text(expr)


def _text(expr: Any) -> str | None:
    if not expr or expr[:2] != ("lit", "str") or len(expr) < 3:
        return None
    written: str | None = expr[2]
    return written if written and _DOTTED.fullmatch(written.replace(":", ".")) else None


def _named_by(reader: PythonReader, loader: Loader, texts: list[Texts | None]) -> Type:
    """The class named by a module and a name, or by both in one text."""
    alone = len(texts) == 1
    if alone and isinstance(texts[0], str):
        module, _, name = texts[0].replace(":", ".").rpartition(".")
        texts = [module, name]
    if len(texts) != 2 or not texts[0] or not isinstance(texts[0], str) or texts[1] is None:
        return None
    files = _files(reader, loader, texts[0], alone)
    if isinstance(names := texts[1], str):
        return reader.program.class_in(files, names)
    return ("t", tuple(reader.program.class_in(files, name) for name in names), ())


def _files(reader: PythonReader, loader: Loader, module: str, alone: bool) -> list[str]:
    """The files that *module* may be. *alone*: the one text there is names it."""
    ending = reader.program.modules.ending
    if loader.whole:
        return ending(f"{module}.models") if loader.app else ending(module, whole=True)
    if loader.app:
        return []
    packaged = ending(f"{loader.package}.{module}", whole=True) if loader.package else []
    return packaged if packaged or alone else ending(module)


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
        #: By ``id()``. Held, for the id of what is gone may be given again.
        self._seen: dict[int, Any] = {}

    def of(self, expr: Any, env: Frame, depth: int) -> Loader | None:
        if not expr or depth > _MAX_DEPTH or id(expr) in self._seen:
            return None
        self._seen[id(expr)] = expr
        if expr[0] == "slice":
            return self.of(expr[2], Frame(env.at, expr[1]), depth + 1)
        if expr[0] == "call":
            return self._call(expr, env, depth)
        found = [self.of(part, env, depth + 1) for part in _handed_on(expr, env)]
        return _either([one for one in found if one is not None])

    def _call(self, expr: Any, env: Frame, depth: int) -> Loader | None:
        _, target, args = expr
        t = self._reader.read(target, env)
        if target == ("global", "__import__"):
            t = ("x", "importlib.__import__", ())
        if t is not None and t[:2] == ("b", _GETATTR):
            return self._attribute([value for _, value in args], env, depth)
        inner, given = _asked(self._reader, t, args)
        if inner is not None:
            return _passed(inner, given, env)
        return self._chosen(target, args, env, depth) if t is None or t[0] != "b" else None

    def _attribute(self, given: list[Expr], env: Frame, depth: int) -> Loader | None:
        """``getattr(module, name)``."""
        holder = self.of(given[0], env, depth + 1) if len(given) > 1 else None
        if holder is None or not holder.params or not _unchanged(given[1], env):
            return None
        return holder._replace(params=holder.params | _parameters(given[1], env), module=False)

    def _chosen(self, target: Expr, args: Args, env: Frame, depth: int) -> Loader | None:
        """A loader that was itself loaded, from a setting, and is handed the texts."""
        inner = self.of(target, env, depth + 1)
        params = [_parameters(value, env) for _, value in args]
        if inner is None or inner.params or inner.module or not params or not all(params):
            return None
        return Loader(frozenset().union(*params), whole=False)


def _handed_on(expr: Any, env: Frame) -> Sequence[Expr]:
    """The expressions that the value of *expr* may come from."""
    form = expr[0]
    if form == "use":
        return [env.defs[i] for i in expr[1]]
    if form in ("returned", "list", "tuple"):
        return expr[1]
    if form in ("choice", "bool"):
        return expr[-2:]
    if form in ("declared", "comp"):
        return expr[2:3]
    picked = form == "item" and expr[2] and expr[2][:2] == ("lit", "int")
    return expr[1:2] if form == "narrow" or picked else ()


def _either(found: list[Loader]) -> Loader | None:
    """What a function is that hands back what one of *found* does."""
    if not found or len({one.package for one in found}) > 1:
        return None
    return Loader(
        frozenset().union(*(one.params for one in found)),
        app=any(one.app for one in found),
        module=all(one.module for one in found),
        whole=all(one.whole for one in found),
        package=found[0].package,
    )


def _passed(loader: Loader, given: list[Expr], env: Frame) -> Loader | None:
    """*loader* as the function around it uses it. None where a part of the name is
    neither from that function's parameters nor chosen elsewhere."""
    params = [_parameters(expr, env) for expr in given]
    if not any(params):
        fixed = any(_texts(expr) for expr in given)
        return None if fixed else loader._replace(params=frozenset())
    if not all(params):
        return None
    whole = loader.whole and all(_unchanged(expr, env) for expr in given)
    return loader._replace(params=frozenset().union(*params), whole=whole)


def _parameters(expr: Expr, env: Frame) -> frozenset[int]:
    """The parameters of the function that *expr* is made of."""
    found: set[int] = set()
    pending: list[Any] = [expr]
    followed: set[int] = set()
    while pending:
        one = pending.pop()
        if not isinstance(one, tuple) or not one:
            continue
        if one[0] == "param":
            found.add(one[2])
        elif one[0] == "use":
            pending += [env.defs[i] for i in one[1] if i not in followed]
            followed.update(one[1])
        else:
            pending += one
    return frozenset(found)


def _unchanged(expr: Any, env: Frame, followed: frozenset[int] = frozenset()) -> bool:
    """Whether *expr* can be a parameter or a part of one, with no text added."""
    form = expr[0] if expr else None
    if form == "use":
        seen = followed.union(expr[1])
        return any(_unchanged(env.defs[i], env, seen) for i in expr[1] if i not in followed)
    if form in ("list", "tuple"):
        return all(_unchanged(one, env, followed) for one in expr[1])
    if form in ("part", "each", "item", "narrow"):
        return _unchanged(expr[1], env, followed)
    if form == "call" and expr[1] and expr[1][0] == "attr" and expr[1][2] in _SPLITS:
        return _unchanged(expr[1][1], env, followed)
    return form == "param"
