"""Python source -> :mod:`.expressions`."""

from __future__ import annotations

import ast
from collections.abc import Iterable

from repowise.core.ingestion.python_local_refs import parse_python_module

from .expressions import (
    Assigned,
    Call,
    Choice,
    Class,
    Expr,
    Function,
    Item,
    Joined,
    Member,
    Module,
    Name,
    Text,
    Unread,
)

_BRANCHES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.Match)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_SELF = ("self", "cls")


def read_python(path: str, source: str) -> Module | None:
    """*source* as a :class:`.Module`, or None when it does not parse or nests too deeply."""
    module = Module(path, Function(path, ""))
    try:
        tree = parse_python_module(source)
        for node in tree.body if tree is not None else ():
            _read(node, module, None, module.top, True)
    except RecursionError:  # generated code: thousands of terms or `elif`s in one statement
        return None
    return module if tree is not None else None


def _expr(node: ast.AST | None) -> Expr:
    match node:
        case ast.Constant(value=str() | int() as value) if not isinstance(value, bool):
            return Text(str(value))
        case ast.JoinedStr(values=values):
            return Joined(tuple(_expr(v) for v in values))
        case ast.FormattedValue(value=value) | ast.Await(value=value):
            return _expr(value)
        case ast.Name(id=name):
            return Name(name) if name.isidentifier() else Unread(name[1:])  # see `_hide`
        case ast.Attribute(value=value, attr=name):
            return Member(_expr(value), name)
        case (
            ast.BinOp(left=ast.Constant(value=int()), op=ast.Add() | ast.Mod())
            | ast.BinOp(op=ast.Add(), right=ast.Constant(value=int()))
        ):
            return Unread("number")
        case ast.BinOp(left=left, op=ast.Add(), right=right):
            return Joined((_expr(left), _expr(right)))
        case ast.BinOp(left=left, op=ast.Mod(), right=right):
            values = right.elts if isinstance(right, ast.Tuple) else [right]
            return _call(Member(_expr(left), "%"), values, [], node)
        case ast.IfExp(body=body, orelse=orelse):
            return Choice((_expr(body), _expr(orelse)))
        case ast.BoolOp(op=ast.Or(), values=values):
            return Choice(tuple(_expr(v) for v in values))
        case ast.Subscript(value=value, slice=key):
            written = isinstance(key, ast.Constant) and isinstance(key.value, str)
            return Item(_expr(value), key.value if written else None)
        case ast.Call(func=func, args=args, keywords=keywords):
            return _call(_expr(func), args, keywords, node)
    return Unread(type(node).__name__.lower())


def _type(node: ast.expr) -> Expr:
    """The type *node* names, out of ``X | None``, ``Optional[X]`` and ``Annotated[X, ...]``."""
    match node:
        case ast.BinOp(left=left, op=ast.BitOr()):
            return _type(left)
        case ast.Subscript(value=ast.Name(id="Annotated"), slice=ast.Tuple(elts=[named, *_])):
            return _type(named)
        case ast.Subscript(value=ast.Name(id="Optional"), slice=named):
            return _type(named)
    return _expr(node)


def _call(callee: Expr, args: list[ast.expr], keywords: list[ast.keyword], node: ast.expr) -> Call:
    starred = next((i for i, a in enumerate(args) if isinstance(a, ast.Starred)), len(args))
    return Call(
        callee,
        tuple(_expr(a) for a in args[:starred]),
        {k.arg: _expr(k.value) for k in keywords if k.arg},
        (node.lineno, node.end_lineno or node.lineno),
    )


def _import(node: ast.Import | ast.ImportFrom, module: Module) -> None:
    if isinstance(node, ast.Import):
        for a in node.names:
            top = a.name.partition(".")[0]
            module.imports[a.asname or top] = (a.name if a.asname else top, None)
        return
    source = node.module or ""
    if node.level:
        package = module.path.split("/")[: -node.level]
        source = ".".join([*package, *([source] if source else [])])
    for a in node.names:
        module.imports[a.asname or a.name] = (source, a.name)


def _assign(
    target: ast.expr,
    value: Expr,
    line: int,
    module: Module,
    cls: Class | None,
    fn: Function,
    settled: bool,
) -> None:
    match target:
        case ast.Tuple(elts=parts) | ast.List(elts=parts):
            for part in parts:
                _assign(part, Unread("part"), line, module, cls, fn, settled)
        case ast.Name(id=name) if cls is not None:
            cls.fields.setdefault(name, []).append((None, value))
        case ast.Name(id=name):
            fn.assigned.setdefault(name, []).append(Assigned(line, settled, value))
        case ast.Attribute(value=ast.Name(id=owner), attr=name) if owner in _SELF and fn.owner:
            fn.owner.fields.setdefault(name, []).append((fn, value))
        case ast.Subscript(value=of, slice=ast.Constant(value=str() as key)):
            if isinstance(of, ast.Attribute) and of.attr == "config":
                module.config.setdefault(key, []).append((fn, value))


def _read(node: ast.AST, module: Module, cls: Class | None, fn: Function, settled: bool) -> None:
    """Record what *node* declares, assigns, returns and calls, in *fn* or the body of *cls*."""
    match node:
        case ast.Import() | ast.ImportFrom():
            _import(node, module)
        case ast.ClassDef():
            found = Class(node.name, module.path, tuple(_expr(b) for b in node.bases))
            module.classes[node.name] = found
            for child in node.body:
                _read(child, module, found, fn, True)
            return
        case ast.FunctionDef() | ast.AsyncFunctionDef():
            _function(node, module, cls, fn)
            return
        case ast.Assign(targets=targets, value=value):
            for target in targets:
                _assign(target, _expr(value), node.lineno, module, cls, fn, settled)
        case ast.AnnAssign(target=target, value=ast.expr() as value):
            _assign(target, _expr(value), node.lineno, module, cls, fn, settled)
        case ast.NamedExpr(target=target, value=value):
            _assign(target, _expr(value), node.lineno, module, None, fn, False)
        case ast.AugAssign(target=ast.Name() as target, op=ast.Add(), value=value) if cls is None:
            joined = Joined((_expr(target), _expr(value)))
            _assign(target, joined, node.lineno, module, cls, fn, settled)
        case ast.AugAssign(target=target):
            _assign(target, Unread("value"), node.lineno, module, cls, fn, settled)
        case ast.For(target=target) | ast.AsyncFor(target=target):
            _assign(target, Unread("each"), node.lineno, module, cls, fn, True)
        case ast.withitem(context_expr=value, optional_vars=ast.expr() as target):
            _assign(target, _expr(value), value.lineno, module, cls, fn, settled)
        case ast.Return(value=ast.expr() as value):
            fn.returns.append(_expr(value))
        case ast.Call():
            fn.calls.append(_expr(node))
        case ast.Lambda(args=args):
            _hide([a.arg for a in ast.walk(args) if isinstance(a, ast.arg)], node)
        case _ if isinstance(node, _COMPREHENSIONS):
            targets = [n for g in node.generators for n in ast.walk(g.target)]
            _hide([n.id for n in targets if isinstance(n, ast.Name)], node)
    inner = settled and not isinstance(node, _BRANCHES)
    for child in ast.iter_child_nodes(node):
        _read(child, module, cls, fn, inner)


def _hide(names: Iterable[str], node: ast.AST) -> None:
    """Mark *names* as unknown inside *node*, which binds them to values of its own.

    The mark is a digit in front, so the name is no other variable's.
    """
    hidden = set(names)
    for found in ast.walk(node) if hidden else ():
        if isinstance(found, ast.Name) and found.id in hidden:
            found.id = f"0{found.id}"


def _function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    module: Module,
    cls: Class | None,
    outer: Function,
) -> None:
    decorators = {ast.unparse(d).rpartition(".")[2] for d in node.decorator_list}
    # A function nested in a method shares its class, whose `self` it closes over.
    owner = cls or outer.owner
    fn = Function(module.path, node.name, owner, outer, node.lineno, node.end_lineno or 0)
    a = node.args
    names = [*a.posonlyargs, *a.args]
    defaults = [*[None] * (len(names) - len(a.defaults)), *a.defaults, *a.kw_defaults]
    params = list(zip([*names, *a.kwonlyargs], defaults, strict=True))
    if cls is not None and names and "staticmethod" not in decorators:
        del params[0]
    fn.positional = len(params) - len(a.kwonlyargs)
    _hide([arg.arg for arg in (a.vararg, a.kwarg) if arg], node)
    fn.params = {arg.arg: _expr(default) if default else None for arg, default in params}
    fn.types = {arg.arg: _type(arg.annotation) for arg, _ in params if arg.annotation}
    module.functions.append(fn)
    for child in node.body:
        _read(child, module, None, fn, True)
    if cls is not None and any(d.endswith("property") for d in decorators):
        cls.fields.setdefault(node.name, []).extend((fn, r) for r in fn.returns)
